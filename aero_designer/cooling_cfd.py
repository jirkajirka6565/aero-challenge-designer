"""CFD chladicí soustavy: vnitřní proudění kanály a heatboxem.

Vstupy inlet_* jsou pressure-inlet s celkovým přetlakem p0 = Cp0 · q∞ (náporový tlak), každý výstup
outlet_* má vlastní statický přetlak (Cp · q∞, nebo pevná hodnota v Pa). Průtok vzniká z rozdílu tlaků
Δp = p0 - p_out a závisí na odporu soustavy – to je to, co se porovnává. Případ = rychlost.

Heatbox jde do CFD jako čistá uzavřená skořepina (cfd_heatbox): otvory jen tam, kam vede kanál,
nepoužité otvory a otvory pro dráty zavřené. Uvnitř je hotend (blok 60 °C) a dráty se šroubem (adiabatické
překážky). Počítá se i energetická rovnice: hlavní výsledek je teplo odvedené z hotendu (výkon topení, který
pravidla soutěže měří při udržování bloku na 60 °C).

Souřadnice mm, x podélně (příď = -x), y příčně, z nahoru.
"""
import csv
import json
import os
import re

import numpy as np

SPEEDS = (25.0, 35.0, 45.0)
P_ATM = 101325.0
R_AIR = 287.05
MU_AIR = 1.81e-5
CP_AIR = 1006.43         # měrné teplo vzduchu [J/(kg·K)]
T_HOT = 60.0             # teplota hliníkového bloku hotendu podle pravidel [°C]
# tepelná vodivost šroubu M5 [W/(m·K)]: ocel (ISO 4017, třída 8.8) ~45, nerez A2 ~16, 0 = šroub nevede (adiabatický)
BOLT_K = {"ocel": 45.0, "nerez": 16.0, "adiabaticky": 0.0}
CAP_INSET = 0.6          # záslepka kanálu musí být celá aspoň takhle hluboko pod povrchem karoserie [mm]
A_REF = np.pi * 8.0 ** 2  # referenční plocha pro součinitel ztrát: otvor heatboxu Ø16 [mm²]
PORT_TOL = 0.3           # povolená odchylka průřezu kanálu od otvoru heatboxu [mm]

OUTLET_TYPES = {"cp": "Cp · q∞", "p": "Pa"}
DEFAULT_OUT = {"type": "cp", "value": 0.0}


STEPS_PER_TAU = {40: "krok τ/40", 80: "krok τ/80", 160: "krok τ/160"}
TRANSIENT_MODES = {"off": "vypnuto – jen ustálený výpočet",
                   "auto": "jen nestabilní návrhy (doporučeno)",
                   "always": "vždy"}


def default_setup():
    return {
        "speeds": list(SPEEDS),
        "air_T": 20.0,
        "hot_T": T_HOT,           # teplota bloku hotendu (pravidla: regulace na 60 °C)
        "bolt": "ocel",           # materiál šroubu M5 (vede teplo z bloku jako žebro), viz BOLT_K
        "inlet": {"type": "total", "cp0": 1.0},
        "outlets": {},            # zóna výstupu -> {"type": "cp"|"p", "value": float}
        # nestacionární dopočet s průměrováním: "off" | "auto" (neustálené, nesouměrné, výstup nasává) | "always";
        # window = nejmenší délka průměrování v dobách průchodu soustavou τ, steps_per_tau = časový krok τ/N
        "transient": {"mode": "auto", "window": 3.0, "steps_per_tau": 80},
    }


def merged_setup(s):
    d = default_setup()
    if isinstance(s, dict):
        for k in ("speeds", "air_T", "hot_T", "bolt"):
            if k in s:
                d[k] = s[k]
        if isinstance(s.get("outlets"), dict):
            d["outlets"] = {z: dict(o) for z, o in s["outlets"].items() if o.get("type") in OUTLET_TYPES}
        d["inlet"]["cp0"] = float((s.get("inlet") or {}).get("cp0", 1.0))
        tr = s.get("transient") or {}
        if tr.get("mode") in TRANSIENT_MODES:
            d["transient"]["mode"] = tr["mode"]
        if tr.get("window") is not None:
            d["transient"]["window"] = float(min(max(float(tr["window"]), 1.0), 10.0))
        if tr.get("steps_per_tau") in STEPS_PER_TAU:
            d["transient"]["steps_per_tau"] = int(tr["steps_per_tau"])
    return d


def rho(T):
    return P_ATM / (R_AIR * (T + 273.15))


def air_mu(T):
    """Dynamická viskozita vzduchu [Pa·s] při T [°C] (Sutherland)."""
    Tk = T + 273.15
    return 1.716e-5 * (Tk / 273.15) ** 1.5 * (273.15 + 110.4) / (Tk + 110.4)


def air_k(T):
    """Tepelná vodivost vzduchu [W/(m·K)] při T [°C] (Sutherlandův tvar, 0 °C: 0,0241)."""
    Tk = T + 273.15
    return 0.0241 * (Tk / 273.15) ** 1.5 * (273.15 + 194.0) / (Tk + 194.0)


def air_props(setup):
    """Konstantní vlastnosti vzduchu pro výpočet s přenosem tepla: hustota při teplotě nabíhajícího vzduchu
    (tlaky, průtok), viskozita a vodivost při teplotě filmu (T∞ + T_bloku) / 2 (přestup tepla u hotendu)."""
    s = merged_setup(setup)
    t_inf, t_hot = float(s["air_T"]), float(s["hot_T"])
    t_film = 0.5 * (t_inf + t_hot)
    return {"density": rho(t_inf), "viscosity": air_mu(t_film), "cp": CP_AIR, "k": air_k(t_film),
            "t_inf": t_inf, "t_hot": t_hot, "t_film": t_film}


