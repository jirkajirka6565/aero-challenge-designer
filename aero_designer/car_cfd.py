"""CFD celého auta v aerodynamickém tunelu: nastavení, oblast tunelu, geometrie pro síť a rozdělení sil na nápravy.

Auto visí v měřicí části tunelu (700 × 500 × 2000 mm) na dvou snímačích, které se nepočítají; kola se netočí a jsou
`gap` mm nad podlahou. Počítá se celé auto včetně kanálů, heatboxu a hotendu (60 °C) – kanály jsou otevřené do okolí,
takže průtok vychází ze skutečného tlaku u karoserie a nic se neodhaduje (na rozdíl od cooling_cfd).

Geometrie: uzavřená karoserie s vyříznutými kanály (cut.closed_parts), heatbox (cfd_heatbox) a z platformy jen to, co
z karoserie vyčnívá. Karoserie je plné těleso; co je uvnitř, vzduch neuvidí. Síťovač (Fault-tolerant Meshing) obalí
všechny díly dohromady, překryvy proto nevadí.

Souřadnice mm: x podélně (předek auta −x, proud teče k +x), y příčně, z nahoru, z = 0 spodní plocha podvozku.
"""
import hashlib
import json

import numpy as np

from . import cooling_cfd as cc
from . import experiments as ex

# --- tunel Leteckého ústavu FSI VUT: měřicí část 700 × 500 × 2000 mm. Před ní je v CFD nástavec s klouzavými stěnami
# (rozvoj tlaku před autem bez mezní vrstvy), za ní pokračuje stejný průřez k výstupu.
TUNNEL_W, TUNNEL_H, TUNNEL_L = 700.0, 500.0, 2000.0
UPSTREAM, DOWNSTREAM = 400.0, 1000.0
SPEEDS = (25.0, 35.0, 45.0)                      # rychlosti měření podle pravidel
FIRST_SPEED = 35.0                               # touto se začíná, ostatní pokračují z jejího řešení
SENSOR_X = 130.0                                 # záloha: |x| středu zapuštěných ploch pro snímače
TURB_MODELS = {"sst": "k-ω SST", "sst-transition": "Transition SST (přechod)"}
BOLTS = {"ocel": "ocel", "nerez": "nerez", "adiabaticky": "nevede teplo"}
DROP_TOL = 0.05                                  # díl platformy do této vzdálenosti nad karoserií s ní splývá [mm]
PAYLOAD_TOL = 1.0                                # interiér a heatbox: do proudu jen to, co vyčnívá o víc [mm]
SPLIT = 5.0                                      # delší trojúhelníky platformy se dělí (posouzení, co vyčnívá) [mm]
SLIT = 3.0                                       # užší štěrbina mezi kolem a stěnou podběhu se v geometrii vyplní [mm]
TIGHT = 4.8                                      # užší mezera kolem kola dostane jemnější síť (refinement) [mm]
# Místa s poloviční buňkou proti okolí auta (refinement), rozměry v mm nebo jako podíl délky auta L. Vybraná podle
# Convergence study z 25. 12. 2026: mezi sítěmi se měnil hlavně tlak na šikmé zádi a na zadní stěně a úplav předních
# kol, který vychází z podběhu ven a drží se nízko nad podlahou.
ZOOM = {"wheel_in": 8.0, "wheel_out": 22.0,      # box kola: o kolik přesahuje stěnu podběhu a vnější bok kola
        "trail": 100.0, "trail_out": 25.0, "trail_top": 14.0, "trail_floor": 6.0,     # úplav kola: délka za kolem …
        "rear": 0.30, "behind": 0.20, "steps": 3,                    # záď: část L před koncem auta a za ním, stupňů
        "nose": 0.14, "skin": 8.0, "under": 6.0}                     # příď: část L; přesah boxů přes obrys a pod desku
WAKE = 0.6                                       # délka jemného úplavu za autem (podíl L)

GROUPS = (("body", "Karoserie"), ("chassis", "Podvozek"), ("wheels", "Kola"), ("cooling", "Chlazení"))
VG_ZONE, CURTAIN_ZONE = "car_vg", "wall_clona"   # vířiče a stěny vzduchové clony: odporem patří ke karoserii
ZONE_GROUP = {"car_body": "body", VG_ZONE: "body", CURTAIN_ZONE: "body", "car_payload": "body",
              "car_plate": "chassis", "car_holder": "chassis", "car_wheels_f": "wheels", "car_wheels_r": "wheels"}
# typ hranice pro síťovač; tun_slip je v síti stěna (vrstvy buněk pak plynule navazují na podlahu a stěny tunelu),
# na klouzavou (souměrnost) ji změní až řešič
TUNNEL_ZONES = {"tun_inlet": "velocity-inlet", "tun_outlet": "pressure-outlet", "tun_slip": "wall",
                "tun_floor": "wall", "tun_walls": "wall"}


def group_of(zone):
    """Skupina dílu pro rozpad sil (None = tunel)."""
    if zone in TUNNEL_ZONES:
        return None
    return ZONE_GROUP.get(zone, "cooling")


# ------------------------------------------------------------------ nastavení
def default_setup():
    return {
        "gap": 12.0,             # mezera mezi koly a podlahou tunelu [mm] (loňské finále 10,5–14 mm podle fotek)
        "x_car": 850.0,          # střed auta od začátku měřicí části [mm]
        "speeds": list(SPEEDS),
        "air_T": 25.0,           # teplota vzduchu v tunelu [°C]
        "p_atm": 983.0,          # tlak vzduchu [hPa]; s 25 °C dá 1,149 kg/m³ (displej tunelu z loňského finále)
        "hot_T": cc.T_HOT,       # teplota bloku hotendu [°C]
        "bolt": "ocel",
        "mesh": "fine",
        "turb": "sst",
        "tu": 0.5,               # intenzita turbulence na vstupu [%] (v tunelu nezměřená, odhad)
        "np": 12,
    }


LIMITS = {"gap": (1.0, 60.0), "x_car": (400.0, 1400.0), "air_T": (-10.0, 45.0), "p_atm": (850.0, 1080.0),
          "hot_T": (30.0, 120.0), "tu": (0.05, 5.0), "np": (1, 64)}


def merged_setup(s):
    """Nastavení doplněné o výchozí hodnoty a oříznuté na povolené meze (starší nebo poškozený projekt)."""
    d = default_setup()
    if not isinstance(s, dict):
        return d
    for k, (lo, hi) in LIMITS.items():
        try:
            v = float(s.get(k, d[k]))
        except (TypeError, ValueError):
            continue
        if v == v:
            d[k] = type(d[k])(min(max(v, lo), hi))
    sp = []
    for v in s.get("speeds") or []:
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if 5.0 <= v <= 60.0 and v not in sp:
            sp.append(v)
    if sp:
        d["speeds"] = sorted(sp)
    if s.get("bolt") in BOLTS:
        d["bolt"] = s["bolt"]
    if s.get("turb") in TURB_MODELS:
        d["turb"] = s["turb"]
    if isinstance(s.get("mesh"), str):
        d["mesh"] = s["mesh"]
    return d


