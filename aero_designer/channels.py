"""Vzduchové kanály: trubice mezi vstupem a výstupem proudu vzduchu.

Kanál je určen body vstupu a výstupu (volné body, nebo otvor heatboxu), body trasy (tvar z boku
a z půdorysu) a průřezy (uzavřené křivky v rovině kolmé na osu kanálu). Volitelně kanál obepíná
celý heatbox – v místě heatboxu se automaticky vloží průřez kolem krychle s danou mezerou.

Souřadnice průřezu: (u, v) v mm, v = „nahoru“ (u kanálu vedeného podél x je to z), u = v × tečna
(u kanálu vedeného dozadu je to +y, tedy stejně jako v pohledu Čelo).
"""
import copy

import numpy as np

NS = 120             # vzorky po délce kanálu
RING = 48            # body po obvodu průřezu
DEFAULT_R = 8.0      # výchozí poloměr kanálu [mm]
# Kanál a jeho zrcadlo těsně vedle sebe u osy auta: s přesahem přes osu do TOUCH se jen dotýkají a dostanou mezi sebe
# přepážku (tloušťka DIVIDER, u sacího hrdla jako jeho stěna), s větším se spojí do jednoho.
TOUCH, DIVIDER = 1.0, 1.0
PORT_SIDES = {
    "-x": (0, -1.0, "přední stěna (−x)"),
    "+x": (0, 1.0, "zadní stěna (+x)"),
    "-y": (1, -1.0, "levý bok (−y)"),
    "+y": (1, 1.0, "pravý bok (+y)"),
    "top": (2, 1.0, "víko (+z)"),
}


# ---------------------------------------------------------------- otvory heatboxu
def _components(mask):
    """Souvislé oblasti True v 2D masce (4-okolí) jako seznam polí indexů (i, j)."""
    lab = np.zeros(mask.shape, int)
    comps = []
    H, W = mask.shape
    for i0, j0 in zip(*np.nonzero(mask)):
        if lab[i0, j0]:
            continue
        cid = len(comps) + 1
        lab[i0, j0] = cid
        stack, cells = [(i0, j0)], []
        while stack:
            i, j = stack.pop()
            cells.append((i, j))
            for a, b in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                if 0 <= a < H and 0 <= b < W and mask[a, b] and not lab[a, b]:
                    lab[a, b] = cid
                    stack.append((a, b))
        comps.append(np.array(cells))
    return comps


def _inside(pd, surface):
    """Maska bodů uvnitř uzavřeného povrchu (pyvista 0.47+ i starší)."""
    try:
        sel = pd.select_interior_points(surface, check_surface=False)
        return np.asarray(sel["selected_points"]).astype(bool)
    except Exception:  # noqa: BLE001
        sel = pd.select_enclosed_points(surface, tolerance=1e-6, check_surface=False)
        return np.asarray(sel["SelectedPoints"]).astype(bool)


PORT_MIN_AREA = 50.0      # otvor pro kanál má aspoň tuto plochu [mm²] (Ø16 = 201 mm², dráty Ø3,2 = 8 mm²)


def heatbox_ports(plat):
    """Otvory ve stěnách heatboxu: [{key, label, c (3,), n (3,), r}] v souřadnicích platformy (bez posunu)."""
    if plat is None:
        return []
    cached = getattr(plat, "_hb_ports", None)
    if cached is not None:
        return cached
    ports = []
    parts = [p for p in plat.parts_of("heatbox") if not getattr(p, "inner", False)]   # jen stěny (bez hotendu)
    if parts:
        import pyvista as pv
        V, F, off = [], [], 0
        for p in parts:
            V.append(p.points)
            F.append(np.column_stack([np.full(len(p.tris), 3), p.tris + off]).ravel())
            off += len(p.points)
        mesh = pv.PolyData(np.vstack(V), np.concatenate(F))
        lo, hi = mesh.points.min(axis=0), mesh.points.max(axis=0)
        step = 0.5
        for key, (ax, sgn, label) in PORT_SIDES.items():
            o = [a for a in range(3) if a != ax]
            g0 = np.arange(lo[o[0]] + step / 2, hi[o[0]], step)
            g1 = np.arange(lo[o[1]] + step / 2, hi[o[1]], step)
            A, B = np.meshgrid(g0, g1, indexing="ij")
            P = np.zeros((A.size, 3))
            P[:, ax] = (hi[ax] if sgn > 0 else lo[ax]) - sgn * 0.6     # uvnitř stěny
            P[:, o[0]] = A.ravel()
            P[:, o[1]] = B.ravel()
            inside = _inside(pv.PolyData(P), mesh)
            empty = ~inside.reshape(A.shape)
            for comp in _components(empty):
                i, j = comp[:, 0], comp[:, 1]
                if i.min() == 0 or j.min() == 0 or i.max() == A.shape[0] - 1 or j.max() == A.shape[1] - 1:
                    continue                      # okolí krabice, ne otvor ve stěně
                area = len(comp) * step * step
                if area < PORT_MIN_AREA:
                    continue                      # otvory pro dráty a šroub – utěsněné, kanál do nich nevede
                c = np.zeros(3)
                c[ax] = hi[ax] if sgn > 0 else lo[ax]
                c[o[0]] = float(A[i, j].mean())
                c[o[1]] = float(B[i, j].mean())
                n = np.zeros(3)
                n[ax] = sgn
                k = key if not any(pp["key"] == key for pp in ports) else "%s%d" % (key, len(ports))
                ports.append({"key": k, "side": key, "label": label, "c": c, "n": n,
                              "r": float(np.sqrt(area / np.pi))})
    plat._hb_ports = ports
    return ports


# ---------------------------------------------------------------- tvary průřezů
def circle_pts(r=DEFAULT_R, n=8):
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return [[round(float(r * np.cos(t)), 3), round(float(r * np.sin(t)), 3)] for t in a]


def ellipse_pts(w, h, n=8):
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return [[round(float(w / 2 * np.cos(t)), 3), round(float(h / 2 * np.sin(t)), 3)] for t in a]


