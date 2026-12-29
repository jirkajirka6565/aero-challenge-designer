"""Import chladicí soustavy (sestava z Inventoru nebo STEP) do editovatelných kanálů aplikace.

Postup:
1. díly sestavy se roztřídí na heatbox, potrubí a záslepky otvorů (záslepky se zahodí – nepoužité otvory
   heatboxu se v aplikaci zavírají samy),
2. orientace soustavy se určí podle heatboxu (podstavec dole, sání míří dopředu) a heatbox se ztotožní
   s heatboxem platformy,
3. každé potrubí se projde řezy kolmými na osu (od otvoru heatboxu k volnému konci): střed vnitřní
   smyčky = osa kanálu, smyčka = průřez dutiny, koncová plocha = otvor v karoserii,
4. z osy a průřezů vznikne kanál aplikace (body trasy + průřezy), který kopíruje dutinu potrubí
   s odchylkou v desetinách milimetru a dá se dál normálně upravovat.

Souřadnice aplikace: mm, x podélně (příď = -x), y příčně, z nahoru.
"""
import copy

import numpy as np
from matplotlib.path import Path

from . import channels as chm

INLET_WORDS = ("intake", "inlet", "sani", "sání", "vstup", "nasav", "nasáv", "scoop", "naca")
PLUG_WORDS = ("plug", "zatk", "zátk", "zaslep", "záslep", "cap", "vicko", "víčko")
HB_SIZE = (50.0, 50.0, 56.0)     # krychle 50 mm + podstavec 6 mm
TRACE_STEP = 1.5                 # krok řezů podél potrubí [mm]
FIT_TOL = 0.35                   # cílová odchylka osy a průřezů kanálu od dutiny [mm]


class ImportError_(RuntimeError):
    pass


# ---------------------------------------------------------------- třídění dílů
def _bbox(mesh):
    b = np.array(mesh.bounds, float).reshape(3, 2)
    return b[:, 0], b[:, 1]


def _is_heatbox(part):
    if "heatbox" in part["base"].lower().replace(" ", ""):
        return True
    lo, hi = _bbox(part["mesh"])
    d = np.sort(hi - lo)
    return bool(np.all(np.abs(d - np.array(HB_SIZE)) < 2.0))


def classify(parts):
    """(heatbox, [potrubí], [záslepky]) – heatbox je jeden díl, ostatní seznamy dílů."""
    hbs = [p for p in parts if _is_heatbox(p)]
    if not hbs:
        raise ImportError_("V sestavě není heatbox (díl s názvem „HeatBox“ nebo krychle 50 × 50 mm s podstavcem).")
    if len(hbs) > 1:
        hbs.sort(key=lambda p: -("heatbox" in p["base"].lower()))
    hb = hbs[0]
    lo, hi = _bbox(hb["mesh"])
    ducts, plugs = [], []
    for p in parts:
        if p is hb:
            continue
        plo, phi = _bbox(p["mesh"])
        nm = p["base"].lower()
        small = np.max(phi - plo) < 30.0
        near = np.all(plo > lo - 5.0) and np.all(phi < hi + 5.0)
        if any(w in nm for w in PLUG_WORDS) or (small and near):
            plugs.append(p)
        else:
            ducts.append(p)
    if not ducts:
        raise ImportError_("V sestavě není žádné potrubí – jen heatbox a záslepky.")
    return hb, ducts, plugs


def is_inlet_name(name):
    n = name.lower()
    return any(w in n for w in INLET_WORDS)


# ---------------------------------------------------------------- orientace podle heatboxu
def _dominant_normal(N, A, mask):
    k = np.argmax(np.where(mask, A, -1.0))
    n0 = N[k]
    sel = mask & (N @ n0 > 0.95)
    v = (N[sel] * A[sel, None]).sum(axis=0)
    return v / np.linalg.norm(v)


def heatbox_axes(hb_mesh):
    """Osy krychle heatboxu v souřadnicích sestavy: (osy [3], směr od podstavce nebo None, střed krychle)."""
    m = hb_mesh.compute_normals(cell_normals=True, point_normals=False, auto_orient_normals=True)
    N = np.asarray(m.cell_normals, float)
    A = np.asarray(m.compute_cell_sizes(length=False, volume=False)["Area"], float)
    a1 = _dominant_normal(N, A, np.ones(len(N), bool))
    a2 = _dominant_normal(N, A, np.abs(N @ a1) < 0.2)
    a2 -= (a2 @ a1) * a1
    a2 /= np.linalg.norm(a2)
    axes = [a1, a2, np.cross(a1, a2)]
    P = np.asarray(hb_mesh.points, float)
    ext = np.array([float(np.ptp(P @ a)) for a in axes])
    mids = [float((P @ a).max() + (P @ a).min()) / 2 for a in axes]
    center = sum(m_ * a for m_, a in zip(mids, axes))
    order = np.argsort(ext)[::-1]
    ped = None
    if ext[order[0]] > ext[order[1]] + 3.0:
        k = int(order[0])                     # podstavec prodlužuje jednu osu
        ped = axes[k]
        C = np.asarray(m.cell_centers().points, float)
        ca = (C * A[:, None]).sum(axis=0) / A.sum()
        if (ca - center) @ ped < 0:           # krychle má víc plochy než podstavec
            ped = -ped
        center = center + ped * (ext[k] - ext[order[1]]) / 2      # střed krychle bez podstavce
    return axes, ped, center