def air(setup):
    """Konstantní vlastnosti vzduchu. Hustota a viskozita při teplotě v tunelu (síly), tepelná vodivost upravená tak,
    aby přestup tepla z hotendu vyšel jako s vlastnostmi při teplotě filmu (jako v CFD chlazení): při Nu ~ Re^m·Pr^n
    (m = 0,6, n = 0,36) k = k_film · (μ_film/μ∞)^((n−m)/(1−n))."""
    s = merged_setup(setup)
    t, th = float(s["air_T"]), float(s["hot_T"])
    film = 0.5 * (t + th)
    mu = cc.air_mu(t)
    k = cc.air_k(film) * (cc.air_mu(film) / mu) ** ((0.36 - 0.6) / (1.0 - 0.36))
    return {"density": float(s["p_atm"]) * 100.0 / (cc.R_AIR * (t + 273.15)), "viscosity": mu, "cp": cc.CP_AIR,
            "k": k, "t_inf": t, "t_hot": th, "t_film": film}


def speed_order(speeds):
    """Pořadí výpočtu: nejdřív 35 m/s (nebo prostřední), potom vyšší a nižší – obě z řešení první rychlosti."""
    sp = sorted(float(v) for v in speeds)
    if not sp:
        return []
    first = min(sp, key=lambda v: (abs(v - FIRST_SPEED), v))
    return [first] + [v for v in sp[::-1] if v != first]


def design_hash(design, setup=None):
    """Otisk návrhu (data bez pomocných položek) – pozná se podle něj, že se návrh od výpočtu změnil."""
    data = {k: v for k, v in design.data.items() if not str(k).startswith("_")
            and (k != "experiments" or ex.active(v))}
    txt = json.dumps(data, sort_keys=True, default=lambda o: np.asarray(o).tolist())
    return hashlib.sha1(txt.encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ tunel
def car_center_x(platform):
    return 0.5 * (platform.x_min + platform.x_max)


def tunnel_box(setup, platform):
    """Rozměry oblasti v souřadnicích auta: x_in (vstup), x0–x1 (měřicí část), x_out (výstup), ±y, z0 (podlaha), z1."""
    s = merged_setup(setup)
    x0 = car_center_x(platform) - s["x_car"]
    z0 = float(platform.z_ground) - s["gap"]
    return {"x_in": x0 - UPSTREAM, "x0": x0, "x1": x0 + TUNNEL_L, "x_out": x0 + TUNNEL_L + DOWNSTREAM,
            "y": TUNNEL_W / 2.0, "z0": z0, "z1": z0 + TUNNEL_H}


def _rect(o, u, v, nu, nv):
    """Obdélník o + a·u + b·v (a, b 0–1) z trojúhelníků."""
    a, b = np.meshgrid(np.linspace(0, 1, nu + 1), np.linspace(0, 1, nv + 1), indexing="ij")
    P = np.asarray(o, float) + a.reshape(-1, 1) * np.asarray(u, float) + b.reshape(-1, 1) * np.asarray(v, float)
    i, j = np.meshgrid(np.arange(nu), np.arange(nv), indexing="ij")
    k = (i * (nv + 1) + j).ravel()
    F = np.vstack([np.column_stack([k, k + nv + 1, k + nv + 2]), np.column_stack([k, k + nv + 2, k + 1])])
    return P, F


def tunnel_surfaces(box, step=50.0):
    """[(zóna, typ, PolyData)] stěn oblasti. Sousední plochy mají na společných hranách stejné body."""
    y, z0, z1 = box["y"], box["z0"], box["z1"]
    ny, nz = max(1, int(round(2 * y / step))), max(1, int(round((z1 - z0) / step)))
    Y, Z = np.array([0.0, 2 * y, 0.0]), np.array([0.0, 0.0, z1 - z0])
    out = {}

    def add(zone, *rect):
        out.setdefault(zone, []).append(_rect(*rect))
    add("tun_inlet", (box["x_in"], -y, z0), Y, Z, ny, nz)
    add("tun_outlet", (box["x_out"], -y, z0), Y, Z, ny, nz)
    for xa, xb, floor, walls in ((box["x_in"], box["x0"], "tun_slip", "tun_slip"),
                                 (box["x0"], box["x_out"], "tun_floor", "tun_walls")):
        X = np.array([xb - xa, 0.0, 0.0])
        nx = max(1, int(round((xb - xa) / step)))
        add(floor, (xa, -y, z0), X, Y, nx, ny)
        add(walls, (xa, -y, z1), X, Y, nx, ny)
        add(walls, (xa, -y, z0), X, Z, nx, nz)
        add(walls, (xa, y, z0), X, Z, nx, nz)
    return [(zone, TUNNEL_ZONES[zone], _merge(out[zone])) for zone in TUNNEL_ZONES]


# ------------------------------------------------------------------ pomocné funkce sítí
def _mesh(P, F):
    import pyvista as pv
    F = np.asarray(F, np.int64).reshape(-1, 3)
    return pv.PolyData(np.asarray(P, float), np.column_stack([np.full(len(F), 3), F]).ravel())


def _merge(pf):
    base, Ps, Fs = 0, [], []
    for P, F in pf:
        Ps.append(P)
        Fs.append(np.asarray(F, np.int64) + base)
        base += len(P)
    return _mesh(np.vstack(Ps), np.vstack(Fs))


def tris_of(poly):
    """(body, trojúhelníky) sítě PolyData."""
    m = poly.extract_surface(algorithm="dataset_surface").triangulate() if not poly.is_all_triangles else poly
    return np.asarray(m.points, float), np.asarray(m.faces).reshape(-1, 4)[:, 1:].astype(np.int64)


def _split_long(P, F, hmax):
    """Trojúhelníky s hranou delší než hmax rozpůlí (opakovaně) přes nejdelší hranu; plocha zůstává stejná."""
    P, F = np.asarray(P, float), np.asarray(F, np.int64)
    done = []
    for _ in range(24):
        if not len(F):
            break
        E = np.stack([P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 1]], P[F[:, 0]] - P[F[:, 2]]], axis=1)
        L = np.linalg.norm(E, axis=2)
        k = L.argmax(axis=1)
        long_ = L[np.arange(len(F)), k] > hmax
        done.append(F[~long_])
        F, k = F[long_], k[long_]
        if not len(F):
            break
        r = np.arange(len(F))
        a, b, c = F[r, k], F[r, (k + 1) % 3], F[r, (k + 2) % 3]
        mid = np.arange(len(F)) + len(P)
        P = np.vstack([P, 0.5 * (P[a] + P[b])])
        F = np.vstack([np.column_stack([a, mid, c]), np.column_stack([mid, b, c])])
    else:
        done.append(F)
    return P, np.vstack(done) if done else F


def _compact(P, F):
    used = np.zeros(len(P), bool)
    used[F] = True
    remap = np.cumsum(used) - 1
    return P[used], remap[F]