def outlet_bc(setup, zone):
    o = (setup.get("outlets") or {}).get(zone) or DEFAULT_OUT
    return {"type": o.get("type", "cp"), "value": float(o.get("value", 0.0))}


def outlet_label(o):
    if o["type"] == "p":
        return "%g Pa" % o["value"]
    return "Cp %+.2f" % o["value"]


def safe_name(s):
    s = re.sub(r"[^\w\-]+", "_", s, flags=re.UNICODE).strip("_")
    return s or "soustava"


def cases(setup, zones):
    """Případ pro každou rychlost; p_out a dp jsou slovníky podle zóny výstupu (přetlaky vůči okolí)."""
    s = merged_setup(setup)
    r = rho(float(s["air_T"]))
    inl = s["inlet"]
    out = []
    for v in sorted(float(x) for x in s["speeds"]):
        q = 0.5 * r * v * v
        c = {"name": "v%02d" % round(v), "v": v, "q": q, "rho": r, "p_out": {}, "dp": {}}
        c["inlet"] = "total"
        c["p0_in"] = float(inl.get("cp0", 1.0)) * q
        for z in zones:
            o = outlet_bc(s, z)
            p = o["value"] * (q if o["type"] == "cp" else 1.0)
            c["p_out"][z] = p
            c["dp"][z] = c["p0_in"] - p
        out.append(c)
    return out


# ------------------------------------------------------------------ geometrie soustavy
def _rings(g):
    return g["C"][:, None, :] + g["U"][:, None, :] * g["R"][:, :, 0:1] + g["V"][:, None, :] * g["R"][:, :, 1:2]


def _end_role(ch, which):
    """Role konce kanálu: inlet / outlet (volný konec), None = napojený na heatbox nebo jiný kanál."""
    if ch.end_kind(which) != "free":
        return None
    if ch.end_mode(which) == "naca":
        return "inlet"
    return "inlet" if which == "a" else "outlet"


DEBUG = False


def _dbg(msg):
    if DEBUG:
        print("   [cfd] " + msg)


def standalone(design):
    """Soustava bez auta (import pro srovnání v CFD): konce se uzavírají koncovou plochou potrubí, ne karoserií."""
    return bool(design.data.get("standalone"))


def _geoms(design, ch):
    """Tvary kanálu pro CFD. Soustava bez auta: delší prodloužení volných konců, aby šikmou koncovou plochou
    potrubí prošel celý průřez (u auta stačí 8 mm za povrch karoserie)."""
    return ch.geoms(ext_free=30.0 if standalone(design) else 8.0)


def _end_field(design, ch, g, which, mirror=False):
    """Znaménková vzdálenost od plochy, kterou se volný konec uzavírá (záporná na straně kanálu).
    Návrh s autem: karoserie. Soustava bez auta: rovina koncové plochy potrubí (uložená při importu),
    jinak kolmá rovina v koncovém bodě osy."""
    if not standalone(design):
        from .cut import body_field
        if _end_role(ch, which) == "inlet":
            pl = _inlet_plane(design, g, which)
            if pl is not None:
                c, n = pl
                return lambda W: (np.asarray(W, float) - c) @ n
        return lambda W: body_field(design, W)
    op = ch.data[which].get("opening")
    if op:
        c, n = np.asarray(op["c"], float), np.asarray(op["n"], float)
        if mirror:
            c, n = c * np.array([1.0, -1.0, 1.0]), n * np.array([1.0, -1.0, 1.0])
    else:
        k = 1 if which == "a" else len(g["C"]) - 2
        c = g["C"][k]
        n = -g["T"][k] if which == "a" else g["T"][k]
    n = n / max(np.linalg.norm(n), 1e-9)
    return lambda W: (np.asarray(W, float) - c) @ n


MERGE_FRAC = 0.4         # konec, jehož průřez je aspoň z této části uvnitř jiného kanálu, se do něj vlévá


def _present(g, a=1, b=None):
    """Část trubky bez prodloužení konců (to v CFD neexistuje, když konec není oříznutý karoserií)."""
    b = len(g["C"]) - 2 if b is None else b
    return {k: g[k][a:b + 1] for k in ("C", "T", "U", "V", "R")}


