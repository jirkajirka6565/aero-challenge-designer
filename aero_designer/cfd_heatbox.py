"""Heatbox pro CFD: čistá uzavřená skořepina (vnější krychle, dutina, válcové otvory jen tam,
kam vede kanál). Nepoužité otvory jsou zavřené a dno dutiny je rovné (bez reprezentace drátu).

Plochy se sítí sdílejí body na hranách (stejné dělení hran, kruh otvoru navázaný na válec),
po sloučení bodů vznikne vodotěsné těleso.
"""
import numpy as np

N_EDGE = 16          # dělení hrany stěny
N_RING = 5           # prstence mezi otvorem a obvodem stěny
WALL_DEFAULT = 2.0   # tloušťka stěny, když ji nejde zjistit z geometrie [mm]


def cube_boxes(platform, offset):
    """(vnější lo, hi), (dutina lo, hi) krychle heatboxu v souřadnicích návrhu. Krychle je horní část
    obalového kvádru (pod ní podstavec); tloušťka stěn se zjistí paprsky ze středu mimo otvory."""
    import pyvista as pv
    parts = platform.parts_of("heatbox")
    if not parts:
        return None
    offs = np.cumsum([0] + [len(p.points) for p in parts])
    mesh = pv.PolyData(np.vstack([p.points for p in parts]),
                       np.concatenate([np.column_stack([np.full(len(p.tris), 3), p.tris + offs[i]]).ravel()
                                       for i, p in enumerate(parts)]))
    lo, hi = mesh.points.min(axis=0), mesh.points.max(axis=0)
    size = min(hi[0] - lo[0], hi[1] - lo[1])
    olo = np.array([lo[0], lo[1], max(lo[2], hi[2] - size)])
    ohi = hi.copy()
    c = (olo + ohi) / 2
    ilo, ihi = olo + WALL_DEFAULT, ohi - WALL_DEFAULT
    for ax in range(3):
        for sg in (-1.0, 1.0):
            d = np.zeros(3)
            d[ax] = sg
            side = np.zeros(3)
            side[(ax + 1) % 3] = 0.3 * size          # mimo otvor uprostřed stěny
            o = c + side
            try:
                pts, _ = mesh.ray_trace(o, o + d * size)
            except Exception:  # noqa: BLE001
                pts = np.zeros((0, 3))
            if len(pts):
                t = float(np.min((pts - o) @ d))
                wall = (ohi[ax] - o[ax] if sg > 0 else o[ax] - olo[ax]) - t
                if 0.3 < wall < 0.25 * size:
                    if sg > 0:
                        ihi[ax] = ohi[ax] - wall
                    else:
                        ilo[ax] = olo[ax] + wall
    off = np.asarray(offset, float)
    return (olo + off, ohi + off), (ilo + off, ihi + off)


def used_ports(channels, ports, offset, pose=None):
    """Otvory, do kterých vede kanál (vč. zrcadlených kopií): [(osa, znaménko, střed (3,), r)].
    S pose (otočený heatbox) se konce kanálů převedou do rámce heatboxu a výsledek je v něm (offset = 0)."""
    off = np.asarray(offset, float)
    out = []
    for ch in channels:
        if ch is None:
            continue
        for which in ("a", "b"):
            if ch.end_kind(which) != "port":
                continue
            c, n, r = ch.end(which)
            cs = [(c, n)] + ([ch.mirror_end(which)] if ch.mirror else [])
            if pose is not None:
                cs = [(pose.inv(cc), None) for cc, _nn in cs]
            for cc, nn in cs:
                # zrcadlený konec musí sedět na skutečný otvor (y-symetrický heatbox)
                best = min(ports, key=lambda p: np.linalg.norm(p["c"] + off - cc), default=None)
                if best is None or np.linalg.norm(best["c"] + off - cc) > 1.0:
                    continue
                ax = int(np.argmax(np.abs(best["n"])))
                key = (ax, float(np.sign(best["n"][ax])))
                if not any(u[0] == key[0] and u[1] == key[1] for u in out):
                    out.append((key[0], key[1], best["c"] + off, float(best["r"])))
    return out


def _perimeter(a0, a1, b0, b1, n=N_EDGE):
    t = np.arange(n) / n
    e = [np.column_stack([a0 + (a1 - a0) * t, np.full(n, b0)]),
         np.column_stack([np.full(n, a1), b0 + (b1 - b0) * t]),
         np.column_stack([a1 - (a1 - a0) * t, np.full(n, b1)]),
         np.column_stack([np.full(n, a0), b1 - (b1 - b0) * t])]
    return np.vstack(e)


def _ray_rect(c, th, a0, a1, b0, b1):
    d = np.column_stack([np.cos(th), np.sin(th)])
    with np.errstate(divide="ignore", invalid="ignore"):
        ta = np.where(d[:, 0] > 0, (a1 - c[0]) / d[:, 0], np.where(d[:, 0] < 0, (a0 - c[0]) / d[:, 0], np.inf))
        tb = np.where(d[:, 1] > 0, (b1 - c[1]) / d[:, 1], np.where(d[:, 1] < 0, (b0 - c[1]) / d[:, 1], np.inf))
    return c + d * np.minimum(ta, tb)[:, None]