def _above(P, sdf, tol, cell=3.0):
    """Které body leží dál než tol nad povrchem tělesa. Vzdálenost se počítá jen pro zástupce krychliček cell mm a pro
    body, o kterých zástupce nerozhodne (vzdálenost se mezi dvěma body změní nejvýš o jejich rozestup)."""
    out = np.zeros(len(P), bool)
    if not len(P):
        return out
    _, first, inv = np.unique(np.floor(P / cell).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    d = sdf(P[first])[inv] - tol
    r = np.linalg.norm(P - P[first][inv], axis=1)
    out[d > r] = True
    todo = np.abs(d) <= r
    if todo.any():
        out[todo] = sdf(P[todo]) > tol
    return out


def _outside(P, F, sdf, tol=DROP_TOL):
    """Které trojúhelníky aspoň zčásti vyčnívají z tělesa (vrchol nebo těžiště dál než tol nad jeho povrchem)."""
    if not len(F):
        return np.zeros(0, bool)
    keep = _above(P, sdf, tol)[F].any(axis=1)
    T = P[F]
    big = ~keep & (np.linalg.norm(T - T.mean(axis=1, keepdims=True), axis=2).max(axis=1) > 0.6)
    if big.any():
        keep[big] = _above(T[big].mean(axis=1), sdf, tol)
    return keep


def _protruding(P, F, sdf, tol):
    """Souvislé části sítě, které aspoň někde vyčnívají z tělesa o víc než tol – celé až k povrchu tělesa (mezi
    vyčnívající částí a karoserií nesmí zůstat škvíra). Vrací (P, F) nebo None."""
    keep = _outside(P, F, sdf, 0.0)
    if not keep.any():
        return None
    m = _mesh(*_compact(P, F[keep])).clean(tolerance=1e-4, absolute=True).triangulate()
    Q, G = np.asarray(m.points, float), np.asarray(m.faces).reshape(-1, 4)[:, 1:].astype(np.int64)
    if not len(G):
        return None
    high = _above(Q, sdf, tol)
    reg = np.asarray(m.connectivity().point_data["RegionId"]).astype(int)
    ok = np.zeros(reg.max() + 1, bool)
    np.logical_or.at(ok, reg, high)
    sel = ok[reg[G[:, 0]]]
    return _compact(Q, G[sel]) if sel.any() else None


def _free_loops(P, F, q=1e-3):
    """Čáry volných hran sítě: [(čísla bodů, hrany (n, 2))]."""
    _, first, inv = np.unique(np.round(P / q).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    F = inv.reshape(-1)[F]
    F = F[(F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])]
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    u, cnt = np.unique(E, axis=0, return_counts=True)
    b = first[u[cnt == 1]]
    adj = {}
    for a, c in b:
        adj.setdefault(int(a), []).append(int(c))
        adj.setdefault(int(c), []).append(int(a))
    out, seen = [], set()
    for v0 in adj:
        if v0 in seen:
            continue
        comp, stack = [], [v0]
        seen.add(v0)
        while stack:
            v = stack.pop()
            comp.append(v)
            for w in adj[v]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        out.append((comp, b[np.isin(b[:, 0], comp)]))
    return out


def _loops(P, F, q=1e-3):
    """Body čar volných hran sítě: [(n, 3)] – okraje kanálů u heatboxu, díry v karoserii."""
    return [P[ids] for ids, _edges in _free_loops(P, F, q)]


def _close_loops(P, F, owner, q=1e-6):
    """Zacelí drobné škvíry: hrany každé z nich spojí s jejím středem. Vrací (P, F, owner)."""
    for ids, edges in _free_loops(P, F, q):
        F = np.vstack([F, np.column_stack([edges, np.full(len(edges), len(P))])])
        P = np.vstack([P, P[ids].mean(axis=0)])
        owner = np.concatenate([owner, np.full(len(edges), -1, owner.dtype)])
    return P, F, owner


def volume_of(P, F):
    """Objem uzavřené sítě [mm³] (kladný pro normály ven)."""
    return float(np.einsum("ij,ij->i", P[F[:, 0]], np.cross(P[F[:, 1]], P[F[:, 2]])).sum() / 6.0)


# ------------------------------------------------------------------ podvozek
def plate_openings(platform):
    """Průchozí otvory desky podvozku (zapuštěné plochy pro snímače): [obrysy (n, 3) na spodní ploše]."""
    cached = getattr(platform, "_plate_openings", None)
    if cached is not None:
        return cached
    out = []
    for p in platform.parts_of("podvozek"):
        P, F = np.asarray(p.points, float), np.asarray(p.tris, np.int64)
        f = F[(np.abs(P[F][:, :, 2] - platform.z_bottom) < 1e-3).all(axis=1)]
        if not len(f):
            continue
        _, first, inv = np.unique(np.round(P / 1e-4).astype(np.int64), axis=0, return_index=True, return_inverse=True)
        Q, f = P[first], inv.reshape(-1)[f]
        E = np.sort(np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
        u, cnt = np.unique(E, axis=0, return_counts=True)
        adj = {}
        for a, c in u[cnt == 1]:
            adj.setdefault(int(a), []).append(int(c))
            adj.setdefault(int(c), []).append(int(a))
        seen, loops = set(), []
        for v0 in adj:
            if v0 in seen:
                continue
            loop, prev, v = [v0], None, v0
            seen.add(v0)
            while True:
                nx = [w for w in adj[v] if w != prev and w not in seen]
                if not nx:
                    break
                prev, v = v, nx[0]
                seen.add(v)
                loop.append(v)
            loops.append(Q[loop])
        if len(loops) > 1:
            loops.sort(key=lambda L: float(np.prod(np.ptp(L[:, :2], axis=0))))
            out += loops[:-1]                      # největší obrys je okraj desky
    platform._plate_openings = out
    return out


def sensor_x(platform):
    """x předního a zadního snímače = středy zapuštěných ploch v desce (záloha ±SENSOR_X)."""
    xs = sorted(0.5 * (float(L[:, 0].min()) + float(L[:, 0].max())) for L in plate_openings(platform)
                if np.ptp(L[:, 0]) > 20.0 and np.ptp(L[:, 1]) > 20.0)
    if len(xs) == 2 and xs[0] < 0 < xs[1]:
        return round(xs[0], 3), round(xs[1], 3)
    return -SENSOR_X, SENSOR_X


def wheel_spots(design, platform):
    """Kola a jejich podběhy: [{"x", "z" střed, "side" −1 levé / +1 pravé, "r" poloměr kola, "y" (|y| vnitřního a
    vnějšího boku kola), "arch" poloměr podběhu nad kolem a "wall" |y| jeho vnitřní stěny (None = bez podběhu), "rim"
    poloměr i s náběhem}]. platform.wheels má na každou nápravu jeden záznam pro obě strany."""
    a, on, out = design.arches, bool(design.arch_params()), []
    for w in platform.wheels:
        r, y = float(w.r), float(w.y_in)
        arch = r + a["gap"] + a["extra"] if on else None
        for side, edge in ((-1.0, -float(w.y_min)), (1.0, float(w.y_max))):
            if edge > y:
                out.append({"x": float(w.cx), "z": float(w.cz), "side": side, "r": r, "y": (y, edge), "arch": arch,
                            "wall": y - a["gap"] if on else None, "rim": arch + max(a["lip"], 0.1) if on else r})
    return out


def _slit_fill(spot, z_bottom, solid, channels):
    """Výplň štěrbiny mezi kolem a vnitřní stěnou podběhu. Podle pravidel má aspoň 2 mm, vzduch v ní skoro stojí a na
    síť je moc úzká: každá síť by ji zacelila jinak. Vyplní ji úseč kola od spodní plochy desky nahoru; pod autem
    zůstává kolo takové, jaké je. (P, F), nebo None: štěrbina je širší než SLIT, chybí stěna podběhu nebo tudy vede
    kanál (channels = body stěn kanálů)."""
    if spot["arch"] is None or not 0.0 < spot["y"][0] - spot["wall"] <= SLIT:
        return None
    c, r, y = np.array([spot["x"], spot["z"]]), spot["r"] - 0.05, (spot["wall"] - 0.5, spot["y"][0] + 0.5)
    a0 = np.arcsin(np.clip((z_bottom - c[1]) / r, -1.0, 1.0))
    t = np.linspace(a0, np.pi - a0, 60)
    ring = np.vstack([c + r * np.column_stack([np.cos(t), np.sin(t)]), c + [0.0, 0.5 * r]])     # obvod a bod uvnitř

    def at(yy, q=ring):
        return np.column_stack([q[:, 0], np.full(len(q), spot["side"] * yy), q[:, 1]])
    if (solid(at(y[0], c + 0.95 * (ring - c))) > 0.0).mean() > 0.1:
        return None
    if len(channels):
        near = np.hypot(channels[:, 0] - c[0], channels[:, 2] - c[1]) < r
        if (near & (channels[:, 1] * spot["side"] > spot["wall"] - 1.5)).any():
            return None
    n = len(t)
    i, j = np.arange(n), (np.arange(n) + 1) % n
    F = np.vstack([np.column_stack([i, j, np.full(n, n)]), np.column_stack([j, i, np.full(n, n)]) + n + 1,
                   np.column_stack([i, i + n + 1, j]), np.column_stack([j, i + n + 1, j + n + 1])])
    return np.vstack([at(y[0]), at(y[1])]), F


def duct_shapes(parts, out=1.0, rays=600, far=40.0):
    """Tvar kanálů pro volbu a odhad sítě (car_batch.duct_size, mesh_cells): {zóna: {"width": šířka [mm] – vzdálenost
    protějších stěn, pod kterou je jen desetina plochy kanálu, "edge": délka okrajů a ostrých hran [mm]}}. out = 1:
    normály stěn míří do proudu, −1: do materiálu."""
    import vtk
    walls = [(z, *tris_of(p)) for z, _t, p in parts if z.startswith("wall_")]
    if not walls:
        return {}
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(_merge([(P, F) for _z, P, F in walls]))
    loc.BuildLocator()
    t, x, pc, sub, cid, cell = (vtk.reference(0.0), [0.0] * 3, [0.0] * 3, vtk.reference(0), vtk.reference(0),
                                vtk.vtkGenericCell())
    res = {}
    for zone, P, F in walls:
        n = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
        a = np.linalg.norm(n, axis=1)
        s = np.cumsum(a)
        pick = np.minimum(np.searchsorted(s, (np.arange(rays) + 0.5) / rays * s[-1]), len(F) - 1)
        c, d = P[F[pick]].mean(axis=1), out * n[pick] / np.maximum(a[pick], 1e-12)[:, None]
        dist = np.full(rays, far)
        for k, (p, q) in enumerate(zip(c + 1e-3 * d, c + far * d)):
            if loc.IntersectWithLine(p, q, 1e-6, t, x, pc, sub, cid, cell):
                dist[k] = t.get() * far
        edges = _mesh(P, F).clean(tolerance=1e-4, absolute=True).extract_feature_edges(
            25.0, non_manifold_edges=False, manifold_edges=False)
        res[zone] = {"width": round(float(np.percentile(dist, 10)), 2), "edge": round(float(edges.compute_cell_sizes(
            area=False, volume=False)["Length"].sum()), 1) if edges.n_cells else 0.0}
    return res


def _opening_caps(platform):
    """Zapuštěné plochy se uzavřou v rovině spodní plochy desky (snímač, který je při měření vyplňuje, se nepočítá)."""
    caps = []
    for L in plate_openings(platform):
        n = len(L)
        P = np.vstack([L, L.mean(axis=0)])
        i = np.arange(n)
        caps.append((P, np.column_stack([i, (i + 1) % n, np.full(n, n)])))
    return caps


def frontal_area(meshes, px=0.25):
    """Čelní plocha [mm²]: obrys všech sítí promítnutých do roviny y–z (rastr px mm)."""
    from PIL import Image, ImageDraw
    pf = [tris_of(m) for m in meshes if m is not None and m.n_cells]
    if not pf:
        return 0.0
    lo = np.min([P[:, 1:].min(axis=0) for P, _ in pf], axis=0) - 1.0
    hi = np.max([P[:, 1:].max(axis=0) for P, _ in pf], axis=0) + 1.0
    size = np.ceil((hi - lo) / px).astype(int)
    img = Image.new("1", (int(size[0]), int(size[1])))
    dr = ImageDraw.Draw(img)
    for P, F in pf:
        Q = (P[:, 1:] - lo) / px
        T = Q[F]
        n = np.abs((T[:, 1, 0] - T[:, 0, 0]) * (T[:, 2, 1] - T[:, 0, 1])
                   - (T[:, 1, 1] - T[:, 0, 1]) * (T[:, 2, 0] - T[:, 0, 0]))
        for t in T[n > 0.05].reshape(-1, 6).tolist():
            dr.polygon(t, fill=1)
    return float(np.count_nonzero(np.asarray(img))) * px * px


# ------------------------------------------------------------------ geometrie auta
_SOLIDS = {}                                     # karoserie s kanály podle otisku návrhu (řez trvá 20–70 s)
SOLIDS_MAX = 6


def car_solid(design, cancel=None):
    """(P, F, owner, info) uzavřené karoserie s kanály (cut.closed_parts), naposledy počítané návrhy z paměti."""
    import pyvista as pv
    from . import cut
    key = design_hash(design)
    if key in _SOLIDS:
        _SOLIDS[key] = _SOLIDS.pop(key)          # naposledy použitý na konec
        return _SOLIDS[key]
    pts, faces = design.body_mesh()
    res = cut.closed_parts(design, pv.PolyData(pts, faces).triangulate(), design.tubes, cancel)
    _SOLIDS[key] = res
    while len(_SOLIDS) > SOLIDS_MAX:
        _SOLIDS.pop(next(iter(_SOLIDS)))
    return res


def _clip_cube(P, F, owner, box, pose):
    """Odřízne vše uvnitř krychle heatboxu (konce kanálů zasahující do otvorů). Vrací (P, F, owner)."""
    lo, hi = np.asarray(box[0], float), np.asarray(box[1], float)
    L = pose.inv(P)
    T = L[F]
    near = ((T.max(axis=1) > lo - 1e-6) & (T.min(axis=1) < hi + 1e-6)).all(axis=1)
    if not near.any():
        return P, F, owner
    Q, G = _compact(L, F[near])
    sub = _mesh(Q, G)
    sub.cell_data["owner"] = owner[near].astype(np.int32)
    cl = sub.clip_box((lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]))
    cl = cl.extract_surface(algorithm="dataset_surface").triangulate()
    R, H = np.asarray(cl.points, float), np.asarray(cl.faces).reshape(-1, 4)[:, 1:].astype(np.int64)
    return (np.vstack([P, pose.apply(R)]), np.vstack([F[~near], H + len(P)]),
            np.concatenate([owner[~near], np.asarray(cl.cell_data["owner"], np.int64)]))


def _hole_checks(P, F, owner, holes, box, pose):
    """Okraje kanálů u heatboxu proti otvorům jeho stěn: [(text chyby)] – prázdné, když vše sedí."""
    if not holes:
        return []
    lo, hi = np.asarray(box[0], float), np.asarray(box[1], float)
    ch = owner >= 0
    Q, G = _compact(pose.inv(P), F[ch])
    bad, hit = [], set()
    for L in _loops(Q, G):
        c = L.mean(axis=0)
        best, dist = None, 1e9
        for i, (ax, sg, hc, r) in enumerate(holes):
            d = np.asarray(hc, float) - c
            d[ax] = 0.0
            plane = hi[ax] if sg > 0 else lo[ax]
            e = np.linalg.norm(d) + np.abs(L[:, ax] - plane).max()
            if e < dist:
                best, dist = i, e
        if best is None or dist > 3.0:
            continue                              # okraj mimo heatbox: šev s karoserií (hlásí ho info["open"])
        ax, sg, hc, r = holes[best]
        o = [a for a in range(3) if a != ax]
        rad = np.linalg.norm(L[:, o] - np.asarray(hc, float)[o], axis=1)
        dev = float(np.abs(rad - r).max())
        hit.add(best)
        if dev > cc.PORT_TOL:
            bad.append("otvor heatboxu (%s): okraj kanálu se liší o %.1f mm" % (
                "xyz"[ax] + ("+" if sg > 0 else "−"), dev))
    miss = len(holes) - len(hit)
    if miss > 0:
        bad.append("%d z %d otvorů heatboxu nemá navazující kanál" % (miss, len(holes)))
    return bad


def _probes(design, holes, box, inner, pose, solid_sdf):
    """Roviny, ve kterých se vyhodnotí průtok, tlak a teplota: otvory heatboxu (uprostřed stěny, normála ven z heatboxu)
    a ústí kanálů (asi průměr hluboko, normála podél osy ve směru proudění kanálu).
    [{name, kind, label, point, normal, u, v, poly, area_mm2}] – u, v osy roviny, poly obrys průřezu v nich [mm]."""
    out = []
    th = np.linspace(0.0, 2.0 * np.pi, 48, endpoint=False)

    def item(name, kind, label, c, n, u, v, poly, area):
        out.append({"name": name, "kind": kind, "label": label, "point": [round(float(x), 4) for x in c],
                    "normal": [round(float(x), 6) for x in n], "u": [round(float(x), 6) for x in u],
                    "v": [round(float(x), 6) for x in v], "poly": np.round(np.asarray(poly, float), 3).tolist(),
                    "area_mm2": round(float(area), 2)})
    for i, (ax, sg, c, r) in enumerate(holes or []):
        c = np.asarray(c, float).copy()
        c[ax] = 0.5 * ((box[1][ax] + inner[1][ax]) if sg > 0 else (box[0][ax] + inner[0][ax]))
        n, u, v = np.zeros(3), np.zeros(3), np.zeros(3)
        n[ax], u[(ax + 1) % 3], v[(ax + 2) % 3] = sg, 1.0, 1.0
        item("hole%d" % (i + 1), "hole", "otvor heatboxu %s%s" % ("xyz"[ax], "+" if sg > 0 else "−"),
             pose.apply(c[None])[0], pose.dir(n), pose.dir(u), pose.dir(v),
             (r + 0.05) * np.column_stack([np.cos(th), np.sin(th)]), np.pi * r * r)
    merged = cc._merged_ends(design)
    k = 0
    for ci, ch in enumerate(design.tubes):
        if ch is None:
            continue
        for gi, g in enumerate(cc._geoms(design, ch)):
            rings = cc._rings(g)
            n = len(rings)
            for which in ("a", "b"):
                role = cc._end_role(ch, which)
                if role is None or (ci, gi, which) in merged:
                    continue
                order = np.arange(n) if which == "a" else np.arange(n - 1, -1, -1)
                C = np.asarray(g["C"], float)[order]
                R = rings[order]
                # první průřez, který je celý uvnitř karoserie (bez kanálů), a od něj zhruba průměr dovnitř
                f = solid_sdf(R.reshape(-1, 3)).reshape(len(R), -1).max(axis=1)
                ins = np.nonzero(f < -0.3)[0]
                if not len(ins):
                    continue
                i0 = int(ins[0])
                D = 2.0 * float(np.sqrt(cc._ring_area(R[i0]) / np.pi))
                s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(C[i0:], axis=0), axis=1))])
                j = min(i0 + int(np.searchsorted(s, D)), i0 + max(0, (n - 1 - i0) // 2))
                T = np.asarray(g["T"], float)[order[j]]
                U, V = np.asarray(g["U"], float)[order[j]], np.asarray(g["V"], float)[order[j]]
                q = np.asarray(g["R"], float)[order[j]]
                m = q.mean(axis=0)
                q = m + (q - m) * (1.0 + 0.05 / np.maximum(np.linalg.norm(q - m, axis=1, keepdims=True), 1e-6))
                k += 1
                item("mouth%d" % k, role, "%s %s%s" % ("vstup" if role == "inlet" else "výstup",
                                                       ch.name if ci < len(design.channels) else "clony",
                                                       " (zrc.)" if gi else ""),
                     C[j], T / max(np.linalg.norm(T), 1e-9), U, V, q[::max(1, len(q) // 64)], cc._ring_area(R[j]))
    return out


def flow_tubes(design, zones, hb_frame=None):
    """Kudy vedou kanály a kde je heatbox: {zóna: [[x, y, z, polovina hrany] mm]}. V těchhle krychlích výpočet ukládá
    proud jemněji (car_batch.flow_grids). zones = {pořadí kanálu: zóna jeho stěny}."""
    res = {}
    for ci, zone in zones.items():
        out = res.setdefault(zone, [])
        for g in cc._geoms(design, design.tubes[ci]):
            C = np.asarray(g["C"], float)
            r = np.linalg.norm(cc._rings(g) - C[:, None], axis=2).max(axis=1) + 2.0
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(C, axis=0), axis=1))])
            last = -1e9
            for i in range(len(C)):
                if s[i] - last >= 0.5 * r[i] or i == len(C) - 1:
                    out.append(list(C[i]) + [r[i]])
                    last = s[i]
    if hb_frame:                                 # otočená krychle zabere v osách auta víc místa
        turn = float(np.abs(np.asarray(hb_frame["axes"], float)).sum(axis=0).max())
        res["heatbox"] = [list(hb_frame["center"]) + [max(hb_frame["half"]) * turn + 3.0]]
    return {z: [[round(float(v), 2) for v in t] for t in ts] for z, ts in res.items()}


PART_LABELS = {"podvozek": "deska podvozku", "drzaky": "držák nápravy", "kola": "kolo s nápravou",
               "interier": "interiér"}


def channel_conflicts(design, platform, raw_sdf):
    """Díly platformy, které zasahují do kanálů a clony: [(díl, kanál, hloubka mm)], clona má místo jména None. Platforma
    se nesmí upravovat, takže takové auto nejde postavit; ve výpočtu zůstává kanál volný (stejně jako v CFD chlazení)
    a jen se to hlásí."""
    from .cut import tube_field
    out = []
    groups = [(ch.name if i < len(design.channels) else None, cc._geoms(design, ch))
              for i, ch in enumerate(design.tubes) if ch is not None]
    for cat, label in PART_LABELS.items():
        pose = design.part_pose(cat) if cat == "interier" else None
        worst = {}
        for p in platform.parts_of(cat):
            Q, G = _split_long(p.points if pose is None else pose.apply(p.points), p.tris, SPLIT)
            for name, gs in groups:
                for g in gs:
                    f = tube_field(g, Q)
                    deep = np.nonzero(f < -0.5)[0]
                    if not len(deep):
                        continue
                    deep = deep[np.argsort(f[deep])[:400]]
                    deep = deep[raw_sdf(Q[deep]) < -0.3]          # venku před ústím už kanál není
                    if len(deep):
                        worst[name] = max(worst.get(name, 0.0), float(-f[deep].min()))
        out += [(label, name, d) for name, d in worst.items()]
    return out


def build_geometry(design, platform, setup, progress=None, cancel=None, same=()):
    """Geometrie auta v tunelu pro síťovač. Vrací dict:
    parts [(zóna, typ, PolyData)] – tunel, karoserie, vířiče, díly platformy, kanály, heatbox a jeho vnitřek;
    box (tunel), bounds (auto bez vířičů), sensors (x), point (bod tekutiny), probes, holes, volumes, areas,
    frontal_mm2, info, bolt_fins, hb_frame, zoom (jemnější místa u vířičů a clony), vane_cell, errors a warnings (texty
    pro uživatele). same = další návrhy, jejichž jemnější místa má síť mít taky: auto s vířiči a bez nich jde srovnat,
    jen když se nemění i síť."""
    from . import cfd_heatbox, cut, exp_cfd

    def step(msg):
        if progress is not None:
            progress(msg)

    def check():
        if cancel is not None and cancel():
            raise cut.Cancelled()
    s = merged_setup(setup)
    errors, warnings = [], []
    step("Karoserie s kanály…")
    P, F, owner, info = car_solid(design, cancel)
    check()
    if info["open"]:
        gaps = [L for L in _loops(P, F, 1e-6) if np.ptp(L, axis=0).max() > 1.5]
        if gaps:                                 # díra, kterou by vzduch v CFD natekl do karoserie
            big = max(gaps, key=lambda L: float(np.ptp(L, axis=0).max()))
            near = min((c for c in design.tubes if c is not None), default=None,
                       key=lambda c: float(np.linalg.norm(np.asarray(c.C) - big.mean(axis=0), axis=1).min()))
            errors.append("Karoserie nejde uzavřít – díra %.0f mm u kanálu %s (x %.0f, y %.0f, z %.0f). Nejspíš kanál "
                          "prochází sám sebou, dotýká se jiného nebo má konec moc blízko heatboxu; posuň ho, prodluž "
                          "nebo narovnej." % (
                              (float(np.ptp(big, axis=0).max()), near.name if near is not None else "?")
                              + tuple(big.mean(axis=0))))
        else:
            P, F, owner = _close_loops(P, F, owner)
            warnings.append("Síť karoserie měla %d volných hran (drobné škvíry) – jsou zacelené." % info["open"])
    v_solid = volume_of(P, F)
    out, v_solid = 1.0 if v_solid > 0 else -1.0, abs(v_solid)     # out: normály sítě míří ven z karoserie
    raw = _raw_body(design)                      # karoserie bez kanálů: co z ní nevyčnívá, vzduch neuvidí
    solid = _raw_sdf(raw)
    step("Heatbox…")
    channels = [c for c in design.channels if c is not None]
    shell, hbox, inner, nh, pose = cfd_heatbox.build(design, platform)
    holes = cfd_heatbox.used_ports(design.channels, _ports(platform), np.zeros(3), pose) if pose is not None else []
    use_hb = bool(shell is not None and nh > 0)
    parts, areas = [], {}
    if use_hb:
        P, F, owner = _clip_cube(P, F, owner, hbox, pose)
        for t in _hole_checks(P, F, owner, holes, hbox, pose):
            errors.append(t[0].upper() + t[1:] + " – kanál u heatboxu nesedí.")
        for name in cc.mirror_port_miss(design):
            warnings.append("Zrcadlená kopie kanálu %s nesedí na otvor otočeného heatboxu – otvor zůstane zavřený."
                            % name)
    elif channels:
        warnings.append("Do heatboxu nevede žádný kanál – chladicí výkon se nepočítá.")
    else:
        warnings.append("Návrh nemá kanály – počítají se jen síly, bez chlazení.")

    def add(zone, typ, Q, G):
        Q, G = _compact(np.asarray(Q, float), np.asarray(G, np.int64))
        parts.append((zone, typ, _mesh(Q, G)))
    add("car_body", "wall", P, F[owner == -1])
    rows, curtain = ex.rows_of(design), ex.curtain_of(design)
    if (owner == ex.VANE).any():
        add(VG_ZONE, "wall", P, F[owner == ex.VANE])
    for i, r in enumerate(rows):
        if r.problem:
            warnings.append("Řada vířičů %d se nepočítá: %s" % (i + 1, r.problem))
    done, plan = info.get("vanes") or (0, 0)
    if done < plan:
        warnings.append("Z %d vířičů se jich %d nepodařilo spojit s karoserií, počítá se bez nich." % (plan, plan - done))
    if curtain.problem:
        warnings.append("Vzduchová clona se nepočítá: %s" % curtain.problem)
    elif curtain.clash:
        warnings.append("Vzduchová clona zasahuje do kanálu %s, vzduch se mezi nimi míchá." % ", ".join(curtain.clash))
    check()
    # --- díly platformy: jen co vyčnívá z karoserie
    step("Podvozek a kola…")
    for label, name, depth in channel_conflicts(design, platform, solid):
        what = ("kanálu %s" % name, "kanál volný") if name else ("vzduchové clony", "clona volná")
        warnings.append("Do %s zasahuje %s (%.0f mm) – takhle auto postavit nejde; ve výpočtu je %s."
                        % (what[0], label, depth, what[1]))
    caps = _opening_caps(platform)
    todo = [("car_plate", [(p.points, p.tris) for p in platform.parts_of("podvozek")] + caps),
            ("car_holder", [(p.points, p.tris) for p in platform.parts_of("drzaky")]),
            ("car_wheels_f", [(p.points, p.tris) for p in platform.parts_of("kola") if p.points[:, 0].mean() < 0]),
            ("car_wheels_r", [(p.points, p.tris) for p in platform.parts_of("kola") if p.points[:, 0].mean() >= 0])]
    spots, v_fill = wheel_spots(design, platform), 0.0
    hidden, ducts = {}, P[np.unique(F[owner >= 0])]
    for zone, pf in todo:
        Qs, Gs, base, tot = [], [], 0, 0
        for Q, G in pf:
            Q, G = _split_long(Q, G, SPLIT)
            keep = _outside(Q, G, solid)
            tot += len(G)
            if keep.any():
                Q, G = _compact(Q, G[keep])
                Qs.append(Q)
                Gs.append(G + base)
                base += len(Q)
        hidden[zone] = 1.0 - sum(len(g) for g in Gs) / float(tot) if tot else None
        for w in spots:
            if zone == ("car_wheels_f" if w["x"] < 0 else "car_wheels_r"):
                fill = _slit_fill(w, platform.z_bottom, solid, ducts)
                if fill is not None:
                    Qs.append(fill[0])
                    Gs.append(fill[1] + base)
                    base += len(fill[0])
                    v_fill += abs(volume_of(*fill)) * (w["y"][0] - w["wall"]) / (w["y"][0] - w["wall"] + 1.0)
        if Qs:
            add(zone, "wall", np.vstack(Qs), np.vstack(Gs))
        check()
    # --- interiér a heatbox mají být celé uvnitř karoserie; co vyčnívá, překáží proudu
    pay = []
    for cat, label in (("interier", "Interiér"), ("heatbox", "Heatbox")):
        po = design.part_pose(cat)
        for p in platform.parts_of(cat):
            if getattr(p, "inner", False):
                continue
            Q, G = _split_long(po.apply(p.points), p.tris, SPLIT)
            if cat == "heatbox" and use_hb:       # krychli dodá skořepina, z původního heatboxu jen podstavec
                L = pose.inv(Q)
                ins = ((L > np.asarray(hbox[0]) - 0.05) & (L < np.asarray(hbox[1]) + 0.05)).all(axis=1)
                G = G[~ins[G].all(axis=1)]
            r = _protruding(Q, G, solid, PAYLOAD_TOL)
            if r is not None:
                T = r[0][r[1]]
                f = float(np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1).sum() / 2.0)
                pay.append(r)
                warnings.append("%s vyčnívá z karoserie (%.0f mm² plochy) – počítá se i s tím, co vyčnívá."
                                % (label, f))
    if pay:
        parts.append(("car_payload", "wall", _merge(pay)))
    check()
    # --- kanály a heatbox
    from .cfd_batch import slug
    names, last = {}, len(design.channels)       # clona je za kanály; její zóna se má jmenovat vždycky stejně
    for ci in sorted(set(int(c) for c in owner if c >= 0), key=lambda c: (c != last, c)):
        zone = CURTAIN_ZONE if ci == last else "wall_" + slug(design.channels[ci].name)
        while zone in names.values():
            zone += "_b"
        names[ci] = zone
        add(zone, "wall", P, F[owner == ci])
    fins, hb_frame = [], None
    if use_hb:
        parts.append(("heatbox", "wall", shell))
        for zone, poly in cfd_heatbox.inner_parts(design, platform):
            parts.append((zone, "wall", poly))
        fins = cfd_heatbox.bolt_fins(design, platform)
        lo, hi = np.asarray(inner[0], float), np.asarray(inner[1], float)
        hb_frame = {"center": [float(v) for v in pose.apply((lo + hi) / 2)],
                    "axes": [[float(v) for v in pose.R[:, i]] for i in range(3)],
                    "half": [float(v) for v in (hi - lo) / 2], "rot": list(pose.rot), "rotated": bool(pose.rotated)}
        if not any(z == "hotend" for z, _t, _p in parts):
            warnings.append("Heatbox nemá hotend – tepelný výpočet nemá zdroj tepla.")
        if len(holes) < 2:
            warnings.append("Do heatboxu vede jen jeden kanál – vzduch nemá kudy odtékat a hotend se skoro neochladí.")
    # --- tunel
    step("Tunel…")
    box = tunnel_box(s, platform)
    car = np.vstack([np.asarray(p.points, float) for z, _t, p in parts if z != VG_ZONE])
    clo, chi = car.min(axis=0), car.max(axis=0)
    if clo[0] < box["x0"] + 50 or chi[0] > box["x1"] - 50 or clo[2] < box["z0"] + 0.5 or chi[2] > box["z1"] - 50 \
            or max(-clo[1], chi[1]) > box["y"] - 50:
        errors.append("Auto se nevejde do tunelu nebo je moc blízko stěny – zkontroluj mezeru pod koly a polohu.")
    if clo[2] < platform.z_ground - 0.01:
        warnings.append("Karoserie sahá níž než kola.")
    tunnel = tunnel_surfaces(box)
    parts = tunnel + parts
    for zone, _t, poly in parts:
        areas[zone] = round(float(poly.area), 2)
    v_tun = (box["x_out"] - box["x_in"]) * 2 * box["y"] * (box["z1"] - box["z0"])
    v_out = _outside_volume(platform, solid) + v_fill
    cav = 0.0
    if use_hb:
        cav = float(np.prod(np.asarray(inner[1], float) - np.asarray(inner[0], float))) * 0.88     # hotend a dráty
    front = frontal_area([_raw_body(design, coarse=True)] + [c.mesh for c in design.cowls]
                         + [p for z, _t, p in parts if z.startswith("car_") and z != "car_body"])
    zoom = exp_cfd.merged([exp_cfd.zones(d, solid) for d in (design, *same)])
    check()
    return {"parts": parts, "box": box, "bounds": [clo.tolist(), chi.tolist()], "sensors": list(sensor_x(platform)),
            "point": [box["x0"] - 0.5 * UPSTREAM, 0.6 * box["y"], 0.5 * (box["z0"] + box["z1"])],
            "probes": _probes(design, holes if use_hb else [], hbox, inner, pose, solid) if names else [],
            "holes": len(holes) if use_hb else 0, "cooling": bool(use_hb and any(z == "hotend" for z, _t, _p in parts)),
            "volumes": {"tunnel": v_tun, "solid": v_solid, "platform_out": v_out, "cavity": cav,
                        "fluid": v_tun - v_solid - v_out + cav},
            "areas": areas, "frontal_mm2": front, "info": dict(info), "hidden": hidden, "bolt_fins": fins,
            "hb_frame": hb_frame, "hb_inner": None if not use_hb else [list(map(float, inner[0])), list(map(float,
                                                                                                          inner[1]))],
            "flow_tubes": flow_tubes(design, names, hb_frame), "wheels": spots,
            "ducts": duct_shapes(parts, out), "outline": outline(parts), "zoom": zoom,
            "vane_cell": exp_cfd.vane_cell(rows) if VG_ZONE in areas else None, "n_vanes": done,
            "channels": cc.system_summary(design) if channels else [], "errors": errors, "warnings": warnings}