def _merged_ends(design):
    """Volné konce, které se vlévají do jiného kanálu: {(index kanálu, kopie, konec): jméno kanálu}.

    Konec se vlévá, když je jeho průřez aspoň z MERGE_FRAC uvnitř jiného kanálu a sám končí uvnitř karoserie
    (u soustavy bez auta: celý uvnitř). Takový konec není výstup ani vstup – uzavře se stěnou, kterou druhý
    kanál ořízne, a proud pokračuje druhým kanálem. Když jsou dva konce v sobě navzájem, výstupem zůstane
    dřívější kanál."""
    cache = getattr(design, "_cfd_merged", None)
    if cache is not None:
        return cache
    from .cut import tube_field, body_field
    alone = standalone(design)
    groups = []
    for ci, ch in enumerate(design.channels):
        if ch is None:
            continue
        for gi, g in enumerate(_geoms(design, ch)):
            groups.append((ci, gi, ch, _present(g), g))

    def end_ring(g, which):
        R = _rings(g)
        return R[1 if which == "a" else len(R) - 2]

    def frac_in(ring, pg):
        return float((tube_field(pg, ring) < -0.1).mean())

    def merges(ring, pg):
        fr = frac_in(ring, pg)
        if alone:
            return fr > 0.95
        if fr > 0.95:
            return True
        return fr >= MERGE_FRAC and float((body_field(design, ring) > 0).mean()) <= 0.1
    out = {}
    for ci, gi, ch, pg, g in groups:
        for which in ("a", "b"):
            if _end_role(ch, which) is None:
                continue
            ring = end_ring(g, which)
            for cj, gj, ch2, pg2, g2 in groups:
                if (cj, gj) == (ci, gi) or not merges(ring, pg2):
                    continue
                mutual = any(_end_role(ch2, w2) is not None and merges(end_ring(g2, w2), pg) for w2 in ("a", "b"))
                if mutual and (cj, gj) > (ci, gi):
                    continue                          # dvojice konců v sobě: výstupem zůstává tenhle
                out[(ci, gi, which)] = ch2.name + (" (zrc.)" if gj else "")
                break
    design._cfd_merged = out
    return out


def _inlet_plane(design, g, which):
    """Vstup se uzavírá rovinou: tečná rovina karoserie v bodě, kde osa kanálu prochází povrchem.
    Vrací (bod, vnější normála) nebo None."""
    from .cut import body_field
    C = g["C"]
    order = list(range(len(C))) if which == "a" else list(range(len(C) - 1, -1, -1))
    f = body_field(design, C[order])
    out_ = f >= 0
    if not out_[0] or out_.all():
        return None
    k = int(np.argmax(~out_))                   # první bod osy uvnitř karoserie (od konce)
    A, B = C[order[k]][None], C[order[k - 1]][None]
    X = _zero_on_segments(lambda W: body_field(design, W), A, B)[0]
    h = 0.4
    E = np.eye(3) * h
    grad = np.array([(body_field(design, (X + e)[None])[0] - body_field(design, (X - e)[None])[0]) / (2 * h) for e in E])
    if np.linalg.norm(grad) < 1e-6:
        return None
    n = grad / np.linalg.norm(grad)
    return X, n


def _cap_index(design, ch, g, which):
    """Index prstence, kterým se konec kanálu zaslepí: hrdlo a NACA v otvoru, výřez první prstenec
    celý pod povrchem karoserie. U výřezu je to jen záloha, když nejde ořez plochou karoserie (_body_cut_end)."""
    rings = _rings(g)
    n = len(rings)
    order = range(n) if which == "a" else range(n - 1, -1, -1)
    mode = ch.end_mode(which)
    if mode in ("scoop", "naca") or standalone(design):
        return 1 if which == "a" else n - 2       # 0 a n-1 jsou jen prodloužení do otvoru
    idx = list(order)[: max(2, n - 3)]
    from .cut import body_field
    f = body_field(design, rings[idx].reshape(-1, 3)).reshape(len(idx), -1).max(axis=1)
    inside = np.where(f < -CAP_INSET)[0]
    if not len(inside):
        return idx[-1]
    k = min(inside[0] + 1, len(idx) - 1)       # o prstenec dál – rovná plocha bez dotyku povrchu
    return idx[k]


def _grid_faces(nr, m, closed=True):
    """Trojúhelníky pravidelné mřížky nr řad × m bodů (řada za řadou), po obvodu uzavřené."""
    idx = np.arange(m if closed else m - 1)
    nxt = (idx + 1) % m
    f = []
    for i in range(nr - 1):
        f.append(np.column_stack([np.full(len(idx), 3), i * m + idx, (i + 1) * m + idx, (i + 1) * m + nxt]))
        f.append(np.column_stack([np.full(len(idx), 3), i * m + idx, (i + 1) * m + nxt, i * m + nxt]))
    return np.vstack(f).ravel()


def _zero_on_segments(field, A, B, iters=24):
    """Bod, kde pole přechází přes nulu na úsečkách A→B (field(A) < 0 <= field(B)), půlením intervalu."""
    lo = np.zeros(len(A))
    hi = np.ones(len(A))
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        ins = field(A + (B - A) * mid[:, None]) < 0
        lo = np.where(ins, mid, lo)
        hi = np.where(ins, hi, mid)
    t = 0.5 * (lo + hi)
    return A + (B - A) * t[:, None]


CUT_MAX_ANGLE = 82.0     # nejvyšší šikmost řezu vůči kolmému průřezu [°] – jen pojistka pro skoro tečný výstup
                         # (výstup má tvar otvoru v karoserii jako v aplikaci; ostrý klín u špičky řeší síť
                         # stupňovitými prizmaty, viz remote/mesh.py)


