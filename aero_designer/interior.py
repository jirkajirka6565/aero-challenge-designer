"""Interiér v karoserii: jak daleko je jeho povrch od povrchu auta a kde z něj vyčnívá (červené vyznačení ve 3D,
podklad pro automatickou opravu tvaru – fairing.fit_interior).

Vzdálenost se počítá ve svislých příčných řezech karoserie po RES mm a mezi nimi lineárně. V šikmém místě (čelní
sklo, konec podběhu) je v řezu větší než kolmo k ploše, proto se zmenší podle sklonu plochy. Auto i interiér jsou
souměrné, stačí pravá polovina.
"""
import numpy as np

RES = 1.0            # rozteč řezů karoserie [mm]
SHOW = 0.05          # menší přesah se neukazuje (zaokrouhlení) [mm]
NEAR = 8.0           # trojúhelníky interiéru (do 8 mm) dál od povrchu ven zasahovat nemůžou, jemně se dělí jen bližší
BATCH = 1500         # kolik bodů se měří najednou (pole se pak vejdou do mezipaměti procesoru)

_SKIN = {}


def skin(plat):
    """Povrch interiéru v platformě: (vrcholy, trojúhelníky, středy hran, čísla středů hran 01, 12 a 20 trojúhelníků).
    Čísla středů pokračují za vrcholy. Bez interiéru prázdné."""
    hit = _SKIN.get(id(plat))
    if hit is None or hit[0] is not plat:
        P, T = np.zeros((0, 3)), np.zeros((0, 3), int)
        if plat.parts_of("interier"):
            from .rules import _surface
            m = _surface(plat, "interier").triangulate()
            P, T = np.asarray(m.points, float), np.asarray(m.faces).reshape(-1, 4)[:, 1:]
        E, inv = np.unique(np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1), axis=0,
                           return_inverse=True)
        hit = (plat, P, T, (P[E[:, 0]] + P[E[:, 1]]) / 2, len(P) + inv.reshape(3, -1).T)
        _SKIN.clear()
        _SKIN[id(plat)] = hit
    return hit[1:]


