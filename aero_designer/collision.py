"""Kolize dílů platformy: heatbox, interiér a podvozek (deska, držáky náprav, kola s nápravami) se nesmí
protínat. Dotyk ploch je dovolený – přesah nejvýš TOL.

Každý díl je těleso ve vlastních souřadnicích platformy, do návrhu se dostane polohou (pose.Pose). Průnik dvou
těles: vzorky povrchu jednoho (vrcholy, body na trojúhelnících po SAMPLE mm, ostré hrany po EDGE mm) se převedou
do souřadnic druhého a zjistí se jejich znaménková vzdálenost od jeho povrchu (záporná uvnitř) – a obráceně.
Hloubka průniku = nejzápornější hodnota. Vzdálenost od sítě je přesná do BAND mm od plochy (trojúhelníky z mřížky
buněk, znaménko podle pseudonormály nejbližšího prvku); dál stačí vědět, zda je bod uvnitř (mřížka vnitřek/vně
z paprsků). Heatbox = plná krychle (obal stěn – dutina, hotend a dráty jsou uvnitř) + šroub, který vyčnívá ze dna.

Hlídání pohybu (move_limit, rotate_limit): z dovolené polohy se díl posouvá / otáčí k cílové po krocích
nejvýš STEP mm a zastaví se v dotyku (při tažení pak klouže po ploše v ostatních osách). Zadaná hodnota (pole,
nabídka) skočí rovnou na cíl, je-li volný, jinak na nejbližší volnou polohu směrem k němu. Díl, který už koliduje
(starší projekt, jiná platforma), se smí posouvat jen tak, aby se průnik nezvětšil – odsunout ho jde i naráz
(resolve).
"""
import threading

import numpy as np

from .pose import Pose, rot_matrix

TOL = 0.1            # dovolený přesah ploch (dotyk) [mm]
BAND = 0.75          # do této vzdálenosti od plochy je vzdálenost přesná [mm]
CELL = 1.0           # buňka mřížky trojúhelníků [mm]
OCC = 0.8            # rozteč mřížky vnitřek/vně [mm] (polovina úhlopříčky < BAND)
SAMPLE = 1.0         # rozteč vzorků na plochách [mm]
EDGE = 0.5           # rozteč vzorků na ostrých hranách [mm]
LB_CELL = 2.0        # hrubá mřížka dolní meze vzdálenosti [mm]
LB_K = 6             # ... do LB_K buněk
SHARP = 0.9          # ostrá hrana: cos úhlu normál sousedních trojúhelníků menší než toto (~25°)
FAR = 1e3
STEP = 2.0           # nejdelší krok při kontrole dráhy [mm]
LIFT = 10.0          # výchozí rozmístění: nejvýš o tolik se interiér zvedne, aby prošel nad držáky náprav [mm]
CHASSIS = ("podvozek", "drzaky", "kola", "ostatni")
PAIRS = (("heatbox", "interier"), ("heatbox", "podvozek"), ("interier", "podvozek"))
LABELS = {"heatbox": "heatbox", "interier": "interiér", "podvozek": "deska podvozku", "drzaky": "držák nápravy",
          "kola": "kolo s nápravou", "ostatni": "díl podvozku"}
LABEL_ACC = {"heatbox": "heatbox", "interier": "interiér", "podvozek": "desku podvozku", "drzaky": "držák nápravy",
             "kola": "kolo s nápravou", "ostatni": "díl podvozku"}          # „zastavil se o …“
LABEL_GEN = {"heatbox": "heatboxu", "interier": "interiéru", "podvozek": "desky podvozku",
             "drzaky": "držáku nápravy", "kola": "kola s nápravou", "ostatni": "dílu podvozku"}   # „zasahuje do …“
MOVABLE = {"heatbox": (0, 1, 2), "interier": (0,)}       # osy pro odsunutí z kolize (interiér zůstane ve středu auta
#                                                           a ve své výšce)


# ------------------------------------------------------------------ pomocné mřížky
def _csr(cell, val, ncell):
    """Seznamy hodnot po buňkách: (začátky (ncell+1), hodnoty seřazené podle buňky)."""
    o = np.argsort(cell, kind="stable")
    start = np.zeros(ncell + 1, np.int64)
    np.cumsum(np.bincount(cell, minlength=ncell), out=start[1:])
    return start, val[o]


class _Sparse:
    """Seznamy hodnot jen pro neprázdné buňky (klíče seřazené, hledání půlením)."""

    def __init__(self, cell, val):
        o = np.argsort(cell, kind="stable")
        cell, self.val = cell[o], val[o]
        self.keys, first = np.unique(cell, return_index=True)
        self.start = np.r_[first, len(cell)].astype(np.int64)

    def lookup(self, flat):
        """(začátek, počet) hodnot pro buňky flat."""
        if not len(self.keys):
            return np.zeros(len(flat), np.int64), np.zeros(len(flat), np.int64)
        pos = np.minimum(np.searchsorted(self.keys, flat), len(self.keys) - 1)
        hit = self.keys[pos] == flat
        s0 = self.start[pos]
        return s0, np.where(hit, self.start[pos + 1] - s0, 0)


def _ranges(s0, cnt):
    """Indexy s0[i] .. s0[i]+cnt[i]-1 za sebou a k nim číslo úseku i."""
    tot = int(cnt.sum())
    if not tot:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    rep = np.repeat(np.arange(len(cnt)), cnt)
    off = np.arange(tot) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    return np.repeat(s0, cnt) + off, rep