def _body_cut_end(design, ch, g, which, mirror=False):
    """Konec kanálu typu výřez oříznutý skutečně plochou karoserie (jako v aplikaci).

    Kde kanál vychází z karoserie skoro tečně, řez by vytvořil dlouhý břitový klín mezi stěnou a výstupem,
    ve kterém se zhroutí mezní vrstva. Proto je délka řezu podél osy omezená na D · tan(CUT_MAX_ANGLE):
    za tím špičku utne kolmá rovina (stěna a výstup pak svírají aspoň 90° - CUT_MAX_ANGLE).

    Vrací (k, řady, záslepka, plocha, utnuto) nebo None, když řez nejde udělat čistě (kanál nevystupuje celým
    průřezem z karoserie). k = prstenec celý uvnitř karoserie, kde končí běžná trubka; řady = mřížka stěny
    od prstence k po čáru řezu (každá površka trubky zvlášť až k povrchu); záslepka leží na ploše karoserie."""
    import pyvista as pv
    if ch.end_mode(which) != "cut":
        return None
    surf = _end_field(design, ch, g, which, mirror)
    rings = _rings(g)
    n, m, _ = rings.shape
    order = list(range(n)) if which == "a" else list(range(n - 1, -1, -1))
    idx = order[: max(2, n - 3)]                  # po celé délce (krátký kanál může být venku skoro celý)
    f = surf(rings[idx].reshape(-1, 3)).reshape(len(idx), m)
    inside = np.where(f.max(axis=1) < -CAP_INSET)[0]
    if not len(inside) or inside[0] == 0:
        _dbg("bodycut %s%s: žádný prstenec celý uvnitř" % (ch.name, which))
        return None
    s_in = int(inside[0])                         # index v idx (0 = konec kanálu)
    if not (f[0] >= 0).all():                     # konec musí být celý venku, jinak by řez nebyl uzavřený
        _dbg("bodycut %s%s: konec není celý venku (min f %.2f)" % (ch.name, which, f[0].min()))
        return None
    path = rings[idx[s_in::-1]]                   # (s_in+1, m, 3): od prstence uvnitř ke konci
    c_in = path[0].mean(axis=0)
    ax = path[-1].mean(axis=0) - c_in             # osa ven z karoserie
    ax = ax / max(np.linalg.norm(ax), 1e-9)
    cols = np.arange(m)

    def crossings(field, fp):
        first = np.argmax(fp >= 0, axis=0)        # první stanice venku (>= 1, protože fp[0] < 0)
        return first, _zero_on_segments(field, path[first - 1, cols], path[first, cols])

    bf = surf
    first, P = crossings(bf, f[s_in::-1])
    a = (P - c_in) @ ax
    rad = P - c_in - np.outer(a, ax)
    D = 2.0 * float(np.linalg.norm(rad, axis=1).mean())
    a_lim = float(a.min()) + D * np.tan(np.radians(CUT_MAX_ANGLE))
    trimmed = bool(a.max() > a_lim)
    field = bf
    if trimmed:
        def field(W):
            return np.maximum(surf(W), (W - c_in) @ ax - a_lim)
        fp = field(path.reshape(-1, 3)).reshape(path.shape[:2])
        first, P = crossings(field, fp)
    # mřížka stěny: každá površka přeuspořádaná po délce do M dílů
    M = max(2, int(first.max()))
    rows = np.empty((M + 1, m, 3))
    for j in range(m):
        pl = np.vstack([path[:first[j], j], P[j]])
        seg = np.linalg.norm(np.diff(pl, axis=0), axis=1)
        s = np.concatenate([[0.0], np.cumsum(seg)])
        t = np.linspace(0.0, s[-1], M + 1)
        for d in range(3):
            rows[:, j, d] = np.interp(t, s, pl[:, d])
    rows[0] = path[0]
    rows[-1] = P
    # záslepka: soustředné kružnice z čáry řezu, vnitřní body promítnuté podél osy na plochu řezu
    c = P.mean(axis=0)
    # směr promítnutí: normála roviny proložené čárou řezu (u šikmého řezu se od osy liší), záložně osa;
    # bod, který nejde promítnout ani jedním směrem, zůstane na přímce k těžišti (záslepka je pořád uzavřená)
    nrm = np.linalg.svd(P - c, full_matrices=False)[2][-1]
    dirs = [nrm, ax]
    K = 5
    levels = [P]
    for sc in np.linspace(1.0, 0.0, K + 1)[1:]:
        Q = c + (P - c) * sc if sc > 0 else c[None, :]
        out = Q.copy()
        todo = np.ones(len(Q), bool)
        for dv in dirs:
            if not todo.any():
                break
            span = float(np.ptp(P @ dv)) + D + 2.0
            A, B = Q[todo] - dv * span, Q[todo] + dv * span
            fa, fb = field(A), field(B)
            up = (fa < 0) & (fb >= 0)
            dn = (fb < 0) & (fa >= 0)
            ok = up | dn
            if ok.any():
                A2 = np.where(up[:, None], A, B)[ok]
                B2 = np.where(up[:, None], B, A)[ok]
                ids = np.where(todo)[0][ok]
                out[ids] = _zero_on_segments(field, A2, B2)
                todo[ids] = False
        if todo.any():
            _dbg("bodycut %s%s: %d bodů záslepky bez promítnutí (úroveň %.2f)" % (ch.name, which, todo.sum(), sc))
        levels.append(out)
    pts = np.vstack(levels[:-1] + [levels[-1][:1]])
    faces = [_grid_faces(K, m)]
    ci = K * m
    o = (K - 1) * m
    faces.append(np.column_stack([np.full(m, 3), o + cols, o + (cols + 1) % m, np.full(m, ci)]).ravel())
    cap = pv.PolyData(pts, np.concatenate(faces))
    return idx[s_in], rows, cap, float(cap.area), trimmed


def _disc(ring):
    import pyvista as pv
    m = len(ring)
    c = ring.mean(axis=0)
    pts = np.vstack([ring, c])
    idx = np.arange(m)
    faces = np.column_stack([np.full(m, 3), idx, (idx + 1) % m, np.full(m, m)]).ravel()
    return pv.PolyData(pts, faces)