class Slices:
    """Svislé řezy pravou polovinou karoserie v rozsahu x0–x1 (po res mm) pro rychlé měření vzdáleností."""

    def __init__(self, design, x0, x1, res=RES, arches=True):
        a, b = design.xf + 0.05, design.xr - 0.05
        lo, hi = max(float(x0), a), min(float(x1), b)
        self.ends = (a, b)
        n = max(int(np.ceil((hi - lo) / res)), 1) + 1 if hi > lo else 0
        self.xs = np.linspace(lo, hi, n) if n else np.zeros(0)
        if not n:
            return
        G = design.slice_grid(self.xs, arches=arches)
        self.R = G[:, : G.shape[1] // 2 + 1, 1:].copy()            # od spodku v ose k vrchu v ose
        self.R[:, :, 0] = np.maximum(self.R[:, :, 0], 0.0)
        # jak rychle se řez po délce auta mění (pro sklon plochy)
        self.D = np.gradient(self.R, self.xs, axis=0) if n > 2 else np.zeros_like(self.R)
        self.V = np.diff(self.R, axis=1)
        self.L2 = np.maximum((self.V ** 2).sum(axis=2), 1e-12)

    def clearance(self, P, full=False):
        """Vzdálenost bodů P od povrchu [mm]: kladná uvnitř karoserie, záporná venku. full: navíc (řez, úsek obvodu,
        poloha na úseku) nejbližšího místa pro každý bod. Strana a největší přesah sedí na 0,1 mm, vůle uvnitř ale
        u hran podběhů vychází i o 4 mm jinak – tam ji měřit přesně, nebo bez nich (arches=False)."""
        P = np.asarray(P, float).reshape(-1, 3)
        x, n = P[:, 0], len(self.xs)
        out = np.minimum(self.ends[1] - x, x - self.ends[0])       # před čelem a za zádí: podélně
        near, where = np.full((len(P), 2), -1), np.zeros(len(P))
        if n:
            q = np.column_stack([np.maximum(np.abs(P[:, 1]), 1e-6), P[:, 2]])
            f = np.interp(x, self.xs, np.arange(n))
            i = np.minimum(f.astype(int), max(n - 2, 0))
            w = f - i
            j = np.minimum(i + 1, n - 1)
            a, b = self._measure(i, q), self._measure(j, q)
            inside = (x > self.ends[0]) & (x < self.ends[1])
            out = np.where(inside, a[0] * (1 - w) + b[0] * w, out)
            first = w < 0.5
            near = np.where(first[:, None], np.column_stack([i, a[1]]), np.column_stack([j, b[1]]))
            where = np.where(first, a[2], b[2])
        return (out, near, where) if full else out

    def _measure(self, i, q):
        """Vzdálenost bodů q (y, z) od řezů i (pro každý bod jeho řez), kladná uvnitř, úsek obvodu a poloha na něm."""
        res = [self._ring(i[k: k + BATCH], q[k: k + BATCH]) for k in range(0, len(q), BATCH)]
        return [np.concatenate(c) for c in zip(*res)] if res else [np.zeros(0), np.zeros(0, int), np.zeros(0)]

    def _ring(self, i, q):
        y0, z0 = self.R[i, :-1, 0], self.R[i, :-1, 1]
        vy, vz, L2 = self.V[i, :, 0], self.V[i, :, 1], self.L2[i]
        dy, dz = q[:, 0:1] - y0, q[:, 1:2] - z0
        t = np.clip((dy * vy + dz * vz) / L2, 0.0, 1.0)
        dist = (dy - t * vy) ** 2 + (dz - t * vz) ** 2
        seg = np.argmin(dist, axis=1)
        row = np.arange(len(q))
        dist, t = np.sqrt(dist[row, seg]), t[row, seg]
        # uvnitř / venku: kolikrát polopřímka z bodu ven (+y) protne obrys řezu
        cross = (dz >= 0) != (dz >= vz)
        side = dz * vy - dy * vz                                   # průsečík leží vpravo od bodu: y0 + dz / vz · vy > y
        inside = (cross & ((side > 0) == (vz > 0))).sum(axis=1) % 2 == 1
        # sklon plochy k ose auta: rychlost řezu ve směru jeho normály
        D, s = self.D[i, seg] * (1 - t[:, None]) + self.D[i, seg + 1] * t[:, None], np.sqrt(L2[row, seg])
        v = (D[:, 0] * vz[row, seg] - D[:, 1] * vy[row, seg]) / s
        return np.where(inside, dist, -dist) / np.sqrt(1.0 + v * v), seg, t


def outside(design, plat):
    """Část povrchu interiéru, která z karoserie vyčnívá: (síť v souřadnicích platformy nebo None, největší přesah
    [mm])."""
    import pyvista as pv
    P, T, C, M = skin(plat)
    if not len(P):
        return None, 0.0
    pose = design.part_pose("interier")
    Q = pose.apply(P)
    cuts = Slices(design, Q[:, 0].min(), Q[:, 0].max())
    d = np.r_[cuts.clearance(Q), np.full(len(C), np.inf)]
    near = (d[T] < NEAR).any(axis=1)
    mid = np.unique(M[near])
    if len(mid):
        d[mid] = cuts.clearance(pose.apply(C[mid - len(P)]))
    worst = float(max(-d.min(), 0.0))
    if worst <= SHOW:
        return None, 0.0
    T, M = T[near], M[near]
    fine = np.vstack([np.column_stack(c) for c in ((T[:, 0], M[:, 0], M[:, 2]), (M[:, 0], T[:, 1], M[:, 1]),
                                                   (M[:, 2], M[:, 1], T[:, 2]), (M[:, 0], M[:, 1], M[:, 2]))])
    fine = fine[(d[fine] < -SHOW).any(axis=1)]
    m = pv.PolyData(np.vstack([P, C]), np.column_stack([np.full(len(fine), 3), fine]).ravel())
    m.point_data["d"] = np.minimum(d, 1e3)
    m = m.clip_scalar(scalars="d", value=-SHOW, invert=True)
    m.clear_data()
    return (m if m.n_cells else None), worst