def _boxes(i0, i1, dims):
    """Všechny celočíselné buňky kvádrů i0..i1 (včetně): (číslo kvádru, číslo buňky v mřížce dims)."""
    n = np.maximum(i1 - i0 + 1, 0)
    cnt = n.prod(axis=1)
    tot = int(cnt.sum())
    if not tot:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    item = np.repeat(np.arange(len(cnt)), cnt)
    rem = np.arange(tot) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    idx = np.empty((tot, n.shape[1]), np.int64)
    for a in range(n.shape[1] - 1, -1, -1):
        na = n[item, a]
        idx[:, a] = i0[item, a] + rem % na
        rem = rem // na
    return item, np.ravel_multi_index(tuple(idx.T), tuple(dims))


class _Buckets:
    """Rychlý výběr vzorků v kvádru (kapsy po cell mm)."""

    def __init__(self, S, cell=6.0):
        self.S = S
        self.cell = cell
        self.o = S.min(axis=0) if len(S) else np.zeros(3)
        self.d = (np.floor((S.max(axis=0) - self.o) / cell).astype(int) + 1) if len(S) else np.ones(3, int)
        c = np.floor((S - self.o) / cell).astype(int)
        flat = np.ravel_multi_index(tuple(c.T), tuple(self.d)) if len(S) else np.zeros(0, np.int64)
        self.start, self.idx = _csr(flat, np.arange(len(S)), int(np.prod(self.d)))

        self.rad = cell * np.sqrt(3.0) / 2              # vzorky kapsy leží do rad od jejího středu

    def cells(self, lo, hi):
        """Neprázdné kapsy zasahující do kvádru lo..hi: (čísla, středy)."""
        i0 = np.floor((lo - self.o) / self.cell).astype(int)
        i1 = np.floor((hi - self.o) / self.cell).astype(int)
        if (i1 < 0).any() or (i0 >= self.d).any() or not len(self.S):
            return np.zeros(0, np.int64), np.zeros((0, 3))
        i0, i1 = np.clip(i0, 0, self.d - 1), np.clip(i1, 0, self.d - 1)
        g = np.meshgrid(*[np.arange(a, b + 1) for a, b in zip(i0, i1)], indexing="ij")
        flat = np.ravel_multi_index(tuple(x.ravel() for x in g), tuple(self.d))
        flat = flat[self.start[flat + 1] > self.start[flat]]
        c = np.column_stack(np.unravel_index(flat, tuple(self.d)))
        return flat, self.o + (c + 0.5) * self.cell

    def samples(self, flat):
        s0 = self.start[flat]
        ii, _ = _ranges(s0, self.start[flat + 1] - s0)
        return self.idx[ii]


# ------------------------------------------------------------------ síť dílu
def _rowkey(P, q):
    """Jedno celé číslo pro každý bod (souřadnice zaokrouhlené na q) – rychlé hledání shodných bodů."""
    K = np.round(np.asarray(P, float) / q).astype(np.int64)
    K -= K.min(axis=0)
    span = K.max(axis=0) + 1
    if np.prod(span.astype(float)) < 9e18:
        return (K[:, 0] * span[1] + K[:, 1]) * span[2] + K[:, 2]
    return np.unique(K, axis=0, return_inverse=True)[1].reshape(-1)


def _components(T, nv):
    """Souvislé části sítě: číslo části pro každý vrchol."""
    lab = np.arange(nv)
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]]])
    while True:
        a, b = lab[E[:, 0]], lab[E[:, 1]]
        ch = a != b
        if not ch.any():
            return lab
        lo, hi = np.minimum(a[ch], b[ch]), np.maximum(a[ch], b[ch])
        np.minimum.at(lab, hi, lo)
        while True:
            nl = lab[lab]
            if (nl == lab).all():
                break
            lab = nl


def _prep(P, T):
    """Svařené vrcholy, bez zdegenerovaných trojúhelníků, každá souvislá část orientovaná ven."""
    import pyvista as pv
    P = np.asarray(P, float)
    T = np.asarray(T, np.int64).reshape(-1, 3)
    _, first, inv = np.unique(_rowkey(P, 1e-5), return_index=True, return_inverse=True)
    P, T = P[first], inv.reshape(-1)[T]
    T = T[(T[:, 0] != T[:, 1]) & (T[:, 1] != T[:, 2]) & (T[:, 0] != T[:, 2])]
    T = T[np.linalg.norm(np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), axis=1) > 1e-12]
    m = pv.PolyData(P, np.column_stack([np.full(len(T), 3), T]).ravel())
    m = m.compute_normals(cell_normals=True, point_normals=False, consistent_normals=True,
                          auto_orient_normals=False, split_vertices=False)
    if m.n_points == len(P):
        T = np.asarray(m.faces).reshape(-1, 4)[:, 1:].astype(np.int64)
    comp = _components(T, len(P))[T[:, 0]]
    vol = np.einsum("ij,ij->i", P[T[:, 0]], np.cross(P[T[:, 1]], P[T[:, 2]]))
    s = np.zeros(len(P))
    np.add.at(s, comp, vol)
    flip = s[comp] < 0
    T[flip] = T[flip][:, ::-1]
    return P, T


def _dot(a, b):
    return np.einsum("ij,ij->i", a, b)