def _ring_area(ring):
    c = ring.mean(axis=0)
    a = np.cross(ring - c, np.roll(ring, -1, axis=0) - c)
    return 0.5 * float(np.linalg.norm(a.sum(axis=0)))


def system_summary(design):
    """Přehled kanálů pro dialog: [dict(name, copies, a, b, A_min, length)]."""
    rows = []
    merged = _merged_ends(design)
    for ci, ch in enumerate(design.channels):
        if ch is None:
            continue
        ar = ch.areas()

        def desc(w):
            k = ch.end_kind(w)
            if k == "port":
                return "heatbox %s" % ch.data[w].get("port", "")
            if k == "join":
                return "větev z %s" % ch.join_parent(w)
            if (ci, 0, w) in merged:
                return "vlévá se do %s" % merged[(ci, 0, w)]
            role = "vstup" if _end_role(ch, w) == "inlet" else "výstup"
            mode = {"cut": "výřez", "scoop": "hrdlo", "naca": "NACA"}[ch.end_mode(w)]
            return "%s (%s)" % (role, mode)
        rows.append({"name": ch.name, "copies": 2 if ch.mirror else 1, "a": desc("a"), "b": desc("b"),
                     "A_a": float(ar[0]), "A_b": float(ar[-1]), "A_min": float(ar.min()),
                     "length": float(ch.length)})
    return rows


def boundary_parts(design, notes=None):
    """Záslepky volných konců: [(role, jméno, PolyData, plocha mm²)] vč. zrcadlených kopií."""
    out = []
    merged = _merged_ends(design)
    for ci, ch in enumerate(design.channels):
        if ch is None:
            continue
        gs = _geoms(design, ch)
        for gi, g in enumerate(gs):
            suffix = "" if gi == 0 else "_zrc"
            rings = _rings(g)
            for which in ("a", "b"):
                role = _end_role(ch, which)
                if role is None or (ci, gi, which) in merged:
                    continue
                name = "%s_%s%s" % (role, safe_name(ch.name), suffix)
                bc = _body_cut_end(design, ch, g, which, mirror=gi > 0)
                if bc is not None:
                    out.append((role, name, bc[2], bc[3]))
                    continue
                ring = rings[_cap_index(design, ch, g, which)]
                out.append((role, name, _disc(ring), _ring_area(ring)))
                if notes is not None and ch.end_mode(which) == "cut" and not standalone(design):
                    notes.append("%s: konec kanálu nevystupuje celým průřezem z karoserie – místo ořezu karoserií "
                                 "je kolmá záslepka pod povrchem." % name)
    return out


def outlet_zones(design):
    """Jména zón výstupů (bez stavby geometrie): [(zóna, jméno kanálu)] vč. zrcadlených kopií."""
    out = []
    merged = _merged_ends(design)
    for ci, ch in enumerate(design.channels):
        if ch is None:
            continue
        for gi, suffix in enumerate([""] + (["_zrc"] if ch.mirror else [])):
            for which in ("a", "b"):
                if _end_role(ch, which) == "outlet" and (ci, gi, which) not in merged:
                    out.append(("outlet_%s%s" % (safe_name(ch.name), suffix), ch.name + (" (zrc.)" if suffix else "")))
    return out


def mirror_port_miss(design):
    """Souměrné kanály, jejichž zrcadlená kopie u heatboxu nemíří do žádného otvoru (otočený heatbox)."""
    ports = (design.data.get("_platform") or {}).get("ports") or []
    pose = design.part_pose("heatbox")
    out = []
    for ch in design.channels:
        if ch is None or not ch.mirror:
            continue
        for which in ("a", "b"):
            if ch.end_kind(which) != "port":
                continue
            c = pose.inv(ch.mirror_end(which)[0])
            if not ports or min(np.linalg.norm(np.asarray(p["c"], float) - c) for p in ports) > 1.0:
                out.append(ch.name)
                break
    return out


def port_mismatch(design):
    """Kanály, jejichž průřez u heatboxu nesedí na otvor (odchylka od kruhu otvoru > PORT_TOL)."""
    bad = []
    for ch in design.channels:
        if ch is None:
            continue
        for which, i in (("a", 0), ("b", -1)):
            if ch.end_kind(which) != "port":
                continue
            c, n, r = ch.end(which)
            ring = ch.rings[i]
            d = ring - c
            T = ch.T[i]                     # stopa trubky na stěně = průřez promítnutý podél osy (i šikmé konce)
            tn = float(T @ n)
            d -= np.outer(d @ n / tn, T) if abs(tn) > 0.2 else np.outer(d @ n, n)
            dev = float(np.abs(np.linalg.norm(d, axis=1) - r).max())
            if dev > PORT_TOL:
                bad.append((ch.name, which, dev))
    return bad


def _save(poly, path):
    poly = poly.extract_surface(algorithm="dataset_surface").triangulate()
    poly.save(path, binary=True)


def _grad(g, W, h=0.15):
    """Směr gradientu pole trubky (vnější normála jejího povrchu) v bodech W."""
    from .cut import tube_field
    G = np.column_stack([tube_field(g, W + e) - tube_field(g, W - e) for e in np.eye(3) * h])
    return G / np.maximum(np.linalg.norm(G, axis=1, keepdims=True), 1e-9)


