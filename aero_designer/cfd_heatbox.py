"""Heatbox pro CFD: čistá uzavřená skořepina (vnější krychle, dutina, válcové otvory jen tam,
kam vede kanál). Nepoužité otvory i otvory pro dráty a šroub jsou zavřené (utěsněné).

Vnitřek heatboxu jde do CFD jako samostatné zóny stěn (inner_parts):
  hotend    – hliníkový blok s topnou patronou a snímačem, stěna s teplotou 60 °C,
  hb_wires  – dráty a trubičky, adiabatická překážka,
  hb_bolt   – šroub M5, adiabatická překážka.
Překážky se ořežou na dutinu (+1 mm do stěny): hlava šroubu pod dnem a konce drátů v otvorech zmizí.
Dutina je v CFD o SEAL menší než skutečná, takže trubičky ležící na stěně a konce drátů těsně před stěnou
stěnu protnou – místo tečného dotyku a mikroskopických mezer (na nich síť selhává) vznikne čistý průnik.

Plochy se sítí sdílejí body na hranách (stejné dělení hran, kruh otvoru navázaný na válec),
po sloučení bodů vznikne vodotěsné těleso.
"""
import numpy as np

N_EDGE = 16          # dělení hrany stěny
SEAL = 0.4           # o kolik je dutina v CFD menší než skutečná (dotyky drátů a šroubu se stěnou) [mm]
CLIP_INTO_WALL = 1.0 # překážky se ořežou na dutinu zvětšenou o tolik (konec uvnitř stěny) [mm]
ZONES = {"hotend": "hotend", "wires": "hb_wires", "bolt": "hb_bolt"}     # role -> jméno zóny v CFD
# Šroub M5 (ISO 4017, celozávitový) je zašroubovaný v bloku a funguje jako žebro: v CFD se rozdělí na část nad a
# pod blokem (BOLT_ZONES), povrch obou má teplotu bloku a vedení tepla ocelí se započítá rovnicí žebra
# (cfd_results.fin_heat). Průřez pro vedení = napěťový průřez závitu (M5: 14,2 mm², 0,723 plného kruhu).
BOLT_ZONES = ("hb_bolt_top", "hb_bolt_bot")
BOLT_THREAD_AREA = 0.723
N_RING = 5           # prstence mezi otvorem a obvodem stěny
WALL_DEFAULT = 2.0   # tloušťka stěny, když ji nejde zjistit z geometrie [mm]


def cube_boxes(platform, offset):
    """(vnější lo, hi), (dutina lo, hi) krychle heatboxu v souřadnicích návrhu. Krychle je horní část
    obalového kvádru (pod ní podstavec); tloušťka stěn se zjistí paprsky ze středu mimo otvory."""
    import pyvista as pv
    parts = [p for p in platform.parts_of("heatbox") if not getattr(p, "inner", False)]   # jen stěny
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
    inner = (boxes[1][0] + SEAL, boxes[1][1] - SEAL)          # utěsněná dutina (viz SEAL)
    body = shell(boxes[0], inner, holes)
    return pose.poly(body), boxes[0], boxes[1], len(holes), pose


def inner_bodies(platform):
    """Vnitřek heatboxu podle role: {role: PolyData} v souřadnicích platformy (bez posunu a otočení)."""
    import pyvista as pv
    out = {}
    for p in platform.parts_of("heatbox"):
        if not getattr(p, "inner", False):
            continue
        m = pv.PolyData(p.points, np.column_stack([np.full(len(p.tris), 3), p.tris]).ravel())
        role = getattr(p, "role", "") or "wires"
        out[role] = out[role].merge(m) if role in out else m
    return out