def _face(ax, coord, lo, hi, hole=None, thetas=None):
    """Stěna kolmá na osu ax v rovině coord (2D obdélník lo..hi v ostatních osách).
    hole = (střed 2D, r): kruhový otvor. thetas: úhly bodů kruhu (navázání na válec otvoru)."""
    o = [a for a in range(3) if a != ax]
    a0, a1, b0, b1 = lo[o[0]], hi[o[0]], lo[o[1]], hi[o[1]]

    def to3(P):
        X = np.zeros((len(P), 3))
        X[:, ax] = coord
        X[:, o[0]] = P[:, 0]
        X[:, o[1]] = P[:, 1]
        return X
    if hole is None:
        g = np.linspace(0, 1, N_EDGE + 1)
        A, B = np.meshgrid(a0 + (a1 - a0) * g, b0 + (b1 - b0) * g, indexing="ij")
        pts = to3(np.column_stack([A.ravel(), B.ravel()]))
        n1 = N_EDGE + 1
        i, j = np.meshgrid(np.arange(N_EDGE), np.arange(N_EDGE), indexing="ij")
        k = (i * n1 + j).ravel()
        tris = np.vstack([np.column_stack([k, k + n1, k + n1 + 1]), np.column_stack([k, k + n1 + 1, k + 1])])
        return pts, tris, None
    c, r = np.asarray(hole[0], float), hole[1]
    if thetas is None:
        P = _perimeter(a0, a1, b0, b1)
        thetas = np.arctan2(P[:, 1] - c[1], P[:, 0] - c[0])
    else:
        P = _ray_rect(c, thetas, a0, a1, b0, b1)
    C = c + r * np.column_stack([np.cos(thetas), np.sin(thetas)])
    m = len(P)
    rings = [C + (P - C) * (j / N_RING) for j in range(N_RING + 1)]
    pts = to3(np.vstack(rings))
    idx = np.arange(m)
    nx = (idx + 1) % m
    tris = []
    for j in range(N_RING):
        a, b = j * m, (j + 1) * m
        tris.append(np.column_stack([a + idx, b + idx, b + nx]))
        tris.append(np.column_stack([a + idx, b + nx, a + nx]))
    return pts, np.vstack(tris), thetas


def shell(outer, inner, holes):
    """Uzavřená skořepina heatboxu jako PolyData. holes: [(osa, znaménko, střed (3,), r)]."""
    import pyvista as pv
    (olo, ohi), (ilo, ihi) = outer, inner
    P, T, n = [], [], 0

    def add(pts, tris):
        nonlocal n
        P.append(pts)
        T.append(tris + n)
        n += len(pts)
    for ax in range(3):
        o = [a for a in range(3) if a != ax]
        for sg in (-1.0, 1.0):
            h = next((x for x in holes if x[0] == ax and x[1] == sg), None)
            oc = ohi[ax] if sg > 0 else olo[ax]
            ic = ihi[ax] if sg > 0 else ilo[ax]
            if h is None:
                add(*_face(ax, oc, olo, ohi)[:2])
                add(*_face(ax, ic, ilo, ihi)[:2])
                continue
            c2 = np.array([h[2][o[0]], h[2][o[1]]])
            r = h[3]
            pts, tris, th = _face(ax, oc, olo, ohi, hole=(c2, r))
            add(pts, tris)
            pts, tris, _ = _face(ax, ic, ilo, ihi, hole=(c2, r), thetas=th)
            add(pts, tris)
            # válcová stěna otvoru mezi vnější a vnitřní rovinou
            m = len(th)
            ring = c2 + r * np.column_stack([np.cos(th), np.sin(th)])
            cyl = []
            for coord in np.linspace(oc, ic, 3):
                X = np.zeros((m, 3))
                X[:, ax] = coord
                X[:, o[0]] = ring[:, 0]
                X[:, o[1]] = ring[:, 1]
                cyl.append(X)
            idx = np.arange(m)
            nx = (idx + 1) % m
            tr = []
            for j in range(len(cyl) - 1):
                a, b = j * m, (j + 1) * m
                tr.append(np.column_stack([a + idx, b + idx, b + nx]))
                tr.append(np.column_stack([a + idx, b + nx, a + nx]))
            add(np.vstack(cyl), np.vstack(tr))
    pts = np.vstack(P)
    tris = np.vstack(T)
    poly = pv.PolyData(pts, np.column_stack([np.full(len(tris), 3), tris]).ravel())
    return poly.clean(tolerance=1e-3)


def build(design, platform):
    """(skořepina heatboxu v návrhu, vnější krychle (lo, hi), dutina (lo, hi), počet použitých otvorů, poloha)
    nebo (None, None, None, 0, None). Krychle a dutina jsou v rámci heatboxu (souřadnice platformy bez posunu
    a otočení) – do návrhu je převede poloha (pose.Pose)."""
    from .channels import heatbox_ports
    pose = design.part_pose("heatbox")
    boxes = cube_boxes(platform, np.zeros(3))
    if boxes is None:
        return None, None, None, 0, None
    holes = used_ports(design.channels, heatbox_ports(platform), np.zeros(3), pose)
    return pose.poly(shell(boxes[0], boxes[1], holes)), boxes[0], boxes[1], len(holes), pose
