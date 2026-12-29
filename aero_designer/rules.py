"""Kontrola geometrických pravidel ŠKODA Aero Challenge V (bod 5 pravidel).

Vstup: vyhodnocený návrh (geometry.Design) a platforma. Výstup: seznam výsledků pro každé pravidlo,
každý s naměřenou hodnotou a body porušení (pro zvýraznění ve 3D a 2D).
"""
from dataclasses import dataclass, field

import numpy as np
from matplotlib.path import Path

from .platform_step import OVERHANG, WHEEL_GAP

TOL = 0.05            # numerická tolerance [mm]
WALL_MIN = 1.5        # doporučená vůle pro tloušťku stěny kolem interiéru/heatboxu [mm]
MAX_MARKS = 400       # max. počet zvýrazněných bodů na pravidlo

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class RuleResult:
    key: str
    title: str
    status: str
    value: str
    detail: str
    points: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    data: object = None          # doplňující údaje (uložení dílů: seznam kolizí pro panel Rozmístění)


def mm(v):
    return ("%.1f" % v).replace(".", ",").replace("-", "−") + " mm"


def _thin(P):
    P = np.asarray(P, float).reshape(-1, 3)
    if len(P) > MAX_MARKS:
        P = P[np.linspace(0, len(P) - 1, MAX_MARKS).astype(int)]
    return P


def _part_samples(plat, cat, pose):
    """(vrcholy, těžiště trojúhelníků) dílu v poloze podle rozmístění (pose.Pose)."""
    ps = plat.parts_of(cat)
    if not ps:
        return np.zeros((0, 3)), np.zeros((0, 3))
    V = pose.apply(np.vstack([p.points for p in ps]))
    C = pose.apply(np.vstack([p.points[p.tris].mean(axis=1) for p in ps]))
    return V, C


def _seg_dist(Q, R):
    """Vzdálenost bodů Q (n,2) k uzavřené lomené čáře R (m,2)."""
    ax, ay = R[:, 0], R[:, 1]
    bx, by = np.roll(ax, -1) - ax, np.roll(ay, -1) - ay
    L2 = np.maximum(bx * bx + by * by, 1e-12)
    dx = Q[:, 0:1] - ax
    dy = Q[:, 1:2] - ay
    t = np.clip((dx * bx + dy * by) / L2, 0, 1)
    dx -= t * bx
    dy -= t * by
    return np.sqrt((dx * dx + dy * dy).min(axis=1))


def _enclosure(design, P, nv, res=1.0):
    """Pro body P (n,3): (je uvnitř karoserie, vzdálenost k povrchu průřezu – jen pro prvních nv bodů).
    Body se vyhodnocují v řezech po res mm."""
    inside = np.zeros(len(P), bool)
    clear = np.full(len(P), np.inf)
    if not len(P):
        return inside, clear
    xb = np.round(P[:, 0] / res) * res           # řezy po res mm
    xs = np.unique(xb)
    valid = (xs > design.xf + TOL) & (xs < design.xr - TOL)
    G = design.slice_grid(np.clip(xs, design.xf, design.xr)) if valid.any() else None
    for i, x in enumerate(xs):
        sel = np.where(xb == x)[0]
        if not valid[i]:
            continue
        ring = G[i][:, 1:3]
        q = P[sel][:, 1:3]
        inside[sel] = Path(ring).contains_points(q)
        sv = sel[sel < nv]
        if len(sv):
            clear[sv] = _seg_dist(P[sv][:, 1:3], ring)
    return inside, clear