def inner_parts(design, platform):
    """Zóny vnitřku heatboxu pro CFD v souřadnicích návrhu: [(jméno zóny, PolyData)] – ořezané na dutinu
    (+CLIP_INTO_WALL do stěny), v poloze heatboxu. Prázdný seznam, když model nemá vnitřek."""
    boxes = cube_boxes(platform, np.zeros(3))
    if boxes is None:
        return []
    ilo, ihi = boxes[1]
    lo, hi = ilo - CLIP_INTO_WALL, ihi + CLIP_INTO_WALL
    pose = design.part_pose("heatbox")
    out = []
    bodies = inner_bodies(platform)
    for role, m in bodies.items():
        c = m.clip_box([lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]], invert=False)
        c = c.extract_surface(algorithm="dataset_surface").triangulate().clean()
        if not c.n_cells:
            continue
        if role == "bolt" and "hotend" in bodies:
            for zone, part, _fin in _bolt_split(c, bodies["hotend"], boxes[1], pose):
                out.append((zone, pose.poly(part)))
            continue
        out.append((ZONES.get(role, "hb_" + role), pose.poly(c)))
    order = ["hotend", "hb_wires"] + list(BOLT_ZONES) + ["hb_bolt"]
    out.sort(key=lambda zp: order.index(zp[0]) if zp[0] in order else len(order))
    return out


def _bolt_axis(bolt):
    """Osa šroubu (bod, jednotkový směr) z bodů jeho povrchu (hlavní směr)."""
    P = np.asarray(bolt.points, float)
    c = P.mean(axis=0)
    w, V = np.linalg.eigh(np.cov((P - c).T))
    return c, V[:, -1]


def _bolt_split(bolt_clipped, hotend, cavity, pose):
    """Rozdělí ořezaný povrch šroubu na část nad a pod blokem hotendu (podle polohy podél osy vůči středu bloku).
    Vrací [(zóna, PolyData v souřadnicích platformy, žebro)], žebro = rozměry pro rovnici žebra:
    L (volná délka od plochy bloku po konec v dutině), D, P (obvod), A_c (průřez pro vedení), tip (free = volný
    konec v proudu, insulated = konec ve stěně heatboxu z PLA)."""
    c, ax = _bolt_axis(bolt_clipped)
    H = np.asarray(hotend.points, float)
    Pb = np.asarray(bolt_clipped.points, float)
    rb = np.linalg.norm((Pb - c) - np.outer((Pb - c) @ ax, ax), axis=1)
    # plochy bloku na ose: body hotendu do poloměru šroubu + 1 mm
    th = (H - c) @ ax
    rh = np.linalg.norm((H - c) - np.outer(th, ax), axis=1)
    near = rh < np.median(rb) + 1.0
    if not near.any():
        return [("hb_bolt", bolt_clipped, None)]
    t_lo, t_hi = th[near].min(), th[near].max()
    t_mid = 0.5 * (t_lo + t_hi)
    D = 2.0 * float(np.median(rb[(rb > 1.0)]))
    # kde osa šroubu opouští utěsněnou dutinu (dál je stěna z PLA)
    ilo, ihi = np.asarray(cavity[0], float) + SEAL, np.asarray(cavity[1], float) - SEAL
    tb = (Pb - c) @ ax

    def exit_t(side):
        ts = [(b - c[k]) / ax[k] for k in range(3) if abs(ax[k]) > 1e-9 for b in (ilo[k], ihi[k])]
        ts = [t for t in ts if t * side > 0]
        return min(ts, key=abs) if ts else side * 1e9
    cc = np.asarray(bolt_clipped.cell_centers().points, float)
    tc = (cc - c) @ ax
    out = []
    for side in (-1, 1):
        sel = tc < t_mid if side < 0 else tc >= t_mid
        if not sel.any():
            continue
        part = bolt_clipped.extract_cells(np.nonzero(sel)[0]).extract_surface(algorithm="dataset_surface")
        face = t_lo if side < 0 else t_hi
        end = tb.min() if side < 0 else tb.max()           # konec šroubu (ořezaného 1 mm za stěnou)
        wall = exit_t(side)
        # šroub pokračuje za stěnu dutiny -> konec v PLA (izolovaný), jinak volný konec v proudu
        cut = (end - wall) * side > 0.1
        L = abs((wall if cut else end) - face)
        zc = float(pose.apply(np.asarray(part.points, float).mean(axis=0))[2])
        fin = {"L_mm": round(float(L), 3), "D_mm": round(D, 3), "P_mm": round(float(np.pi * D), 3),
               "A_c_mm2": round(float(BOLT_THREAD_AREA * np.pi * D * D / 4.0), 3),
               "tip": "insulated" if cut else "free", "z": zc}
        out.append((None, part, fin))
    out.sort(key=lambda t: -t[2]["z"])          # vyšší část = nad blokem
    return [(BOLT_ZONES[i], part, fin) for i, (_z, part, fin) in enumerate(out[:2])]