def rect_pts(w, h, r=None, dense=False):
    """Zaoblený obdélník jako řídicí body. dense=True: přesný tvar (automatický průřez kolem heatboxu)."""
    hw, hh = w / 2.0, h / 2.0
    r = min(max(r if r is not None else 0.25 * min(w, h), 0.3), 0.49 * min(w, h))
    angs = np.linspace(0, 90, 7) if dense else (0, 45, 90)

    def corner(cx, cy, a0):
        return [[cx + r * np.cos(np.radians(a0 + da)), cy + r * np.sin(np.radians(a0 + da))] for da in angs]

    def side(p0, p1):
        if not dense:
            return [[(p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2]]
        n = max(2, int(np.hypot(p1[0] - p0[0], p1[1] - p0[1]) / 3))
        return [[p0[0] + (p1[0] - p0[0]) * k / n, p0[1] + (p1[1] - p0[1]) * k / n] for k in range(1, n)]
    c1, c2 = corner(hw - r, hh - r, 0), corner(-hw + r, hh - r, 90)
    c3, c4 = corner(-hw + r, -hh + r, 180), corner(hw - r, -hh + r, 270)
    pts = (side(c4[-1], c1[0]) + c1 + side(c1[-1], c2[0]) + c2 + side(c2[-1], c3[0]) + c3
           + side(c3[-1], c4[0]) + c4)
    # začátek na kladné ose u (kvůli prolnutí průřezů bez zkroucení)
    k0 = int(np.argmax([x - 3 * abs(y) for x, y in pts]))
    pts = pts[k0:] + pts[:k0]
    return _dedupe([[round(float(x), 3), round(float(y), 3)] for x, y in pts])


def _dedupe(pts):
    out = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) + abs(p[1] - out[-1][1]) > 0.05:
            out.append(p)
    if len(out) > 2 and abs(out[0][0] - out[-1][0]) + abs(out[0][1] - out[-1][1]) < 0.05:
        out.pop()
    return out


def closed_dense(pts, per=12):
    """Uzavřená hladká křivka (centripetální Catmull-Rom) přes řídicí body (n,2)."""
    P = np.asarray(pts, float)
    n = len(P)
    if n < 3:
        return P.copy()
    out = []
    for i in range(n):
        p0, p1, p2, p3 = P[(i - 1) % n], P[i], P[(i + 1) % n], P[(i + 2) % n]
        out.append(_cr(p0, p1, p2, p3, per))
    return np.vstack(out)


def _cr(p0, p1, p2, p3, n):
    def tj(ti, a, b):
        return ti + max(np.linalg.norm(b - a), 1e-6) ** 0.5
    t0 = 0.0
    t1 = tj(t0, p0, p1)
    t2 = tj(t1, p1, p2)
    t3 = tj(t2, p2, p3)
    t = np.linspace(t1, t2, n, endpoint=False)[:, None]
    a1 = (t1 - t) / (t1 - t0) * p0 + (t - t0) / (t1 - t0) * p1
    a2 = (t2 - t) / (t2 - t1) * p1 + (t - t1) / (t2 - t1) * p2
    a3 = (t3 - t) / (t3 - t2) * p2 + (t - t2) / (t3 - t2) * p3
    b1 = (t2 - t) / (t2 - t0) * a1 + (t - t0) / (t2 - t0) * a2
    b2 = (t3 - t) / (t3 - t1) * a2 + (t - t1) / (t3 - t1) * a3
    return (t2 - t) / (t2 - t1) * b1 + (t - t1) / (t2 - t1) * b2


def poly_area(R):
    x, y = R[:, 0], R[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def ring_samples(pts, m=RING):
    """Průřez převzorkovaný na m bodů: proti směru hodinových ručiček, začátek na kladné ose u."""
    D = closed_dense(pts)
    if poly_area(D) < 0:
        D = D[::-1]
    c = D.mean(axis=0)
    # začátek: průsečík s paprskem +u ze středu (nejvzdálenější), jinak bod s největším u
    k0 = int(np.argmax(D[:, 0] - 3.0 * np.abs(D[:, 1] - c[1])))
    D = np.roll(D, -k0, axis=0)
    D = np.vstack([D, D[:1]])
    d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(D, axis=0), axis=1))]
    s = np.linspace(0, d[-1], m, endpoint=False)
    return np.column_stack([np.interp(s, d, D[:, 0]), np.interp(s, d, D[:, 1])])


MIRROR = np.array([1.0, -1.0, 1.0])     # zrcadlení podle osy auta (rovina y = 0)
MIRROR_BLEND = (12.0, 60.0)             # zrcadlená kopie: plný posun na otvor do 12 mm od heatboxu, pak 60 mm přechod


def sec_full(sec):
    """Řídicí body celého průřezu. Symetrický průřez má uloženou jen pravou polovinu
    (od spodního bodu na ose přes pravou stranu k hornímu bodu na ose), levá se zrcadlí."""
    pts = [list(map(float, q)) for q in sec["pts"]]
    if not sec.get("sym") or len(pts) < 2:
        return pts
    a = float(sec.get("axis", 0.0))
    return pts + [[2 * a - u, v] for u, v in reversed(pts[1:-1])]