def _closest(p, A, B, C):
    """Nejbližší body trojúhelníků k bodům p (Ericson): (bod, prvek) – prvek 0 plocha, 1–3 vrchol A/B/C,
    4 hrana AB, 5 hrana BC, 6 hrana CA."""
    ab, ac = B - A, C - A
    ap, bp, cp = p - A, p - B, p - C
    d1, d2 = _dot(ab, ap), _dot(ac, ap)
    d3, d4 = _dot(ab, bp), _dot(ac, bp)
    d5, d6 = _dot(ab, cp), _dot(ac, cp)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    n = len(p)
    v, w = np.zeros(n), np.zeros(n)
    feat = np.zeros(n, np.int8)
    with np.errstate(divide="ignore", invalid="ignore"):
        den = va + vb + vc
        ok = np.abs(den) > 1e-300
        v[ok], w[ok] = vb[ok] / den[ok], vc[ok] / den[ok]
        # podle Ericsona má přednost dřívější podmínka – přiřazuje se od poslední
        m = (va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0)
        t = (d4 - d3)[m] / ((d4 - d3) + (d5 - d6))[m]
        v[m], w[m], feat[m] = 1 - t, t, 5
        m = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
        t = d2[m] / (d2 - d6)[m]
        v[m], w[m], feat[m] = 0, t, 6
        m = (d6 >= 0) & (d5 <= d6)
        v[m], w[m], feat[m] = 0, 1, 3
        m = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
        t = d1[m] / (d1 - d3)[m]
        v[m], w[m], feat[m] = t, 0, 4
        m = (d3 >= 0) & (d4 <= d3)
        v[m], w[m], feat[m] = 1, 0, 2
        m = (d1 <= 0) & (d2 <= 0)
        v[m], w[m], feat[m] = 0, 0, 1
    v, w = np.nan_to_num(v), np.nan_to_num(w)
    return A + v[:, None] * ab + w[:, None] * ac, feat