def check(design, plat):
    d, res = design, []
    G = d.body_grid()
    V = G.reshape(-1, 3)
    vanes = d.vanes                                  # vířiče jsou součást karoserie, platí pro ně stejné rozměry
    if vanes:
        tips = [v.O + a * v.u + b * v.v + v.height(a) * v.n for v in vanes for a in (-v.len / 2, v.len / 2)
                for b in (-v.t / 2, v.t / 2)]
        V = np.vstack([V, tips])
    cowls = [c.visible(d) for c in d.cowls]          # stejně tak hřbety za sacími hrdly
    if cowls:
        V = np.vstack([V, *cowls])

    # ---- obrys: horní nad spodním (křivky z řídicích bodů). Konec smí být špičatý (horní křivka sejde ke spodní,
    # šikmá úsečka konce) – u konců jen nesmí obrys protnout, jinde je výška aspoň 1 mm.
    xa = max(d.top[0, 0], d.bottom[0, 0])
    xb = min(d.top[-1, 0], d.bottom[-1, 0])
    xs = np.linspace(xa, xb, 400) if xb > xa else np.zeros(0)
    h = d.ztop_ctrl(xs) - d.zbot_ctrl(xs)
    inner = (xs > xa + 3.0) & (xs < xb - 3.0)
    bad = np.where(inner, h < 1.0, h < -0.3)
    xe = np.concatenate([np.linspace(d.xf, xa, 40)[1:-1], np.linspace(xb, d.xr, 40)[1:-1]])
    he = d.ztop(xe) - d.zbot(xe)
    bad_e = he < -0.3
    xs_bad = np.concatenate([xs[bad], xe[bad_e]])
    nbad = len(xs_bad)
    res.append(RuleResult(
        "obrys", "Obrys", FAIL if nbad else OK,
        "výška min " + mm(h[inner].min() if inner.any() else 0.0),
        "Horní obrys boku musí být všude nad spodním." if nbad else "Horní obrys je všude nad spodním.",
        _thin(np.column_stack([xs_bad, np.zeros(nbad), d.zbot(xs_bad)]))))

    # ---- délka: přesah dopředu a dozadu max 20 mm
    for key, title, over, sel in (
            ("pred", "Přesah vpředu", plat.x_min - V[:, 0].min(), V[:, 0] < plat.x_min - OVERHANG - TOL),
            ("zad", "Přesah vzadu", V[:, 0].max() - plat.x_max, V[:, 0] > plat.x_max + OVERHANG + TOL)):
        st = FAIL if over > OVERHANG + TOL else OK
        res.append(RuleResult(
            key, title, st, "%s / %d mm" % (mm(over)[:-3], OVERHANG),
            "Model smí přečnívat nejvýše %d mm před/za hranu podvozku." % OVERHANG, _thin(V[sel])))

    # ---- šířka: boky zarovnané s podvozkem, žádný přesah do stran
    hw = plat.half_width
    wide = np.abs(V[:, 1]) > hw + TOL
    if wide.any():
        res.append(RuleResult("sirka", "Šířka", FAIL, "+" + mm(np.abs(V[:, 1]).max() - hw)[:-3] + " mm do strany",
                              "Model nesmí přečnívat do stran přes bok podvozku.", _thin(V[wide])))
    else:
        # odkrytý bok podvozku (mimo podběhy kol)
        xe = np.linspace(max(plat.x_min, d.xf), min(plat.x_max, d.xr), 240)
        Gx = d.slice_grid(xe)
        reach = np.abs(Gx[:, :, 1]).max(axis=1)
        free = np.ones(len(xe), bool)
        for w in plat.wheels:
            free &= np.abs(xe - w.cx) > w.r + d.arches.get("gap", 2) + d.arches.get("extra", 3) + d.arches.get("lip", 5)
        short = free & (reach < hw - 1.0)
        span = (plat.x_max - plat.x_min)
        outside = max(d.xf - plat.x_min, 0) + max(plat.x_max - d.xr, 0)
        frac = (short.sum() / max(free.sum(), 1)) * (1 - outside / span) + outside / span
        pts = []
        for s in (1, -1):
            pts.append(np.column_stack([xe[short], np.full(short.sum(), s * hw), np.full(short.sum(), plat.z_top)]))
        st = WARN if frac > 0.02 else OK
        res.append(RuleResult(
            "sirka", "Šířka", st,
            ("bok odkrytý na %d %% délky" % round(100 * frac)) if st == WARN else "zarovnáno (" + mm(2 * hw) + ")",
            "Boky modelu mají být zarovnané s bokem podvozku. Hrana podvozku zůstává místy odkrytá."
            if st == WARN else "Boky nepřečnívají přes podvozek.", _thin(np.vstack(pts))))

    # ---- spodek: nic pod spodní plochou podvozku
    low = V[:, 2] < plat.z_bottom - TOL
    zmin = V[:, 2].min() - plat.z_bottom
    res.append(RuleResult(
        "spodek", "Spodek", FAIL if low.any() else OK,
        ("o %s pod podvozkem" % mm(-zmin)) if low.any() else "nad podvozkem",
        "Model nesmí přečnívat pod spodní plochu podvozku.", _thin(V[low])))

    # ---- kola: viditelná z boku a 2 mm mezera
    cover_pts, gap_pts, gmin, covered, n = [], [], np.inf, 0, 0
    for w in plat.wheels:
        y_in, y_out = w.y_in, max(abs(w.y_min), abs(w.y_max))
        sides = (1.0, -1.0) if w.y_min < 0 < w.y_max else (np.sign(w.y_min + w.y_max),)
        rxz = np.hypot(V[:, 0] - w.cx, V[:, 2] - w.cz)
        near = rxz < w.r + 3 * WHEEL_GAP + 5
        Vn, rn = V[near], rxz[near]
        ay = np.abs(Vn[:, 1])
        # zakrytí z boku: karoserie vně vnitřního boku pneumatiky v obrysu kola
        cov = (rn < w.r - 0.5) & (ay > y_in + TOL)
        for sg in sides:
            n += 1
            c = cov & (np.sign(Vn[:, 1]) == sg)
            if c.any():
                covered += 1
                cover_pts.append(Vn[c])
        # vzdálenost k válci kola (r, y_in..y_out)
        dr = rn - w.r
        dy = np.maximum(y_in - ay, ay - y_out)
        dist = np.where((dr <= 0) & (dy <= 0), np.maximum(dr, dy), np.hypot(np.maximum(dr, 0), np.maximum(dy, 0)))
        if len(dist):
            gmin = min(gmin, float(dist.min()))
            gap_pts.append(Vn[dist < WHEEL_GAP - TOL])
    res.append(RuleResult(
        "kola", "Kola z boku", FAIL if covered else OK,
        ("zakryto %d z %d" % (covered, n)) if covered else "%d volná" % n,
        "Kola nesmí být zakrytá, z boku musí být vidět. Zapněte podběhy nebo zužte karoserii u kol.",
        _thin(np.vstack(cover_pts)) if cover_pts else np.zeros((0, 3))))
    gp = np.vstack(gap_pts) if gap_pts else np.zeros((0, 3))
    res.append(RuleResult(
        "mezera", "Mezera u kol", FAIL if len(gp) else OK,
        ("min " + mm(gmin)) if np.isfinite(gmin) else "—",
        "Mezi koly a modelem musí být aspoň %d mm, aby se kola volně otáčela." % WHEEL_GAP, _thin(gp)))

    # ---- interiér a heatbox uvnitř karoserie
    for cat, title, fail_status in (("interier", "Interiér", FAIL), ("heatbox", "Heatbox", FAIL)):
        Pv, Pc = _part_samples(plat, cat, d.part_pose(cat))
        if not len(Pv):
            continue
        P = np.vstack([Pv, Pc])
        inside, clear = _enclosure(d, P, len(Pv))
        out = ~inside
        if out.any():
            st, val = fail_status, "mimo: %d %%" % max(1, round(100 * out.mean()))
            txt = ("Interiér musí být opsán karoserií." if cat == "interier"
                   else "Heatbox musí být uvnitř modelu.")
            if _in_arches(d, P[out]):
                txt += " Koliduje s podběhem kola – posuňte díl (Rozmístění) nebo zmenšete podběh."
            pts = P[out]
        else:
            c = float(clear.min())
            st = WARN if c < WALL_MIN else OK
            val = "vůle " + mm(c)
            txt = ("Uvnitř, ale vůle k povrchu je menší než %s – nezbude místo na stěnu." % mm(WALL_MIN)
                   if st == WARN else "Celý uvnitř karoserie.")
            pts = P[clear < WALL_MIN]
        res.append(RuleResult(cat, title, st, val, txt, _thin(pts)))

    # ---- uložení dílů: heatbox, interiér a podvozek se neprotínají (přesné sítě), díly nad podvozkem
    from . import collision
    msgs, pts = [], []
    col = collision.get(plat)
    hits = collision.summary(col, collision.poses_of(d), points=True) if col is not None else []
    for a, b, depth, P in hits:
        how = ("o " + mm(depth)) if depth <= collision.BAND else ("o víc než " + mm(collision.BAND))
        msgs.append("%s zasahuje do %s %s" % (collision.LABELS[a].capitalize(), collision.LABEL_GEN.get(b, b), how))
        if len(P):
            pts.append(_thin(P))
    for cat in ("interier", "heatbox"):
        if plat.parts_of(cat):
            V = d.part_pose(cat).apply(np.vstack([p.points for p in plat.parts_of(cat)]))
            lo, hi = V.min(axis=0), V.max(axis=0)
            if (lo[0] < plat.x_min - TOL or hi[0] > plat.x_max + TOL or lo[1] < -plat.half_width - TOL
                    or hi[1] > plat.half_width + TOL):
                msgs.append("%s přečnívá podvozek" % ("Interiér" if cat == "interier" else "Heatbox"))
                pts.append(_box_pts(lo, hi))
    txt = (". ".join(msgs) + ".") if msgs else "Heatbox, interiér a podvozek se neprotínají, díly leží nad podvozkem."
    if hits:
        txt += " Díly odsunete tlačítkem Odsunout díly z kolize (Rozmístění dílů v panelu Bok / Půdorys)."
    res.append(RuleResult(
        "ulozeni", "Uložení dílů", FAIL if msgs else OK, "kolize" if hits else "přesah" if msgs else "v pořádku",
        txt, np.vstack(pts) if pts else np.zeros((0, 3)), data=[h[:3] for h in hits]))

    # ---- kanály: uvnitř karoserie, mimo interiér a heatbox
    chs = [c for c in d.channels if c is not None]
    if chs:
        res.append(_channels_rule(d, plat, chs))
    if d.data.get("experiments"):
        r = _curtain_rule(d, plat)
        if r is not None:
            res.append(r)
    return res


