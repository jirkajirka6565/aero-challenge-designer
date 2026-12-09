"""Vyříznutí kanálů z karoserie (booleovský rozdíl pro zobrazení a export).

Bez knihovny pro booleovské operace: karoserie se ořízne implicitní funkcí trubek (záporná uvnitř
trubky) a stěny kanálů se oříznou funkcí karoserie (záporná uvnitř karoserie). Obě funkce jsou
spojité, takže řez vede přesně po průsečíku ploch (lineární interpolace na hranách sítě).
"""
import numpy as np

NA = 72                      # úhlové vzorky polárního tvaru průřezu
EDGE_OVERLAP = 0.25          # přesah stěn kanálu přes hranu řezu [mm] (bez škvír mezi plochami)
FAR = 1e3


def _polar(R):
    """Průřezy R (n, m, 2) -> (středy (n,2), poloměry (n, NA)) pro paprsky ze středu."""
    c = R.mean(axis=1)
    ang = np.linspace(-np.pi, np.pi, NA, endpoint=False)
    d = np.stack([np.cos(ang), np.sin(ang)], axis=1)            # (NA,2)
    A = R - c[:, None, :]
    B = np.roll(A, -1, axis=1)
    E = B - A                                                   # hrany (n, m, 2)
    # průsečík paprsku t*d s hranou A + s*E:  t*d - s*E = A
    den = d[None, :, None, 0] * (-E[:, None, :, 1]) - d[None, :, None, 1] * (-E[:, None, :, 0])
    with np.errstate(divide="ignore", invalid="ignore"):
        t = (A[:, None, :, 0] * (-E[:, None, :, 1]) - A[:, None, :, 1] * (-E[:, None, :, 0])) / den
        sv = (d[None, :, None, 0] * A[:, None, :, 1] - d[None, :, None, 1] * A[:, None, :, 0]) / den
    ok = (sv >= -1e-9) & (sv <= 1 + 1e-9) & (t > 0) & np.isfinite(t)
    r = np.where(ok, t, 0.0).max(axis=2)
    return c, r


def _nearest_seg(Q, A, AB, L2, chunk):
    """Index nejbližší úsečky a parametr pro body Q."""
    k_out = np.empty(len(Q), int)
    t_out = np.empty(len(Q))
    d_out = np.empty(len(Q))
    for s0 in range(0, len(Q), chunk):
        q = Q[s0:s0 + chunk]
        AQ = q[:, None, :] - A[None]
        tt = np.clip(np.einsum("ijk,jk->ij", AQ, AB) / L2[None], 0, 1)
        D = AQ - tt[..., None] * AB[None]
        d2 = np.einsum("ijk,ijk->ij", D, D)
        k = np.argmin(d2, axis=1)
        r = np.arange(len(q))
        k_out[s0:s0 + chunk], t_out[s0:s0 + chunk], d_out[s0:s0 + chunk] = k, tt[r, k], d2[r, k]
    return k_out, t_out, np.sqrt(d_out)