def _coincident_offset(g2, own, W, f2):
    """Posun pole dřívějšího kanálu g2 pro ořez stěny pozdějšího kanálu own.

    Běžně stěna zasahuje o EDGE_OVERLAP do druhého kanálu (bez škvíry). Kde ale stěny obou kanálů leží na sobě
    (zrcadlené větve ze společného otvoru, souběžný úsek), měla by obě stejnou stěnu dvakrát a ořez by podle
    šumu pole střídavě bral jednu nebo druhou (zubatý šev, dvojité plochy). Tam stěnu drží jen dřívější kanál:
    pozdější se ořízne už EDGE_OVERLAP/2 před ním. Mezi souběžnou a příčnou stěnou se posun mění plynule."""
    from .cut import EDGE_OVERLAP as e
    off = np.full(len(W), e)
    band = np.abs(f2) < 4.0 * e
    if band.any():
        Wb = W[band]
        dot = np.einsum("ij,ij->i", _grad(g2, Wb), _grad(own, Wb))
        w = np.clip((dot - 0.90) / 0.09, 0.0, 1.0)          # 0 příčně (< 25°), 1 souběžně (< 8°)
        off[band] = e - 1.5 * e * w
    return off


def cfd_walls(design, cancel=None):
    """Stěny kanálů pro CFD vnitřního proudění: celé trubky mezi záslepkami (karoserie ořezává jen konce typu
    výřez – kanál, který uprostřed místy vystoupí z karoserie, nesmí mít díru), části uvnitř jiného kanálu
    (rozvětvení) jsou odstraněné.
    Vrací {index kanálu: PolyData} (vč. zrcadlených kopií)."""
    from . import cut as cutmod

    def check():
        if cancel is not None and cancel():
            raise cutmod.Cancelled()
    import pyvista as pv
    groups = []
    merged = _merged_ends(design)
    for ci, ch in enumerate(design.channels):
        if ch is None:
            continue
        for gi, g in enumerate(_geoms(design, ch)):
            n = len(g["C"])
            ends = []
            ia, ib = 0, n - 1
            discs = []
            pa, pb = 0, n - 1                          # rozsah trubky, kterým se ořezávají ostatní kanály
            if (ci, gi, "a") in merged:                # vlévá se do jiného kanálu: konec uzavře stěna,
                ia = pa = 1                            # kterou ten kanál ořízne
                discs.append(_disc(_rings(g)[1]))
            elif _end_role(ch, "a"):
                bc = _body_cut_end(design, ch, g, "a", mirror=gi > 0)
                ia = bc[0] if bc is not None else _cap_index(design, ch, g, "a")
                if bc is not None:
                    ends.append(bc[1])
                else:
                    pa = ia
            if (ci, gi, "b") in merged:
                ib = pb = n - 2
                discs.append(_disc(_rings(g)[n - 2]))
            elif _end_role(ch, "b"):
                bc = _body_cut_end(design, ch, g, "b", mirror=gi > 0)
                ib = bc[0] if bc is not None else _cap_index(design, ch, g, "b")
                if bc is not None:
                    ends.append(bc[1])
                else:
                    pb = ib
            groups.append((ci, g, ia, ib, ends, discs, _present(g, pa, pb)))
    allg = [grp[6] for grp in groups]
    out = {}
    for gi_, (ci, g, ia, ib, ends, discs, pg) in enumerate(groups):
        check()
        sub = {k: g[k][ia:ib + 1] for k in ("C", "T", "U", "V", "R")}
        sub["caps"] = (False, False)
        surf = cutmod._tube_surface(sub, caps=False).triangulate()
        for rows in ends:                         # konec oříznutý plochou karoserie (navazuje na prstenec ia/ib)
            nr, m, _ = rows.shape
            surf = surf.merge(pv.PolyData(rows.reshape(-1, 3), _grid_faces(nr, m)))
        for dsc in discs:
            surf = surf.merge(dsc.triangulate())
        if ends or discs:
            surf = surf.clean(tolerance=1e-6, absolute=True)
        near = [(g2, j < gi_) for j, g2 in enumerate(allg)
                if j != gi_ and cutmod._bbox_mask(np.asarray(surf.points), [g2], pad=1.0).any()]
        if near:
            def field(W, near=near, own=pg):
                f = np.full(len(W), cutmod.FAR)
                for g2, later in near:
                    m = cutmod._bbox_mask(W, [g2])
                    if m.any():
                        f2 = cutmod.tube_field(g2, W[m])
                        f[m] = np.minimum(f[m], f2 + (_coincident_offset(g2, own, W[m], f2) if later
                                                      else cutmod.EDGE_OVERLAP))
                return f
            surf = cutmod._clip_refined(surf, field, keep_positive=True, band=1.0, nsub=2, check=check)
        if surf.n_cells:
            out.setdefault(ci, []).append(surf)
    return {ci: (ps[0] if len(ps) == 1 else ps[0].merge(ps[1:])) for ci, ps in out.items()}