def _mesh_samples(P, T, fn):
    A, B, C = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    L = np.max(np.stack([np.linalg.norm(B - A, axis=1), np.linalg.norm(C - B, axis=1),
                         np.linalg.norm(A - C, axis=1)]), axis=0)
    k = np.maximum(np.ceil(L / SAMPLE).astype(int), 1)
    out = [P]
    for kk in np.unique(k):
        if kk <= 1:
            continue
        ij = np.array([(i, j) for i in range(kk + 1) for j in range(kk + 1 - i)
                       if (i, j) not in ((0, 0), (kk, 0), (0, kk))], float) / kk
        s = k == kk
        out.append((A[s][:, None] + ij[None, :, 0, None] * (B - A)[s][:, None]
                    + ij[None, :, 1, None] * (C - A)[s][:, None]).reshape(-1, 3))
    # ostré hrany hustěji
    E = np.stack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]], axis=1).reshape(-1, 2)
    E.sort(axis=1)
    _, inv, cnt = np.unique(E[:, 0] * len(P) + E[:, 1], return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    face = np.repeat(np.arange(len(T)), 3)
    o = np.argsort(inv, kind="stable")
    io, fo = inv[o], face[o]
    first = np.r_[0, np.nonzero(np.diff(io))[0] + 1]
    two = cnt[io[first]] == 2
    f0, f1 = fo[first[two]], fo[first[two] + 1]
    sharp = _dot(fn[f0], fn[f1]) < SHARP
    es = E[o][first[two]][sharp]
    if len(es):
        a, b = P[es[:, 0]], P[es[:, 1]]
        n = np.maximum(np.ceil(np.linalg.norm(b - a, axis=1) / EDGE).astype(int), 1)
        ii, rep = _ranges(np.zeros(len(n), np.int64), n)
        t = (ii / n[rep])[:, None]
        out.append(a[rep] + t * (b - a)[rep])
    S = np.vstack(out)
    _, u = np.unique(_rowkey(S, 1e-4), return_index=True)
    return S[np.sort(u)]


class MeshSolid:
    """Uzavřená trojúhelníková síť ve vlastních souřadnicích dílu."""

    def __init__(self, P, T, label):
        self.label = label
        P, T = _prep(P, T)
        self.P, self.T = P, T
        A, B, C = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        self.A, self.B, self.C = A, B, C
        n = np.cross(B - A, C - A)
        fn = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-300)
        self.fn = fn

        def ang(u, v):
            c = _dot(u, v) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-300)
            return np.arccos(np.clip(c, -1.0, 1.0))
        vn = np.zeros_like(P)
        for k, wgt in ((0, ang(B - A, C - A)), (1, ang(C - B, A - B)), (2, ang(A - C, B - C))):
            np.add.at(vn, T[:, k], fn * wgt[:, None])
        self.vn = vn
        E = np.stack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]], axis=1).reshape(-1, 2)
        E.sort(axis=1)
        _, inv = np.unique(E[:, 0] * len(P) + E[:, 1], return_inverse=True)
        inv = inv.reshape(-1)
        es = np.zeros((inv.max() + 1, 3))
        np.add.at(es, inv, np.repeat(fn, 3, axis=0))
        self.en = es[inv].reshape(-1, 3, 3)          # [trojúhelník, hrana AB/BC/CA]
        self.lo, self.hi = P.min(axis=0), P.max(axis=0)
        # trojúhelníky po buňkách (každý v buňkách, které zasahuje jeho obal rozšířený o BAND)
        self.g0 = self.lo - BAND - CELL
        self.gd = np.floor((self.hi + BAND + CELL - self.g0) / CELL).astype(int) + 1
        tlo = np.minimum(np.minimum(A, B), C) - BAND
        thi = np.maximum(np.maximum(A, B), C) + BAND
        item, flat = _boxes(np.floor((tlo - self.g0) / CELL).astype(int),
                            np.floor((thi - self.g0) / CELL).astype(int), self.gd)
        self.cells = _Sparse(flat, item)
        self._lower_bound(np.minimum(np.minimum(A, B), C), np.maximum(np.maximum(A, B), C))
        self._occupancy()
        self.samples = _mesh_samples(P, T, fn)
        self.buckets = _Buckets(self.samples)

    def _occupancy(self):
        """Vnitřek/vně v uzlech mřížky OCC: lichý počet průsečíků svislého paprsku pod uzlem = uvnitř."""
        h = OCC
        o = self.lo - 2 * h
        dims = np.floor((self.hi + 2 * h - o) / h).astype(int) + 1
        jx, jy = 1.37e-4, 2.71e-4                    # paprsky kousek vedle uzlů (mimo hrany trojúhelníků)
        A, B, C = self.A, self.B, self.C
        xy = np.stack([A[:, :2], B[:, :2], C[:, :2]], axis=1)
        dd = ((B[:, 1] - C[:, 1]) * (A[:, 0] - C[:, 0]) + (C[:, 0] - B[:, 0]) * (A[:, 1] - C[:, 1]))
        jit = np.array([jx, jy])
        i0 = np.ceil((xy.min(axis=1) - o[:2] - jit) / h).astype(int)
        i1 = np.floor((xy.max(axis=1) - o[:2] - jit) / h).astype(int)
        ok = (np.abs(dd) > 1e-12) & (i1 >= i0).all(axis=1)
        tri = np.nonzero(ok)[0]
        item, flat = _boxes(i0[tri], i1[tri], dims[:2])
        tri = tri[item]
        ci, cj = np.unravel_index(flat, tuple(dims[:2]))
        px, py = o[0] + ci * h + jx, o[1] + cj * h + jy
        ax, ay, bx, by, cx, cy = A[tri, 0], A[tri, 1], B[tri, 0], B[tri, 1], C[tri, 0], C[tri, 1]
        d = dd[tri]
        l1 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / d
        l2 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / d
        l3 = 1.0 - l1 - l2
        hit = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
        z = l1 * A[tri, 2] + l2 * B[tri, 2] + l3 * C[tri, 2]
        kk = np.clip(np.floor((z - o[2]) / h).astype(int) + 1, 0, dims[2])
        tog = np.zeros((int(dims[0] * dims[1]), int(dims[2]) + 1), np.int16)
        np.add.at(tog, (flat[hit], kk[hit]), 1)
        self.occ = (np.cumsum(tog, axis=1)[:, :dims[2]] & 1).astype(bool).reshape(tuple(dims))
        self.oo, self.od = o, dims

    def _lower_bound(self, tlo, thi):
        """Hrubá mřížka po LB_CELL mm: dolní mez vzdálenosti od povrchu (počet buněk k nejbližší buňce
        s trojúhelníkem, max. LB_K)."""
        G = LB_CELL
        pad = (LB_K + 1) * G
        o = self.lo - pad
        dims = np.floor((self.hi + pad - o) / G).astype(int) + 1
        _, flat = _boxes(np.floor((tlo - o) / G).astype(int), np.floor((thi - o) / G).astype(int), dims)
        d = np.zeros(int(np.prod(dims)), bool)
        d[flat] = True
        d = d.reshape(tuple(dims))
        k = np.full(tuple(dims), LB_K + 1, np.int8)
        k[d] = 0
        for it in range(1, LB_K + 1):
            for ax in range(3):                    # krychlové rozšíření o 1 buňku (po osách)
                a, b = [slice(None)] * 3, [slice(None)] * 3
                a[ax], b[ax] = slice(1, None), slice(None, -1)
                e = d.copy()
                e[tuple(a)] |= d[tuple(b)]
                e[tuple(b)] |= d[tuple(a)]
                d = e
            k[d & (k > it)] = it
        self.lb = (np.maximum(k.astype(np.float32) - 1.0, 0.0) * G)
        self.lb_o, self.lb_d, self.lb_pad = o, dims, pad

    def bound(self, Q):
        """(dolní mez |vzdálenosti| od povrchu, je uvnitř) – uvnitř platí, je-li mez kladná."""
        k = np.floor((Q - self.lb_o) / LB_CELL).astype(int)
        ok = ((k >= 0) & (k < self.lb_d)).all(axis=1)
        lb = np.full(len(Q), self.lb_pad)
        lb[ok] = self.lb[k[ok, 0], k[ok, 1], k[ok, 2]]
        return lb, self._inside(Q)

    def _inside(self, Q):
        k = np.round((Q - self.oo) / OCC).astype(int)
        ok = ((k >= 0) & (k < self.od)).all(axis=1)
        out = np.zeros(len(Q), bool)
        out[ok] = self.occ[k[ok, 0], k[ok, 1], k[ok, 2]]
        return out

    def sdf(self, Q):
        """Znaménková vzdálenost od povrchu (záporná uvnitř); přesná do BAND, dál ±(víc než BAND)."""
        out = np.full(len(Q), FAR)
        m = np.nonzero(((Q >= self.lo - BAND) & (Q <= self.hi + BAND)).all(axis=1))[0]
        if not len(m):
            return out
        q = Q[m]
        val = np.where(self._inside(q), -FAR, FAR)
        c = np.floor((q - self.g0) / CELL).astype(int)
        flat = np.ravel_multi_index(tuple(c.T), tuple(self.gd))
        s0, cnt = self.cells.lookup(flat)
        near = np.nonzero(cnt > 0)[0]
        if len(near):
            ii, rep = _ranges(s0[near], cnt[near])
            ti = self.cells.val[ii]
            pi = near[rep]
            qp = q[pi]
            cp, feat = _closest(qp, self.A[ti], self.B[ti], self.C[ti])
            d2 = ((qp - cp) ** 2).sum(axis=1)
            starts = np.r_[0, np.cumsum(cnt[near])[:-1]]
            mn = np.minimum.reduceat(d2, starts)
            cand = np.nonzero(d2 <= mn[rep])[0]
            _, f = np.unique(rep[cand], return_index=True)
            best = cand[f]                                 # nejbližší trojúhelník pro každý bod near
            t, fe = ti[best], feat[best]
            T = self.T
            nrm = self.fn[t].copy()
            for code, col in ((1, 0), (2, 1), (3, 2)):
                s = fe == code
                nrm[s] = self.vn[T[t[s], col]]
            for code, e in ((4, 0), (5, 1), (6, 2)):
                s = fe == code
                nrm[s] = self.en[t[s], e]
            dist = np.sqrt(mn)
            sg = _dot(qp[best] - cp[best], nrm)
            close = dist <= BAND
            val[near[close]] = np.where(sg[close] < 0, -dist[close], dist[close])
        out[m] = val
        return out