def _snap(v, horiz):
    best = max(horiz, key=lambda a: abs(v @ a))
    return best * (1.0 if v @ best >= 0 else -1.0)


def _duct_dir(d, center, axes):
    """Osa krychle (se znaménkem), kterou potrubí opouští heatbox – podle nejbližších bodů potrubí."""
    P = np.asarray(d["mesh"].points, float)
    dist = np.linalg.norm(P - center, axis=1)
    near = P[dist < dist.min() + 6.0]
    v = near.mean(axis=0) - center
    return _snap(v / max(np.linalg.norm(v), 1e-9), axes)


def frame_from_heatbox(hb, ducts):
    """Rotace R (aplikace <- sestava) a střed krychle heatboxu v sestavě.

    Nahoru: směr od podstavce heatboxu. Když by tím sací potrubí (podle názvu) mířilo svisle, ale podle
    konvence Inventoru (Y nahoru) vodorovně, platí konvence – heatbox je v sestavě jen otočený.
    Dopředu: směr, kterým od heatboxu odchází sací potrubí, jinak +Z sestavy."""
    axes, ped, center = heatbox_axes(hb["mesh"])
    y_up = _snap(np.array([0.0, 1.0, 0.0]), axes)
    inlets = [d for d in ducts if is_inlet_name(d["base"])]
    in_dir = _duct_dir(inlets[0], center, axes) if inlets else None
    up = ped if ped is not None else y_up
    if in_dir is not None and abs(in_dir @ up) > 0.9 and abs(in_dir @ y_up) < 0.1:
        up = y_up
    horiz = [a for a in axes if abs(a @ up) < 0.5]
    if in_dir is not None and abs(in_dir @ up) < 0.5:
        front = in_dir
    else:
        z = np.array([0.0, 0.0, 1.0])
        front = _snap(z, horiz) if abs(z @ up) < 0.5 else horiz[0]
    ex = -front
    ez = up
    ey = np.cross(ez, ex)
    return np.vstack([ex, ey, ez]), center


def app_heatbox_center(ports):
    """Střed krychle heatboxu platformy z otvorů (bez podstavce, bez posunu rozmístění)."""
    cs = [p["c"] - p["n"] * HB_SIZE[0] / 2 for p in ports]
    return np.mean(cs, axis=0) if cs else None


def to_app(mesh, R, c_inv, c_app):
    m = mesh.copy()
    m.points = (np.asarray(mesh.points, float) - c_inv) @ R.T + c_app
    return m


# ---------------------------------------------------------------- řezy potrubím
def _basis(n):
    a = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(n, a)
    e1 /= np.linalg.norm(e1)
    return e1, np.cross(n, e1)


def _area_centroid(q):
    x, y = q[:, 0], q[:, 1]
    x1, y1 = np.roll(x, -1), np.roll(y, -1)
    cr = x * y1 - x1 * y
    A = 0.5 * cr.sum()
    if abs(A) < 1e-9:
        return 0.0, q.mean(axis=0)
    return A, np.array([((x + x1) * cr).sum(), ((y + y1) * cr).sum()]) / (6 * A)


def loops(mesh, origin, normal):
    """Smyčky řezu plochy rovinou: [(body (k,3), uzavřená)]."""
    s = mesh.slice(normal=normal, origin=origin)
    if s.n_points < 3:
        return []
    s = s.strip(join=True, max_length=100000)
    pts = np.asarray(s.points, float)
    lines = np.asarray(s.lines)
    out, i = [], 0
    while i < len(lines):
        n = int(lines[i])
        ids = lines[i + 1:i + 1 + n]
        i += n + 1
        if n < 4:
            continue
        L = pts[ids]
        closed = ids[0] == ids[-1] or np.linalg.norm(L[0] - L[-1]) < 0.05
        if ids[0] == ids[-1]:
            L = L[:-1]
        out.append((L, bool(closed)))
    return out


def section(mesh, origin, normal, hint=None):
    """Vnitřní smyčka dutiny v rovině (origin, normal): nejmenší uzavřená smyčka obsahující bod hint.
    Vrací dict(L, area, c) nebo None."""
    normal = normal / np.linalg.norm(normal)
    e1, e2 = _basis(normal)
    E = np.vstack([e1, e2])
    h = origin if hint is None else hint
    hq = (h - origin) @ E.T
    best = None
    for L, closed in loops(mesh, origin, normal):
        if not closed:
            continue
        q = (L - origin) @ E.T
        if not Path(q).contains_point(hq):
            continue
        A, cq = _area_centroid(q)
        if best is None or abs(A) < best["area"]:
            best = {"L": L, "area": abs(A), "c": origin + cq @ E}
    return best