def _ports(platform):
    from .channels import heatbox_ports
    return heatbox_ports(platform)


def _raw_body(design, coarse=False):
    import pyvista as pv
    pts, faces = design.body_mesh(coarse=coarse)
    return pv.PolyData(pts, faces).triangulate()


def _raw_sdf(raw):
    from . import cut
    return cut._Sdf(cut.pv_clean_tri(raw))


def _outside_volume(platform, solid, h=5.0):
    """Objem desky, držáků a kol mimo karoserii [mm³] – odhad na mřížce h mm (jen pro kontrolu objemu sítě)."""
    from . import cut
    out = 0.0
    for cat in ("podvozek", "kola"):
        for p in platform.parts_of(cat):
            try:
                s = cut._Sdf(_mesh(p.points, p.tris))
            except Exception:  # noqa: BLE001
                continue
            lo, hi = p.bbox
            g = [np.arange(a + h / 2, b, h) for a, b in zip(lo, hi)]
            if cat == "podvozek":
                g[2] = lo[2] + (hi[2] - lo[2]) * np.array([1.0, 3.0, 5.0]) / 6.0
            X = np.stack(np.meshgrid(*g, indexing="ij"), axis=-1).reshape(-1, 3)
            ins = X[s(X) < 0]
            cell = h * h * (h if cat != "podvozek" else (hi[2] - lo[2]) / 3.0)
            if len(ins):
                out += float((solid(ins) > 0).sum()) * cell
    return out