def make_sym(pts):
    """Celý průřez -> (pravá polovina, osa): svislá osa prochází středem průřezu."""
    D = closed_dense(pts, per=16)
    if poly_area(D) < 0:
        D = D[::-1]
    a = float((D[:, 0].max() + D[:, 0].min()) / 2)
    n = len(D)
    cross = []
    for i in range(n):
        p0, p1 = D[i], D[(i + 1) % n]
        if (p0[0] - a) * (p1[0] - a) < 0 or p0[0] == a:
            f = 0.0 if p0[0] == a else (a - p0[0]) / (p1[0] - p0[0])
            cross.append((i, p0[1] + f * (p1[1] - p0[1])))
    if len(cross) < 2:
        return [[a, D[:, 1].min()], [D[:, 0].max(), float(D[:, 1].mean())], [a, D[:, 1].max()]], a
    ib, vb = min(cross, key=lambda c: c[1])
    it, vt = max(cross, key=lambda c: c[1])
    seg = [[a, vb]]
    i = (ib + 1) % n
    while i != (it + 1) % n:
        seg.append(list(D[i]))
        i = (i + 1) % n
    seg.append([a, vt])
    seg = np.array(seg)
    d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(seg, axis=0), axis=1))]
    k = max(3, (len(pts) + 1) // 2 + 1)
    s = np.linspace(0, d[-1], k)
    half = np.column_stack([np.interp(s, d, seg[:, 0]), np.interp(s, d, seg[:, 1])])
    half[0, 0] = half[-1, 0] = a
    half[1:-1, 0] = np.maximum(half[1:-1, 0], a)
    return [[round(float(u), 3), round(float(v), 3)] for u, v in half], round(a, 3)


def set_sym(sec, on):
    """Zapne/vypne symetrii průřezu (převod mezi celým tvarem a polovinou)."""
    if on and not sec.get("sym"):
        half, a = make_sym(sec["pts"])
        sec["pts"], sec["axis"], sec["sym"] = half, a, True
    elif not on and sec.get("sym"):
        sec["pts"] = [[round(u, 3), round(v, 3)] for u, v in sec_full(sec)]
        sec["sym"] = False
        sec.pop("axis", None)


def shape_size(pts):
    P = np.asarray(pts, float)
    D = closed_dense(P)
    return float(D[:, 0].max() - D[:, 0].min()), float(D[:, 1].max() - D[:, 1].min())


# ---------------------------------------------------------------- data
def new_channel(name, a, b, port_a=None, port_b=None, r_a=DEFAULT_R, r_b=DEFAULT_R):
    return {
        "name": name,
        "a": {"p": [round(float(v), 2) for v in a], "port": port_a},
        "b": {"p": [round(float(v), 2) for v in b], "port": port_b},
        "path": [],
        "secs": [{"t": 0.0, "pts": circle_pts(r_a)}, {"t": 1.0, "pts": circle_pts(r_b)}],
        "wrap": {"on": False, "gap": 4.0, "r": 6.0},
        "mirror": False,
    }


def next_name(items):
    names = {c.get("name") for c in items}
    i = 1
    while "K%d" % i in names:
        i += 1
    return "K%d" % i


def deep(d):
    return copy.deepcopy(d)


# ---------------------------------------------------------------- vyhodnocený kanál
def _hermite_path(P, D):
    """Hladká osa přes body P (k,3); D[i] = pevný směr tečny v bodě (jednotkový) nebo None."""
    k = len(P)
    h = np.maximum(np.linalg.norm(np.diff(P, axis=0), axis=1), 1e-6)
    M = np.zeros_like(P)
    for i in range(k):
        if D[i] is not None:
            M[i] = D[i]
        elif i == 0:
            M[i] = (P[1] - P[0]) / h[0]
        elif i == k - 1:
            M[i] = (P[-1] - P[-2]) / h[-1]
        else:
            M[i] = (P[i + 1] - P[i - 1]) / (h[i - 1] + h[i])
    # volné konce: přirozená tečna (nekroutí se k pevnému sousedovi)
    if k > 2:
        if D[0] is None:
            M[0] = 1.5 * (P[1] - P[0]) / h[0] - 0.5 * M[1]
        if D[-1] is None:
            M[-1] = 1.5 * (P[-1] - P[-2]) / h[-1] - 0.5 * M[-2]
    segs, knot_idx = [], [0]
    for i in range(k - 1):
        n = max(6, int(h[i] / 1.5))
        t = np.linspace(0, 1, n, endpoint=False)[:, None]
        t2, t3 = t * t, t * t * t
        seg = ((2 * t3 - 3 * t2 + 1) * P[i] + (t3 - 2 * t2 + t) * h[i] * M[i]
               + (-2 * t3 + 3 * t2) * P[i + 1] + (t3 - t2) * h[i] * M[i + 1])
        segs.append(seg)
        knot_idx.append(knot_idx[-1] + n)
    segs.append(P[-1:])
    return np.vstack(segs), knot_idx


def _frames(C, V0=None):
    """Tečny a rotačně minimální rámce (double reflection) podél lomené čáry C (n,3).
    V0: počáteční směr „nahoru“ (u větve navazuje na rámec mateřského kanálu)."""
    T = np.gradient(C, axis=0)
    T /= np.maximum(np.linalg.norm(T, axis=1, keepdims=True), 1e-9)
    up = np.array([0.0, 0.0, 1.0]) if V0 is None else np.asarray(V0, float)
    if abs(np.dot(T[0], up)) > 0.9:
        up = np.array([1.0, 0.0, 0.0])
    v0 = up - np.dot(up, T[0]) * T[0]
    v0 /= np.linalg.norm(v0)
    # postupný přenos rámce – v obyčejných floatech (numpy na trojicích je tu řádově pomalejší)
    Cl, Tl = C.tolist(), T.tolist()
    vx, vy, vz = (float(q) for q in v0)
    out = [(vx, vy, vz)]
    for i in range(len(Cl) - 1):
        (ax, ay, az), (bx, by, bz) = Cl[i], Cl[i + 1]
        dx, dy, dz = bx - ax, by - ay, bz - az
        c1 = dx * dx + dy * dy + dz * dz
        if c1 < 1e-12:
            out.append((vx, vy, vz))
            continue
        t0x, t0y, t0z = Tl[i]
        t1x, t1y, t1z = Tl[i + 1]
        k = 2.0 / c1 * (dx * vx + dy * vy + dz * vz)
        rx, ry, rz = vx - k * dx, vy - k * dy, vz - k * dz
        k = 2.0 / c1 * (dx * t0x + dy * t0y + dz * t0z)
        ex, ey, ez = t1x - (t0x - k * dx), t1y - (t0y - k * dy), t1z - (t0z - k * dz)
        c2 = ex * ex + ey * ey + ez * ez
        if c2 > 1e-12:
            k = 2.0 / c2 * (ex * rx + ey * ry + ez * rz)
            rx, ry, rz = rx - k * ex, ry - k * ey, rz - k * ez
        k = rx * t1x + ry * t1y + rz * t1z
        rx, ry, rz = rx - k * t1x, ry - k * t1y, rz - k * t1z
        nrm = max((rx * rx + ry * ry + rz * rz) ** 0.5, 1e-9)
        vx, vy, vz = rx / nrm, ry / nrm, rz / nrm
        out.append((vx, vy, vz))
    V = np.array(out, float)
    U = np.cross(V, T)
    return T, U, V


class Channel:
    """Vyhodnocený kanál: osa, rámce, průřezy po délce a síť trubice."""

    def __init__(self, data, ports=(), hb_offset=(0, 0, 0), hb_box=None, resolver=None, surface=None):
        """hb_offset: posun heatboxu (3,) nebo jeho poloha pose.Pose (posun + otočení); hb_box: obalový kvádr
        heatboxu v souřadnicích platformy (bez posunu a otočení)."""
        self.data = data
        self.surface = surface
        self.naca = None
        self.name = data.get("name", "K")
        self.mirror = bool(data.get("mirror"))
        self.resolver = resolver
        self._join = {}
        for which in ("a", "b"):
            j = data[which].get("join")
            if j and resolver is not None:
                r = resolver(j.get("ch"), float(j.get("t", 1.0)))
                if r is not None:                  # bod, tečna, průřez a rámec na mateřském kanálu
                    self._join[which] = dict(zip(("C", "T", "R", "U", "V"), r), name=j.get("ch"),
                                             t=float(j.get("t", 1.0)))
        from .pose import Pose
        self.ports = {p["key"]: p for p in ports}
        self.pose = hb_offset if isinstance(hb_offset, Pose) else Pose(hb_offset)
        self.hb_off = self.pose.off
        self.hb_lbox = None if hb_box is None else (np.asarray(hb_box[0], float), np.asarray(hb_box[1], float))
        # osový obalový kvádr heatboxu v návrhu (u otočeného heatboxu obal otočeného kvádru)
        self.hb_box = None if hb_box is None else self.pose.aabb(*self.hb_lbox)
        w = data.get("wrap") or {}
        self.wrap = bool(w.get("on")) and self.hb_box is not None
        self.wrap_gap = float(w.get("gap", 4.0))
        self.wrap_r = float(w.get("r", 6.0))
        self._build()

    # --- konce
    def end(self, which):
        e = self.data[which]
        if which in self._join:
            return self._join[which]["C"].copy(), None, None
        port = e.get("port")
        if port and port in self.ports:
            P = self.ports[port]
            return self.pose.apply(P["c"]), self.pose.dir(P["n"]), P["r"]
        return np.asarray(e["p"], float), None, None

    def is_locked(self, which):
        return self.end_kind(which) != "free"

    def end_kind(self, which):
        if which in self._join:
            return "join"
        port = self.data[which].get("port")
        return "port" if port and port in self.ports else "free"

    def end_mode(self, which):
        """Typ otvoru volného konce: "cut" (výřez), "scoop" (sací hrdlo se stěnou), "naca" (zapuštěné sání)."""
        if self.end_kind(which) != "free":
            return "cut"
        m = self.data[which].get("mode", "cut")
        if m == "naca" and (which != "a" or self.surface is None):
            return "cut"
        return m if m in ("cut", "scoop", "naca") else "cut"

    def stub(self, which, r):
        """Délka rovného kusu kolmo ze stěny heatboxu u konce v otvoru (výchozí 1,4 r, aspoň 6 mm).
        Importované potrubí, které se hned od otvoru naklání, má kratší (uložené v datech konce)."""
        v = self.data[which].get("stub")
        return max(float(v), 0.5) if v is not None else max(1.4 * r, 6.0)

    def straight(self, which):
        """Konec v otvoru heatboxu vede nejdřív kolmo ze stěny (rovný kus). Vypnuté = kanál jde do otvoru
        přímo šikmo; průřez u stěny se pak upraví tak, aby šikmý řez stěnou byl přesně kruh otvoru."""
        return bool(self.data[which].get("straight", True))

    def oblique(self, which):
        """Úhel [°] mezi osou kanálu a kolmicí otvoru u konce v otvoru bez narovnání, jinak None."""
        if self.end_kind(which) != "port" or self.straight(which):
            return None
        n = self.end(which)[1]
        T = self.T[0] if which == "a" else -self.T[-1]
        return float(np.degrees(np.arccos(np.clip(abs(float(T @ n)), -1.0, 1.0))))

    def _oblique_ring(self, which):
        """Průřez kolmý na osu u šikmého konce: kruh otvoru promítnutý podél osy kanálu (elipsa zúžená ve směru
        naklonění), takže trubka protne stěnu heatboxu přesně v kruhu otvoru – bez schodu i mezery."""
        c, n, r = self.end(which)
        k = 0 if which == "a" else len(self.C) - 1
        T, U, V = self.T[k], self.U[k], self.V[k]
        tn = float(T @ n)
        if abs(tn) < 0.2:                       # skoro souběžně se stěnou – nejde rozumně napojit
            tn = 0.2 if tn >= 0 else -0.2
        base = np.asarray(ring_samples(circle_pts(r)), float)
        Pp = self.C[k] + U * base[:, 0:1] + V * base[:, 1:2]          # kruh kolmo na osu
        W = Pp - np.outer((Pp - c) @ n / tn, T)                       # ... podél osy na stěnu (elipsa)
        dW = W - c
        dW -= np.outer(dW @ n, n)
        W = c + dW / np.maximum(np.linalg.norm(dW, axis=1, keepdims=True), 1e-9) * r   # na kruh otvoru
        Q = W - np.outer((W - self.C[k]) @ T, T)                      # zpět do roviny kolmé na osu
        X = Q - self.C[k]
        return np.column_stack([X @ U, X @ V])

    def port_reach(self, which):
        """Šikmý konec v otvoru: o kolik [mm] prodloužit trubku podél osy, aby celý koncový průřez prošel
        rovinou stěny heatboxu (+1 mm překryv). U ostatních konců 0."""
        if self.oblique(which) is None:
            return 0.0
        c, n, _ = self.end(which)
        k = 0 if which == "a" else len(self.C) - 1
        T = self.T[k] if which == "a" else -self.T[k]        # osa směrem od otvoru ven
        h = float(((self.rings[k] - c) @ n).max())          # nejvyšší bod průřezu nad stěnou
        return 1.0 + max(h, 0.0) / max(abs(float(T @ n)), 0.2)

    def wall(self, which):
        return float(self.data[which].get("wall", 1.5))

    def join_parent(self, which):
        j = self.data[which].get("join")
        return j.get("ch") if (j and which in self._join) else None

    # --- osa
    def _knots(self):
        A, nA, rA = self.end("a")
        B, nB, rB = self.end("b")
        path = [np.asarray(p, float) for p in self.data.get("path", [])]
        P, D, src = [A], [self._join["a"]["T"] if "a" in self._join else None], [("a",)]
        self._V0 = self._join["a"]["V"] if "a" in self._join else None
        if self.end_mode("a") == "naca":
            # NACA: kanál začíná v hrdle rampy – horní hrana na povrchu, osa v polovině výšky průřezu
            S, n = self.surface(A)
            first = sorted(self.data.get("secs", []), key=lambda q: q["t"])
            w, h = shape_size(sec_full(first[0])) if first else (16.0, 8.0)
            nxt = np.asarray(path[0], float) if path else self.end("b")[0]
            d = nxt - A
            d -= np.dot(d, n) * n
            if np.linalg.norm(d) < 1e-6:
                d = np.array([1.0, 0.0, 0.0]) - n[0] * n
            d /= np.linalg.norm(d)
            ang = np.radians(float(np.clip(self.data["a"].get("naca_angle", 7.0), 2.0, 25.0)))
            lip = max(self.wall("a"), 0.3)                  # obruba nad hrdlem
            u = np.cross(n, d)
            # zakřivená karoserie (bok přechází ve střechu): okraje hrdla by po tečné rovině vylezly nad povrch –
            # změří se skutečná hloubka horní hrany hrdla po šířce a hrdlo se zanoří o chybějící kus
            top = A - n * lip
            dmin = lip
            for x in (-0.5, -0.25, 0.25, 0.5):
                Pt = top + u * (x * w)
                Si, ni = self.surface(Pt)
                dmin = min(dmin, float(np.dot(Si - Pt, ni)))
            extra = float(np.clip(lip - dmin, 0.0, 1.5 * h))
            Aeff = A - n * (h / 2 + lip + extra)
            h = h + lip + extra
            # za hrdlem kanál pokračuje ve sklonu rampy dovnitř karoserie (po tečně by na vypouklém boku vyšel ven)
            dd = d * np.cos(ang) - n * np.sin(ang)
            P[0] = Aeff
            D[0] = dd
            P.append(Aeff + dd * max(0.6 * h, 4.0))
            D.append(dd)
            src.append(("auto",))
            self._V0 = n
            self.naca = dict(A=A.copy(), n=n, s=d, u=u, W=w, H=h, L=h / np.tan(ang), sink=extra)
        if nA is not None and self.straight("a"):
            P.append(A + nA * self.stub("a", rA))
            D[0] = nA
            D.append(nA)
            src.append(("auto",))
        tail_P, tail_D, tail_s = [], [], []
        if nB is not None and self.straight("b"):
            tail_P.append(B + nB * self.stub("b", rB))
            tail_D.append(-nB)
            tail_s.append(("auto",))
        self.wrap_axis = None
        if self.wrap:
            # obtékání se počítá v rámci heatboxu (u otočeného heatboxu podél jeho vlastních os)
            lo, hi = self.hb_lbox
            c = (lo + hi) / 2
            half = (hi - lo) / 2
            d = self.pose.inv(B) - self.pose.inv(A)
            ax = int(np.argmax(np.abs(d)))
            sgn = 1.0 if d[ax] >= 0 else -1.0
            el = np.zeros(3)
            el[ax] = sgn
            L = half[ax] + self.wrap_gap
            E0, E1 = self.pose.apply(c - el * L), self.pose.apply(c + el * L)
            e = self.pose.dir(el)
            cw = self.pose.apply(c)
            before = [(i, p) for i, p in enumerate(path) if np.dot(p - cw, e) < 0]
            after = [(i, p) for i, p in enumerate(path) if np.dot(p - cw, e) >= 0]
            for i, p in before:
                P.append(p)
                D.append(None)
                src.append(("p", i))
            P += [E0, E1]
            D += [e, e]
            src += [("w0",), ("w1",)]
            for i, p in after:
                P.append(p)
                D.append(None)
                src.append(("p", i))
            self.wrap_axis = (ax, sgn, c, half)
        else:
            for i, p in enumerate(path):
                P.append(p)
                D.append(None)
                src.append(("p", i))
        P += tail_P + [B]
        D += tail_D + [(-nB) if (nB is not None and self.straight("b"))
                       else (self._join["b"]["T"] if "b" in self._join else None)]
        src += tail_s + [("b",)]
        # odstranit splývající body (např. bod trasy přesně v otvoru)
        fixed = ("a", "b", "w0", "w1")
        keep = [0]
        for i in range(1, len(P)):
            if np.linalg.norm(P[i] - P[keep[-1]]) > 0.3 or (src[i][0] in fixed and src[keep[-1]][0] in fixed):
                keep.append(i)
            elif src[i][0] in fixed:
                keep[-1] = i
        return np.array([P[i] for i in keep]), [D[i] for i in keep], [src[i] for i in keep]

    def _build(self):
        P, D, src = self._knots()
        self.knots, self.knot_src = P, src
        if len(P) < 2:
            P = np.vstack([P, P + [1.0, 0, 0]])
            D, src = [None, None], [src[0], ("b",)]
        dense, kidx = _hermite_path(P, D)
        d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(dense, axis=0), axis=1))]
        self.length = float(d[-1])
        L = max(self.length, 1e-6)
        s = np.linspace(0, L, NS)
        # vzorky po délce + přesná místa uzlů (kvůli rovnému úseku kolem heatboxu)
        knot_s = d[np.clip(kidx, 0, len(d) - 1)]
        self.knot_t = knot_s / L
        s = np.unique(np.concatenate([s, knot_s]))
        C = np.column_stack([np.interp(s, d, dense[:, k]) for k in range(3)])
        self.s = s
        self.t = s / L
        self.C = C
        self.T, self.U, self.V = _frames(C, self._V0)
        self._sections()
        self.divider, self._apart = 0.0, []
        R = self.section_curves(self.t)
        if self.mirror:
            self._find_divider(R)
            if self._apart:
                R = self.section_curves(self.t)
        self.R = R
        self.rings = C[:, None, :] + self.U[:, None, :] * R[:, :, 0:1] + self.V[:, None, :] * R[:, :, 1:2]

    # --- průřezy
    def user_sections(self):
        return sorted(self.data.get("secs", []), key=lambda q: q["t"])

    def _sections(self):
        secs = []
        user = self.user_sections()
        t_w = None
        if self.wrap:
            i0 = next(k for k, s in enumerate(self.knot_src) if s[0] == "w0")
            t0, t1 = float(self.knot_t[i0]), float(self.knot_t[i0 + 1])
            t_w = (t0, t1)
        self.wrap_t = t_w
        for k, q in enumerate(user):
            t = float(np.clip(q["t"], 0, 1))
            if t_w and t_w[0] - 1e-6 <= t <= t_w[1] + 1e-6 and 0 < k < len(user) - 1:
                continue        # uvnitř úseku kolem heatboxu platí automatický průřez
            end = "a" if k == 0 else "b" if k == len(user) - 1 else None
            if end in self._join:
                secs.append((t, self._linked_ring(end), ("j", end)))      # společný průřez s mateřským kanálem
                continue
            if end and self.end_kind(end) == "port" and not self.straight(end):
                secs.append((t, self._oblique_ring(end), ("u", k)))     # šikmo do otvoru: průřez sedí na otvor
                continue
            secs.append((t, ring_samples(sec_full(q)), ("u", k)))
        if t_w:
            w = self.wrap_shape()
            R = ring_samples(w)
            secs += [(t_w[0], R, ("w", 0)), (t_w[1], R, ("w", 1))]
        secs.sort(key=lambda a: a[0])
        self.secs = secs

    def _linked_ring(self, which):
        """Průřez mateřského kanálu v místě napojení převedený do rámce tohoto kanálu."""
        j = self._join[which]
        W = j["C"] + j["U"] * j["R"][:, 0:1] + j["V"] * j["R"][:, 1:2]
        k = 0 if which == "a" else len(self.C) - 1
        X = W - self.C[k]
        return np.column_stack([X @ self.U[k], X @ self.V[k]])

    def linked(self, which):
        """(jméno mateřského kanálu, t) pro napojený konec, jinak None."""
        j = self._join.get(which)
        return (j["name"], j["t"]) if j else None

    def wrap_shape(self):
        """Řídicí body průřezu kolem heatboxu v místním rámci (zaoblený obdélník + mezera)."""
        ax, sgn, c, half = self.wrap_axis
        k = int(np.argmin(np.abs(self.t - self.wrap_t[0])))
        U, V = self.U[k], self.V[k]
        lo, hi = self.hb_lbox
        corners = self.pose.apply(np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1])
                                            for z in (lo[2], hi[2])]))
        cu = (corners - self.C[k]) @ U
        cv = (corners - self.C[k]) @ V
        g = self.wrap_gap
        w = cu.max() - cu.min() + 2 * g
        h = cv.max() - cv.min() + 2 * g
        offu, offv = (cu.max() + cu.min()) / 2, (cv.max() + cv.min()) / 2
        pts = rect_pts(w, h, min(self.wrap_r + g, 0.45 * min(w, h)), dense=True)
        return [[p[0] + offu, p[1] + offv] for p in pts]

    def section_curves(self, ts):
        """Průřezy (len(ts), RING, 2) – plynulé prolnutí mezi zadanými průřezy."""
        ts = np.atleast_1d(np.asarray(ts, float))
        tk = np.array([a[0] for a in self.secs])
        Rk = np.array([a[1] for a in self.secs])
        if len(tk) == 1:
            return np.repeat(Rk[:1], len(ts), axis=0)
        i = np.clip(np.searchsorted(tk, ts, side="right") - 1, 0, len(tk) - 2)
        span = np.maximum(tk[i + 1] - tk[i], 1e-9)
        f = np.clip((ts - tk[i]) / span, 0, 1)
        f = f * f * (3 - 2 * f)
        R = Rk[i] * (1 - f)[:, None, None] + Rk[i + 1] * f[:, None, None]
        return self._divided(ts, R) if self._apart else R

    # --- přepážka mezi kanálem a jeho zrcadlem
    def _find_divider(self, R):
        """Úseky [(t od, t do)], kde se kanál svého zrcadla u osy auta jen dotýká (TOUCH), a tloušťka přepážky."""
        side = -1.0 if np.median(self.C[:, 1]) < 0 else 1.0
        thick = max([DIVIDER] + [self.wall(w) for w in ("a", "b") if self.end_mode(w) == "scoop"])
        over = -side * (self.C[:, None, 1] + self.U[:, None, 1] * R[:, :, 0] + self.V[:, None, 1] * R[:, :, 1])
        over = over.max(axis=1)                                              # o kolik průřez přesahuje osu
        flat = self.U[:, 1] ** 2 + self.V[:, 1] ** 2 > 0.25                  # kanál vede podél osy, ne napříč
        near = np.nonzero(over > -0.5 * thick)[0]
        runs = [r for r in np.split(near, np.nonzero(np.diff(near) > 1)[0] + 1) if len(r)]
        last = len(self.t) - 1
        self._apart = [(self.t[max(r[0] - 1, 0)], self.t[min(r[-1] + 1, last)]) for r in runs
                       if over[r].max() < TOUCH and flat[r].all()]
        self.divider, self._side = (thick if self._apart else 0.0), side

    def _divided(self, ts, R):
        """Průřezy R v místech ts bez části, která leží k ose blíž než půl přepážky."""
        C, _T, U, V = self._along(ts)
        y = C[:, None, 1] + U[:, None, 1] * R[:, :, 0] + V[:, None, 1] * R[:, :, 1]
        on = np.any([(ts >= a) & (ts <= b) for a, b in self._apart], axis=0)
        d = np.where(on[:, None], np.maximum(0.5 * self.divider - self._side * y, 0.0), 0.0) * self._side
        d /= np.maximum(U[:, 1] ** 2 + V[:, 1] ** 2, 0.25)[:, None]          # posun v rovině průřezu
        return R + np.stack([d * U[:, None, 1], d * V[:, None, 1]], axis=-1)

    def _along(self, ts):
        """Body osy a rámce (C, T, U, V) v místech ts."""
        k = np.clip(np.searchsorted(self.t, ts), 1, len(self.t) - 1)
        a = ((ts - self.t[k - 1]) / np.maximum(self.t[k] - self.t[k - 1], 1e-12))[:, None]
        C = self.C[k - 1] * (1 - a) + self.C[k] * a

        def nrm(X):
            return X / np.maximum(np.linalg.norm(X, axis=1, keepdims=True), 1e-9)
        return (C,) + tuple(nrm(X[k - 1] * (1 - a) + X[k] * a) for X in (self.T, self.U, self.V))

    def frame_at(self, t):
        t = float(np.clip(t, 0, 1))
        k = int(np.clip(np.searchsorted(self.t, t), 1, len(self.t) - 1))
        a = (t - self.t[k - 1]) / max(self.t[k] - self.t[k - 1], 1e-12)
        C = self.C[k - 1] * (1 - a) + self.C[k] * a
        T = self.T[k - 1] * (1 - a) + self.T[k] * a
        U = self.U[k - 1] * (1 - a) + self.U[k] * a
        V = self.V[k - 1] * (1 - a) + self.V[k] * a
        T /= np.linalg.norm(T)
        U /= np.linalg.norm(U)
        V /= np.linalg.norm(V)
        return C, T, U, V

    def ring_at(self, t):
        C, T, U, V = self.frame_at(t)
        R = self.section_curves([t])[0]
        return C + U * R[:, 0:1] + V * R[:, 1:2]

    # --- zrcadlená kopie (symetrie podle osy auta)
    def mirror_pts(self, X):
        """Zrcadlení bodů podle osy auta (y -> -y) pro souměrnou kopii kanálu. Heatbox nemusí stát přesně
        na ose (y ≠ 0): prosté zrcadlení by konec kopie u otvoru minulo o 2·y a vznikl by schod se štěrbinou.
        Body u heatboxu se proto posunou celé na skutečný protější otvor a s rostoucí vzdáleností od něj
        posun plynule mizí (MIRROR_BLEND) – konce u karoserie zůstanou souměrné. Posun závisí jen na poloze,
        takže všechny zrcadlené kanály se deformují stejně a napojení/vlévání mezi nimi zůstane."""
        X = np.asarray(X, float)
        M = X * MIRROR
        if self.hb_box is None:
            return M
        lo, hi = self.hb_box
        dy = float(lo[1] + hi[1])                 # 2·y středu heatboxu
        if abs(dy) < 1e-6:
            return M
        d = np.linalg.norm(np.maximum(np.maximum(lo - X, X - hi), 0.0), axis=-1)
        s = np.clip((d - MIRROR_BLEND[0]) / MIRROR_BLEND[1], 0.0, 1.0)
        M[..., 1] += dy * (1.0 - s * s * (3.0 - 2.0 * s))
        return M

    def mirror_end(self, which):
        """Konec zrcadlené kopie: (bod, normála otvoru nebo None)."""
        c, n, _ = self.end(which)
        return self.mirror_pts(c), (None if n is None else n * MIRROR)

    def ring_sets(self):
        if not self.mirror:
            return [self.rings]
        return [self.rings, self.mirror_pts(self.rings)]

    def axis_sets(self):
        if not self.mirror:
            return [self.C]
        return [self.C, self.mirror_pts(self.C)]

    def geoms(self, step=1.5, ext_free=8.0):
        """Hustě vzorkované tvary pro řez karoserie: [dict(C, T, U, V, R, ends)] vč. zrcadlené kopie.
        Konce se prodlouží – volné ven z karoserie (o ext_free), napojené jen o kousek (překryv)."""
        n = int(np.clip(self.length / step, 40, 600))
        ts = np.linspace(0, 1, n)
        C, T, U, V = self._along(ts)
        R = self.section_curves(ts)
        ext = {"free": float(ext_free), "port": 1.0, "join": 1.5}
        ea, eb = ext[self.end_kind("a")], ext[self.end_kind("b")]
        ea = {"scoop": 0.01, "naca": 0.5}.get(self.end_mode("a"), ea)      # hrdlo končí přesně v otvoru
        eb = {"scoop": 0.01, "naca": 0.5}.get(self.end_mode("b"), eb)
        # šikmo do otvoru: koncový průřez je napůl před stěnou – prodloužit, až celý projde rovinou stěny
        ea = max(ea, self.port_reach("a"))
        eb = max(eb, self.port_reach("b"))
        forks = getattr(self, "forks", set())       # na konec navazují větve – neprodlužovat
        if "a" in forks:
            ea = 0.5
        if "b" in forks:
            eb = 0.5
        C = np.vstack([C[:1] - T[:1] * ea, C, C[-1:] + T[-1:] * eb])
        T = np.vstack([T[:1], T, T[-1:]])
        U = np.vstack([U[:1], U, U[-1:]])
        V = np.vstack([V[:1], V, V[-1:]])
        R = np.concatenate([R[:1], R, R[-1:]])
        g = dict(C=C, T=T, U=U, V=V, R=R, caps=(self.end_kind("a") == "port", self.end_kind("b") == "port"))
        # sací hrdlo se stěnou: část kanálu nad karoserií je součástí karoserie (vnější stěna + obruba)
        im = len(C) // 2
        g["scoop"] = {w: (self.wall(w), C[im].copy(), T[im].copy()) for w in ("a", "b") if self.end_mode(w) == "scoop"}
        g["naca"] = dict(self.naca) if self.naca is not None else None
        g["divider"] = self.divider
        out = [g]
        if self.mirror:
            gm = dict(C=self.mirror_pts(C), T=T * MIRROR, U=U * MIRROR, V=V * MIRROR, R=R, caps=g["caps"],
                      divider=self.divider)
            gm["scoop"] = {w: (t, self.mirror_pts(c), tt * MIRROR) for w, (t, c, tt) in g["scoop"].items()}
            gm["naca"] = None if self.naca is None else {k: (v * MIRROR if isinstance(v, np.ndarray) else v)
                                                         for k, v in self.naca.items()}
            out.append(gm)
        return out

    def areas(self):
        x, y = self.R[..., 0], self.R[..., 1]
        return np.abs(0.5 * ((x * np.roll(y, -1, axis=1)).sum(1) - (y * np.roll(x, -1, axis=1)).sum(1)))

    # --- síť
    def mesh(self, rings=None):
        """Body a plochy otevřené trubice (pyvista formát)."""
        rings = self.rings if rings is None else rings
        n, m, _ = rings.shape
        return rings.reshape(-1, 3), _tube_faces(n, m)

    def view_mesh(self):
        """Sítě trubice pro 3D (vč. zrcadlené kopie): [(body, plochy (k, 5), normály)] – pamatují se
        (kanál z paměti se při úpravě jiného kanálu nepřepočítává)."""
        vm = getattr(self, "_view_mesh", None)
        if vm is None:
            vm = []
            for rings, C in zip(self.ring_sets(), self.axis_sets()):
                pts, faces = self.mesh(rings)
                nrm = (rings - C[:, None, :]).reshape(-1, 3)          # normála ~ směr od osy trubky
                vm.append((pts, faces.reshape(-1, 5), nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-9)))
            self._view_mesh = vm
        return vm

    def closed_mesh(self):
        """Trubice s uzavřenými konci (těleso pro export a kontrolu)."""
        pts, faces = self.mesh()
        n, m, _ = self.rings.shape
        extra = []
        for i, flip in ((0, True), (n - 1, False)):
            cidx = len(pts) + len(extra)
            extra.append(self.rings[i].mean(axis=0))
            base = i * m
            idx = np.arange(m)
            nxt = (idx + 1) % m
            tri = np.column_stack([np.full(m, 3), base + idx, base + nxt, np.full(m, cidx)])
            if flip:
                tri = tri[:, [0, 2, 1, 3]]
            faces = np.concatenate([faces, tri.ravel()])
        return np.vstack([pts, np.array(extra)]), faces

    # --- pomocné pro editory
    def t_of_knot(self, src):
        for k, s in enumerate(self.knot_src):
            if s == src:
                return float(self.knot_t[k])
        return None

    def path_insert_index(self, t):
        """Index v data['path'] pro nový bod trasy vložený v místě t."""
        before = [s[1] for s, tk in zip(self.knot_src, self.knot_t) if s[0] == "p" and tk < t]
        return (max(before) + 1) if before else 0