def _port_of(mesh, ports):
    """Otvor heatboxu, na který potrubí doléhá (body potrubí v rovině stěny kolem středu otvoru)."""
    P = np.asarray(mesh.points, float)
    best, cnt = None, 0
    for p in ports:
        d = P - p["c"]
        on = np.abs(d @ p["n"]) < 0.8
        rad = np.linalg.norm(d - np.outer(d @ p["n"], p["n"]), axis=1)
        k = int((on & (rad < p["r"] + 6.0)).sum())
        if k > cnt:
            best, cnt = p, k
    return best if cnt >= 6 else None


def trace(part_app, ports, log=None):
    """Projde potrubí od otvoru heatboxu k volnému konci. Vrací dict:
    port, C (n,3) středy dutiny, T (n,3) směry, loops [L], end (bod konce osy), opening (otvor v karoserii)."""
    mesh = part_app["mesh"]
    port = _port_of(mesh, ports)
    if port is None:
        raise ImportError_("Potrubí %s nenavazuje na žádný otvor heatboxu." % part_app["name"])
    c, d = port["c"].copy(), port["n"].copy()
    s0 = section(mesh, c + d * 0.4, d)
    if s0 is None:
        raise ImportError_("Potrubí %s: u heatboxu nejde najít dutinu." % part_app["name"])
    C, T, Ls, areas = [s0["c"]], [d.copy()], [s0["L"]], [s0["area"]]
    cur = C[0]
    max_turn = np.radians(10.0)              # největší změna směru na jeden krok (šum řezu)
    for _ in range(3000):
        o = cur + d * TRACE_STEP
        s1 = section(mesh, o, d, o)
        if s1 is None:
            break
        back = C[max(0, len(C) - 3)]
        dn = s1["c"] - back
        if np.linalg.norm(dn) < 1e-6:
            break
        dn /= np.linalg.norm(dn)
        dnew = d * 0.25 + dn * 0.75
        dnew /= np.linalg.norm(dnew)
        ang = np.arccos(np.clip(dnew @ d, -1, 1))
        if ang > max_turn:
            w = np.cross(d, dnew)
            w /= np.linalg.norm(w)
            dnew = d * np.cos(max_turn) + np.cross(w, d) * np.sin(max_turn)
        s2 = section(mesh, s1["c"], dnew, s1["c"])
        if s2 is None or not (0.45 * areas[-1] < s2["area"] < 2.2 * areas[-1]):
            break
        cur, d = s2["c"], dnew
        C.append(cur)
        T.append(d)
        Ls.append(s2["L"])
        areas.append(s2["area"])
    C, T = np.array(C), np.array(T)
    if len(C) < 4:
        raise ImportError_("Potrubí %s: dutinu se nepodařilo projít." % part_app["name"])
    ck, dk = C[-1], T[-1]
    Rk = float(np.linalg.norm(Ls[-1] - ck, axis=1).max())
    P = np.asarray(mesh.points, float)
    proj = (P - ck) @ dk
    rad = np.linalg.norm((P - ck) - np.outer(proj, dk), axis=1)
    reg = (proj > -1.0) & (rad < 2.0 * Rk + 5.0)
    tip = float(proj[reg].max()) if reg.any() else 0.0
    opening = _opening(part_app, ck, dk, Rk, tip)
    end = ck + dk * (tip + 0.5)
    if opening["planar"]:
        n = opening["normal"]
        dn = float(dk @ n)
        if dn > 0.2:                               # osa končí ve středu koncové plochy (otvoru v karoserii)
            sp = float((opening["center"] - ck) @ n) / dn
            if 0.0 <= sp <= tip + 1.0:
                end = ck + dk * sp
    return {"name": part_app["name"], "base": part_app["base"], "port": port, "C": C, "T": T, "loops": Ls,
            "areas": np.array(areas), "end": end, "opening": opening, "mesh": mesh}