def bolt_fins(design, platform):
    """Rozměry žeber šroubu pro tepelné vyhodnocení: [{zone, L_mm, D_mm, P_mm, A_c_mm2, tip, A_s_mm2}]."""
    boxes = cube_boxes(platform, np.zeros(3))
    bodies = inner_bodies(platform)
    if boxes is None or "bolt" not in bodies or "hotend" not in bodies:
        return []
    ilo, ihi = boxes[1]
    lo, hi = ilo - CLIP_INTO_WALL, ihi + CLIP_INTO_WALL
    c = bodies["bolt"].clip_box([lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]], invert=False)
    c = c.extract_surface(algorithm="dataset_surface").triangulate().clean()
    out = []
    for zone, part, fin in _bolt_split(c, bodies["hotend"], boxes[1], design.part_pose("heatbox")):
        if fin is None:
            continue
        d = {"zone": zone}
        d.update({k: v for k, v in fin.items() if k != "z"})
        # povrch v proudu (bez části v bloku); přesnou plochu zóny dá solver
        d["A_s_mm2"] = round(fin["P_mm"] * fin["L_mm"] + (np.pi * fin["D_mm"] ** 2 / 4 if fin["tip"] == "free" else 0.0), 2)
        out.append(d)
    return out


def fluid_point(design, platform, margin=2.0):
    """Bod tekutiny v dutině heatboxu (pro síťovač): ze sítě kandidátů ten, který je nejdál od hotendu, drátů,
    šroubu i stěn dutiny a neleží v žádném z nich. Souřadnice návrhu, nebo None."""
    import pyvista as pv
    boxes = cube_boxes(platform, np.zeros(3))
    bodies = list(inner_bodies(platform).values())
    if boxes is None:
        return None
    ilo, ihi = boxes[1][0] + SEAL + margin, boxes[1][1] - SEAL - margin
    g = [np.linspace(ilo[k], ihi[k], 9) for k in range(3)]
    C = np.stack(np.meshgrid(*g, indexing="ij"), axis=-1).reshape(-1, 3)
    wall = np.min(np.minimum(C - (boxes[1][0] + SEAL), (boxes[1][1] - SEAL) - C), axis=1)
    if bodies:
        allb = bodies[0].merge(bodies[1:]) if len(bodies) > 1 else bodies[0]
        pts = pv.PolyData(C)
        inside = np.zeros(len(C), bool)
        try:                          # hotend a dráty z bloku jsou uzavřené těleso až spolu – test na sjednocení
            closed = allb.clean()
            import warnings
            with warnings.catch_warnings():     # paprskový test (nový filtr počítá vzdálenost – pomalejší)
                warnings.simplefilter("ignore")
                sel = pts.select_enclosed_points(closed, tolerance=1e-6, check_surface=False)
            inside = np.asarray(sel["SelectedPoints"]).astype(bool)
        except Exception:  # noqa: BLE001
            pass
        dist = np.abs(np.asarray(pts.compute_implicit_distance(allb)["implicit_distance"]))
    else:
        inside, dist = np.zeros(len(C), bool), np.full(len(C), np.inf)
    score = np.where(inside, -1.0, np.minimum(dist, wall))
    k = int(np.argmax(score))
    if score[k] <= 0.5:
        return None
    return design.part_pose("heatbox").apply(C[k])