def tight_wheels(geo):
    """Je kolem kol úzká mezera (podběh těsně kolem kola nebo auto nízko nad podlahou)?"""
    gaps = [w["arch"] - w["r"] for w in geo["wheels"] if w["arch"]]
    gaps += [w["z"] - w["r"] - geo["box"]["z0"] for w in geo["wheels"]]
    return bool(gaps) and min(gaps) < TIGHT


def outline(parts, step=10.0):
    """Obrys auta po délce: {"x0", "step", "top": nejvyšší bod [mm], "half": největší |y| [mm]} po úsecích step mm.
    parts = díly z build_geometry; kola, chlazení a vířiče se nepočítají."""
    A, B, X = [], [], []
    for zone, _t, poly in parts:
        if ZONE_GROUP.get(zone) in ("body", "chassis") and zone != VG_ZONE:
            P, F = tris_of(poly)
            X.append(P[np.unique(F)])
            A += [P[F[:, i]] for i in range(3)]
            B += [P[F[:, (i + 1) % 3]] for i in range(3)]
    X, A, B = np.vstack(X), np.vstack(A), np.vstack(B)
    x0 = float(X[:, 0].min())
    n = max(1, int(np.ceil((X[:, 0].max() - x0) / step)))
    top, half = np.full(n, -np.inf), np.zeros(n)

    def put(k, Q):
        k = np.clip(k, 0, n - 1)
        np.maximum.at(top, k, Q[:, 2])
        np.maximum.at(half, k, np.abs(Q[:, 1]))
    put(((X[:, 0] - x0) / step).astype(int), X)
    # hrana přes víc úseků: i její body na jejich hranicích (karoserie mívá na rovných plochách dlouhé trojúhelníky)
    swap = A[:, 0] > B[:, 0]
    A[swap], B[swap] = B[swap], A[swap].copy()
    lo, hi = np.ceil((A[:, 0] - x0) / step).astype(int), np.floor((B[:, 0] - x0) / step).astype(int)
    m = np.maximum(hi - lo + 1, 0)
    e = np.repeat(np.arange(len(A)), m)
    k = np.arange(m.sum()) - np.repeat(np.cumsum(m) - m, m) + lo[e]
    d = B[e, 0] - A[e, 0]
    Q = A[e] + (B[e] - A[e]) * np.where(d > 1e-9, (x0 + k * step - A[e, 0]) / np.maximum(d, 1e-9), 0.0)[:, None]
    put(k, Q)
    put(k - 1, Q)
    ok = np.isfinite(top)
    if not ok.all():                             # mezera v autě po délce
        top = np.interp(np.arange(n), np.nonzero(ok)[0], top[ok])
    return {"x0": x0, "step": float(step), "top": top.round(2).tolist(), "half": half.round(2).tolist()}