_FACES = {}


def _tube_faces(n, m):
    """Čtyřúhelníky trubice z n prstenců po m bodech (pyvista formát), pamatují se podle (n, m)."""
    key = (n, m)
    if key not in _FACES:
        if n < 2:
            _FACES[key] = np.zeros(0, int)
        else:
            i = np.arange(n - 1)[:, None] * m
            j = np.arange(m)[None, :]
            jn = (j + 1) % m
            f = np.stack([np.full((n - 1, m), 4), i + j, i + m + j, i + m + jn, i + jn], axis=-1)
            _FACES[key] = f.reshape(-1)
            if len(_FACES) > 64:
                _FACES.pop(next(iter(_FACES)))
    return _FACES[key]


_BUILT = {}            # paměť sestavených kanálů: klíč (data kanálu, heatbox, karoserie, mateřské kanály) -> Channel
_BUILT_MAX = 96


def _sig(obj):
    import json
    return json.dumps(obj, sort_keys=True, default=lambda o: np.asarray(o).tolist() if hasattr(o, "__len__") else str(o))


def build_channels(data, ports, hb_offset, hb_box, surface=None, body_sig=None):
    """Vyhodnotí kanály; větve se napojí na mateřský kanál (podle jména) – mateřský se spočítá dřív.
    body_sig: podpis tvaru karoserie – kanály, jejichž vstupy se nezměnily, se vezmou z paměti (při tažení
    jednoho kanálu se ostatní nepřepočítávají)."""
    import traceback
    items = (data or {}).get("items", [])
    by_name = {c.get("name"): i for i, c in enumerate(items)}
    built, state = [None] * len(items), [0] * len(items)
    pose_sig = (_sig(list(np.asarray(getattr(hb_offset, "off", hb_offset), float).ravel())),
                _sig(getattr(hb_offset, "rot", None)), _sig(getattr(hb_offset, "c0", None)))
    common = None if body_sig is None else (_sig(ports), pose_sig, _sig(hb_box), body_sig)
    keys = {}

    def key_of(i, seen=()):
        if common is None:
            return None
        if i in keys:
            return keys[i]
        it = items[i]
        par = []
        for w in ("a", "b"):
            j = by_name.get(((it.get(w) or {}).get("join") or {}).get("ch"))
            if j is not None and j != i and j not in seen:
                par.append(key_of(j, seen + (i,)))
        keys[i] = (_sig(it), common, tuple(par))
        return keys[i]

    def get(i):
        if state[i] == 2:
            return built[i]
        if state[i] == 1:
            return None                     # cyklus napojení
        state[i] = 1

        def resolver(name, t):
            j = by_name.get(name)
            if j is None or j == i:
                return None
            par = get(j)
            if par is None:
                return None
            C, T, U, V = par.frame_at(t)
            return C, T, par.section_curves([t])[0], U, V
        k = key_of(i)
        if k is not None and k in _BUILT:
            built[i] = _BUILT[k]
            state[i] = 2
            return built[i]
        try:
            built[i] = Channel(items[i], ports, hb_offset, hb_box, resolver, surface)
        except Exception:  # noqa: BLE001 – vadný kanál nesmí shodit zbytek návrhu
            traceback.print_exc()
            built[i] = None
        if k is not None and built[i] is not None:
            if len(_BUILT) >= _BUILT_MAX:
                _BUILT.pop(next(iter(_BUILT)))
            _BUILT[k] = built[i]
        state[i] = 2
        return built[i]
    for i in range(len(items)):
        get(i)
    for ch in built:                          # větve na koncích se určují znovu (kanál může být z paměti)
        if ch is not None:
            ch.forks = set()
    for ch in built:
        if ch is None:
            continue
        for which in ("a", "b"):
            ln = ch.linked(which)
            if ln:
                par = next((c for c in built if c is not None and c.name == ln[0]), None)
                if par is not None and (ln[1] >= 0.999 or ln[1] <= 0.001):
                    par.forks = getattr(par, "forks", set()) | {"b" if ln[1] >= 0.999 else "a"}
    return built