CH_WALL = 1.0         # nejmenší rozumná stěna mezi kanálem a povrchem karoserie [mm]


def _deep_inside(plat, cat, pose, P, depth=0.5):
    """Body P, které leží uvnitř dílu hlouběji než depth (dotyk a otvory nevadí)."""
    import warnings
    import pyvista as pv
    if not plat.parts_of(cat) or not len(P):
        return np.zeros((0, 3))
    S = pose.poly(_surface(plat, cat))
    b = np.array(S.bounds).reshape(3, 2)
    m = ((P >= b[:, 0] - 0.5) & (P <= b[:, 1] + 0.5)).all(axis=1)
    if not m.any():
        return np.zeros((0, 3))
    Q = P[m]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sel = pv.PolyData(Q).select_enclosed_points(S, tolerance=1e-6, check_surface=False)
    inside = np.asarray(sel["SelectedPoints"]).astype(bool)
    if not inside.any():
        return np.zeros((0, 3))
    Qi = Q[inside]
    dist = np.abs(np.asarray(pv.PolyData(Qi).compute_implicit_distance(S)["implicit_distance"]))
    return Qi[dist > depth]


def _channels_rule(d, plat, chs):
    from .cut import with_neck
    fails, warns, fpts, wpts = [], [], [], []
    tmin = np.inf
    for ch in chs:
        for mi, rings in enumerate(ch.ring_sets()):
            nm = ch.name + (" (zrcadlo)" if mi else "")
            step = 2 if len(ch.s) > 60 else 1
            R = rings[::step, ::3]
            rad = np.abs(ch.R).max(axis=(1, 2))[::step]
            sv = ch.s[::step]
            keep = (sv > rad[0] + 1.0) & (sv < ch.length - rad[-1] - 1.0)
            # hrdlo se stěnou smí z karoserie vystupovat (stěna je součástí karoserie)
            g = with_neck(d, ch.geoms()[mi])
            if g.get("reach"):
                far = np.concatenate([[0.0], np.linalg.norm(np.diff(g["C"], axis=0), axis=1).cumsum()])
                if "a" in g["reach"]:
                    keep &= sv > max(0.5 * ch.length, far[g["reach"]["a"]])
                if "b" in g["reach"]:
                    keep &= sv < min(0.5 * ch.length, far[g["reach"]["b"]])
            if keep.any():
                P = R[keep].reshape(-1, 3)
                inside, clear = _enclosure(d, P, len(P), res=2.5)
                out = ~inside
                if out.mean() > 0.002:
                    warns.append("%s vystupuje z karoserie" % nm)
                    wpts.append(P[out])
                elif inside.any():
                    c = float(clear[inside].min())
                    tmin = min(tmin, c)
                    if c < CH_WALL:
                        warns.append("%s: stěna jen %s" % (nm, mm(c)))
                        wpts.append(P[inside & (clear < CH_WALL)])
            A = R.reshape(-1, 3)
            # šikmý konec v otvoru: koncové průřezy zasahují napůl do stěny heatboxu – to je napojení, ne kolize
            ra, rb = ch.port_reach("a"), ch.port_reach("b")
            Ah = R[(sv >= ra) & (sv <= ch.length - rb)].reshape(-1, 3) if (ra or rb) else A
            for cat, txt in (("interier", "zasahuje do interiéru"), ("heatbox", "prochází heatboxem")):
                bad = _deep_inside(plat, cat, d.part_pose(cat), Ah if cat == "heatbox" else A)
                if len(bad):
                    fails.append("%s %s" % (nm, txt))
                    fpts.append(bad)
    if fails:
        st, val = FAIL, "kolize"
        txt = ". ".join(fails) + ". Interiér musí zůstat celý obalený karoserií, heatbox jen napojte na otvor nebo obtékejte."
        if warns:                                   # i při kolizi ukázat, kde kanál vychází ven / má tenkou stěnu
            txt += " Dále: " + ". ".join(warns) + "."
        pts = np.vstack(fpts)
    elif warns:
        st = WARN
        val = "mimo karoserii" if any("vystupuje" in w for w in warns) else "tenká stěna"
        txt = ". ".join(warns) + ". Kanál má vést uvnitř karoserie se stěnou aspoň %s." % mm(CH_WALL)
        pts = np.vstack(wpts)
    else:
        st = OK
        val = ("stěna min " + mm(tmin)) if np.isfinite(tmin) else "v pořádku"
        txt = "Kanály vedou uvnitř karoserie a nezasahují do interiéru ani heatboxu."
        pts = np.zeros((0, 3))
    return RuleResult("kanaly", "Kanály", st, val, txt, _thin(pts))