def _opening(part, ck, dk, Rk, tip):
    """Koncová plocha potrubí (otvor v karoserii): body plochy, střed, normála ven."""
    faces = []
    for ty, f in part["faces"]:
        Q = np.asarray(f.points, float)
        if not len(Q):
            continue
        pr = (Q - ck) @ dk
        rd = np.linalg.norm((Q - ck) - np.outer(pr, dk), axis=1)
        if (pr > -1.5).all() and (rd < 2.0 * Rk + 6.0).all():
            faces.append(f)
    if faces:
        import pyvista as pv
        info = []
        for f in faces:
            g = f.compute_normals(cell_normals=True, point_normals=False, auto_orient_normals=False)
            A = np.asarray(g.compute_cell_sizes(length=False, volume=False)["Area"], float)
            N = np.asarray(g.cell_normals, float)
            v = (N * A[:, None]).sum(axis=0)
            flat = np.linalg.norm(v) / max(A.sum(), 1e-12)          # 1 = rovinná plocha
            info.append((A.sum(), flat, v / max(np.linalg.norm(v), 1e-12), f))
        # koncová plocha = největší rovinná plocha konce; k ní rovnoběžné rovinné plochy (např. dělené mezikruží)
        info.sort(key=lambda t: -t[0] * (t[1] > 0.98))
        A0, fl0, n, F0 = info[0]
        sel = [f for A, fl, v, f in info if fl > 0.98 and abs(v @ n) > 0.98]
        if not sel:
            sel = [F0]
        F = sel[0] if len(sel) == 1 else pv.merge(sel)
        if abs(n @ dk) < 0.2:
            n = dk.copy()
        if n @ dk < 0:
            n = -n
        pts = np.asarray(F.points, float)
        cen = pts.mean(axis=0)
        d = (pts - cen) @ n
        pts = pts[np.abs(d) < 0.5] if (np.abs(d) < 0.5).sum() > 10 else pts
        cen = pts.mean(axis=0)
        # díra uprostřed mezikruží: doplnit body (otvor je plocha karoserie i uvnitř)
        fill = [cen + (pts - cen) * sc for sc in (0.3, 0.6)]
        return {"points": np.vstack([pts] + fill), "rim": pts, "center": cen, "normal": n, "planar": True}
    cen = ck + dk * tip
    return {"points": np.array([cen]), "rim": np.array([cen]), "center": cen, "normal": dk.copy(), "planar": False}


# ---------------------------------------------------------------- převod na kanál aplikace
def _seg_dist(P, Q):
    """Vzdálenost bodů P (n,3) k lomené čáře Q (m,3)."""
    A, B = Q[:-1], Q[1:]
    AB = B - A
    L2 = np.maximum((AB * AB).sum(axis=1), 1e-12)
    out = np.full(len(P), np.inf)
    for i in range(0, len(P), 256):
        X = P[i:i + 256]
        t = np.clip(((X[:, None, :] - A[None]) * AB[None]).sum(axis=2) / L2[None], 0, 1)
        D = X[:, None, :] - (A[None] + t[..., None] * AB[None])
        out[i:i + 256] = np.sqrt((D * D).sum(axis=2)).min(axis=1)
    return out


def _t_on(ch, P):
    """Parametr t nejbližšího bodu osy kanálu pro body P."""
    C = ch.C
    d = np.linalg.norm(P[:, None, :] - C[None], axis=2)
    k = d.argmin(axis=1)
    return ch.t[k]


def _loop_ctrl(L, Cc, U, V, k=16):
    """Smyčka dutiny -> k řídicích bodů průřezu (u, v) v rámci kanálu."""
    X = L - Cc
    q = np.column_stack([X @ U, X @ V])
    q = np.vstack([q, q[:1]])
    d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(q, axis=0), axis=1))]
    s = np.linspace(0, d[-1], k, endpoint=False)
    pts = np.column_stack([np.interp(s, d, q[:, 0]), np.interp(s, d, q[:, 1])])
    return [[round(float(u), 3), round(float(v), 3)] for u, v in pts], q[:-1]


def _pt_loop(P, Q):
    """Vzdálenost bodů P (n,2) k uzavřené lomené čáře Q (m,2)."""
    A = Q
    AB = np.roll(Q, -1, axis=0) - Q
    L2 = np.maximum((AB * AB).sum(axis=1), 1e-12)
    t = np.clip(((P[:, None, :] - A[None]) * AB[None]).sum(axis=2) / L2[None], 0, 1)
    D = P[:, None, :] - (A[None] + t[..., None] * AB[None])
    return np.sqrt((D * D).sum(axis=2)).min(axis=1)


def _hausdorff(A, B):
    """Hausdorffova vzdálenost dvou uzavřených křivek (body na lomené čáře, ne jen mezi vrcholy)."""
    return float(max(_pt_loop(A, B).max(), _pt_loop(B, A).max()))