def build_geometry(design, platform, progress=None, cancel=None):
    """Plochy pro CFD vnitřního proudění: stěny kanálů (celé trubky mezi záslepkami, u heatboxu končí v rovině
    jeho stěny), záslepky vstupů/výstupů a heatbox jako uzavřená skořepina. Vrací dict s PolyData."""
    from . import cfd_heatbox

    def step(msg):
        if progress is not None:
            progress(msg)
    step("Stěny kanálů…")
    walls = cfd_walls(design, cancel)
    step("Heatbox…")
    geo = {"walls": {}, "bounds": [], "heatbox": None, "warnings": [], "hb_inner": None, "hb_holes": 0}
    box, hpose = None, None
    if platform is not None:
        shell, box, inner, nh, hpose = cfd_heatbox.build(design, platform)
        geo["heatbox"] = shell
        # dutina v návrhu: osový obal (u otočeného heatboxu obal otočené dutiny – střed sedí)
        geo["hb_inner"] = None if inner is None else hpose.aabb(np.asarray(inner[0], float),
                                                                np.asarray(inner[1], float))
        geo["hb_holes"] = nh
        geo["hb_parts"] = cfd_heatbox.inner_parts(design, platform)
        geo["bolt_fins"] = cfd_heatbox.bolt_fins(design, platform)
        if not any(z == "hotend" for z, _ in geo["hb_parts"]):
            geo["warnings"].append("Heatbox nemá hotend – tepelný výpočet nemá zdroj tepla.")
        elif nh == 0:
            geo["warnings"].append("Do heatboxu nevede žádný kanál – hotend se neochladí.")
        if inner is not None:               # vlastní osy dutiny (řezy a jejich zobrazení u otočeného heatboxu)
            lo, hi = np.asarray(inner[0], float), np.asarray(inner[1], float)
            geo["hb_frame"] = {"center": [float(v) for v in hpose.apply((lo + hi) / 2)],
                               "axes": [[float(v) for v in hpose.R[:, i]] for i in range(3)],
                               "half": [float(v) for v in (hi - lo) / 2], "rot": list(hpose.rot),
                               "rotated": bool(hpose.rotated)}
    for ci, w in walls.items():
        ch = design.channels[ci]
        w = w.extract_surface(algorithm="dataset_surface")
        if box is not None:
            # prodloužení kanálu do otvoru heatboxu pryč – kanál končí v rovině vnější stěny, dál vede válec
            # otvoru; ořez se dělá v rámci heatboxu (u otočeného heatboxu podél jeho stěn)
            lo, hi = box
            wl = w.copy()
            wl.points = hpose.inv(np.asarray(w.points, float))
            w = hpose.poly(wl.clip_box((lo[0], hi[0], lo[1], hi[1], lo[2], hi[2])).extract_surface(
                algorithm="dataset_surface"))
        geo["walls"][safe_name(ch.name)] = (ch.name, ch.mirror, w)
    step("Vstupy a výstupy…")
    geo["bounds"] = boundary_parts(design, geo["warnings"])
    for name in mirror_port_miss(design):
        geo["warnings"].append("Zrcadlená kopie kanálu %s nesedí na otvor otočeného heatboxu (heatbox otočený "
                               "nesouměrně podle osy auta) – otvor zůstane zavřený. Vypni symetrii kanálu a udělej "
                               "samostatnou kopii napojenou na skutečný otvor." % name)
    for name, which, dev in port_mismatch(design):
        geo["warnings"].append("Kanál %s: průřez u heatboxu se liší od otvoru o %.1f mm – na napojení vznikne "
                               "mezera nebo přesah." % (name, dev))
    return geo