def _curtain_rule(d, plat):
    """Vzduchová clona: vejde se na karoserii a nezasahuje do kanálů, interiéru ani heatboxu."""
    from .experiments import curtain_of
    c = curtain_of(d)
    if c.problem:
        return RuleResult("clona", "Vzduchová clona", WARN, "nejde vytvořit", c.problem)
    if c.channel is None:
        return None
    ch = c.channel
    m = (ch.t >= c.span[0]) & (ch.t <= c.span[1])
    P = np.concatenate([R[m][:, ::2].reshape(-1, 3) for R in ch.ring_sets()])
    msgs, pts = [], []
    for cat, txt in (("interier", "do interiéru"), ("heatbox", "do heatboxu"), ("drzaky", "do držáku nápravy")):
        bad = _deep_inside(plat, cat, d.part_pose(cat), P)
        if len(bad):
            msgs.append(txt)
            pts.append(bad)
    if c.clash:
        msgs.append("do kanálu %s" % ", ".join(c.clash))
        pts.append(P)
    if msgs:
        return RuleResult("clona", "Vzduchová clona", FAIL, "kolize", "Clona zasahuje %s." % " a ".join(msgs),
                          _thin(np.vstack(pts)))
    return RuleResult("clona", "Vzduchová clona", WARN if c.note else OK, "stěna " + mm(c.wall),
                      c.note or "Clona vede uvnitř karoserie a do ničeho nezasahuje.")


_SURF = {}


def _surface(plat, cat):
    key = (id(plat), cat)
    if key not in _SURF:
        import pyvista as pv
        ps = plat.parts_of(cat)
        _SURF.clear() if len(_SURF) > 8 else None
        _SURF[key] = pv.merge([pv.PolyData(p.points, np.column_stack([np.full(len(p.tris), 3), p.tris]).ravel())
                               for p in ps]).clean()
    return _SURF[key]


def _in_arches(d, P):
    for cx, cz, rin, rout, yt in d.arch_params():
        if ((np.hypot(P[:, 0] - cx, P[:, 2] - cz) < rout + 1) & (np.abs(P[:, 1]) > yt - 1)).any():
            return True
    return False


def _box_pts(lo, hi):
    return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])], float)


def summary(results):
    """(nejhorší stav, počet chyb, počet varování)."""
    nf = sum(r.status == FAIL for r in results)
    nw = sum(r.status == WARN for r in results)
    return (FAIL if nf else WARN if nw else OK), nf, nw