def make_channel(tr, role, name, ports, hb_box, log=None):
    """Kanál aplikace z prošlého potrubí. role "inlet": a = otvor v karoserii, b = heatbox; "outlet" naopak.
    Vrací (data kanálu, statistika přesnosti)."""
    poly = np.vstack([tr["C"], tr["end"][None]])            # od heatboxu ke konci
    port_end = {"p": [round(float(v), 2) for v in tr["port"]["c"]], "port": tr["port"]["key"]}
    free_end = {"p": [round(float(v), 2) for v in tr["end"]], "port": None, "mode": "cut"}
    op = tr["opening"]
    if op.get("planar"):                 # koncová plocha potrubí – podle ní se soustava bez auta uzavře v CFD
        free_end["opening"] = {"c": [round(float(v), 3) for v in op["center"]],
                               "n": [round(float(v), 5) for v in op["normal"]]}
    if role == "inlet":
        poly = poly[::-1]
        a, b = free_end, port_end
    else:
        a, b = port_end, free_end
    data = {"name": name, "a": a, "b": b, "path": [],
            "secs": [{"t": 0.0, "pts": chm.circle_pts(8.0)}, {"t": 1.0, "pts": chm.circle_pts(8.0)}],
            "wrap": {"on": False, "gap": 4.0, "r": 6.0}, "mirror": False,
            "source": tr["name"]}
    s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(poly, axis=0), axis=1))]
    Ltot = s[-1]
    # rovný kus u heatboxu: jak daleko potrubí vede kolmo ze stěny (jinak by kanál začínal 1,4 r rovně
    # a u potrubí, které se hned naklání, by se v ohybu přeložil)
    ang = np.degrees(np.arccos(np.clip(tr["T"] @ tr["port"]["n"], -1, 1)))
    sc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(tr["C"], axis=0), axis=1))]
    bent = np.where(ang > 3.0)[0]
    straight = float(sc[bent[0]] - 0.75 * TRACE_STEP) if len(bent) else float(sc[-1])
    default_stub = max(1.4 * tr["port"]["r"], 6.0)
    if straight < default_stub:
        port_end["stub"] = round(max(straight, 0.5), 2)
    stub = min(straight, default_stub) + 2.0                # tenhle kus doplní aplikace sama
    if role == "inlet":
        cand = (s < Ltot - stub) & (s > 1.0)
    else:
        cand = (s > stub) & (s < Ltot - 1.0)
    knots = []
    dev = None
    for _ in range(24):
        data["path"] = [[round(float(v), 2) for v in poly[i]] for i in sorted(knots)]
        ch = chm.Channel(data, ports, (0, 0, 0), hb_box)
        dev = _seg_dist(poly, ch.C)
        dev[~cand] = 0.0
        w = int(np.argmax(dev))
        if dev[w] < FIT_TOL:
            break
        if any(abs(s[w] - s[k]) < 3.0 for k in knots):
            break
        knots.append(w)
    path_dev = float(dev.max()) if dev is not None else 0.0
    # průřezy: změřit dutinu v rámcích kanálu, přidávat stanice tam, kde prolnutí nejvíc chybí
    ch = chm.Channel(data, ports, (0, 0, 0), hb_box)
    mesh = tr["mesh"]
    t_trace = _t_on(ch, tr["C"])
    t_last = float(t_trace.max() if role == "outlet" else t_trace.min())
    t_first = float(t_trace.min() if role == "outlet" else t_trace.max())
    lo_t, hi_t = sorted((t_first, t_last))
    ts = np.unique(np.r_[np.linspace(lo_t, hi_t, max(8, int((hi_t - lo_t) * ch.length / 3.0))), lo_t, hi_t])
    meas = []
    for t in ts:
        Cc, T, U, V = ch.frame_at(t)
        sec = section(mesh, Cc, T, Cc)
        if sec is None:
            continue
        ctrl, q = _loop_ctrl(sec["L"], Cc, U, V)
        ring = chm.ring_samples(ctrl)
        if _hausdorff(ring, q) > 0.25:                   # ostřejší tvar: víc řídicích bodů
            ctrl, q = _loop_ctrl(sec["L"], Cc, U, V, k=24)
            ring = chm.ring_samples(ctrl)
        meas.append((float(t), ctrl, ring, q))
    if len(meas) < 2:
        raise ImportError_("Potrubí %s: průřezy dutiny nejdou změřit." % tr["name"])
    tm = np.array([m[0] for m in meas])
    rings = np.array([m[2] for m in meas])
    chosen = {0, len(meas) - 1}
    err = 0.0
    for _ in range(20):
        idx = sorted(chosen)
        tk = tm[idx]
        errs = np.zeros(len(meas))
        for j in range(len(meas)):
            i = int(np.clip(np.searchsorted(tk, tm[j], side="right") - 1, 0, len(idx) - 2))
            span = max(tk[i + 1] - tk[i], 1e-9)
            f = np.clip((tm[j] - tk[i]) / span, 0, 1)
            f = f * f * (3 - 2 * f)
            Rj = rings[idx[i]] * (1 - f) + rings[idx[i + 1]] * f
            errs[j] = _hausdorff(Rj, rings[j])
        w = int(np.argmax(errs))
        err = float(errs[w])
        if err < FIT_TOL or w in chosen:
            break
        if min(abs(tm[w] - tm[c]) for c in chosen) * ch.length < 3.0:
            break
        chosen.add(w)
    secs = [{"t": round(float(tm[i]), 4), "pts": meas[i][1]} for i in sorted(chosen)]
    # konce: průřez platí až k t = 0 a t = 1 (u heatboxu i za poslední celý řez dutinou)
    secs[0]["t"] = 0.0
    secs[-1]["t"] = 1.0
    if role == "outlet" and tm[max(chosen)] < 0.999:
        secs[-1]["t"] = round(float(tm[max(chosen)]), 4)
        secs.append({"t": 1.0, "pts": copy.deepcopy(secs[-1]["pts"])})
    if role == "inlet" and tm[min(chosen)] > 0.001:
        secs[0]["t"] = round(float(tm[min(chosen)]), 4)
        secs.insert(0, {"t": 0.0, "pts": copy.deepcopy(secs[0]["pts"])})
    data["secs"] = secs
    # kontrola: skutečná odchylka stěny kanálu od dutiny potrubí
    ch = chm.Channel(data, ports, (0, 0, 0), hb_box)
    wall = []
    for t, ctrl, ring, q in meas[::2]:
        Cc, T, U, V = ch.frame_at(t)
        R = ch.section_curves([t])[0]
        wall.append(_hausdorff(R, q))
    stats = {"path_dev": path_dev, "sec_err": err, "wall_err": float(max(wall)) if wall else 0.0,
             "knots": len(data["path"]), "secs": len(secs), "length": float(ch.length)}
    return data, stats


