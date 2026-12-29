"""Vyříznutí kanálů z karoserie (booleovský rozdíl pro zobrazení a export).

Bez knihovny pro booleovské operace: karoserie se ořízne implicitní funkcí trubek (záporná uvnitř
trubky) a stěny kanálů se oříznou funkcí karoserie (záporná uvnitř karoserie).

Zobrazení (cut): rychlá přibližná pole (polární tvar průřezu, řezy karoserie po 1 mm), stěny o EDGE_OVERLAP
přesahují hranu řezu – v obraze bez škvír, ale síť není uzavřená.
Export STL (closed_body): přesná znaménková vzdálenost od skutečných sítí (VTK), karoserie u řezu zjemněná
bez T-spojů, průsečík na hranách hledaný regula falsi, bez přesahů; okraje dílů se potom sešijí (stitch) a
zbylé drobné díry v uzlech švů zacelí – výsledek je uzavřená, jednotně orientovaná síť.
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
    G = design.slice_grid(xs)
    step = 1 if design.creases else 2                        # s ostrými hranami všechny body, ať roh zůstane rohem
    for gi, x in enumerate(xs):
        sel = np.where(xb == x)[0]
        ring = G[gi][::step, 1:3]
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
            # orientace souhlasná se stěnou (koncová záslepka obráceně než počáteční) – uzavřená trubka
            # pak má jednotnou orientaci (znaménková vzdálenost v exportu)
            a_, b_ = (idx, nxt) if end == 0 else (nxt, idx)
            faces.append(np.column_stack([np.full(m, 3), end * m + a_, end * m + b_, np.full(m, ci)]).ravel())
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
        sub = _surf(mesh.extract_cells(np.nonzero(ref)[0]))
        if nsub > 0:              # bez zjemnění (export) navazuje pás na okolní síť bez T-spojů
            sub = sub.subdivide(nsub, subfilter="linear")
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


def _clip_exact(mesh, field, keep_positive, iters=8):
    """Ořez trojúhelníkové sítě podle nulové hladiny field (bez dat bodů, pro export): průsečík na každé
    přecházející hraně se hledá půlením (ne lineárním odhadem), takže leží přesně na ploše, kterou field
    popisuje – i u ostrých hran, kde vzdálenost není lineární. Hrany sdílí sousední trojúhelníky (bez T-spojů)."""
    import pyvista as pv
    m = _surf(mesh).triangulate()
    if not m.n_cells:
        return pv.PolyData()
    P = np.asarray(m.points, float)
    F = m.faces.reshape(-1, 4)[:, 1:]
    f = field(P)
    keep = (f > 0) if keep_positive else (f < 0)
    k = keep[F]
    nk = k.sum(1)
    full = F[nk == 3]
    mix = F[(nk == 1) | (nk == 2)]
    if not len(mix):
        return pv.PolyData(P, np.column_stack([np.full(len(full), 3), full]).ravel()) if len(full) else pv.PolyData()
    # přecházející hrany (jednou za hranu, od drženého bodu k vyhozenému)
    e = np.concatenate([mix[:, [0, 1]], mix[:, [1, 2]], mix[:, [2, 0]]])
    e = e[keep[e[:, 0]] != keep[e[:, 1]]]
    e = np.where(keep[e[:, 0]][:, None], e, e[:, ::-1])
    e = np.unique(e, axis=0)
    A, B = P[e[:, 0]], P[e[:, 1]]
    # regula falsi (Illinois) v intervalu hrany: f(lo) na straně drženého bodu, f(hi) na druhé – průsečík
    # zůstává uzavřený v intervalu, u hladké vzdálenosti konverguje za pár kroků, u zlomu (ostrá hrana) jistě
    lo, hi = np.zeros(len(e)), np.ones(len(e))
    flo, fhi = f[e[:, 0]].astype(float), f[e[:, 1]].astype(float)
    side = np.zeros(len(e), int)
    for _ in range(iters):
        den = flo - fhi
        t = np.where(np.abs(den) > 1e-15, flo / np.where(den == 0, 1.0, den), 0.5)
        t = lo + (hi - lo) * np.clip(t, 0.02, 0.98)
        ft = field(A + (B - A) * t[:, None])
        ins = (ft > 0) if keep_positive else (ft < 0)
        # Illinois: když se dvakrát po sobě mění stejný konec, polovina hodnoty druhého konce
        fhi = np.where(ins & (side == 1), fhi / 2, fhi)
        flo = np.where(~ins & (side == -1), flo / 2, flo)
        lo, flo = np.where(ins, t, lo), np.where(ins, ft, flo)
        hi, fhi = np.where(ins, hi, t), np.where(ins, fhi, ft)
        side = np.where(ins, 1, -1)
        if (np.abs(hi - lo) * np.linalg.norm(B - A, axis=1)).max() < 1e-4:
            break
    den = flo - fhi
    t = lo + (hi - lo) * np.clip(np.where(np.abs(den) > 1e-15, flo / np.where(den == 0, 1.0, den), 0.5), 0, 1)
    Q = A + (B - A) * t[:, None]
    n0 = len(P)
    key = {(int(a), int(b)): n0 + i for i, (a, b) in enumerate(e)}
    out = [full] if len(full) else []
    tris = []
    for t in mix:
        kk = keep[t]
        r = int(np.argmax(kk != (kk.sum() == 2)))      # osamělý vrchol (jediný držený / jediný vyhozený)
        a, b, c = int(t[r]), int(t[(r + 1) % 3]), int(t[(r + 2) % 3])
        if kk.sum() == 1:                              # držený jen a
            tris.append((a, key[(a, b)], key[(a, c)]))
        else:                                          # vyhozený jen a: čtyřúhelník b, c, (c,a), (b,a)
            ab, ac = key[(b, a)], key[(c, a)]
            tris.append((b, c, ac))
            tris.append((b, ac, ab))
    out.append(np.array(tris, np.int64))
    Fo = np.vstack(out)
    return pv.PolyData(np.vstack([P, Q]), np.column_stack([np.full(len(Fo), 3), Fo]).ravel())


def _split_tris(F, mid):
    """Rozdělí trojúhelníky podle bodů ve středech hran (mid[t, k] = bod na hraně F[t,k]–F[t,k+1], jinak -1);
    zachová orientaci."""
    ns = (mid >= 0).sum(1)
    out = [F[ns == 0]]
    s3 = ns == 3
    if s3.any():
        v0, v1, v2 = F[s3].T
        m0, m1, m2 = mid[s3].T
        out += [np.column_stack(t) for t in ((v0, m0, m2), (m0, v1, m1), (m2, m1, v2), (m0, m1, m2))]
    for k in range(3):
        s1 = (ns == 1) & (mid[:, k] >= 0)
        if s1.any():
            v0, v1, v2, m = F[s1, k], F[s1, (k + 1) % 3], F[s1, (k + 2) % 3], mid[s1, k]
            out += [np.column_stack((v0, m, v2)), np.column_stack((m, v1, v2))]
        s2 = (ns == 2) & (mid[:, k] < 0)          # nerozdělená hrana k
        if s2.any():
            v0, v1, v2 = F[s2, (k + 1) % 3], F[s2, (k + 2) % 3], F[s2, k]
            m0, m1 = mid[s2, (k + 1) % 3], mid[s2, (k + 2) % 3]
            out += [np.column_stack(t) for t in ((m0, v1, m1), (v0, m0, m1), (v0, m1, v2))]
    return np.vstack(out)


def _refine_band(mesh, field, h=0.8, band=2.0, rounds=5, check=None):
    """Zjemní síť u nulové hladiny field: hrany trojúhelníků v pásu (|f| < band nebo změna znaménka) delší než
    h se rozpůlí. Rozdělí se každý trojúhelník s rozpůlenou hranou (i soused mimo pás), takže síť zůstane
    navazující (bez T-spojů) – hrana řezu pak sleduje skutečný průsečík i na velkých trojúhelnících."""
    import pyvista as pv
    m = _surf(mesh).triangulate()
    P = np.asarray(m.points, float)
    F = m.faces.reshape(-1, 4)[:, 1:].astype(np.int64)
    f = field(P)
    for _ in range(rounds):
        if check:
            check()
        fv = f[F]
        inb = (np.abs(fv) < band).any(1) | ((fv > 0).any(1) & (fv < 0).any(1))
        if not inb.any():
            break
        N = len(P)
        Eu = np.sort(np.stack([F, np.roll(F, -1, axis=1)], axis=2), axis=2).reshape(-1, 2)
        key = Eu[:, 0] * N + Eu[:, 1]
        L = np.linalg.norm(P[Eu[:, 0]] - P[Eu[:, 1]], axis=1)
        split = (L > h) & np.repeat(inb, 3)
        if not split.any():
            break
        sk = np.unique(key[split])
        a, b = sk // N, sk % N
        newp = (P[a] + P[b]) / 2
        pos = np.minimum(np.searchsorted(sk, key), len(sk) - 1)
        mid = np.where(sk[pos] == key, N + pos, -1).reshape(-1, 3)
        P = np.vstack([P, newp])
        f = np.concatenate([f, field(newp)])
        F = _split_tris(F, mid)
    return pv.PolyData(P, np.column_stack([np.full(len(F), 3), F]).ravel())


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


def naca_field(design, nc, P, throat=0.05):
    """Implicitní těleso rampy: záporné uvnitř (pod povrchem nad podlahou rampy, uvnitř půdorysu).
    throat: o kolik rampa přesahuje rovinu hrdla [mm] (pro zobrazení, ať nevznikne škvíra; export 0)."""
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
    g = np.maximum.reduce([-(X[m] + L), X[m] - throat, np.abs(Y[m]) - hw, dep - H * np.clip(xi, 0, 1)])
    out[m] = g
    return out


def naca_surface(design, nc, nx=40, ny=15, rows=5, hole=None, overlap=EDGE_OVERLAP, nsub=2):
    """Podlaha, boční stěny a čelní stěna rampy jako síť (povrch se hledá půlením podél normály).
    Čelní stěna v rovině hrdla uzavírá prostor mezi podlahou a povrchem (spodek obruby nad ústím);
    hole(W): pole kanálu (záporné uvnitř) – v čelní stěně se jím vyřízne ústí.
    Export (overlap=0, rows=18, nsub=0): čelní stěna končí přesně na povrchu a boční stěny mají stejné
    dělení jako její kraje – díly na sebe navazují bod na bod."""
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
    top = S[-1] + n * overlap
    E = F[-1][:, None, :] * (1 - k) + top[:, None, :] * k
    pts, faces = [], []
    grid(E)
    wall = pv.PolyData(np.vstack(pts), np.concatenate(faces)).clean().triangulate()
    if hole is not None:
        wall = _clip_refined(wall, hole, keep_positive=True, band=1.5, nsub=nsub)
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


NECK_DEEP = 0.5      # jak hluboko pod povrchem [mm] musí být vnější stěna hrdla, aby hrdlo mohlo skončit


def with_neck(design, g):
    """Kanál, jehož hrdlo sahá tak daleko, dokud z karoserie vyčnívá: nejmíň do půlky délky, u plochého kanálu pod
    klesající střechou i dál ("reach": poslední průřez hrdla). Jinak by v karoserii zbyla škvíra za koncem stěny."""
    if not g.get("scoop"):
        return g
    n, scoop, reach = len(g["C"]), {}, {}
    for w, (t, _c, _t) in g["scoop"].items():
        def deep(idx, t=t):
            W = _ring_world(g, idx, _offset(g["R"][idx], t))
            return body_field(design, W.reshape(-1, 3)).reshape(W.shape[:2]).max(axis=1) < -NECK_DEEP
        im = n // 2
        if not deep(np.array([im]))[0]:
            ok = np.nonzero(deep(np.arange(n)))[0]
            if len(g["scoop"]) == 1:                         # od ústí dál; když se neschová nikde, až na konec
                ok = ok[ok > im] if w == "a" else ok[ok < im]
                im = (n - 1 if w == "a" else 0) if not len(ok) else int(ok[0] if w == "a" else ok[-1])
            elif len(ok):
                im = int(ok[np.argmin(np.abs(ok - im))])
        reach[w], scoop[w] = im, (t, g["C"][im].copy(), g["T"][im].copy())
    return dict(g, scoop=scoop, reach=reach)


def _half(g, which):
    """Indexy průřezů té části kanálu, která patří hrdlu na konci which (viz with_neck)."""
    n = len(g["C"])
    im = g.get("reach", {}).get(which, n // 2)
    return np.arange(0, im + 1) if which == "a" else np.arange(im, n)


def _neck(g, which, t):
    """Hrdlo i s vnitřkem jako těleso: kanál zvětšený o tloušťku stěny t."""
    idx = _half(g, which)
    return dict({k: g[k][idx] for k in ("C", "T", "U", "V")}, R=_offset(g["R"][idx], t), caps=(True, True))


def _twins(groups):
    """{id trubky: (id jejího zrcadla, na které straně osy auta leží)} pro kanály, jejichž zrcadlo je přesné (blízko
    heatboxu mimo osu není) a jen se jich dotýká (Channel.divider)."""
    out = {}
    for _ci, gs in groups:
        if len(gs) == 2 and gs[0].get("divider") and np.allclose(gs[0]["C"][:, 1], -gs[1]["C"][:, 1], atol=1e-9):
            side = -1.0 if np.median(gs[0]["C"][:, 1]) < 0 else 1.0
            out[id(gs[0])], out[id(gs[1])] = (id(gs[1]), side), (id(gs[0]), -side)
    return out


def _mouth(g, which, rows=8):
    """Plocha ústí hrdla (koncový průřez kanálu)."""
    e = 0 if which == "a" else -1
    return _disc(_ring_world(g, np.array([e]), g["R"][[e]])[0], rows)


def _disc(ring, rows=8):
    """Rovinná plocha uvnitř prstence bodů."""
    c = ring.mean(axis=0)
    return _strip(c + (ring - c) * np.linspace(0.0, 1.0, rows)[:, None, None])


def scoop_shell(g, which, t):
    """Vnější stěna hrdla a obruba v ústí (ještě neořezané karoserií)."""
    idx = _half(g, which)
    R = g["R"][idx]
    outer = _ring_world(g, idx, _offset(R, t))
    inner = _ring_world(g, idx, R)
    e = 0 if which == "a" else -1
    lip = np.stack([inner[e], outer[e]]) if which == "a" else np.stack([outer[e], inner[e]])
    return _smooth(_strip(outer).merge(_strip(lip)))


def _smooth(m):
    return m.compute_normals(point_normals=True, cell_normals=False, split_vertices=False,
                             auto_orient_normals=False, consistent_normals=False)


class _Sdf:
    """Znaménková vzdálenost od uzavřené trojúhelníkové sítě (záporná uvnitř) – přesná, VTK s lokátorem.
    Mimo obal sítě (+pad) vrací FAR (venku)."""

    def __init__(self, mesh, pad=2.0):
        import pyvista as pv
        import vtk
        m = _surf(mesh).triangulate().clean()
        F = m.faces.reshape(-1, 4)[:, 1:]
        P = np.asarray(m.points, float)
        vol = np.einsum("ij,ij->i", P[F[:, 0]], np.cross(P[F[:, 1]], P[F[:, 2]])).sum() / 6.0
        if vol < 0:                       # normály dovnitř – otočit, jinak by znaménko vyšlo obráceně
            m = pv.PolyData(P, np.column_stack([np.full(len(F), 3), F[:, ::-1]]).ravel())
        self.lo, self.hi = P.min(0) - pad, P.max(0) + pad
        self.imp = vtk.vtkImplicitPolyDataDistance()
        self.imp.SetInput(m)

    def __call__(self, Q):
        import vtk
        from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
        out = np.full(len(Q), FAR)
        m = ((Q >= self.lo) & (Q <= self.hi)).all(axis=1)
        if m.any():
            res = vtk.vtkDoubleArray()
            self.imp.FunctionValue(numpy_to_vtk(np.ascontiguousarray(Q[m], float), deep=True), res)
            out[m] = vtk_to_numpy(res)
        return out


def _densify(R, step=0.6):
    """Průřezy R (n, m, 2) s vloženými body na hranách (stejně u všech průřezů), hrany nejvýš ~step mm."""
    E = np.roll(R, -1, axis=1) - R
    k = np.maximum(np.ceil(np.linalg.norm(E, axis=2).max(axis=0) / step).astype(int), 1)    # (m,)
    if (k == 1).all():
        return R
    fr = np.concatenate([np.arange(kk) / kk for kk in k])
    src = np.repeat(np.arange(R.shape[1]), k)
    return R[:, src] + E[:, src] * fr[None, :, None]


TIE = 0.02    # export: stěna pozdější trubky končí o kousek před dřívější (splývající stěny drží jen jedna)


def _cowl_parts(cowl, part, clip, bf, tf, others, mates, ov, closed, check=None):
    """Díly vyhlazeného hrdla: oblá obruba ústí jednoho kanálu a u prvního z dvojice i hřbet se zadní stěnou (Cowl).
    others = ostatní trubky, mates = které z nich patří ke stejnému hřbetu."""
    import pyvista as pv

    def free(W):
        """Vzdálenost od cizích kanálů (záporná uvnitř)."""
        f = np.full(len(W), FAR)
        for g, mate in zip(others, mates):
            m = np.zeros(len(W), bool) if mate else _bbox_mask(W, [g])
            if m.any():
                f[m] = np.minimum(f[m], tf(g, W[m]))
        return f

    def trim(m, *fields):
        """Ořez jedním polem po druhém, aby rohy, kde se hrany řezu potkají, zůstaly přesné."""
        for flat, f in fields:                        # (rovina, pole); řez rovinou je přesný i bez zjemnění
            if closed and m.n_cells and not flat:
                m = _refine_band(m, f, h=0.6, check=check)
            m = clip(m, f, True, band=1.5, nsub=0 if closed else 1).triangulate() if m.n_cells else m
        return m
    out = []
    lip = _smooth(_strip(part["lip"]))
    if np.asarray(lip.point_data["Normals"])[:, 0].mean() > 0:                      # obruba míří proti proudu
        lip = _smooth(_strip(part["lip"][:, ::-1]))
    half = [(True, lambda W: part["side"] * W[:, 1])] if len(cowl.members) == 2 else []
    out.append(trim(lip, *half, (False, free)))
    if part is cowl.members[0]:
        back = _smooth(_strip(cowl.rings[:, ::-1]))
        out.append(trim(back, *([(True, lambda W: -cowl.beyond(W))] if cowl.whole else []),
                        (False, lambda W: bf(W) + ov), (False, free)))
        if cowl.whole:                                                              # zadní stěna hřbetu v rovině zádě
            P, F = cowl.sheet()
            m = _smooth(pv.PolyData(P, np.column_stack([np.full(len(F), 3), F]).ravel()))
            ahead = np.array([0.05, 0.0, 0.0])                # v samotné rovině by vzdálenost od karoserie byla nula
            out.append(trim(m, (False, lambda W: -cowl.inside(W)), (False, lambda W: bf(W - ahead) + ov),
                            (False, free)))
    return [m for m in out if m.n_cells]


def _build(design, body, channels, cancel=None, closed=False):
    """Díly řezu: (karoserie s otvory, [(index kanálu, stěna jedné trubky)], [díly přidané ke karoserii]) nebo None.

    closed=False (zobrazení): stěny kanálů o EDGE_OVERLAP přesahují hranu řezu a pás kolem ní je zjemněný – bez
    škvír v obraze. closed=True (export STL): řeže se přesnou vzdáleností od skutečných sítí (karoserie, trubky
    se zhuštěnými průřezy) místo přibližných polí, bez přesahů a bez zjemnění (bez T-spojů); trubky mají
    záslepky (kromě ústí sacího hrdla), vnější stěna hrdla vyřízne karoserii (sjednocení), rampa NACA ořízne
    stěny kanálů a kanály rampu. Díly na sebe navazují a stitch() je sešije do uzavřené sítě."""
    def check():
        if cancel is not None and cancel():
            raise Cancelled()
    groups = [(ci, [with_neck(design, g) for g in ch.geoms()]) for ci, ch in enumerate(channels) if ch is not None]
    if not groups:
        return None
    ov = 0.0 if closed else EDGE_OVERLAP
    throat = 0.0 if closed else 0.05
    nsub_body, nsub_wall = (0, 0) if closed else (2, 1)
    if closed:
        groups = [(ci, [dict({k: v for k, v in g.items() if k != "_polar"}, R=_densify(g["R"])) for g in gs])
                  for ci, gs in groups]
    allg = [g for _, gs in groups for g in gs]
    order = {id(g): i for i, g in enumerate(allg)}
    # vyhlazená sací hrdla (cowl): místo rovné obruby a stěny hrdla mají oblou obrubu a hřbet až na konec zádě
    keys = {(ci, gi): id(g) for ci, gs in groups for gi, g in enumerate(gs)}
    cowls = {keys[m["key"]]: (c, m) for c in design.cowls for m in c.members if m["key"] in keys}
    nacas = [g["naca"] for g in allg if g.get("naca") is not None]
    necks = [(id(g), w_, _neck(g, w_, t_)) for g in allg for w_, (t_, _c, _t) in (g.get("scoop") or {}).items()]
    twins = _twins(groups)
    if closed:
        check()
        sdf = {id(g): _Sdf(_tube_surface(dict(g, caps=(True, True)))) for g in allg}
        bm = pv_clean_tri(_surf(body).triangulate())
        body_sdf = _Sdf(bm)

        def tf(g, W):
            return sdf[id(g)](W)

        def bf(W):
            return body_sdf(W)
        outer = [cowls[i][0].field if i in cowls else _Sdf(_tube_surface(nk)) for i, _w, nk in necks]
    else:
        tf = tube_field

        def bf(W):
            return body_field(design, W)
        outer = [cowls[i][0].field if i in cowls else lambda W, nk=nk: tube_field(nk, W) for i, _w, nk in necks]

    def tubes(Q):
        f = np.full(len(Q), FAR)
        near = _bbox_mask(Q, allg)
        if near.any():
            fq = np.full(near.sum(), FAR)
            for g in allg:
                fq = np.minimum(fq, tf(g, Q[near]))
            f[near] = fq
        for nc in nacas:
            f = np.minimum(f, naca_field(design, nc, Q, throat=throat))
        for so in outer if closed else ():
            f = np.minimum(f, so(Q))
        return f

    def clip(mesh, fld, keep_positive, band=2.5, nsub=2):
        check()
        if closed:
            return _clip_exact(mesh, fld, keep_positive)
        return _clip_refined(mesh, fld, keep_positive=keep_positive, band=band, nsub=nsub, check=check)
    check()
    if closed:          # velké trojúhelníky karoserie (rovné boky) u řezu zjemnit – tětiva otvoru by ujela
        body = _refine_band(bm, tubes, check=check)
    elif "Normals" not in body.point_data:
        body = body.compute_normals(point_normals=True, cell_normals=False, split_vertices=True, feature_angle=80,
                                    auto_orient_normals=False, consistent_normals=False)
    body_cut = clip(body, tubes, True, nsub=nsub_body)
    walls = []
    extra_body = []
    for ci, gs in groups:
        for g in gs:
            check()
            tg = g
            cowl, part = cowls.get(id(g), (None, None))
            if cowl is not None:                              # kus stěny u ústí nahradí oblá obruba
                tg = dict(g, **part["start"])
                tg["R"] = _densify(tg["R"]) if closed else tg["R"]
            if closed:      # záslepky všude kromě ústí hrdla (ty, které leží mimo karoserii, ořez odstraní)
                tg = dict(tg, caps=tuple(w_ not in (g.get("scoop") or {}) for w_ in ("a", "b")))
            surf = _tube_surface(tg).triangulate().compute_normals(
                point_normals=True, cell_normals=False, split_vertices=False, auto_orient_normals=False,
                consistent_normals=False)
            others = [g2 for g2 in allg if g2 is not g]

            def field(W, others=others, g=g, mouth=False):
                fw = bf(W)
                for (i_, _w, _n), so in zip(necks, outer) if closed else ():    # i stěna cizího hrdla je materiál
                    if i_ != id(g):
                        fw = np.minimum(fw, so(W) + TIE)
                for w_, (t_, cm, tm) in () if mouth else (g.get("scoop") or {}).items():
                    zone = ((W - cm) @ tm < 0) if w_ == "a" else ((W - cm) @ tm >= 0)
                    fw = np.where(zone, np.minimum(fw, -1.0), fw)     # vnitřek hrdla i nad karoserií
                for g2 in others:
                    m = _bbox_mask(W, [g2])
                    if m.any():
                        # export: splývající stěny (zrcadlené větve ze společného otvoru) drží dřívější trubka
                        tie = 0.0 if not closed else (TIE if order[id(g2)] < order[id(g)] else -TIE)
                        fw[m] = np.maximum(fw[m], tie - tf(g2, W[m]))
                if closed:
                    for nc in nacas:                                  # část trubky v rampě NACA je pryč
                        fw = np.maximum(fw, -naca_field(design, nc, W, throat=throat))
                return fw
            # stěna o kousek přesahuje povrch karoserie – zakryje mezeru mezi oběma hranami řezu (jen zobrazení)
            w = clip(surf, lambda W, f=field: f(W) - ov, False, band=1.5, nsub=nsub_wall)
            if w.n_cells:
                walls.append((ci, w))
            # vnější stěna hrdla a obruba patří ke karoserii (sjednocení, ne výřez)
            if cowl is not None:
                mates = [id(g2) in cowls and cowls[id(g2)][0] is cowl for g2 in others]
                extra_body += _cowl_parts(cowl, part, clip, bf, tf, others, mates, ov, closed, check)
                if closed:
                    q = part["side"] if len(cowl.members) == 2 else None         # dvojici dělí rovina souměrnosti
                    w = clip(_disc(part["lip"][-1]), lambda W, f=field, q=q: f(W, mouth=True) if q is None else
                             np.maximum(f(W, mouth=True), -q * W[:, 1]), False)
                    if w.n_cells:
                        walls.append((ci, w))
            for w_, (t_, cm, tm) in (g.get("scoop") or {}).items() if cowl is None else ():
                check()
                if closed:      # kde ústí sahá pod povrch karoserie (dno hrdla na střeše), má kanál stěnu i v něm
                    w = clip(_mouth(g, w_), lambda W, f=field: f(W, mouth=True), False)
                    if w.n_cells:
                        walls.append((ci, w))
                shell = scoop_shell(g, w_, t_)

                def sfield(W, others=others, me=(id(g), w_)):
                    f2 = bf(W)
                    for g2 in others:
                        m = _bbox_mask(W, [g2])
                        if m.any():
                            f2[m] = np.minimum(f2[m], tf(g2, W[m]))
                    # hrdla, která se překrývají, jsou jedno těleso: sání a jeho zrcadlo rozdělí rovina souměrnosti,
                    # z jiných drží plochy ležící přesně na sobě jen to dřívější
                    at = [nk[:2] for nk in necks].index(me)
                    twin, side = twins.get(me[0], (None, 0.0))
                    for k, ((i_, w2, nk), so) in enumerate(zip(necks, outer)):
                        if i_ == twin and w2 == me[1]:
                            f2 = np.minimum(f2, side * W[:, 1])
                        elif k != at:
                            m = _bbox_mask(W, [nk])
                            if m.any():
                                f2[m] = np.minimum(f2[m], so(W[m]) - (TIE + ov if k < at else -TIE))
                    return f2
                sh = clip(shell, lambda W, f=sfield: f(W) + ov, True, band=1.5, nsub=nsub_wall)
                if sh.n_cells:
                    extra_body.append(sh)
            if g.get("naca") is not None:
                check()
                if closed:      # rampa bez otvoru, potom ji ořízne kterýkoli kanál (ústí v čelní stěně i jinde)
                    ns = naca_surface(design, g["naca"], overlap=0.0, rows=18).triangulate()
                    ns = clip(ns, lambda W: np.min([tf(g2, W) for g2 in allg], axis=0), True)
                    if ns.n_cells:
                        extra_body.append(ns)
                else:
                    extra_body.append(naca_surface(design, g["naca"], hole=lambda W, g=g: tube_field(g, W)))
    return body_cut, walls, extra_body


def pv_clean_tri(m):
    """Síť jen z trojúhelníků se sloučenými totožnými body (bez čar ze zdegenerovaných buněk)."""
    import pyvista as pv
    m = m.clean()
    return pv.PolyData(np.asarray(m.points), m.faces).triangulate()


def cut(design, body, channels, cancel=None):
    """body: trojúhelníková síť karoserie. Vrací (karoserie s otvory, {index kanálu: stěny}) nebo None.
    cancel(): vrací True, pokud se má výpočet přerušit (novější úprava)."""
    res = _build(design, body, channels, cancel=cancel)
    if res is None:
        return None
    body_cut, wall_list, extra_body = res
    walls = {}
    for ci, w in wall_list:
        walls.setdefault(ci, []).append(w)
    walls = {ci: (ps[0] if len(ps) == 1 else ps[0].merge(ps[1:])) for ci, ps in walls.items()}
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


# ---------------------------------------------------------------- uzavřená síť pro export
def _weld(P, F, part, q=1e-6):
    """Sloučí totožné body (na q mm), zahodí zdegenerované a zdvojené trojúhelníky."""
    key = np.round(P / q).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    P, F = P[first], inv.reshape(-1)[F]
    ok = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    F, part = F[ok], part[ok]
    _, keep = np.unique(np.sort(F, axis=1), axis=0, return_index=True)
    keep.sort()
    F, part = F[keep], part[keep]
    used = np.zeros(len(P), bool)
    used[F] = True
    if not used.all():
        remap = np.cumsum(used) - 1
        P, F = P[used], remap[F]
    return P, F, part


KEYM = 1 << 32           # klíč hrany = menší bod * KEYM + větší bod


def _edge_count(F, frozen=None):
    """Půlhrany (F0,F1),(F1,F2),(F2,F0) každého trojúhelníku, kolika trojúhelníkům patří jejich hrana a klíč
    hrany. frozen: seřazené klíče hran, které mají ještě jeden trojúhelník mimo F (pevná část sítě)."""
    he = np.stack([F, np.roll(F, -1, axis=1)], axis=2).reshape(-1, 2)
    u = np.sort(he, axis=1)
    key = u[:, 0].astype(np.int64) * KEYM + u[:, 1]
    _, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
    cnt = cnt[inv.reshape(-1)]
    if frozen is not None and len(frozen):
        pos = np.minimum(np.searchsorted(frozen, key), len(frozen) - 1)
        cnt = cnt + (frozen[pos] == key)
    return he, cnt, key


def _clean_tris(F, part):
    """Bez zdegenerovaných a zdvojených trojúhelníků (body se nemění)."""
    ok = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    F, part = F[ok], part[ok]
    _, keep = np.unique(np.sort(F, axis=1), axis=0, return_index=True)
    keep.sort()
    return F[keep], part[keep]


def _stitch_pass(P, F, part, tol, frozen=None):
    """Jeden průchod sešívání (viz stitch). Vrací (P, F, part, počet úprav)."""
    he, cnt, key = _edge_count(F, frozen)
    bh = np.nonzero(cnt == 1)[0]
    if not len(bh):
        return P, F, part, 0
    E = he[bh]
    et, el = bh // 3, bh % 3
    ep = part[et]
    A, B = P[E[:, 0]], P[E[:, 1]]
    AB = B - A
    L2 = np.maximum((AB * AB).sum(1), 1e-18)
    L = np.sqrt(L2)
    # díly, kterým patří okrajové hrany u každého bodu (bod se nešije k vlastnímu dílu)
    bv = np.unique(E)
    vp = np.full((len(bv), 4), -1, np.int64)
    pairs = np.unique(np.column_stack([np.concatenate([E[:, 0], E[:, 1]]), np.concatenate([ep, ep])]), axis=0)
    rank = np.arange(len(pairs)) - np.searchsorted(pairs[:, 0], pairs[:, 0])
    ok = rank < 4
    vp[np.searchsorted(bv, pairs[ok, 0]), rank[ok]] = pairs[ok, 1]
    best_j = np.full(len(bv), -1)
    best_d = np.full(len(bv), np.inf)
    best_t = np.zeros(len(bv))
    lo, hi = np.minimum(A, B) - tol, np.maximum(A, B) + tol
    chunk = max(16, 2_000_000 // max(len(E), 1))
    for s0 in range(0, len(bv), chunk):
        vs = bv[s0:s0 + chunk]
        V = P[vs]
        near = ((V[:, None, :] >= lo[None]) & (V[:, None, :] <= hi[None])).all(axis=2)
        near &= (E[None, :, 0] != vs[:, None]) & (E[None, :, 1] != vs[:, None])
        for k in range(4):
            near &= ep[None, :] != vp[s0:s0 + chunk, k:k + 1]
        ii, jj = np.nonzero(near)
        if not len(ii):
            continue
        AV = V[ii] - A[jj]
        t = np.clip((AV * AB[jj]).sum(1) / L2[jj], 0.0, 1.0)
        d = np.linalg.norm(AV - t[:, None] * AB[jj], axis=1)
        order = np.lexsort((d, ii))
        ii, jj, t, d = ii[order], jj[order], t[order], d[order]
        firsts = np.unique(ii, return_index=True)[1]
        gi = s0 + ii[firsts]
        best_j[gi], best_d[gi], best_t[gi] = jj[firsts], d[firsts], t[firsts]
    isb = np.zeros(len(P), bool)
    isb[bv] = True
    edges = set(key[isb[he[:, 0]] & isb[he[:, 1]]].tolist())     # hrany mezi okrajovými body
    n_pts = len(P)
    parent = np.arange(n_pts)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    ins = {}            # půlhrana -> [(t, bod)]
    tri_busy = set()
    used = set()        # body, které už v tomto průchodu něco dělají
    acted = 0
    for i in np.argsort(best_d):
        d, j = best_d[i], best_j[i]
        if j < 0 or d > tol:
            break
        v = int(bv[i])
        a, b = int(E[j, 0]), int(E[j, 1])
        tri = int(et[j])
        if v in F[tri]:
            continue
        if v in used:
            continue
        t = best_t[i]
        sa, sb = t * L[j], (1.0 - t) * L[j]
        mt = max(1e-4, min(0.15 * L[j], tol))
        if min(sa, sb) <= mt:
            w = a if sa <= sb else b
            if min(v, w) * KEYM + max(v, w) in edges:       # už spojené hranou – sloučení by ji zrušilo
                continue
            rv, rw = find(v), find(w)
            if rv != rw:
                parent[max(rv, rw)] = min(rv, rw)
                acted += 1
            continue
        if tri in tri_busy and j not in ins:
            continue
        tri_busy.add(tri)
        used.add(v)
        ins.setdefault(j, []).append((t, v))
        acted += 1
    if not acted:
        return P, F, part, 0
    if ins:
        drop = np.zeros(len(F), bool)
        newf, newp = [], []
        for j, lst in ins.items():
            tri = int(et[j])
            l = int(el[j])
            T = F[tri]
            a, b, o = int(T[l]), int(T[(l + 1) % 3]), int(T[(l + 2) % 3])
            seq = [a] + [v for _, v in sorted(lst)] + [b]
            for p0, p1 in zip(seq[:-1], seq[1:]):
                newf.append((p0, p1, o))
                newp.append(part[tri])
            drop[tri] = True
        F = np.vstack([F[~drop], np.array(newf, np.int64)])
        part = np.concatenate([part[~drop], np.array(newp, np.int64)])
    roots = np.array(parent)
    while True:
        r2 = roots[roots]
        if (r2 == roots).all():
            break
        roots = r2
    if (roots != np.arange(n_pts)).any():
        # sloučené body do středu skupiny, zdegenerované a zdvojené trojúhelníky pryč
        cnt_r = np.bincount(roots, minlength=n_pts).astype(float)
        acc = np.zeros_like(P)
        np.add.at(acc, roots, P)
        moved = cnt_r > 1
        P = P.copy()
        P[moved] = acc[moved] / cnt_r[moved, None]
        touched = moved[roots[F]].any(axis=1)
        F = roots[F]
        ok = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
        tid = np.nonzero(touched & ok)[0]
        if len(tid):
            _, first = np.unique(np.sort(F[tid], axis=1), axis=0, return_index=True)
            dup = np.ones(len(tid), bool)
            dup[first] = False
            ok[tid[dup]] = False
        F, part = F[ok], part[ok]
    return P, F, part, acted


FILL_PART = 1_000_000      # číslo „dílu“ záplat


def _fill_small_holes(P, F, part, max_len, frozen=None):
    """Zacelí malé díry (smyčky volných hran s obvodem do max_len mm) vějířem ze středu smyčky. Smyčky se
    hledají bez ohledu na směr hran (díly mají zatím různou orientaci trojúhelníků); v bodě, kde se
    dotýkají dvě díry, se pokračuje kteroukoli volnou hranou (každá smyčka se zacelí zvlášť)."""
    he, cnt, _ = _edge_count(F, frozen)
    b = he[cnt == 1]
    if not len(b):
        return P, F, part, 0
    adj = {}
    for k, (a, c) in enumerate(b):
        adj.setdefault(int(a), []).append(k)
        adj.setdefault(int(c), []).append(k)
    newP, newF, newp, filled = [], [], [], 0
    used = np.zeros(len(b), bool)
    for k0 in range(len(b)):
        if used[k0]:
            continue
        a0, cur = int(b[k0, 0]), int(b[k0, 1])
        loop, ok = [k0], True
        used[k0] = True
        while cur != a0:
            nx = [k for k in adj[cur] if not used[k]]
            if not nx or len(loop) > 5000:
                ok = False
                break
            k = nx[0]
            used[k] = True
            loop.append(k)
            cur = int(b[k, 1]) if int(b[k, 0]) == cur else int(b[k, 0])
        if not ok or len(loop) < 3:
            continue
        E = b[loop]
        per = np.linalg.norm(P[E[:, 1]] - P[E[:, 0]], axis=1).sum()
        if per > max_len:
            continue
        ci = len(P) + len(newP)
        newP.append(P[np.unique(E)].mean(axis=0))
        for a, c in E:
            newF.append((int(c), int(a), ci))     # opačný směr než okrajová hrana – stejná orientace jako soused
            newp.append(FILL_PART)
        filled += 1
    if not filled:
        return P, F, part, 0
    return (np.vstack([P, np.array(newP)]), np.vstack([F, np.array(newF, np.int64)]),
            np.concatenate([part, np.array(newp, np.int64)]), filled)


def stitch(P, F, part, tols=(0.02, 0.06, 0.15, 0.3, 0.5), passes=6, hole=15.0, check=None):
    """Sešije švy mezi díly (part = číslo dílu každého trojúhelníku): bod okraje jednoho dílu, který leží
    do tol od okrajové hrany jiného dílu, se do té hrany vloží (trojúhelník se rozdělí), u konce hrany se
    s jejím koncovým bodem sloučí. Tolerance roste postupně (nejdřív se spárují nejbližší okraje). Hrany
    s víc než dvěma trojúhelníky (chybné sešití) se rozpojí a sešijí znovu, zbylé malé díry (obvod do
    hole mm – uzly švů tří dílů) se zacelí.
    Vrací (P, F, part, info) – info: open = volné hrany, nonmanifold = hrany s víc než dvěma trojúhelníky,
    fixes = počet sešití, filled = zacelené díry."""
    P = np.asarray(P, float)
    F = np.asarray(F, np.int64)
    part = np.asarray(part, np.int64)
    P, F, part = _weld(P, F, part)
    fixes = filled = 0
    # šije se jen pás trojúhelníků kolem okrajů (rychlost); zbytek sítě je pevný a jeho hrany na hranici
    # pásu (frozen) se počítají jako sdílené
    he, cnt, _ = _edge_count(F)
    vm = np.zeros(len(P), bool)
    vm[he[cnt != 2].ravel()] = True
    act = np.zeros(len(F), bool)
    for _ in range(6):
        act = vm[F].any(axis=1)
        vm[F[act].ravel()] = True
    FS, partS = F[~act], part[~act]
    F, part = F[act], part[act]
    _, cntS, keyS = _edge_count(FS)
    frozen = np.unique(keyS[cntS == 1])

    def sew(tl):
        nonlocal P, F, part, fixes
        for tol in tl:
            for _ in range(passes):
                if check:
                    check()
                P, F, part, acted = _stitch_pass(P, F, part, tol, frozen)
                fixes += acted
                if not acted:
                    break
    sew(tols)
    for _ in range(6):
        he, cnt, _ = _edge_count(F, frozen)
        bad = cnt > 2
        if bad.any():
            # chybně sešité místo: trojúhelníky u nemanifoldních hran pryč, díru sešít znovu / zacelit
            bv = np.unique(he[bad])
            drop = np.isin(F, bv).any(axis=1)
            F, part = _clean_tris(F[~drop], part[~drop])
            sew(tols[:3])
            he, cnt, _ = _edge_count(F, frozen)
        if not (cnt == 1).any() and not (cnt > 2).any():
            break
        P, F, part, nf = _fill_small_holes(P, F, part, hole, frozen)
        filled += nf
        F, part = _clean_tris(F, part)
        if not nf and not bad.any():
            break
    P, F, part = _weld(P, np.vstack([FS, F]), np.concatenate([partS, part]))     # bez nepoužitých bodů
    he, cnt, _ = _edge_count(F)
    info = {"open": int((cnt == 1).sum()), "nonmanifold": int(len(np.unique(np.sort(he[cnt > 2], axis=1), axis=0)))
            if (cnt > 2).any() else 0, "fixes": int(fixes), "filled": int(filled)}
    return P, F, part, info


def closed_parts(design, body, channels, cancel=None):
    """Karoserie s vyříznutými kanály jako uzavřená síť, u které je znát, čemu patří který trojúhelník: přesný řez
    (_build closed=True) a sešití švů (stitch). Vrací (P, F, owner, info): owner[i] = -1 karoserie (i vnější stěny
    hrdel a rampy NACA), experiments.VANE vířiče, jinak index kanálu; zacelené dírky ve švech patří sousednímu dílu.
    info viz stitch(), navíc channels = počet kanálů a vanes = (počet vířičů v síti, počet v návrhu). Trojúhelníky
    uzavřené sítě mají jednotnou orientaci s normálou ven."""
    import pyvista as pv

    def check():
        if cancel is not None and cancel():
            raise Cancelled()
    chs = [c for c in channels if c is not None]
    res = _build(design, body, channels, cancel=cancel, closed=True) if chs else None
    pieces = [(-1, body)] if res is None else ([(-1, res[0])] + list(res[1]) + [(-1, m) for m in res[2]])
    pts, tris, part, owner_of = [], [], [], []
    base = 0
    for ci, m in pieces:
        m = _surf(m).triangulate()
        if not m.n_cells or not len(m.faces):
            continue
        f = m.faces.reshape(-1, 4)[:, 1:]
        pts.append(np.asarray(m.points, float))
        tris.append(f + base)
        part.append(np.full(len(f), len(owner_of)))
        owner_of.append(ci)
        base += m.n_points
    P, F, part, info = stitch(np.vstack(pts), np.vstack(tris), np.concatenate(part), check=check)
    info["channels"] = len(chs)
    owner = np.full(len(F), -1, np.int64)
    own = part < FILL_PART
    owner[own] = np.asarray(owner_of, np.int64)[part[own]]
    if not own.all():                      # záplata = vějíř kolem nového bodu: patří dílu, který s ní sdílí bod
        vo = np.full(len(P), -1, np.int64)
        vo[F[own].ravel()] = np.repeat(owner[own], 3)
        owner[~own] = vo[F[~own]].max(axis=1)
    if info["open"] == 0 and info["nonmanifold"] == 0:
        # jednotná orientace trojúhelníků, normály ven (stěny kanálů míří do kanálu); pořadí se nemění
        mesh = pv.PolyData(P, np.column_stack([np.full(len(F), 3), F]).ravel())
        mesh = mesh.compute_normals(cell_normals=True, point_normals=False, consistent_normals=True,
                                    auto_orient_normals=True, split_vertices=False)
        G = np.asarray(mesh.faces).reshape(-1, 4)[:, 1:].astype(np.int64)
        if len(G) == len(F) and mesh.n_points == len(P) and (np.sort(G, axis=1) == np.sort(F, axis=1)).all():
            F = G
    vanes = design.vanes
    info["vanes"] = (0, len(vanes))
    if vanes:                              # vířiče: přesný výřez půdorysu a stěny nad ním, síť zůstane uzavřená
        from .experiments import add_vanes
        check()
        P, F, owner, n = add_vanes(P, F, owner, vanes)
        info["vanes"] = (n, len(vanes))
    return P, F, owner, info


def closed_body(design, body, channels, cancel=None):
    """Karoserie s vyříznutými kanály jako uzavřená síť (export STL). Vrací (PolyData, info) – viz closed_parts."""
    import pyvista as pv
    P, F, _owner, info = closed_parts(design, body, channels, cancel)
    return pv.PolyData(P, np.column_stack([np.full(len(F), 3), F]).ravel()), info