class BoxSolid:
    """Plný kvádr (heatbox: obal stěn)."""

    def __init__(self, lo, hi, label):
        self.label = label
        self.lo, self.hi = np.asarray(lo, float), np.asarray(hi, float)
        self.c, self.h = (self.lo + self.hi) / 2, (self.hi - self.lo) / 2
        pts = []
        for ax in range(3):
            a, b = (ax + 1) % 3, (ax + 2) % 3
            ua = np.linspace(self.lo[a], self.hi[a], max(int(np.ceil((self.hi[a] - self.lo[a]) / SAMPLE)), 1) + 1)
            ub = np.linspace(self.lo[b], self.hi[b], max(int(np.ceil((self.hi[b] - self.lo[b]) / SAMPLE)), 1) + 1)
            A, Bm = np.meshgrid(ua, ub, indexing="ij")
            for v in (self.lo[ax], self.hi[ax]):
                P = np.zeros((A.size, 3))
                P[:, ax], P[:, a], P[:, b] = v, A.ravel(), Bm.ravel()
                pts.append(P)
            # hrany ve směru ax
            ue = np.linspace(self.lo[ax], self.hi[ax], max(int(np.ceil((self.hi[ax] - self.lo[ax]) / EDGE)), 1) + 1)
            for va in (self.lo[a], self.hi[a]):
                for vb in (self.lo[b], self.hi[b]):
                    P = np.zeros((len(ue), 3))
                    P[:, ax], P[:, a], P[:, b] = ue, va, vb
                    pts.append(P)
        S = np.vstack(pts)
        _, u = np.unique(_rowkey(S, 1e-4), return_index=True)
        self.samples = S[np.sort(u)]
        self.buckets = _Buckets(self.samples)

    def sdf(self, Q):
        q = np.abs(Q - self.c) - self.h
        return np.linalg.norm(np.maximum(q, 0.0), axis=1) + np.minimum(q.max(axis=1), 0.0)

    def bound(self, Q):
        d = self.sdf(Q)
        return np.abs(d), d < 0


class UnionSolid:
    """Sjednocení těles (heatbox = krychle + šroub)."""

    def __init__(self, members, label):
        self.label = label
        self.members = members
        self.lo = np.min([m.lo for m in members], axis=0)
        self.hi = np.max([m.hi for m in members], axis=0)
        S = []
        for i, m in enumerate(members):
            s = m.samples
            for j, o in enumerate(members):
                if j != i and len(s):
                    s = s[o.sdf(s) > -0.05]            # vzorky uvnitř jiného členu nejsou na povrchu
            S.append(s)
        self.samples = np.vstack(S)
        self.buckets = _Buckets(self.samples)

    def sdf(self, Q):
        return np.min([m.sdf(Q) for m in self.members], axis=0)

    def bound(self, Q):
        b = [m.bound(Q) for m in self.members]
        ins = np.any([i for _, i in b], axis=0)
        out_lb = np.min([lb for lb, _ in b], axis=0)                         # venku: k nejbližšímu členu
        in_lb = np.max([np.where(i, lb, 0.0) for lb, i in b], axis=0)        # uvnitř: hloubka v členu
        return np.where(ins, in_lb, out_lb), ins


# ------------------------------------------------------------------ průnik dvou těles
_ID = Pose()


def _corners(lo, hi):
    return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])], float)