# ---------------------------------------------------------------- rozvětvení
def _ctrl_from_ring(R, step=4):
    return [[round(float(u), 3), round(float(v), 3)] for u, v in R[::step]]


def branch_y(items, ci, ch, t, symmetric=True):
    """Rozvětvení kanálu v místě t. Mateřský kanál končí v bodě rozvětvení, zbytek se stane větví.
    symmetric=True: větev se zrcadlí na druhou stranu auta; jinak vznikne druhá, samostatná větev."""
    par = items[ci]
    t = float(np.clip(t, 0.05, 0.95))
    Pt = [round(float(v), 2) for v in ch.frame_at(t)[0]]
    Rt = _ctrl_from_ring(ch.section_curves([t])[0])
    secs = sorted(par["secs"], key=lambda q: q["t"])
    before = [i for s_, tk in zip(ch.knot_src, ch.knot_t) if s_[0] == "p" and tk < t for i in [s_[1]]]
    after = [i for s_, tk in zip(ch.knot_src, ch.knot_t) if s_[0] == "p" and tk >= t for i in [s_[1]]]
    old_b = copy.deepcopy(par["b"])
    path = par.get("path", [])
    br = {
        "name": next_name(items),
        "a": {"p": Pt, "port": None, "join": {"ch": par["name"], "t": 1.0}},
        "b": old_b,
        "path": [copy.deepcopy(path[i]) for i in after if i < len(path)],
        "secs": [{"t": 0.0, "pts": Rt}] + [dict(copy.deepcopy(q), t=round((q["t"] - t) / (1 - t), 4))
                                            for q in secs if q["t"] > t + 0.01],
        "wrap": {"on": False, "gap": 4.0, "r": 6.0},
        "mirror": bool(symmetric),
    }
    if br["secs"][-1]["t"] < 0.999:
        br["secs"].append({"t": 1.0, "pts": copy.deepcopy(secs[-1]["pts"])})
    br["secs"][-1]["t"] = 1.0
    # výstup na ose auta by se se zrcadlem překryl – odsunout do strany
    if not old_b.get("port") and not old_b.get("join") and abs(old_b["p"][1]) < 3:
        br["b"]["p"][1] = 35.0
    par["path"] = [copy.deepcopy(path[i]) for i in before if i < len(path)]
    par["b"] = {"p": Pt, "port": None}
    par["secs"] = [dict(copy.deepcopy(q), t=round(q["t"] / t, 4)) for q in secs if q["t"] < t - 0.01]
    par["secs"].append({"t": 1.0, "pts": Rt})
    par["secs"][0]["t"] = 0.0
    items.append(br)
    if not symmetric:
        items.append(mirrored_copy(br, next_name(items)))
    return len(items) - (1 if symmetric else 2)