def shift_channels(items, off):
    """Posun volných konců a bodů trasy (např. spolu s heatboxem)."""
    chm.shift_free(items, off)


# ---------------------------------------------------------------- celý import soustavy
def import_parts(parts, plat, log=None):
    """Díly sestavy -> kanály aplikace (heatbox na místě heatboxu platformy, bez posunu rozmístění).

    Vrací dict: items (data kanálů), openings (otvory v karoserii), ducts (sítě potrubí v souřadnicích auta),
    heatbox (síť heatboxu ze sestavy), stats, warnings."""
    def say(msg):
        if log is not None:
            log(msg)
    hb, ducts, plugs = classify(parts)
    say("Heatbox: %s, potrubí: %s, záslepky: %d" % (hb["name"], ", ".join(d["name"] for d in ducts), len(plugs)))
    R, c_inv = frame_from_heatbox(hb, ducts)
    ports = chm.heatbox_ports(plat)
    c_app = app_heatbox_center(ports)
    hb_box = plat.bbox_of("heatbox")
    warnings = []
    traces = []
    for d in ducts:
        da = dict(d)
        da["mesh"] = to_app(d["mesh"], R, c_inv, c_app)
        da["faces"] = [(ty, to_app(f, R, c_inv, c_app)) for ty, f in d["faces"]]
        try:
            tr = trace(da, ports)
        except ImportError_ as e:
            warnings.append(str(e))
            continue
        say("Potrubí %s: otvor heatboxu %s, délka %.0f mm" % (d["name"], tr["port"]["key"],
                                                            np.linalg.norm(np.diff(tr["C"], axis=0), axis=1).sum()))
        traces.append(tr)
    if not traces:
        raise ImportError_("Žádné potrubí se nepodařilo převést.\n" + "\n".join(warnings))
    named = [is_inlet_name(t["base"]) for t in traces]
    if any(named):
        roles = ["inlet" if n else "outlet" for n in named]
    else:
        k = int(np.argmin([t["opening"]["normal"][0] for t in traces]))     # otvor nejvíc dopředu
        roles = ["inlet" if i == k else "outlet" for i in range(len(traces))]
    twin = mirror_twins(traces)
    order = sorted(range(len(traces)), key=lambda i: (roles[i] != "inlet", traces[i]["name"]))
    items, stats, openings = [], [], []
    for i in order:
        tr = traces[i]
        j = twin.get(i)
        if j is not None and np.mean(tr["C"][:, 1]) < 0:
            continue                                    # zrcadlová kopie – vznikne zrcadlením dvojčete
        name = "K%d" % (len(items) + 1)
        data, st = make_channel(tr, roles[i], name, ports, hb_box)
        srcs = [tr["name"]]
        if j is not None:
            data["mirror"] = True
            srcs.append(traces[j]["name"])
            data["source"] = " + ".join(srcs)
        st["name"], st["source"], st["role"] = data["name"], data["source"], roles[i]
        say("  %s (%s)%s: %d bodů trasy, %d průřezů, odchylka osy %.2f mm, stěny %.2f mm" % (
            data["name"], data["source"], " – zrcadlený" if j is not None else "", st["knots"], st["secs"],
            st["path_dev"], st["wall_err"]))
        items.append(data)
        stats.append(st)
        for k in [i] + ([j] if j is not None else []):
            o = dict(traces[k]["opening"])
            o["role"], o["source"], o["channel"] = roles[i], traces[k]["name"], data["name"]
            openings.append(o)
    hb_app = to_app(hb["mesh"], R, c_inv, c_app)
    return {"items": items, "openings": openings, "ducts": [t["mesh"] for t in traces], "heatbox": hb_app,
            "stats": stats, "warnings": warnings, "rotation": R}