def pair_depth(A, pa, B, pb, stop=None, points=False):
    """Hloubka průniku těles A (poloha pa) a B (pb) [mm] – přesná do BAND, hlubší průnik = FAR;
    stop: skončit, jakmile ji překročí; points: vrátit i body povrchu hlouběji než TOL (souřadnice návrhu)."""
    la, ha = pa.aabb(A.lo, A.hi)
    lb, hb = pb.aabb(B.lo, B.hi)
    lo, hi = np.maximum(la, lb), np.minimum(ha, hb)
    if (hi - lo < TOL).any():
        return (0.0, np.zeros((0, 3))) if points else 0.0
    lo, hi = lo - TOL, hi + TOL
    worst, pts = 0.0, []
    for X, px, Y, py in ((A, pa, B, pb), (B, pb, A, pa)):
        bk = X.buckets
        L = px.inv(_corners(lo - bk.rad, hi + bk.rad))
        flat, cen = bk.cells(L.min(axis=0), L.max(axis=0))
        if not len(flat):
            continue
        Wc = px.apply(cen)
        m = ((Wc >= lo - bk.rad) & (Wc <= hi + bk.rad)).all(axis=1)
        flat, Wc = flat[m], Wc[m]
        if not len(flat):
            continue
        # celé kapsy daleko od povrchu druhého tělesa: venku se přeskočí, uvnitř = hluboký průnik
        lbd, ins = Y.bound(py.inv(Wc))
        far = lbd > bk.rad + BAND
        deep = far & ins
        if deep.any():
            worst = FAR
            if points:
                W = px.apply(X.samples[bk.samples(flat[deep])])
                pts.append(W[((W >= lo) & (W <= hi)).all(axis=1)])
            if stop is not None and worst > stop:
                break
        keep = flat[~far]
        if not len(keep):
            continue
        W = px.apply(X.samples[bk.samples(keep)])
        W = W[((W >= lo) & (W <= hi)).all(axis=1)]
        if not len(W):
            continue
        d = Y.sdf(py.inv(W))
        worst = max(worst, float(-d.min()))
        if points:
            pts.append(W[d < -TOL])
        if stop is not None and worst > stop:
            break
    if points:
        return worst, (np.vstack(pts) if pts else np.zeros((0, 3)))
    return worst


class Collider:
    """Tělesa heatboxu, interiéru a podvozku jedné platformy."""

    def __init__(self, plat):
        self.solids = {"heatbox": [], "interier": [], "podvozek": []}
        self.pivot = np.zeros(3)                  # střed otáčení heatboxu (jako Design.part_pose)
        self._default = None
        self._memo = []                           # poslední volné polohy a jejich hloubky průniku
        self.middle = None                        # posun interiéru v x doprostřed mezi přední a zadní kola
        xs, box = [w.cx for w in plat.wheels], plat.bbox_of("interier")
        if box is not None and len(xs) > 1:
            self.middle = round(float(min(xs) + max(xs) - box[0][0] - box[1][0]) / 2, 1)
        hb = plat.parts_of("heatbox")
        if hb:
            shell = [p for p in hb if not p.inner] or hb
            lo = np.min([p.points.min(axis=0) for p in shell], axis=0)
            hi = np.max([p.points.max(axis=0) for p in shell], axis=0)
            self.pivot = (lo + hi) / 2
            members = [BoxSolid(lo, hi, "heatbox")]
            for p in hb:
                if p.inner and ((p.points.min(axis=0) < lo - 0.05).any() or (p.points.max(axis=0) > hi + 0.05).any()):
                    members.append(MeshSolid(p.points, p.tris, "heatbox"))   # šroub vyčnívá ze dna
            self.solids["heatbox"] = [members[0] if len(members) == 1 else UnionSolid(members, "heatbox")]
        self.solids["interier"] = [MeshSolid(p.points, p.tris, "interier") for p in plat.parts_of("interier")]
        self.solids["podvozek"] = [MeshSolid(p.points, p.tris, p.category) for p in plat.parts
                                   if p.category in CHASSIS]
        # největší vzdálenost povrchu heatboxu od středu otáčení (délka oblouku při otáčení)
        self.reach = {"heatbox": max((float(np.linalg.norm(s.samples - self.pivot, axis=1).max())
                                      for s in self.solids["heatbox"]), default=1.0)}

    def depths(self, poses, cat=None, limits=None, points=False):
        """{(a, b): (hloubka, štítek dílu podvozku nebo druhého dílu[, body])} pro dvojice dílů (s dílem cat).
        limits {(a, b): mez}: skončit u první dvojice, která mez překročí."""
        res = {}
        for a, b in PAIRS:
            if cat is not None and cat not in (a, b):
                continue
            stop = None if limits is None else limits.get((a, b))
            worst, lab, pts = 0.0, None, []
            for A in self.solids[a]:
                for B in self.solids[b]:
                    r = pair_depth(A, poses.get(a, _ID), B, poses.get(b, _ID), stop=stop, points=points)
                    d = r[0] if points else r
                    if points and len(r[1]):
                        pts.append(r[1])
                    if d > worst:
                        worst, lab = d, (B.label if b == "podvozek" else b if cat == a else a)
                    if stop is not None and worst > stop:
                        break
                if stop is not None and worst > stop:
                    break
            res[(a, b)] = (worst, lab, np.vstack(pts) if pts else np.zeros((0, 3))) if points else (worst, lab)
            if stop is not None and worst > stop:
                break
        return res


_CACHE = {}
_LOCK = threading.Lock()