def branch_t(items, ci, ch, t):
    """Odbočka: nová větev vychází z kanálu v místě t, mateřský kanál pokračuje beze změny."""
    t = float(np.clip(t, 0.02, 0.98))
    P = ch.frame_at(t)[0]
    Rt = _ctrl_from_ring(ch.section_curves([t])[0])
    B = np.asarray(ch.end("b")[0], float).copy()
    B[1] = B[1] + 40.0 if B[1] <= 0 else B[1] - 40.0 if B[1] > 60 else B[1] + 40.0
    br = {
        "name": next_name(items),
        "a": {"p": [round(float(v), 2) for v in P], "port": None, "join": {"ch": items[ci]["name"], "t": round(t, 4)}},
        "b": {"p": [round(float(v), 2) for v in B], "port": None},
        "path": [],
        "secs": [{"t": 0.0, "pts": Rt}, {"t": 1.0, "pts": copy.deepcopy(Rt)}],
        "wrap": {"on": False, "gap": 4.0, "r": 6.0},
        "mirror": False,
    }
    items.append(br)
    return len(items) - 1


def shift_free(items, off):
    """Posune volné konce a body trasy kanálů o off (konce v otvorech heatboxu a napojené konce jdou samy)."""
    off = np.asarray(off, float)
    for c in items:
        for w in ("a", "b"):
            e = c[w]
            if not e.get("port") and not e.get("join"):
                e["p"] = [round(float(v + o), 2) for v, o in zip(e["p"], off)]
                if e.get("opening"):
                    e["opening"]["c"] = [round(float(v + o), 3) for v, o in zip(e["opening"]["c"], off)]
        c["path"] = [[round(float(v + o), 2) for v, o in zip(q, off)] for q in c.get("path", [])]