def refinement(geo, mesh):
    """Boxy, ve kterých jsou buňky na povrchu i v objemu nejvýš size: širší okolí, úplav a těsné okolí auta (i podlaha
    pod ním) a poloviční buňkou místa ZOOM – kola s podběhem, úplav za každým kolem, záď po stupních podle obrysu auta
    a příď. Kola s úzkou mezerou (tight_wheels) mají těsně kolem sebe ještě čtvrtinovou, vířiče a clona osminovou
    a čtvrtinovou, ústí kanálů podle své šířky (exp_cfd.zones). mesh: {"near", "wake", "far"} velikosti buněk [mm].
    [{"name", "box": [x0, y0, z0, x1, y1, z1], "size"}]."""
    lo, hi = [np.asarray(v, float) for v in geo["bounds"]]
    z0 = geo["box"]["z0"] - 1.0
    w = max(abs(lo[1]), abs(hi[1]))
    L, z, fine = hi[0] - lo[0], ZOOM, round(mesh["near"] / 2.0, 3)
    out = [{"name": "ref_far", "size": mesh["far"],
            "box": [lo[0] - 150.0, -(w + 110.0), z0, hi[0] + 2.0 * L, w + 110.0, hi[2] + 110.0]},
           {"name": "ref_wake", "size": mesh["wake"],
            "box": [hi[0] - 40.0, -(w + 45.0), z0, hi[0] + WAKE * L, w + 45.0, hi[2] + 25.0]},
           {"name": "ref_car", "size": mesh["near"],
            "box": [lo[0] - 45.0, -(w + 35.0), z0, hi[0] + 60.0, w + 35.0, hi[2] + 35.0]}]

    def side_box(name, s, size, x, inner, outer, bottom, top):
        y = sorted(s["side"] * v for v in ((s["wall"] or s["y"][0]) - inner, s["y"][1] + outer))
        out.append({"name": name, "size": size, "box": [x[0], y[0], bottom, x[1], y[1], top]})
    for i, s in enumerate(geo["wheels"]):
        r = s["rim"] + 4.0
        side_box("ref_wheel%d" % (i + 1), s, fine, (s["x"] - r, s["x"] + r), z["wheel_in"], z["wheel_out"], z0,
                 s["z"] + r)
        side_box("ref_trail%d" % (i + 1), s, fine, (s["x"] + r, s["x"] + s["r"] + z["trail"]), z["wheel_in"],
                 z["trail_out"], geo["box"]["z0"] + z["trail_floor"], z["trail_top"])
    prof = geo["outline"]

    def body_box(name, x0, x1):
        """Box nad deskou podvozku podle obrysu auta mezi x0 a x1."""
        n = len(prof["top"])
        i, j = (min(max(int((v - prof["x0"]) // prof["step"]), 0), n - 1) for v in (x0, x1))
        half = max(prof["half"][i:j + 1]) + z["skin"]
        out.append({"name": name, "size": fine, "box": [x0, -half, -z["under"], x1, half,
                                                        max(prof["top"][i:j + 1]) + z["skin"]]})
    for k in range(z["steps"]):
        x = [hi[0] - z["rear"] * L * (1.0 - (k + d) / z["steps"]) for d in (0, 1)]
        body_box("ref_rear%d" % (k + 1), x[0], x[1] if k < z["steps"] - 1 else hi[0] + z["behind"] * L)
    body_box("ref_nose", lo[0] - z["skin"], lo[0] + z["nose"] * L)
    if tight_wheels(geo):
        for i, s in enumerate(geo["wheels"]):
            r = s["rim"] + 4.0
            side_box("ref_tight%d" % (i + 1), s, round(fine / 2.0, 3), (s["x"] - r, s["x"] + r), 4.0, 6.0, z0,
                     s["z"] + r)
    more = [{"name": "", "size": round(mesh["near"] / 2.0 ** q["level"], 3), "box": q["box"]}
            for q in geo.get("zoom") or ()]
    for i, r in enumerate(more):                 # box, který celý leží v jiném stejně jemném, by nic nezměnil
        a = r["box"]
        if not any(b["size"] <= r["size"] + 1e-6 and all(b["box"][k] <= a[k] and a[k + 3] <= b["box"][k + 3]
                                                         for k in range(3)) for b in out + more[i + 1:]):
            out.append(dict(r, name="ref_exp%d" % (i + 1)))
    for r in out:
        r["box"] = [round(float(v), 3) for v in r["box"]]
    return out


# ------------------------------------------------------------------ síly a vztlak na nápravách
def split_lift(fz, my, xf, xr):
    """Vztlak na předním a zadním snímači [N] z celkového vztlaku fz [N] a momentu my [N·m] kolem osy y v bodě
    (0, 0, 0) = spodní plocha desky (my = z·Fx − x·Fz). Rovnováha na dvou podporách v x = xf, xr [mm]; moment od
    odporu (síla působí nad snímači) je v my zahrnutý."""
    a, b = xf * 1e-3, xr * 1e-3
    lf = (my + b * fz) / (b - a)
    return lf, fz - lf


def lift_ratio(lf, lr):
    """Poměr vztlaku přední / zadní nápravy v %, nebo None (zadní prakticky nulový)."""
    return 100.0 * lf / lr if abs(lr) > 1e-6 else None


def stability(rows):
    """Rozptyl poměru přední / zadní vztlak přes rychlosti. rows: [(v, lf, lr)]. Vrací dict nebo None: ratios
    [(v, poměr %)], variance [%²], spread (největší − nejmenší), weak = vztlak některé nápravy je tak malý, že poměr
    (a tím i rozptyl) určují chyby měření a výpočtu."""
    rs = [(v, lift_ratio(lf, lr)) for v, lf, lr in rows]
    if len(rs) < 2 or any(r is None for _v, r in rs):
        return None
    x = np.array([r for _v, r in rs], float)
    big = max(abs(lf) + abs(lr) for _v, lf, lr in rows)
    weak = any(abs(lr) < 0.15 * (abs(lf) + abs(lr)) for _v, lf, lr in rows) or big < 0.05
    return {"ratios": rs, "variance": float(x.var()), "spread": float(np.ptp(x)), "weak": bool(weak)}


def points(values, better):
    """Body podle pravidel vůči nejlepšímu z vlastních aut: better 'min' (odpor, nestabilita) nebo 'max' (chlazení)."""
    ok = [v for v in values if v is not None and v == v and v > 0]
    if not ok:
        return [None] * len(values)
    best = min(ok) if better == "min" else max(ok)
    return [None if v is None or v != v or v <= 0 else round(50.0 * (best / v if better == "min" else v / best), 1)
            for v in values]