def mirror_twins(traces, tol=1.0):
    """Dvojice potrubí zrcadlově podle osy auta (y = 0): {i: j, j: i}."""
    out = {}
    for i, a in enumerate(traces):
        for j in range(i + 1, len(traces)):
            if i in out or j in out:
                continue
            b = traces[j]
            if np.linalg.norm(a["end"] - b["end"] * chm.MIRROR) > tol or abs(a["end"][1]) < 5:
                continue
            A, B = a["C"], b["C"] * chm.MIRROR
            d = np.linalg.norm(A[:, None, :] - B[None], axis=2)
            if max(d.min(axis=1).max(), d.min(axis=0).max()) < tol:
                out[i], out[j] = j, i
    return out


# ---------------------------------------------------------------- automatické umístění heatboxu
class _SDF:
    """Znaménková vzdálenost od uzavřené plochy na mřížce (záporná uvnitř), trilineárně interpolovaná."""

    def __init__(self, surf, pad=40.0, h=2.0):
        import pyvista as pv
        b = np.array(surf.bounds, float).reshape(3, 2)
        lo, hi = b[:, 0] - pad, b[:, 1] + pad
        dims = np.ceil((hi - lo) / h).astype(int) + 1
        g = pv.ImageData(dimensions=tuple(dims), spacing=(h, h, h), origin=tuple(lo))
        g = g.compute_implicit_distance(surf)
        self.v = np.asarray(g["implicit_distance"], float).reshape(dims[::-1]).transpose(2, 1, 0)
        self.lo, self.h, self.dims = lo, h, dims

    def __call__(self, P):
        f = (P - self.lo) / self.h
        out = np.full(len(P), 1e3)
        ok = ((f >= 0) & (f <= self.dims - 1.001)).all(axis=1)
        if not ok.any():
            return out
        f = f[ok]
        i = np.floor(f).astype(int)
        t = f - i
        v = self.v
        x, y, z = i[:, 0], i[:, 1], i[:, 2]
        tx, ty, tz = t[:, 0], t[:, 1], t[:, 2]
        c00 = v[x, y, z] * (1 - tx) + v[x + 1, y, z] * tx
        c10 = v[x, y + 1, z] * (1 - tx) + v[x + 1, y + 1, z] * tx
        c01 = v[x, y, z + 1] * (1 - tx) + v[x + 1, y, z + 1] * tx
        c11 = v[x, y + 1, z + 1] * (1 - tx) + v[x + 1, y + 1, z + 1] * tx
        out[ok] = (c00 * (1 - ty) + c10 * ty) * (1 - tz) + (c01 * (1 - ty) + c11 * ty) * tz
        return out


def _sample(P, n):
    P = np.asarray(P, float)
    if len(P) <= n:
        return P
    return P[np.linspace(0, len(P) - 1, n).astype(int)]


def placement_violations(plat, duct_pts, hb_pts, off, sdf=None, interior_off=(0, 0, 0), arches=None):
    """Porušení pravidel pro posun heatboxu off (soustava se posouvá s ním): dict {klíč: hloubka mm}. arches = podběhy
    karoserie, bez nich ty, které dostane nový model."""
    from .geometry import FRESH_ARCHES
    from .platform_step import OVERHANG
    off = np.asarray(off, float)
    P = duct_pts + off
    H = hb_pts + off
    v = {}
    if sdf is not None:
        io = np.asarray(interior_off, float)
        d = sdf(np.vstack([P, H]) - io)
        v["interier"] = float(max(0.0, -d.min() - 0.3))
    v["predek"] = float(max(0.0, plat.x_min - OVERHANG - P[:, 0].min()))
    v["zad"] = float(max(0.0, P[:, 0].max() - (plat.x_max + OVERHANG)))
    v["sirka"] = float(max(0.0, np.abs(P[:, 1]).max() - (plat.half_width + 0.04)))
    v["spodek"] = float(max(0.0, plat.z_bottom + 1.0 - P[:, 2].min()))
    hlo, hhi = H.min(axis=0), H.max(axis=0)
    v["heatbox"] = float(max(0.0, plat.z_top - hlo[2], plat.x_min - hlo[0], hhi[0] - plat.x_max,
                             abs(hlo[1]) - plat.half_width if hlo[1] < -plat.half_width else 0.0))
    wv = 0.0
    a = arches or FRESH_ARCHES
    for w in plat.wheels:
        r_out = w.r + a["gap"] + a["extra"] + a["lip"] + 1.5
        dist = np.hypot(P[:, 0] - w.cx, P[:, 2] - w.cz)
        m = (np.abs(P[:, 1]) > w.y_in - a["gap"] - 1.0) & (dist < r_out)
        if m.any():
            wv = max(wv, float((r_out - dist[m]).max()))
    v["kola"] = wv
    return v