def get(plat, build=True):
    """Collider platformy (staví se jednou; build=False: jen je-li hotový)."""
    if plat is None:
        return None
    key = id(plat)
    c = _CACHE.get(key)
    if c is not None and c[0] is plat:
        return c[1]
    if not build:
        return None
    with _LOCK:
        c = _CACHE.get(key)
        if c is not None and c[0] is plat:
            return c[1]
        col = Collider(plat)
        _CACHE.clear()
        _CACHE[key] = (plat, col)
        return col


def prepare(plat):
    """Postavit collider na pozadí (po načtení platformy), ať je hotový před prvním posunem dílu."""
    threading.Thread(target=get, args=(plat,), daemon=True).start()


def poses_of(design):
    """Polohy pohyblivých dílů návrhu (geometry.Design)."""
    return {"heatbox": design.part_pose("heatbox"), "interier": design.part_pose("interier")}


def default_layout(col):
    """Výchozí rozmístění nového modelu bez kolizí. Interiér stojí uprostřed mezi koly, kde je nejdál od podběhů,
    a jen tak vysoko, aby prošel nad držáky náprav (v poloze z platformy leží kousek v předním držáku; odsunutý za něj
    by zase zasahoval do zadních podběhů). O stejný kus má nový model vyšší střechu (geometry.fresh_defaults). Když
    to nejde, odsune se z polohy v platformě nejmenším posunem – stejně jako pak heatbox."""
    if col._default is None:
        poses = {"heatbox": Pose((0, 0, 0), (0, 0, 0), col.pivot), "interier": Pose((0, 0, 0))}
        lay = {"interier": [0.0, 0.0, 0.0], "heatbox": [0.0, 0.0, 0.0]}
        for cat, others in (("interier", [("interier", "podvozek")]), ("heatbox", None)):
            if not col.solids[cat]:
                continue
            off = None
            if cat == "interier" and col.middle is not None:
                off, _ = resolve(col, dict(poses, interier=Pose((col.middle, 0, 0))), cat, others, LIFT, axes=(2,))
            if off is None:
                off, _ = resolve(col, poses, cat, others)
            if off is not None:
                lay[cat] = [float(v) for v in off]
                poses[cat] = Pose(off, poses[cat].rot, poses[cat].c0)
        col._default = lay
    return {k: list(v) for k, v in col._default.items()}


# ------------------------------------------------------------------ hlídání pohybu
def _key(poses):
    return tuple((k, tuple(np.round(p.off, 3)), tuple(np.round(p.rot, 3))) for k, p in sorted(poses.items()))


def _depths_cached(col, poses, cat):
    key = (cat, _key(poses))
    for k, v in col._memo:
        if k == key:
            return v
    return col.depths(poses, cat)


def _limits(col, poses, cat):
    """Meze hloubky průniku pro dvojice s dílem cat: dotyk (TOL), u dílu, který už koliduje, dosavadní hloubka
    (bez rezervy – průnik se tak nemůže po krocích zvětšovat)."""
    return {k: max(TOL, v[0]) for k, v in _depths_cached(col, poses, cat).items()}


def _blocked(col, poses, cat, pose, lim):
    """Překážka (štítek dílu), když by díl cat v poloze pose překročil meze lim, jinak None."""
    P = dict(poses)
    P[cat] = pose
    res = col.depths(P, cat, limits=lim)
    for k, v in res.items():
        if v[0] > lim[k]:
            return v[1] or "díl"
    col._memo = ([((cat, _key(P)), res)] + col._memo)[:6]     # volná poloha: příští krok z ní začne
    return None


def _search(test, K, jump, coarse):
    """Největší volné k z 0..K (test(k) → překážka nebo None; k = 0 je současná poloha – volná).
    jump=False: spojitě od 0 po coarse krocích (neprojde skrz tenký díl), pak půlení;
    jump=True: K, je-li volné, jinak nejbližší volné k před ním. Vrací (k, překážka)."""
    if K <= 0:
        return 0, None
    coarse = max(int(coarse), 1)
    if jump:
        hit = test(K)
        if hit is None:
            return K, None
        hi, k = K, K - coarse
        while k > 0:
            h = test(k)
            if h is None:
                break
            hi, k = k, k - coarse
        lo = max(k, 0)
    else:
        lo, hit, k = 0, None, min(coarse, K)
        while True:
            h = test(k)
            if h is not None:
                hit, hi = h, k
                break
            lo = k
            if k == K:
                return K, None
            k = min(k + coarse, K)
        if lo == 0 and hi > 1:                     # díl už se dotýká – většinou nejde ani o krok
            h = test(1)
            if h is not None:
                return 0, h
            lo = 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        h = test(mid)
        if h is None:
            lo = mid
        else:
            hi, hit = mid, h
    return lo, hit


RES = 0.1            # rozlišení posunu [mm] (offset se ukládá po 0,1 mm)
RES_DEG = 0.05       # rozlišení otočení při hlídání [°]