def export_package(design, platform, setup, folder, title="soustava", progress=None, geo=None):
    """Zapíše do složky geometrii (STL v mm), cases.csv, setup.json a README.txt. Vrací souhrn.
    geo: hotová geometrie z build_geometry (jinak se spočítá)."""
    def step(msg):
        if progress is not None:
            progress(msg)
    s = merged_setup(setup)
    if geo is None:
        geo = build_geometry(design, platform, progress)
    step("Zapisuji soubory…")
    gdir = os.path.join(folder, "geometry")
    os.makedirs(gdir, exist_ok=True)
    files = {}
    for key, (name, mirror, w) in geo["walls"].items():
        fn = "wall_%s.stl" % key
        _save(w, os.path.join(gdir, fn))
        files[fn] = "stěna kanálu %s%s" % (name, " (obě strany)" if mirror else "")
    bounds = []
    for role, name, poly, area in geo["bounds"]:
        fn = name + ".stl"
        _save(poly, os.path.join(gdir, fn))
        b = {"role": role, "zone": name, "area_mm2": round(area, 2)}
        if role == "outlet":
            b["bc"] = outlet_bc(s, name)
        bounds.append(b)
        files[fn] = ("vstup" if role == "inlet" else "výstup") + " kanálu, %.1f mm²" % area
    if geo.get("heatbox") is not None:
        _save(geo["heatbox"], os.path.join(gdir, "heatbox.stl"))
        files["heatbox.stl"] = "heatbox – uzavřená skořepina, otvory jen u kanálů (wall, adiabatická)"
    for zone, poly in geo.get("hb_parts") or []:
        _save(poly, os.path.join(gdir, zone + ".stl"))
        files[zone + ".stl"] = {"hotend": "hotend – blok s patronou a snímačem (wall, %g °C)" % s["hot_T"],
                                "hb_wires": "dráty a trubičky v heatboxu (wall, adiabatická)",
                                "hb_bolt_top": "šroub M5 nad blokem (wall, teplota bloku; vedení oceli rovnicí žebra)",
                                "hb_bolt_bot": "šroub M5 pod blokem (wall, teplota bloku; vedení oceli rovnicí žebra)",
                                "hb_bolt": "šroub M5 v heatboxu (wall)"}.get(zone, zone)

    zones = [b["zone"] for b in bounds if b["role"] == "outlet"]
    cs = cases(s, zones)
    with open(os.path.join(folder, "cases.csv"), "w", newline="", encoding="utf-8-sig") as f:
        wr = csv.writer(f, delimiter=";")
        wr.writerow(["pripad", "v_inf [m/s]", "q_inf [Pa]", "rho [kg/m3]", "p0_vstup [Pa]"]
                    + ["p_%s [Pa]" % z for z in zones] + ["dp_%s [Pa]" % z for z in zones])
        for c in cs:
            wr.writerow([c["name"], "%g" % c["v"], "%.1f" % c["q"], "%.4f" % c["rho"], "%.1f" % c["p0_in"]]
                        + ["%.1f" % c["p_out"][z] for z in zones]
                        + ["%.1f" % c["dp"][z] for z in zones])
    meta = {"title": title, "units": "mm (STL) – při importu měřítko 0.001", "setup": s,
            "air": air_props(s),
            "boundaries": bounds, "files": files, "cases": cs, "warnings": geo.get("warnings", []),
            "channels": system_summary(design)}
    with open(os.path.join(folder, "setup.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    with open(os.path.join(folder, "README.txt"), "w", encoding="utf-8") as f:
        f.write(readme(title, s, cs, files, bounds, geo.get("warnings", [])))
    step("Hotovo.")
    return {"folder": folder, "files": files, "cases": cs, "boundaries": bounds}


def readme(title, s, cs, files, bounds, warnings=()):
    L = ["CFD chladicí soustavy – %s" % title, "=" * 60, "",
         "Vnitřní proudění s přenosem tepla: kanály + heatbox s hotendem. Jednotky geometrie mm (při importu "
         "měřítko 0.001).",
         "Vzduch: %.1f °C, rho = %.4f kg/m3 (při T∞), mu = %.3g Pa·s, lambda = %.4f W/(m·K) (při teplotě filmu "
         "%.0f °C), cp = %.1f J/(kg·K), nestlačitelně, k-omega SST + energetická rovnice." % (
             s["air_T"], air_props(s)["density"], air_props(s)["viscosity"], air_props(s)["k"],
             air_props(s)["t_film"], CP_AIR), "",
         "Okrajové podmínky:",
         "- inlet_*.stl:  pressure-inlet, celkový přetlak p0_vstup = Cp0 · q∞ (náporový tlak), Cp0 = %g"
         % float(s["inlet"].get("cp0", 1.0)),
         "  a celková teplota T∞",
         "- outlet_*.stl: pressure-outlet, statický přetlak podle tabulky níže (každý výstup zvlášť), zpětný proud T∞",
         "- hotend.stl: wall s pevnou teplotou %g °C (blok s patronou a snímačem; jemná síť a mezní vrstva y+ ~ 1)"
         % float(s["hot_T"]),
         "- hb_wires.stl: adiabatické překážky (dráty, trubičky; bez mezní vrstvy)",
         "- hb_bolt_top.stl, hb_bolt_bot.stl: šroub M5 nad / pod blokem, wall s teplotou bloku; vedení tepla ocelí",
         "  (žebro) se započítá z výsledku: Q_šroub = η · Q_izoterm., η = tanh(m·Lc) / (m·Lc), m = sqrt(h·P / (k·A_c))",
         "- wall_*.stl, heatbox.stl: wall, adiabatická; materiálový bod v dutině heatboxu mimo hotend (Fault-tolerant "
         "meshing)",
         "- heatbox.stl je uzavřená skořepina: otvory jen tam, kam vede kanál, nepoužité otvory i otvory pro dráty "
         "zavřené, dno rovné",
         "- konce typu výřez končí přesně na ploše karoserie (vstup/výstup je šikmý řez jako na autě),",
         "  hrdlo a NACA kolmou záslepkou v otvoru", ""]
    L += ["Okraje kanálů:"]
    for b in bounds:
        bc = ("  " + outlet_label(b["bc"])) if "bc" in b else ""
        L.append("  %-28s %-7s %8.1f mm²%s" % (b["zone"], b["role"], b["area_mm2"], bc))
    zones = [b["zone"] for b in bounds if b["role"] == "outlet"]
    L += ["", "Případy (cases.csv):"]
    for c in cs:
        inl = "p0 %.1f Pa" % c["p0_in"]
        outs = ", ".join("%s %.1f Pa" % (z, c["p_out"][z]) for z in zones)
        L.append("  %-5s v∞ %4.0f m/s  q %7.1f Pa  %s  |  %s" % (c["name"], c["v"], c["q"], inl, outs))
    if warnings:
        L += ["", "Upozornění:"] + ["- " + w for w in warnings]
    L += ["", "Soubory:"] + ["  %-28s %s" % (k, v) for k, v in files.items()]
    L += ["", "Vyhodnotit pro každý případ:",
          "- hmotnostní průtok ṁ [kg/s] každým výstupem (a vstupem – kontrola bilance)",
          "- součinitel ztrát soustavy K = Δp / (½·rho·u²), u = ṁ / (rho·A_ref), A_ref = %.1f mm² (otvor Ø16)" % A_REF,
          "  – K závisí na rychlosti jen málo (Reynoldsovo číslo); srovnává tvar soustavy nezávisle na tom,",
          "  z jakého místa karoserie bere a kam vypouští vzduch: ṁ = rho·A_ref·sqrt(2·Δp / (rho·K))",
          "- teplo odvedené z hotendu Q [W] (integrál tepelného toku stěnou hotend) = výkon topení, který pravidla",
          "  měří při udržování bloku na teplotě; kontrola: ṁ·cp·(T_výstup − T∞) ≈ Q",
          "- G = Q / (T_bloku − T∞) [W/K], účinnost ε = Q / (ṁ·cp·(T_bloku − T∞)), rozložení tepelného toku po hotendu"]
    return "\n".join(L) + "\n"