def auto_place(plat, res, log=None, interior_off=(0, 0, 0)):
    """Najde posun heatboxu (x, z; soustava jde s ním), při kterém soustava splní pravidla platformy.

    Ze všech poloh bez porušení vybere tu, která odpovídá záměru soustavy: otvory mířící dopředu (sání) co
    nejblíž přídi, otvory mířící dozadu co nejblíž zádi, heatbox co nejníž. Heatbox se nesmí protnout
    s podvozkem ani interiérem (collision). Vrací dict(offset, ok, violations, msg)."""
    from . import collision
    from .platform_step import OVERHANG
    from .pose import Pose
    fronts = [o["center"] for o in res["openings"] if o["normal"][0] < -0.7]
    rears = [o["center"] for o in res["openings"] if o["normal"][0] > 0.7]
    x_front = min((c[0] for c in fronts), default=None)
    x_rear = max((c[0] for c in rears), default=None)
    import pyvista as pv
    from .rules import _surface
    duct_pts = _sample(np.vstack([np.asarray(m.points, float) for m in res["ducts"]]), 2500)
    hbp = plat.parts_of("heatbox")
    hb_pts = _sample(np.vstack([p.points for p in hbp]), 600) if hbp else _sample(res["heatbox"].points, 600)
    sdf = _SDF(_surface(plat, "interier"), h=2.5) if plat.parts_of("interier") else None
    lo, hi = plat.bbox_of("heatbox")
    dx_rng = (plat.x_min - lo[0], plat.x_max - hi[0])
    dz_rng = (plat.z_top - lo[2], 220.0)

    def total(v):
        return sum(v.values())

    col = collision.get(plat) if hbp else None

    def clash(off):
        """Hloubka průniku heatboxu s podvozkem a interiérem nad dovolený dotyk [mm]."""
        poses = {"interier": Pose(interior_off), "heatbox": Pose(off, (0, 0, 0), col.pivot)}
        d = max((v[0] for v in col.depths(poses, "heatbox").values()), default=0.0)
        return float(max(0.0, min(d, 50.0) - collision.TOL))

    def cost(off):
        c = 0.5 * max(off[2], 0.0) + 0.02 * abs(off[0])
        if x_front is not None:
            c += x_front + off[0] - (plat.x_min - OVERHANG)
        if x_rear is not None:
            c += 0.3 * ((plat.x_max + OVERHANG) - (x_rear + off[0]))
        return c

    def scan(xs, zs):
        best = None
        for dz in zs:
            for dx in xs:
                off = (float(dx), 0.0, float(dz))
                v = placement_violations(plat, duct_pts, hb_pts, off, sdf, interior_off)
                v["kolize"] = 0.0
                c = cost(off)
                # kolize jen tam, kde by poloha mohla být nejlepší (přidává porušení, nikdy neubírá)
                if col is not None and (best is None or (round(total(v), 2), c) < best[0]):
                    v["kolize"] = clash(off)
                key = (round(total(v), 2), c)
                if best is None or key < best[0]:
                    best = (key, off, v)
        return best
    xs = np.arange(dx_rng[0], dx_rng[1] + 1e-6, 6.0)
    zs = np.arange(dz_rng[0], dz_rng[1] + 1e-6, 6.0)
    best = scan(np.r_[xs, 0.0], np.r_[zs, 0.0])
    off = best[1]
    xs = np.arange(max(dx_rng[0], off[0] - 6), min(dx_rng[1], off[0] + 6) + 0.01, 1.0)
    zs = np.arange(max(dz_rng[0], off[2] - 6), off[2] + 6.01, 1.0)
    best2 = scan(xs, zs)
    if best2[0] <= best[0]:
        best = best2
    (viol, _), off, v = best
    ok = viol < 0.05
    names = {"interier": "koliduje s interiérem", "predek": "přesah vpředu", "zad": "přesah vzadu",
             "sirka": "přesah do strany", "spodek": "pod podvozkem", "heatbox": "heatbox mimo podvozek",
             "kola": "koliduje s koly / podběhy", "kolize": "protíná podvozek nebo interiér"}
    if ok:
        msg = "Heatbox posunut o x %+.0f mm, z %+.0f mm – soustava splňuje pravidla platformy." % (off[0], off[2])
    else:
        bad = ["%s (%.0f mm)" % (names[k], val) for k, val in v.items() if val >= 0.05]
        msg = ("Soustava se do pravidel nevejde v žádné poloze heatboxu. Nejlepší poloha: x %+.0f mm, z %+.0f mm, "
               "zbývá: %s. Posuňte heatbox ručně (Rozmístění) – kanály jsou k němu zamčené." % (off[0], off[2], ", ".join(bad)))
    if log is not None:
        log(msg)
    return {"offset": [round(off[0], 1), 0.0, round(off[2], 1)], "ok": ok, "violations": v, "msg": msg}