def move_limit(col, poses, cat, target, drag=False):
    """Posun dílu cat na offset target s ohledem na kolize. poses: současné polohy (pose.Pose) dílů.
    drag: tažení myší – po osách (od největšího posunu), každá spojitě až k dotyku, takže díl po ploše klouže;
    jinak přímo na cíl, nebo na nejbližší volnou polohu před ním. Vrací (offset po 0,1 mm, překážka nebo None)."""
    cur = poses[cat]
    old = np.round(np.asarray(cur.off, float), 1)
    target = np.round(np.asarray(target, float), 1)
    if np.abs(target - old).max() < 1e-9:
        return old, None
    lim = _limits(col, poses, cat)

    def free(off):
        return _blocked(col, poses, cat, Pose(off, cur.rot, cur.c0), lim)

    coarse = STEP / RES
    if not drag:
        dv = target - old
        K = int(np.ceil(np.abs(dv).max() / RES - 1e-9))
        k, hit = _search(lambda k: free(np.round(old + dv * k / K, 1)), K, True, coarse)
        return np.round(old + dv * k / K, 1), hit
    p, hit = old.copy(), None
    for _ in range(2):                              # druhé kolo: osa zablokovaná před posunem v jiné ose
        rest = target - p
        if np.abs(rest).max() < RES / 2:
            break
        for ax in np.argsort(-np.abs(rest)):
            K = int(round(abs(rest[ax]) / RES))
            if K == 0:
                continue
            e = np.zeros(3)
            e[ax] = np.sign(rest[ax]) * RES
            a = p.copy()
            k, h = _search(lambda k: free(np.round(a + k * e, 1)), K, False, coarse)
            p = np.round(a + k * e, 1)
            hit = hit or h
        if hit is None:
            break
    return p, hit


def _axis_angle(M):
    """Osa a úhel [rad] otočení M."""
    c = np.clip((np.trace(M) - 1.0) / 2.0, -1.0, 1.0)
    th = float(np.arccos(c))
    if th < 1e-9:
        return np.array([1.0, 0.0, 0.0]), 0.0
    if np.pi - th > 1e-4:
        a = np.array([M[2, 1] - M[1, 2], M[0, 2] - M[2, 0], M[1, 0] - M[0, 1]]) / (2 * np.sin(th))
    else:                                         # 180°: osa z (M + I) / 2
        B = (M + np.eye(3)) / 2
        a = B[int(np.argmax(np.diag(B)))]
    return a / np.linalg.norm(a), th


def _rodrigues(a, th):
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + np.sin(th) * K + (1 - np.cos(th)) * K @ K


def rotate_limit(col, poses, cat, rot, drag=False):
    """Otočení dílu cat na úhly rot [°] (pose.rot_matrix) s ohledem na kolize – po oblouku z dosavadního
    otočení. Vrací (úhly [°], překážka nebo None)."""
    from .pose import euler_deg
    cur = poses[cat]
    R0, R1 = cur.R, rot_matrix(rot)
    a, th = _axis_angle(R1 @ R0.T)
    rot = euler_deg(R1)
    if th < 1e-9:
        return rot, None
    lim = _limits(col, poses, cat)
    K = int(np.ceil(np.degrees(th) / RES_DEG - 1e-9))

    def ang(k):
        return rot if k >= K else euler_deg(_rodrigues(a, th * k / K) @ R0)

    def free(k):
        return _blocked(col, poses, cat, Pose(cur.off, ang(k), cur.c0), lim)

    coarse = STEP / (col.reach.get(cat, 50.0) * np.radians(RES_DEG))
    k, hit = _search(free, K, not drag, coarse)
    return ang(k), hit


def resolve(col, poses, cat, others=None, reach=150.0, tol=0.02, axes=None):
    """Nejmenší posun dílu cat (v osách axes, jinak ve všech, kde jde posouvat) z kolize s ostatními díly –
    (offset, None), nebo (None, překážka), když se do reach mm nenajde. others: dvojice, které se mají brát v úvahu.
    tol: přísnější než TOL – odsunutý díl se druhého jen dotýká, nepřesahuje do něj."""
    cur = poses[cat]
    old = np.round(np.asarray(cur.off, float), 1)
    lim = {k: tol for k in col.depths(poses, cat)}
    if others is not None:
        lim = {k: (tol if k in others else np.inf) for k in lim}

    def free(off):
        return _blocked(col, poses, cat, Pose(off, cur.rot, cur.c0), lim)

    if free(old) is None:
        return old, None
    best, hit = None, None
    for ax in axes or MOVABLE.get(cat, (0, 1, 2)):
        for sg in (1.0, -1.0):
            e = np.zeros(3)
            e[ax] = sg
            prev, t, found = 0.0, 0.5, None
            while t <= reach:
                h = free(old + t * e)
                if h is None:
                    found = t
                    break
                hit = h
                prev, t = t, t * 1.5 if t >= 4 else t + 0.5
            if found is None or (best is not None and found >= best[0]):
                continue
            lo, hi = prev, found                     # hi volné, lo ne
            for _ in range(8):
                mid = (lo + hi) / 2
                if free(old + mid * e) is None:
                    hi = mid
                else:
                    lo = mid
            c = np.round(old + np.ceil(hi * 10 - 1e-6) / 10 * e, 1)
            if free(c) is not None:
                c = np.round(c + 0.1 * e, 1)
            if free(c) is None:
                best = (float(np.abs(c - old).max()), c)
    if best is None:
        return None, hit
    return best[1], None


def summary(col, poses, points=False):
    """Kolize v návrhu: [(díl, druhý díl / díl podvozku, hloubka[, body])] pro dvojice hlouběji než TOL."""
    out = []
    for (a, b), v in col.depths(poses, points=points).items():
        if v[0] > TOL:
            other = v[1] if b == "podvozek" else b
            out.append((a, other, v[0]) + ((v[2],) if points else ()))
    return out