def tube_field(g, P):
    """Znaménková „vzdálenost“ bodů P od trubky g (záporná uvnitř)."""
    C, T, U, V, R = g["C"], g["T"], g["U"], g["V"], g["R"]
    out = np.full(len(P), FAR)
    rmax = float(np.abs(R).max()) * 1.5 + 3.0
    lo, hi = C.min(0) - rmax, C.max(0) + rmax
    idx = np.nonzero(((P >= lo) & (P <= hi)).all(axis=1))[0]
    if not len(idx):
        return out
    Q = P[idx]
    A, B = C[:-1], C[1:]
    AB = B - A
    L2 = np.maximum((AB * AB).sum(1), 1e-12)
    # hrubé hledání po úsecích (každý s-tý bod), pak zpřesnění v okolí
    s = 6
    Cc = C[::s]
    if len(Cc) < 2 or not np.allclose(Cc[-1], C[-1]):
        Cc = np.vstack([Cc, C[-1:]])
    ABc = np.diff(Cc, axis=0)
    kc, _, dc = _nearest_seg(Q, Cc[:-1], ABc, np.maximum((ABc * ABc).sum(1), 1e-12), max(256, 1_500_000 // len(Cc)))
    near = dc < rmax
    out[idx[~near]] = dc[~near] - rmax * 0.5 + 1.0
    if not near.any():
        return out
    Q, ids, kc = Q[near], idx[near], kc[near]
    offs = np.arange(-s, 2 * s + 1)
    K = np.clip(kc[:, None] * s + offs[None], 0, len(A) - 1)            # (n, w)
    AQ = Q[:, None, :] - A[K]
    tt = np.clip(np.einsum("ijk,ijk->ij", AQ, AB[K]) / L2[K], 0, 1)
    D = AQ - tt[..., None] * AB[K]
    d2 = np.einsum("ijk,ijk->ij", D, D)
    j = np.argmin(d2, axis=1)
    r = np.arange(len(Q))
    k = K[r, j]
    a = tt[r, j][:, None]
    if "_polar" not in g:
        g["_polar"] = _polar(R)
    cen, rad = g["_polar"]
    Ck = A[k] + a * AB[k]
    Tk = T[k] * (1 - a) + T[k + 1] * a
    Uk = U[k] * (1 - a) + U[k + 1] * a
    Vk = V[k] * (1 - a) + V[k + 1] * a
    X = Q - Ck
    q = np.column_stack([(X * Uk).sum(1), (X * Vk).sum(1)])
    c = cen[k] * (1 - a) + cen[k + 1] * a
    w = q - c
    ang = np.arctan2(w[:, 1], w[:, 0])
    f = (ang + np.pi) / (2 * np.pi) * NA
    i0 = np.floor(f).astype(int) % NA
    i1 = (i0 + 1) % NA
    fr = f - np.floor(f)
    a0 = a[:, 0]
    r0 = rad[k, i0] * (1 - a0) + rad[k + 1, i0] * a0
    r1 = rad[k, i1] * (1 - a0) + rad[k + 1, i1] * a0
    val = np.hypot(w[:, 0], w[:, 1]) - (r0 * (1 - fr) + r1 * fr)
    ax = (X * Tk).sum(1)
    end0 = (k == 0) & (a0 <= 0)
    end1 = (k == len(A) - 1) & (a0 >= 1)
    val = np.where(end0, np.maximum(val, -ax), val)
    val = np.where(end1, np.maximum(val, ax), val)
    out[ids] = val
    return out


def _body_field_slices(design, P, xb):
    from matplotlib.path import Path
    from .rules import _seg_dist
    out = np.full(len(P), FAR)
    eps = 0.05
    xb = np.clip(xb, design.xf + eps, design.xr - eps)       # za čelem/zádí: krajní řez + osová vzdálenost
    xs = np.unique(xb)
    G = design.body_grid(xs)
    for gi, x in enumerate(xs):
        sel = np.where(xb == x)[0]
        ring = G[gi][::2, 1:3]
        q = P[sel][:, 1:3]
        d = _seg_dist(q, ring)
        ins = Path(ring).contains_points(q)
        out[sel] = np.where(ins, -d, d)
    return out


def body_field(design, P, res=1.0):
    """Znaménková vzdálenost bodů P od karoserie (záporná uvnitř) – v řezech x po res mm,
    lineárně interpolovaná mezi sousedními řezy (spojitá i podél x)."""
    if not len(P):
        return np.full(0, FAR)
    x0 = np.floor(P[:, 0] / res) * res
    w = (P[:, 0] - x0) / res
    f0 = _body_field_slices(design, P, x0)
    f1 = _body_field_slices(design, P, x0 + res)
    out = f0 * (1 - w) + f1 * w
    out = np.where(P[:, 0] <= design.xf, np.maximum(out, design.xf - P[:, 0]), out)
    out = np.where(P[:, 0] >= design.xr, np.maximum(out, P[:, 0] - design.xr), out)
    return out


def _tube_surface(g, caps=True):
    import pyvista as pv
    C, U, V, R = g["C"], g["U"], g["V"], g["R"]
    rings = C[:, None, :] + U[:, None, :] * R[:, :, 0:1] + V[:, None, :] * R[:, :, 1:2]
    n, m, _ = rings.shape
    pts = rings.reshape(-1, 3)
    idx = np.arange(m)
    nxt = (idx + 1) % m
    faces = [np.column_stack([np.full(m, 3), i * m + idx, (i + 1) * m + idx, (i + 1) * m + nxt]).ravel()
             for i in range(n - 1)]
    faces += [np.column_stack([np.full(m, 3), i * m + idx, (i + 1) * m + nxt, i * m + nxt]).ravel()
              for i in range(n - 1)]
    extra = []
    for end, on in zip((0, n - 1), g.get("caps", (False, False))):
        if on and caps:
            ci = len(pts) + len(extra)
            extra.append(rings[end].mean(axis=0))
            faces.append(np.column_stack([np.full(m, 3), end * m + idx, end * m + nxt, np.full(m, ci)]).ravel())
    if extra:
        pts = np.vstack([pts, np.array(extra)])
    return pv.PolyData(pts, np.concatenate(faces))


def _bbox_mask(P, geoms, pad=2.0):
    m = np.zeros(len(P), bool)
    for g in geoms:
        rings = g["C"][:, None, :] + g["U"][:, None, :] * g["R"][:, :, 0:1] + g["V"][:, None, :] * g["R"][:, :, 1:2]
        lo, hi = rings.reshape(-1, 3).min(0) - pad, rings.reshape(-1, 3).max(0) + pad
        m |= ((P >= lo) & (P <= hi)).all(axis=1)
    return m


class Cancelled(Exception):
    pass


def _surf(m):
    import pyvista as pv
    if not isinstance(m, pv.PolyData):
        m = m.extract_surface(algorithm="dataset_surface")
    return m


def _clip_refined(mesh, field, keep_positive, band=2.5, nsub=2, check=None):
    """Ořízne trojúhelníkovou síť podle funkce field (nulová hladina). Trojúhelníky v pásu kolem
    průsečíku se nejdřív zjemní, aby hrana řezu byla hladká. Data bodů (normály) se interpolují."""
    import pyvista as pv
    P = np.asarray(mesh.points, float)
    f = field(P)
    tri = mesh.faces.reshape(-1, 4)[:, 1:]
    cf = f[tri]
    sgn = 1.0 if keep_positive else -1.0
    keep_all = (sgn * cf > band).all(axis=1)
    drop_all = (sgn * cf < -band).all(axis=1)
    ref = ~(keep_all | drop_all)
    parts = []
    if keep_all.any():
        parts.append(_surf(mesh.extract_cells(np.nonzero(keep_all)[0])))
    if ref.any():
        if check:
            check()
        sub = _surf(mesh.extract_cells(np.nonzero(ref)[0])).subdivide(nsub, subfilter="linear")
        if check:
            check()
        sub["_f"] = field(np.asarray(sub.points, float))
        clipped = _surf(sub.clip_scalar(scalars="_f", value=0.0, invert=not keep_positive))
        if clipped.n_cells:
            parts.append(clipped)
    if not parts:
        return pv.PolyData()
    out = parts[0] if len(parts) == 1 else parts[0].merge(parts[1:])
    for k in list(out.point_data.keys()):
        if k != "Normals":
            del out.point_data[k]
    for k in list(out.cell_data.keys()):
        del out.cell_data[k]
    if "Normals" in out.point_data:
        n = np.asarray(out.point_data["Normals"], float)
        out.point_data["Normals"] = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
        out.GetPointData().SetActiveNormals("Normals")
    return out


# ---------------------------------------------------------------- NACA (zapuštěné sání)
_NACA_DROP = 0.4      # o kolik se povrch může od tečné roviny v hrdle vzdálit na délku rampy (poměr)
NACA_X = np.linspace(0.0, 1.0, 11)
NACA_Y = np.array([0.083, 0.157, 0.236, 0.312, 0.389, 0.466, 0.556, 0.680, 0.810, 0.937, 1.0])


def naca_half(xi):
    """Poměrná pološířka standardního NACA půdorysu (0 = špička rampy, 1 = hrdlo)."""
    return np.interp(np.clip(xi, 0, 1), NACA_X, NACA_Y)


def naca_outline(nc, n=24):
    """Obrys rampy v tečné rovině (body ve světových souřadnicích): levý okraj, hrdlo, pravý okraj."""
    xi = np.linspace(0, 1, n)
    X = -nc["L"] + xi * nc["L"]
    hw = nc["W"] / 2 * naca_half(xi)
    left = nc["A"] + np.outer(X, nc["s"]) + np.outer(hw, nc["u"])
    right = nc["A"] + np.outer(X, nc["s"]) - np.outer(hw, nc["u"])
    return np.vstack([left, right[::-1]])


def naca_field(design, nc, P):
    """Implicitní těleso rampy: záporné uvnitř (pod povrchem nad podlahou rampy, uvnitř půdorysu)."""
    out = np.full(len(P), FAR)
    A, n, sd, u, W, H, L = nc["A"], nc["n"], nc["s"], nc["u"], nc["W"], nc["H"], nc["L"]
    Q = P - A
    X, Y, Z = Q @ sd, Q @ u, Q @ n
    # zakřivená karoserie se od tečné roviny v hrdle vzdaluje (dopředu se auto zužuje) – rozsah do hloubky
    # podle délky rampy; o tom, co se vyřízne, rozhoduje skutečná hloubka pod povrchem (dep)
    m = (X > -L - 3) & (X < 3) & (np.abs(Y) < W / 2 + 3) & (Z > -H - 6 - _NACA_DROP * L) & (Z < 25)
    if not m.any():
        return out
    xi = (X[m] + L) / L
    hw = W / 2 * naca_half(xi)
    dep = -body_field(design, P[m])
    # rampa končí přesně v rovině hrdla – dál drží obruba nad ústím (čelní stěnu dodá naca_surface)
    g = np.maximum.reduce([-(X[m] + L), X[m] - 0.05, np.abs(Y[m]) - hw, dep - H * np.clip(xi, 0, 1)])
    out[m] = g
    return out


def naca_surface(design, nc, nx=40, ny=15, rows=5, hole=None):
    """Podlaha, boční stěny a čelní stěna rampy jako síť (povrch se hledá půlením podél normály).
    Čelní stěna v rovině hrdla uzavírá prostor mezi podlahou a povrchem (spodek obruby nad ústím);
    hole(W): pole kanálu (záporné uvnitř) – v čelní stěně se jím vyřízne ústí."""
    import pyvista as pv
    A, n, sd, u, W, H, L = nc["A"], nc["n"], nc["s"], nc["u"], nc["W"], nc["H"], nc["L"]
    xi = np.linspace(0, 1, nx)
    eta = np.linspace(-1, 1, ny)
    hw = W / 2 * naca_half(xi)
    Q = A + (-L + xi * L)[:, None, None] * sd + (eta[None, :, None] * hw[:, None, None]) * u
    Q = Q.reshape(-1, 3)
    lo = np.full(len(Q), -(H + 14.0 + _NACA_DROP * L))
    hi = np.full(len(Q), 14.0)
    for _ in range(14):
        mid = (lo + hi) / 2
        f = body_field(design, Q + mid[:, None] * n)
        inside = f < 0
        lo = np.where(inside, mid, lo)
        hi = np.where(inside, hi, mid)
    S = (Q + ((lo + hi) / 2)[:, None] * n).reshape(nx, ny, 3)
    F = S - (H * xi)[:, None, None] * n
    pts, faces = [], []

    def grid(G):
        a, b = G.shape[:2]
        base = sum(len(p) for p in pts)
        pts.append(G.reshape(-1, 3))
        i, j = np.meshgrid(np.arange(a - 1), np.arange(b - 1), indexing="ij")
        q0 = base + i * b + j
        q = np.stack([q0, q0 + b, q0 + b + 1, q0 + 1], axis=-1).reshape(-1, 4)
        faces.append(np.column_stack([np.full(len(q), 3), q[:, 0], q[:, 1], q[:, 2]]).ravel())
        faces.append(np.column_stack([np.full(len(q), 3), q[:, 0], q[:, 2], q[:, 3]]).ravel())
    grid(F)
    for e in (0, ny - 1):
        k = np.linspace(0, 1, rows)
        grid(F[:, e][:, None, :] * (1 - k)[None, :, None] + S[:, e][:, None, :] * k[None, :, None])
    m = pv.PolyData(np.vstack(pts), np.concatenate(faces)).clean()
    # čelní stěna: od podlahy k povrchu (o kousek nad, ať zakryje hranu řezu karoserie), s otvorem kanálu
    k = np.linspace(0, 1, 18)[None, :, None]
    top = S[-1] + n * EDGE_OVERLAP
    E = F[-1][:, None, :] * (1 - k) + top[:, None, :] * k
    pts, faces = [], []
    grid(E)
    wall = pv.PolyData(np.vstack(pts), np.concatenate(faces)).clean().triangulate()
    if hole is not None:
        wall = _clip_refined(wall, hole, keep_positive=True, band=1.5, nsub=2)
    if wall.n_cells:
        for k_ in list(wall.point_data.keys()):
            del wall.point_data[k_]
        m = m.merge(wall)
    return m.compute_normals(point_normals=True, cell_normals=False, split_vertices=False,
                             auto_orient_normals=False, consistent_normals=False)


# ---------------------------------------------------------------- sací hrdlo se stěnou
def _ring_world(g, idx, R):
    return g["C"][idx, None, :] + g["U"][idx, None, :] * R[..., 0:1] + g["V"][idx, None, :] * R[..., 1:2]


def _offset(R, t):
    """Průřezy R (n, m, 2) posunuté ven o t (rovnoběžná křivka)."""
    tang = np.roll(R, -1, axis=1) - np.roll(R, 1, axis=1)
    nr = np.stack([tang[..., 1], -tang[..., 0]], axis=-1)
    nr /= np.maximum(np.linalg.norm(nr, axis=-1, keepdims=True), 1e-9)
    x, y = R[..., 0], R[..., 1]
    area = 0.5 * ((x * np.roll(y, -1, axis=1)).sum(1) - (y * np.roll(x, -1, axis=1)).sum(1))
    nr *= np.where(area < 0, -1.0, 1.0)[:, None, None]
    return R + nr * t


def _strip(rings, closed_u=True):
    import pyvista as pv
    n, m, _ = rings.shape
    idx = np.arange(m)
    nxt = (idx + 1) % m
    f = []
    for i in range(n - 1):
        a, c = i * m, (i + 1) * m
        f.append(np.column_stack([np.full(m, 3), a + idx, c + idx, c + nxt]).ravel())
        f.append(np.column_stack([np.full(m, 3), a + idx, c + nxt, a + nxt]).ravel())
    return pv.PolyData(rings.reshape(-1, 3), np.concatenate(f))


def scoop_shell(g, which, t):
    """Vnější stěna hrdla a obruba v ústí (ještě neořezané karoserií)."""
    n = len(g["C"])
    im = n // 2
    idx = np.arange(0, im + 1) if which == "a" else np.arange(im, n)
    R = g["R"][idx]
    outer = _ring_world(g, idx, _offset(R, t))
    inner = _ring_world(g, idx, R)
    e = 0 if which == "a" else -1
    lip = np.stack([inner[e], outer[e]]) if which == "a" else np.stack([outer[e], inner[e]])
    m = _strip(outer).merge(_strip(lip))
    return m.compute_normals(point_normals=True, cell_normals=False, split_vertices=False,
                             auto_orient_normals=False, consistent_normals=False)


def cut(design, body, channels, cancel=None):
    """body: trojúhelníková síť karoserie. Vrací (karoserie s otvory, {index kanálu: stěny}) nebo None.
    cancel(): vrací True, pokud se má výpočet přerušit (novější úprava)."""
    def check():
        if cancel is not None and cancel():
            raise Cancelled()
    groups = [(ci, ch.geoms()) for ci, ch in enumerate(channels) if ch is not None]
    if not groups:
        return None
    allg = [g for _, gs in groups for g in gs]

    def tubes(Q):
        f = np.full(len(Q), FAR)
        near = _bbox_mask(Q, allg)
        if near.any():
            fq = np.full(near.sum(), FAR)
            for g in allg:
                fq = np.minimum(fq, tube_field(g, Q[near]))
            f[near] = fq
        for g in allg:
            if g.get("naca") is not None:
                f = np.minimum(f, naca_field(design, g["naca"], Q))
        return f
    check()
    if "Normals" not in body.point_data:
        body = body.compute_normals(point_normals=True, cell_normals=False, split_vertices=True, feature_angle=80,
                                    auto_orient_normals=False, consistent_normals=False)
    body_cut = _clip_refined(body, tubes, keep_positive=True, check=check)
    walls = {}
    extra_body = []
    for ci, gs in groups:
        parts = []
        for g in gs:
            check()
            surf = _tube_surface(g).triangulate().compute_normals(
                point_normals=True, cell_normals=False, split_vertices=False, auto_orient_normals=False,
                consistent_normals=False)
            others = [g2 for g2 in allg if g2 is not g]

            def field(W, others=others, g=g):
                fw = body_field(design, W)
                for w_, (t_, cm, tm) in (g.get("scoop") or {}).items():
                    zone = ((W - cm) @ tm < 0) if w_ == "a" else ((W - cm) @ tm >= 0)
                    fw = np.where(zone, np.minimum(fw, -1.0), fw)     # vnitřek hrdla i nad karoserií
                for g2 in others:
                    m = _bbox_mask(W, [g2])
                    if m.any():
                        fw[m] = np.maximum(fw[m], -tube_field(g2, W[m]))
                return fw
            # stěna o kousek přesahuje povrch karoserie – zakryje mezeru mezi oběma hranami řezu
            w = _clip_refined(surf, lambda W, f=field: f(W) - EDGE_OVERLAP, keep_positive=False, band=1.5,
                              nsub=1, check=check)
            if w.n_cells:
                parts.append(w)
            # vnější stěna hrdla a obruba patří ke karoserii (sjednocení, ne výřez)
            for w_, (t_, cm, tm) in (g.get("scoop") or {}).items():
                check()
                shell = scoop_shell(g, w_, t_)

                def sfield(W, others=others):
                    f2 = body_field(design, W)
                    for g2 in others:
                        m = _bbox_mask(W, [g2])
                        if m.any():
                            f2[m] = np.minimum(f2[m], tube_field(g2, W[m]))
                    return f2
                sh = _clip_refined(shell, lambda W, f=sfield: f(W) + EDGE_OVERLAP, keep_positive=True, band=1.5,
                                   nsub=1, check=check)
                if sh.n_cells:
                    extra_body.append(sh)
            if g.get("naca") is not None:
                check()
                extra_body.append(naca_surface(design, g["naca"], hole=lambda W, g=g: tube_field(g, W)))
        if parts:
            walls[ci] = parts[0] if len(parts) == 1 else parts[0].merge(parts[1:])
    if extra_body:
        # normály všech dílů ve stejném typu – jinak VTK při spojení pole normál zahodí a zobrazení si je
        # dopočítá samo (tmavé čáry na švech sítě karoserie)
        for m in [body_cut] + extra_body:
            if "Normals" in m.point_data:
                m.point_data["Normals"] = np.asarray(m.point_data["Normals"], float)
        body_cut = body_cut.merge(extra_body)
        if "Normals" in body_cut.point_data:
            body_cut.GetPointData().SetActiveNormals("Normals")
    return body_cut, walls