def rotate_free(items, M, center):
    """Otočí volné konce a body trasy kanálů maticí M kolem bodu center (zámek kanálů k heatboxu při otáčení)."""
    M, c0 = np.asarray(M, float), np.asarray(center, float)

    def rot(p, nd=2):
        return [round(float(v), nd) for v in (np.asarray(p, float) - c0) @ M.T + c0]
    for c in items:
        for w in ("a", "b"):
            e = c[w]
            if not e.get("port") and not e.get("join"):
                e["p"] = rot(e["p"])
                if e.get("opening"):
                    e["opening"]["c"] = rot(e["opening"]["c"], 3)
                    e["opening"]["n"] = [round(float(v), 5) for v in np.asarray(e["opening"]["n"], float) @ M.T]
        c["path"] = [rot(q) for q in c.get("path", [])]


def mirrored_copy(c, name):
    """Samostatná kopie kanálu zrcadlená podle osy auta (y -> -y)."""
    m = copy.deepcopy(c)
    m["name"] = name
    m["mirror"] = False
    for which in ("a", "b"):
        e = m[which]
        e["p"][1] = -e["p"][1]
        if e.get("opening"):
            e["opening"]["c"][1] = -e["opening"]["c"][1]
            e["opening"]["n"][1] = -e["opening"]["n"][1]
        if e.get("port") in ("+y", "-y"):
            e["port"] = "-y" if e["port"] == "+y" else "+y"
    for q in m.get("path", []):
        q[1] = -q[1]
    for sec in m.get("secs", []):
        full = [[-u, v] for u, v in sec_full(sec)]
        if sec.get("sym"):
            sec["pts"], sec["axis"] = make_sym(full)
        else:
            sec["pts"] = [[round(u, 3), round(v, 3)] for u, v in full]
    return m
