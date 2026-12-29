"""Experimentální prvky karoserie: vířiče (vortex generátory) a vzduchové clony před předními koly.

Vířiče jsou malé trojúhelníkové lamely v protiběžných dvojicích. Za nimi vznikají podélné víry, které do pomalé
mezní vrstvy přimíchají rychlý vzduch zvenku, takže proud vydrží na strmější ploše. Uživatel zadá jen, kde řada je a
jak je široká; velikost vyjde z tloušťky mezní vrstvy v tom místě:

    δ = 1,2 · 0,37 · s / Re_s^0,2      s = délka povrchu od přídě, 35 m/s; 1,2 = změřeno na C1 v Convergence study
    výška h = 0,4 δ, délka 3 h, sklon ±18°, mezera odtokových hran dvojice 3 h, rozteč dvojic asi 7 h

Poměry jsou z měření (Godard a Stanislas 2006, Baldacchino a kol. 2018, Lin 2002): lamela vysoká 0,2–0,5 δ drží proud
skoro stejně jako vyšší, ale má menší odpor.

Clona je krátký kanál v rohu přídě: nabírá vzduch na čele a vyfukuje ho úzkou svislou štěrbinou těsně před podběhem
podél vnějšího boku předního kola. Počítá se celá z tvaru karoserie (make_curtain) a dál se s ní pracuje jako
s kanálem (Design.tubes), ale mezi kanály chlazení nepatří.

Obojí je pevná součást karoserie (aktivní prvky pravidla zakazují), takže se dostane do pravidel, STL i CFD auta.
Výpočet trvá až sekundu, proto běží ve vlákně (viewport3d, pravidla, CFD) a pamatuje se; okno se ptá jen na hotové (ready).
"""
import copy
import threading
import traceback

import numpy as np

# --- vířiče
V_REF = 35.0             # rychlost, pro kterou se počítá mezní vrstva [m/s] (prostřední z 25 / 35 / 45)
NU = 1.60e-5             # kinematická viskozita vzduchu při 25 °C a 983 hPa [m²/s]
BL_FACTOR = 1.2          # skutečná vrstva proti rovné desce (C1, jemná síť, střecha x 0–110 mm: 1,1–1,3)
H_DELTA = 0.4            # výška vířiče / tloušťka mezní vrstvy
H_LIM = (1.5, 8.0)       # meze výšky [mm]: menší nejde vytisknout, větší na modelu nevyjde
LEN_H = 3.0              # délka lamely / výška
ANGLE = 18.0             # sklon lamely ke směru proudu [°]
GAP_H = 3.0              # vzdálenost odtokových hran dvojice / výška
PITCH_H = 7.0            # rozteč dvojic / výška
THICK = 0.8              # tloušťka lamely [mm] (dvě čáry trysky 0,4 mm)
NOSE_H = 0.15            # výška náběžné hrany / výška (aspoň 0,4 mm)
UPSTREAM_H = 8.0         # doporučená řada je o tolik výšek před začátkem strmé zádě
FACE_X = 0.75            # plocha obrácená víc proti proudu nebo po proudu (|n_x|) vířič neunese
WIDTH_LIM = (5.0, 200.0)

EMPTY = {"vg": [], "curtain": {"on": False}, "cowl": {"on": False}}
VANE = -2                # číslo vířičů v owner uzavřené sítě (karoserie −1, kanály 0, 1, …)


def data_of(d):
    """Data experimentů doplněná o chybějící klíče."""
    d = d or {}
    rows = [{"x": float(r.get("x", 0.0)), "s": abs(float(r.get("s", 0.0))), "w": float(r.get("w", 60.0))}
            for r in d.get("vg") or []]
    return {"vg": rows, **{k: {"on": bool((d.get(k) or {}).get("on"))} for k in ("curtain", "cowl")}}


def active(d):
    """Má návrh nějaký experimentální prvek?"""
    d = data_of(d)
    return bool(d["vg"]) or d["curtain"]["on"] or d["cowl"]["on"]


def _unit(v):
    return v / max(float(np.linalg.norm(v)), 1e-12)


# ---------------------------------------------------------------- povrch karoserie
def triangles(faces):
    """Trojúhelníky (n, 3) z pole ploch PyVista (trojúhelníky a čtyřúhelníky)."""
    import pyvista as pv
    from vtkmodules.util.numpy_support import vtk_to_numpy
    f = np.asarray(faces)
    if len(f) % 4 == 0 and (f[::4] == 3).all():
        return f.reshape(-1, 4)[:, 1:]
    ca = pv.CellArray(f)
    off, con = vtk_to_numpy(ca.GetOffsetsArray()), vtk_to_numpy(ca.GetConnectivityArray())
    n = np.diff(off)
    out = []
    for k in np.unique(n):
        idx = con[off[:-1][n == k][:, None] + np.arange(k)]
        out.extend(idx[:, [0, i, i + 1]] for i in range(1, k - 1))
    return np.vstack(out)


def weld(P, F, q=1e-5):
    """Sloučí shodné body (na q mm) a zahodí zdegenerované trojúhelníky."""
    K = np.round(np.asarray(P, float) / q).astype(np.int64).astype(np.uint64)
    with np.errstate(over="ignore"):
        h = K[:, 0] * np.uint64(0x9E3779B97F4A7C15) ^ K[:, 1] * np.uint64(0xC2B2AE3D27D4EB4F) ^ \
            K[:, 2] * np.uint64(0x165667B19E3779F9)
    _, first, inv = np.unique(h, return_index=True, return_inverse=True)
    F = inv.reshape(-1)[F]
    ok = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    return np.asarray(P, float)[first], F[ok]


class Skin:
    """Povrch karoserie jako trojúhelníková síť se sdílenými body: řezy rovinou, normály, místo na povrchu."""

    def __init__(self, P, F):
        self.P, self.F = P, F
        A, B, C = P[F[:, 0]], P[F[:, 1]], P[F[:, 2]]
        N = np.cross(B - A, C - A)
        a = np.linalg.norm(N, axis=1)
        self.N, self.area = N / np.maximum(a, 1e-15)[:, None], a / 2
        if np.einsum("ij,ij->", A, N) < 0:             # normály ven
            self.N = -self.N
        self.M = (A + B + C) / 3
        self.lo, self.hi = np.minimum(np.minimum(A, B), C), np.maximum(np.maximum(A, B), C)

    def part(self, x0, x1, compact=False):
        """Jen trojúhelníky mezi x0 a x1 (rychlejší hledání); compact: i jen jejich body (pro víc řezů)."""
        m = (self.hi[:, 0] >= x0) & (self.lo[:, 0] <= x1)
        s = object.__new__(Skin)
        s.P = self.P
        for k in ("F", "N", "area", "M", "lo", "hi"):
            setattr(s, k, getattr(self, k)[m])
        if compact:
            ids, f = np.unique(s.F, return_inverse=True)
            s.P, s.F = s.P[ids], f.reshape(-1, 3)
        return s

    def normal(self, p, r):
        """Vnější normála v bodě povrchu p, průměr přes okolí r (jen plochy, které k p patří – ne protější stěna)."""
        d = np.linalg.norm(self.M - p, axis=1)
        m = d < r
        if m.sum() < 3:
            m = d <= np.partition(d, 3)[3]
        n0 = self.N[np.nonzero(m)[0][np.argmin(d[m])]]
        w = self.area[m] * (self.N[m] @ n0 > 0.3)
        return _unit((self.N[m] * w[:, None]).sum(0))

    def slice(self, o, m):
        """Průsečnice s rovinou bodem o kolmo na m: [(body (k, 3), uzavřená?)]."""
        d = (self.P - o) @ m
        s = d >= 0
        S = s[self.F]
        k = S.sum(axis=1)
        T = np.nonzero((k == 1) | (k == 2))[0]
        if not len(T):
            return []
        F, S = self.F[T], S[T]
        odd = np.where(S.sum(1) == 1, S.argmax(1), (~S).argmax(1))      # vrchol sám na jedné straně
        r = np.arange(len(T))
        v0, v1, v2 = F[r, odd], F[r, (odd + 1) % 3], F[r, (odd + 2) % 3]
        n = len(self.P)
        key = np.stack([np.minimum(v0, v) * n + np.maximum(v0, v) for v in (v1, v2)], axis=1)
        uk, inv = np.unique(key, return_inverse=True)
        inv = inv.reshape(-1, 2)
        a, b = uk // n, uk % n
        t = (d[a] / (d[a] - d[b]))[:, None]
        X = self.P[a] * (1 - t) + self.P[b] * t
        nb = [[] for _ in range(len(uk))]
        for i, j in inv.tolist():
            nb[i].append(j)
            nb[j].append(i)
        seen, out = np.zeros(len(uk), bool), []
        for start in [i for i in range(len(uk)) if len(nb[i]) == 1] + list(range(len(uk))):
            if seen[start]:
                continue
            line, i = [start], start
            seen[start] = True
            while True:
                j = next((q for q in nb[i] if not seen[q]), None)
                if j is None:
                    break
                seen[j] = True
                line.append(j)
                i = j
            closed = len(line) > 2 and start in nb[line[-1]]
            out.append((X[line], closed))
        return out

    def section(self, x):
        """Příčný řez v x jako obvod od vrcholu na ose doprava dolů: (body (k, 3), délka od osy (k,)) nebo None.
        Pravá polovina (y ≥ 0) končí na ose dole."""
        loops = [L for L, closed in self.slice(np.array([x, 0.0, 0.0]), np.array([1.0, 0.0, 0.0])) if len(L) > 8]
        if not loops:
            return None
        L = max(loops, key=lambda q: np.ptp(q[:, 1]) + np.ptp(q[:, 2]))
        y, z = L[:, 1], L[:, 2]
        n = len(L)
        j = (np.arange(n) + 1) % n
        c = np.nonzero((y < 0) != (y[j] < 0))[0]                       # průchody osou y = 0
        if len(c) < 2:
            return None
        w = y[c] / (y[c] - y[j[c]])
        zc = z[c] + w * (z[j[c]] - z[c])
        k = c[int(np.argmax(zc))]
        top = np.array([x, 0.0, float(zc.max())])
        step = 1 if y[j[k]] >= 0 else -1                               # směr obcházení do pravé poloviny
        start = j[k] if step == 1 else k
        idx = (start + step * np.arange(n)) % n
        stop = np.nonzero(y[idx] < 0)[0]
        idx = idx[: stop[0]] if len(stop) else idx
        X = np.vstack([top, L[idx]])
        s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(X, axis=0), axis=1))]
        keep = np.r_[True, np.diff(s) > 1e-6]
        return X[keep], s[keep]

    def path_length(self, p, n):
        """Délka povrchu od přídě po proudu do bodu p (průsečnice s rovinou, ve které leží osa x a normála n)."""
        m = np.cross(np.array([1.0, 0.0, 0.0]), n)
        if np.linalg.norm(m) < 1e-3:
            return 1.0
        best, bd = None, np.inf
        for L, closed in self.slice(p, _unit(m)):
            d = np.linalg.norm(L - p, axis=1)
            k = int(np.argmin(d))
            if d[k] < bd:
                best, bd = (L, closed, k), d[k]
        if best is None:
            return max(float(p[0] - self.P[:, 0].min()), 1.0)
        L, closed, k = best
        nose = float(L[:, 0].min())
        out = np.inf
        for step in (1, -1):                                          # kratší cesta k přední hraně
            idx = (k + step * np.arange(len(L))) % len(L) if closed else \
                (np.arange(k, len(L)) if step == 1 else np.arange(k, -1, -1))
            X = L[idx]
            front = np.nonzero(X[:, 0] <= nose + 1.0)[0]
            if len(front):
                Y = X[: front[0] + 1]
                out = min(out, float(np.linalg.norm(np.diff(Y, axis=0), axis=1).sum()))
        return max(out if np.isfinite(out) else float(p[0] - nose), 1.0)


_LOCK = threading.RLock()       # stejný tvar počítá jen jedno vlákno, ostatní počkají na výsledek
_SKIN, _ROWS, _CURTAIN, _COWLS = {}, {}, {}, {}


def _remember(cache, key, make, size):
    """Hodnota z paměti cache, nebo nově spočítaná (nejstarší se zapomene)."""
    out = cache.get(key)
    if out is not None:
        return out
    with _LOCK:
        out = cache.get(key)
        if out is None:
            out = make()
            while len(cache) >= size:
                cache.pop(next(iter(cache)))
            cache[key] = out
        return out


def skin(design):
    """Povrch karoserie návrhu bez kanálů (pamatuje se podle tvaru)."""
    def make():
        pts, faces = design.body_mesh()
        return Skin(*weld(pts, triangles(faces)))
    return _remember(_SKIN, design.body_key(), make, 4)


# ---------------------------------------------------------------- velikost a rozložení vířičů
def layer(s):
    """Tloušťka turbulentní mezní vrstvy [mm] ve vzdálenosti s [mm] od přídě (po povrchu) při V_REF."""
    m = max(float(s), 1.0) / 1000.0
    return 1000.0 * BL_FACTOR * 0.37 * m / (V_REF * m / NU) ** 0.2


def size(delta):
    """Rozměry vířiče [mm] pro mezní vrstvu tloušťky delta: výška, délka, tloušťka, mezera dvojice, rozteč dvojic."""
    h = round(float(np.clip(H_DELTA * delta, *H_LIM)), 1)
    return {"h": h, "len": round(LEN_H * h, 1), "t": THICK, "gap": GAP_H * h, "pitch": PITCH_H * h}


class Vane:
    """Jedna lamela: střed na povrchu O, osy u (podél lamely po proudu), v (tloušťka), n (kolmo z povrchu)."""

    def __init__(self, O, u, n, sz):
        self.O, self.n = np.asarray(O, float), _unit(n)
        self.u = _unit(u - (u @ self.n) * self.n)
        self.v = np.cross(self.n, self.u)
        self.len, self.h, self.t = sz["len"], sz["h"], sz["t"]
        self.nose = max(NOSE_H * self.h, 0.4)

    def height(self, u):
        return self.nose + (self.h - self.nose) * np.clip(u / self.len + 0.5, 0.0, 1.0)

    def local(self, X):
        Q = np.asarray(X, float) - self.O
        return Q @ self.u, Q @ self.v, Q @ self.n

    def foot(self, nu=9, margin=0.0):
        """Body půdorysu lamely (v tečné rovině)."""
        a, b = self.len / 2 + margin, self.t / 2 + margin
        U, V = np.meshgrid(np.linspace(-a, a, nu), (-b, 0.0, b), indexing="ij")
        return self.O + U.reshape(-1, 1) * self.u + V.reshape(-1, 1) * self.v

    def mirrored(self):
        M = np.array([1.0, -1.0, 1.0])
        w = object.__new__(Vane)
        w.O, w.n, w.u = self.O * M, self.n * M, self.u * M
        w.v = np.cross(w.n, w.u)
        w.len, w.h, w.t, w.nose = self.len, self.h, self.t, self.nose
        return w


class Row:
    """Vyhodnocená řada vířičů: mezní vrstva, rozměry, lamely. problem = proč v místě řada být nemůže (nebo None)."""

    def __init__(self, x, s, w):
        self.x, self.s, self.w = x, s, w
        self.delta = self.path = 0.0
        self.size = size(1.0)
        self.vanes, self.dropped, self.pairs, self.center = [], 0, 0, True
        self.p = self.n = None                 # místo řady na povrchu (pravá strana) a normála
        self.s_max = 0.0
        self.problem = None
        self.mesh = None                       # síť lamel pro zobrazení (row_mesh)


def _at(X, s, q):
    """Bod obvodu ve vzdálenosti q."""
    return np.array([np.interp(q, s, X[:, k]) for k in range(3)])


def _spots(row, w, s):
    """Vzdálenosti středů dvojic od osy (pravá strana); center = jedna řada přes střed auta."""
    sz = row.size
    pair = sz["gap"] + 0.6 * sz["h"]                    # šířka jedné dvojice i s odklonem lamel
    inner, outer = max(s - w / 2, 0.0), s + w / 2
    if inner < 0.5 * sz["pitch"]:
        W = 2 * outer
        n = max(int(round((W - pair) / sz["pitch"])) + 1, 1)
        c = np.zeros(1) if n == 1 else (np.arange(n) - (n - 1) / 2) * max((W - pair) / (n - 1), 0.75 * sz["pitch"])
        return c[c >= -1e-9], True, n
    W = outer - inner
    n = max(int(round((W - pair) / sz["pitch"])) + 1, 1)
    c = np.full(1, (inner + outer) / 2) if n == 1 else (inner + outer) / 2 + (np.arange(n) - (n - 1) / 2) * max(
        (W - pair) / (n - 1), 0.75 * sz["pitch"])
    return c, False, 2 * n


def evaluate(design, r):
    """Řada vířičů r = {"x", "s", "w"} na karoserii návrhu (Row)."""
    row = Row(r["x"], r["s"], r["w"])
    sk = skin(design)
    if not design.xf + 3.0 < row.x < design.xr - 3.0:
        row.problem = "Řada je mimo karoserii."
        return row
    sec = sk.section(row.x)
    if sec is None:
        row.problem = "V tomhle místě karoserie není."
        return row
    X, s = sec
    near = sk.part(row.x - 3 * LEN_H * H_LIM[1], row.x + 3 * LEN_H * H_LIM[1])
    # spodek karoserie (plocha dolů) k umístění neslouží
    d = np.gradient(X, np.maximum(s, 1e-9), axis=0) if len(s) > 2 else np.zeros_like(X)
    down = np.nonzero((d[:, 1] < -0.6) & (X[:, 2] < X[:, 2].min() + 0.35 * np.ptp(X[:, 2])))[0]
    row.s_max = float(s[down[0]] if len(down) else s[-1])
    row.s = q = min(row.s, row.s_max)
    row.p = _at(X, s, q)
    row.n = near.normal(row.p, 4.0)
    row.path = sk.path_length(row.p, row.n)
    row.delta = layer(row.path)
    row.size = sz = size(row.delta)
    if abs(row.n[0]) > FACE_X:
        row.problem = "Plocha tu stojí proti proudu, vířič na ní nemá smysl."
        return row
    spots, row.center, row.pairs = _spots(row, row.w, q)
    beta = np.radians(ANGLE)
    off = sz["gap"] / 2 - 0.5 * sz["len"] * np.sin(beta)          # střed lamely od středu dvojice
    out = []
    for c in spots:
        for side in (1.0, -1.0):                                 # vnější a vnitřní lamela dvojice
            q = c + side * off
            mirror = q < 0
            if abs(q) > row.s_max:                           # za spodní hranou boku
                row.dropped += 1
                continue
            O = _at(X, s, abs(q))
            n = near.normal(O, max(0.45 * sz["len"], 2.0))
            f = np.array([1.0, 0.0, 0.0]) - n[0] * n            # proud podél povrchu
            a, b = _at(X, s, min(abs(q) + 0.5, s[-1])), _at(X, s, max(abs(q) - 0.5, 0.0))
            f = _unit(f)
            e = np.cross(n, f)
            e = e * np.sign(e @ (a - b) or 1.0)                 # od osy ven
            sg = side if not mirror else -side
            v = Vane(O, np.cos(beta) * f + sg * np.sin(beta) * e, n, sz)
            if mirror:
                v = v.mirrored()
            out.append((v, c > 1e-9 or not row.center))
    vanes = []
    for v, twin in out:
        vanes.append(v)
        if twin:
            vanes.append(v.mirrored())
    fits = _fits(design, near, vanes)
    row.dropped += int((~fits).sum())
    row.vanes = [v for v, ok in zip(vanes, fits) if ok]
    if not row.vanes:
        row.problem = "Na tomhle místě se žádný vířič nevejde na karoserii."
    return row


def _gap(design, g, Q):
    """Vzdálenost bodů Q od kanálu g i s jeho rampou NACA a stěnou hrdla (záporná = uvnitř)."""
    from .cut import naca_field, tube_field
    f = out = tube_field(g, Q)
    if g.get("naca") is not None:
        out = np.minimum(out, naca_field(design, g["naca"], Q))
    for t, _c, _t in (g.get("scoop") or {}).values():
        out = np.minimum(out, f - t)
    return out


def _fits(design, sk, vanes):
    """Které lamely celé leží na karoserii: ne v podběhu, nad otvorem kanálu, u hrdla sání, na čelní ploše ani přes
    hranu."""
    ok = np.ones(len(vanes), bool)
    if not vanes:
        return ok
    pts = np.stack([v.foot(margin=0.6) for v in vanes])            # (n, k, 3)
    up = np.stack([v.len * v.n for v in vanes])[:, None]
    Q = pts.reshape(-1, 3)
    bad = np.zeros(len(Q), bool)
    for cx, cz, rin, rout, yt in design.arch_params():
        bad |= (np.hypot(Q[:, 0] - cx, Q[:, 2] - cz) < rout + 0.5) & (np.abs(Q[:, 1]) > yt - 1.0)
    for c in design.cowls:                                         # pod hřbetem za sáním a těsně u něj
        bad |= c.field(Q) < 0.8
    for ch in design.tubes:
        for g in ch.geoms() if ch is not None else ():
            for k in (0.0, 0.2, 0.4, 0.6) if g.get("scoop") else (0.0,):     # hrdlo vyčnívá a může lamelu převisnout
                bad |= _gap(design, g, (pts + k * up).reshape(-1, 3)) < 0.8
    ok &= ~bad.reshape(len(vanes), -1).any(axis=1)
    for i, v in enumerate(vanes):
        if ok[i]:
            z = _profile(sk, v)
            ok[i] = z is not None and abs(v.n[0]) <= FACE_X and np.abs(z).max() < 0.35 * v.len
    return ok


def _profile(sk, v):
    """Výška povrchu nad tečnou rovinou podél lamely; None, když pod ní povrch celou délku nepokračuje."""
    a = v.len / 2 + 0.3
    m = ((sk.lo <= v.O + 1.2 * v.len) & (sk.hi >= v.O - 1.2 * v.len)).all(axis=1)
    T = np.nonzero(m)[0]
    if not len(T):
        return None
    P = sk.P[sk.F[T]]
    U, V, W = v.local(P.reshape(-1, 3))
    U, V, W = (q.reshape(-1, 3) for q in (U, V, W))
    near = (np.abs(W).min(1) < v.len) & (V.min(1) < 0) & (V.max(1) >= 0) & (U.min(1) < a) & (U.max(1) > -a) & (
        sk.N[T] @ v.n > 0.25)
    if not near.any():
        return None
    U, V, W = U[near], V[near], W[near]
    us, ws = [], []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        c = (V[:, i] < 0) != (V[:, j] < 0)
        t = V[c, i] / (V[c, i] - V[c, j])
        us.append(U[c, i] + t * (U[c, j] - U[c, i]))
        ws.append(W[c, i] + t * (W[c, j] - W[c, i]))
    us, ws = np.concatenate(us), np.concatenate(ws)
    if us.min() > -v.len / 2 or us.max() < v.len / 2:
        return None
    o = np.argsort(us)
    return np.interp(np.linspace(-v.len / 2, v.len / 2, 13), us[o], ws[o])


# ---------------------------------------------------------------- sjednocení vířičů s uzavřenou sítí karoserie
SNAP = 0.01              # vrchol blíž k rovině řezu leží na ní [mm] (bez střípků)
DEPTH = 0.6              # povrch pod lamelou se hledá do téhle výšky nad a pod jejím středem (násobek délky)


def _reach_of(P, F, vanes):
    """Trojúhelníky (maska), které můžou zasahovat do prostoru nad půdorysem některé z lamel a pod ním."""
    A = P[F]
    lo, hi = A.min(axis=1), A.max(axis=1)
    out = np.zeros(len(F), bool)
    for v in vanes:
        R = float(np.linalg.norm([0.5 * v.len, 0.5 * v.t, DEPTH * v.len])) + 0.1
        out |= ((lo <= v.O + R) & (hi >= v.O - R)).all(axis=1)
    return out


def _split(P, F, own, need, d):
    """Rozdělí trojúhelníky podél roviny d = 0 (d = vzdálenost vrcholů). Hrany k dělení určí trojúhelníky need,
    sousedé se rozdělí s nimi, takže síť zůstane bez T-spojů. Vrací (P, F, own); own = údaje k trojúhelníkům."""
    s = np.where(np.abs(d) < SNAP, 0, np.sign(d)).astype(int)
    E = np.concatenate([F[need][:, [0, 1]], F[need][:, [1, 2]], F[need][:, [2, 0]]])
    E = np.unique(np.sort(E[s[E[:, 0]] * s[E[:, 1]] < 0], axis=1), axis=0)
    if not len(E):
        return P, F, own
    n = len(P)
    t = (d[E[:, 0]] / (d[E[:, 0]] - d[E[:, 1]]))[:, None]
    P = np.vstack([P, P[E[:, 0]] * (1 - t) + P[E[:, 1]] * t])
    key = E[:, 0] * n + E[:, 1]                             # E je seřazené, key také
    mid = np.full(F.shape, -1)
    for k in range(3):
        a, b = F[:, k], F[:, (k + 1) % 3]
        q = np.minimum(a, b) * n + np.maximum(a, b)
        i = np.minimum(np.searchsorted(key, q), len(key) - 1)
        mid[:, k] = np.where(key[i] == q, n + i, -1)
    cnt = (mid >= 0).sum(1)
    out, src = [F[cnt == 0]], [np.nonzero(cnt == 0)[0]]
    for i in np.nonzero(cnt == 1)[0]:
        k = int(np.argmax(mid[i] >= 0))
        a, b, c = F[i, k], F[i, (k + 1) % 3], F[i, (k + 2) % 3]
        m = mid[i, k]
        out.append(np.array([[a, m, c], [m, b, c]]))
        src.append(np.array([i, i]))
    for i in np.nonzero(cnt == 2)[0]:
        k = int(np.argmax(mid[i] < 0))                      # nerozdělená hrana a-b, vrchol c sám
        a, b, c = F[i, k], F[i, (k + 1) % 3], F[i, (k + 2) % 3]
        m, q = mid[i, (k + 1) % 3], mid[i, (k + 2) % 3]     # na hraně b-c a c-a
        quad = [[a, b, m], [a, m, q]] if np.linalg.norm(P[a] - P[m]) <= np.linalg.norm(P[b] - P[q]) else \
            [[a, b, q], [b, m, q]]
        out.append(np.array(quad + [[q, m, c]]))
        src.append(np.array([i, i, i]))
    for i in np.nonzero(cnt == 3)[0]:
        (a, b, c), (x, y, z) = F[i], mid[i]
        out.append(np.array([[a, x, z], [x, b, y], [z, y, c], [x, y, z]]))
        src.append(np.full(4, i))
    src = np.concatenate(src)
    return P, np.vstack(out), own[src]


def _patch(F, start):
    """Trojúhelníky (maska), které souvisejí s trojúhelníkem start."""
    m = np.zeros(len(F), bool)
    m[start] = True
    while True:
        more = np.isin(F, F[m]).any(axis=1)
        if more.sum() == m.sum():
            return m
        m = more


def _loop(F):
    """Hranice skupiny trojúhelníků jako jedna smyčka vrcholů (ve směru jejich obcházení), jinak None."""
    he = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    pairs = set(map(tuple, he.tolist()))
    nxt = {}
    for a, b in pairs:
        if (b, a) not in pairs:
            if a in nxt:
                return None
            nxt[a] = b
    if len(nxt) < 4:
        return None
    a0 = next(iter(nxt))
    out, a = [a0], nxt[a0]
    while a != a0:
        out.append(a)
        a = nxt.get(a)
        if a is None or len(out) > len(nxt):
            return None
    return np.array(out) if len(out) == len(nxt) else None


def _raise(P, loop, v, base):
    """Stěny a horní plocha lamely nad smyčkou loop (body sítě P): (nové body, trojúhelníky). base = číslo prvního
    nového bodu. Horní hrana kopíruje povrch pod lamelou, takže výška platí i na vypouklé ploše."""
    U, V, W = v.local(P[loop])
    z = []
    for sg in (1.0, -1.0):                                    # povrch podél obou dlouhých stran
        m = np.abs(V - sg * v.t / 2) < 0.05
        if m.sum() < 2:
            return None
        o = np.argsort(U[m])
        z.append((U[m][o], W[m][o]))

    def top(u):
        return 0.5 * (np.interp(u, *z[0]) + np.interp(u, *z[1])) + v.height(u)
    m = len(loop)
    new = [P[loop] + (top(U) - W)[:, None] * v.n]             # horní okraj stěn
    a, b = np.arange(m), (np.arange(m) + 1) % m
    T = [np.column_stack([loop[a], loop[b], base + b]), np.column_stack([loop[a], base + b, base + a])]
    # horní plocha: pás mezi okrajem a osou lamely
    k = max(int(np.ceil(v.len / 1.0)), 4)
    us = np.linspace(-v.len / 2 + v.t / 2, v.len / 2 - v.t / 2, k)
    new.append(v.O + us[:, None] * v.u + top(us)[:, None] * v.n)
    axis = base + m
    near = np.abs(U[:, None] - us[None]).argmin(1)            # nejbližší bod osy ke každému bodu okraje
    for i in range(m):
        j = (i + 1) % m
        T.append([[base + i, base + j, axis + near[i]]])
        step = 1 if near[j] > near[i] else -1
        for q in range(near[i], near[j], step):
            T.append([[base + j, axis + q + step, axis + q]])
    return np.vstack(new), np.vstack(T)


def add_vanes(P, F, owner, vanes):
    """Přidá vířiče k uzavřené síti (P, F, owner) karoserie: půdorys lamely se z povrchu přesně vyřízne a nad jeho okrajem
    se postaví stěny a horní plocha. Síť zůstane uzavřená bez sešívání. Vrací (P, F, owner, počet přidaných); trojúhelníky
    vířičů mají owner VANE. Lamela, která neleží na souvislém kusu karoserie, se vynechá."""
    P, F, owner = np.asarray(P, float), np.asarray(F, np.int64), np.asarray(owner, np.int64)
    if not vanes:
        return P, F, owner, 0
    # pracuje se jen s výřezem sítě kolem vířičů, zbytek se na konci přidá beze změny
    m = _reach_of(P, F, vanes)
    mark = np.zeros(len(P), bool)
    mark[F[m]] = True
    m = mark[F].any(axis=1)                                  # i sousedé přes hranu
    ids, G = np.unique(F[m], return_inverse=True)
    Q, G, own, done = _add_vanes(P[ids], G.reshape(-1, 3), owner[m], vanes)
    full = np.r_[ids, len(P) + np.arange(len(Q) - len(ids))]
    P = np.vstack([P, Q[len(ids):]])
    F, owner = np.vstack([F[~m], full[G]]), np.concatenate([owner[~m], own])
    used = np.zeros(len(P), bool)
    used[F] = True
    if not used.all():
        P, F = P[used], (np.cumsum(used) - 1)[F]
    return P, F, owner, done


def _add_vanes(P, F, owner, vanes):
    done = 0
    for v in vanes:
        cand = _reach_of(P, F, [v])
        if not cand.any():
            continue
        mark = np.zeros(len(P), bool)
        mark[F[cand]] = True
        loc = np.nonzero(mark[F].any(axis=1))[0]             # okolí i se sousedy přes hranu
        ids, G = np.unique(F[loc], return_inverse=True)
        Q, G, own = P[ids], G.reshape(-1, 3), np.column_stack([owner[loc], cand[loc]])
        a, b, depth = v.len / 2, v.t / 2, DEPTH * v.len
        n = np.cross(Q[G[:, 1]] - Q[G[:, 0]], Q[G[:, 2]] - Q[G[:, 0]]) @ v.n
        flip = np.sign(n[np.argmin(np.linalg.norm(Q[G].mean(1) - v.O, axis=1))]) < 0      # síť s normálami dovnitř

        def near(Q, G):
            """Trojúhelníky, které zasahují do půdorysu lamely na její straně karoserie."""
            U, V, W = (q[G] for q in v.local(Q))
            return ((U.min(1) < a) & (U.max(1) > -a) & (V.min(1) < b) & (V.max(1) > -b)
                    & (W.min(1) < depth) & (W.max(1) > -depth))
        n0 = len(Q)
        for axis, val in ((1, b), (1, -b), (0, a), (0, -a)):      # krajní trojúhelníky okolí se jen dělí se sousedem
            Q, G, own = _split(Q, G, own, near(Q, G) & (own[:, 1] > 0), v.local(Q)[axis] - val)
        own = own[:, 0]
        U, V, W = v.local(Q[G].mean(axis=1))
        inside = np.nonzero((np.abs(U) < a) & (np.abs(V) < b) & (np.abs(W) < depth))[0]
        if not len(inside):
            continue
        skin_ = inside[_patch(G[inside], int(np.argmin(np.abs(W[inside]))))]      # ne stěna kanálu těsně pod povrchem
        inside = np.zeros(len(G), bool)
        inside[skin_] = True
        if (own[inside] != -1).any():
            continue
        loop = _loop(G[inside])
        if loop is None:
            continue
        u, w = v.local(Q[loop])[:2]
        area = 0.5 * abs(float(np.sum(u * np.roll(w, -1) - np.roll(u, -1) * w)))
        if abs(area - v.len * v.t) > 0.03 * v.len * v.t:
            continue
        # číslování zpět do celé sítě: nové body řezu a lamely na konec
        full = np.r_[ids, len(P) + np.arange(len(Q) - n0)]
        P = np.vstack([P, Q[n0:]])
        res = _raise(P, full[loop[::-1] if flip else loop], v, len(P))
        if res is None:
            P = P[: len(P) - (len(Q) - n0)]
            continue
        X, T = res
        if flip:
            T = T[:, ::-1]
        keep = np.ones(len(F), bool)
        keep[loc] = False
        P = np.vstack([P, X])
        F = np.vstack([F[keep], full[G[~inside]], T])
        owner = np.concatenate([owner[keep], own[~inside], np.full(len(T), VANE)])
        done += 1
    return P, F, owner, done


# ---------------------------------------------------------------- vzduchová clona
CURTAIN = "Clona"        # jméno kanálu clony (zóna wall_clona v CFD)
SLOT = (3.5, 28.0)       # šířka a výška výstupní štěrbiny [mm]
INLET = (9.0, 22.0)      # šířka a největší výška sání [mm]
INLET_AREA = 170.0       # nízké sání se rozšíří, aby mělo aspoň tuhle plochu [mm²] (štěrbina má 98)
SKIN_WALL = 2.0          # stěna mezi clonou a povrchem karoserie [mm]
CLEAR = 1.0              # stěna mezi clonou a kanálem chlazení nebo dílem [mm]
MIN_H = 13.0             # nejmenší výška clony [mm]
LEAN = 4.0               # kde se bok nahoře stáčí dovnitř o víc [mm], tam už clona nesahá
PLATE_TOP = 6.0          # horní plocha desky podvozku [mm], když ji návrh nezná
FACING = (65.0, 52.0, 40.0)  # sání leží na ploše, která s podélnou osou svírá aspoň tento úhel [°]; další hodnoty se zkusí,
#                          když by sání vyšlo do kanálu chlazení
WHEEL_Y = 95.0           # vnější bok kola [mm]


class Curtain:
    """Vyhodnocená vzduchová clona: channel = kanál (souměrný) nebo None; problem = proč ji nejde udělat; note = na co si
    dát pozor; clash = kanály chlazení, do kterých zasahuje; inlet, slot = (šířka, výška) sání a štěrbiny; span = (t sání,
    t štěrbiny) na kanálu (jeho konce přesahují povrch karoserie)."""

    def __init__(self, problem=None):
        self.channel, self.problem, self.note, self.clash = None, problem, None, []
        self.inlet, self.slot, self.span, self.wall = INLET, SLOT, (0.0, 1.0), SKIN_WALL


def _side_line(sk, z, x_end):
    """Obrys přídě ve výšce z od osy auta po pravém boku k x_end: body (k, 3) po ~0,5 mm a úhel tečny k ose x [°]."""
    loops = [L for L, closed in sk.slice(np.array([0.0, 0.0, z]), np.array([0.0, 0.0, 1.0])) if len(L) > 8]
    if not loops:
        return None
    L = max(loops, key=lambda q: np.ptp(q[:, 1]))
    n = len(L)
    y = L[:, 1]
    j = (np.arange(n) + 1) % n
    c = np.nonzero((y < 0) != (y[j] < 0))[0]
    if not len(c):
        return None
    k = c[int(np.argmin(L[c, 0]))]
    step = 1 if y[j[k]] >= 0 else -1
    idx = ((j[k] if step == 1 else k) + step * np.arange(n)) % n
    X = L[idx]
    out = np.nonzero((X[:, 0] > x_end) | (X[:, 1] < -1e-6))[0]
    X = X[: out[0] + 1] if len(out) else X
    if len(X) < 4 or X[-1, 0] < x_end - 1.0:
        return None
    s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(X, axis=0), axis=1))]
    q = np.arange(0.0, s[-1], 0.5)
    X = np.column_stack([np.interp(q, s, X[:, i]) for i in range(3)])
    m = 6                                                 # tečna přes ±3 mm
    A, B = X[np.maximum(np.arange(len(X)) - m, 0)], X[np.minimum(np.arange(len(X)) + m, len(X) - 1)]
    return X, np.degrees(np.arctan2(B[:, 1] - A[:, 1], B[:, 0] - A[:, 0]))


def _front_face(sk, y, z0, z1):
    """Rozsah výšek (od, do), ve kterých plocha přídě ve vzdálenosti y od osy míří dopředu (odklon od svislice do 50°)."""
    zs = np.arange(z0, z1, 1.0)
    x = np.full(len(zs), np.nan)
    for L, closed in sk.slice(np.array([0.0, y, 0.0]), np.array([0.0, 1.0, 0.0])):
        a, b = (L, np.roll(L, -1, axis=0)) if closed else (L[:-1], L[1:])
        for k, z in enumerate(zs):
            c = (a[:, 2] < z) != (b[:, 2] < z)
            if c.any():
                t = (z - a[c, 2]) / (b[c, 2] - a[c, 2])
                x[k] = np.nanmin([x[k], (a[c, 0] + t * (b[c, 0] - a[c, 0])).min()])
    ok = np.nonzero(np.isfinite(x))[0]
    if len(ok) < 4:
        return None
    k = ok[int(np.argmin(x[ok]))]                         # nejpřednější místo
    lo = hi = k
    while lo - 1 >= ok[0] and x[lo - 1] - x[lo] < 1.2:
        lo -= 1
    while hi + 1 <= ok[-1] and x[hi + 1] - x[hi] < 1.2:
        hi += 1
    return float(zs[lo]), float(zs[hi])


def _reach(sk, C, T, U, V, vs):
    """Vzdálenost povrchu od středu C ve směru U ve výškách vs (rovina kolmá na T); nan = nic."""
    out = np.full(len(vs), np.nan)
    for L, closed in sk.slice(C, T):
        u, v = (L - C) @ U, (L - C) @ V
        if closed:
            u, v = np.r_[u, u[:1]], np.r_[v, v[:1]]
        for k, q in enumerate(vs):
            c = np.nonzero((v[:-1] < q) != (v[1:] < q))[0]
            x = u[c] + (q - v[c]) / (v[c + 1] - v[c]) * (u[c + 1] - u[c])
            x = x[x > -1.5]
            if len(x):
                out[k] = np.nanmin([out[k], x.min()])
    return out


def _slot(vs, us, w, v0, v1, r):
    """Průřez clony: svislá štěrbina šířky w mezi výškami v0 a v1, prohnutá jako povrch (posun us ve výškách vs)."""
    r = min(r, 0.45 * w)
    a = np.radians([15.0, 45.0, 75.0])
    c, q = r * np.cos(a), r * np.sin(a)
    x, z = w / 2 - r, v1 - r
    top = [(x + c[k], z + q[k]) for k in range(3)] + [(-x - c[k], z + q[k]) for k in (2, 1, 0)]
    z = v0 + r
    bot = [(-x - c[k], z - q[k]) for k in range(3)] + [(x + c[k], z - q[k]) for k in (2, 1, 0)]
    side = np.linspace(v0 + r, v1 - r, 9)[1:-1]
    P = np.array([(w / 2, v) for v in side] + top + [(-w / 2, v) for v in side[::-1]] + bot)
    P[:, 0] += np.interp(P[:, 1], vs, us)
    return [[round(float(b), 3), round(float(v), 3)] for b, v in P]


def _dir(deg):
    a = np.radians(deg)
    return np.array([np.cos(a), np.sin(a), 0.0])


def make_curtain(design):
    """Spočítá clonu z tvaru karoserie (Curtain). Sání se zkusí co nejblíž středu přídě, kde je největší tlak; když tam
    vede kanál chlazení, posune se víc k boku."""
    arches = [a for a in design.arch_params() if a[0] < 0]
    if not arches:
        return Curtain("Clona potřebuje podběhy předních kol.")
    arch = min(arches)
    sk = skin(design).part(-1e9, arch[0] - arch[3] + 6.0, compact=True)
    others = [(ch.name, ch.geoms()) for ch in design.channels if ch is not None]
    first = None
    for facing in FACING:
        c = _curtain(design, sk, arch, facing)
        if c.channel is not None:
            t = c.channel.t
            m = (t >= c.span[0]) & (t <= c.span[1])
            Q = np.concatenate([R[m].reshape(-1, 3) for R in c.channel.ring_sets()])
            c.clash = [n for n, gs in others if min(float(_gap(design, g, Q).min()) for g in gs) < CLEAR]
            if not c.clash:
                return c
        if first is None or first.channel is None:
            first = c
    return first


def _curtain(design, sk, arch, facing):
    from .channels import Channel
    cx, cz, rin, rout, yt = arch
    floor = float((design.data.get("_platform") or {}).get("plate_top", PLATE_TOP)) + 1.6
    xa = cx - rout                                        # přední hrana podběhu
    ws, hs = SLOT
    zm = floor + hs / 2                                   # střed štěrbiny
    side = _side_line(sk, zm, xa)
    if side is None:
        return Curtain("Bok karoserie před předním kolem je na clonu moc nízký.")
    # sání: nejdál od osy, kde příď ještě míří dopředu
    out, z = Curtain(), floor + 7.0
    for _ in range(2):
        line = _side_line(sk, z, xa)
        face = np.nonzero(line[1] >= facing)[0] if line is not None else []
        if not len(face) or line[0][face[-1], 1] < 16.0:
            return Curtain("Příď je na sání clony moc špičatá.")
        S, ang = line
        phi0 = 18.0                                       # sání míří mírně k boku
        w_in, ko = out.inlet[0], int(face[-1])
        kc = max(int(ko - w_in / np.sin(np.radians(max(ang[ko] - phi0, 25.0)))), 0)
        rng = _front_face(sk, float(S[kc, 1]), 0.0, floor + 45.0)
        if rng is None:
            return Curtain("Příď je na sání clony moc nízká.")
        z0 = max(floor, rng[0] + 2.0)
        h_in = min(INLET[1], rng[1] - z0)
        if h_in < 8.0:
            return Curtain("Příď je na sání clony moc nízká.")
        z = z0 + h_in / 2
    A = S[kc].copy()                                      # střed sání na povrchu
    # štěrbina: v boku těsně před podběhem; kde se bok sám otevírá šikmo, rovnoběžně s ním přední stěnou podběhu
    S, ang = side
    near = (S[:, 0] > xa - 16.0) & (S[:, 0] < xa - 1.0)
    skin_ang = float(np.median(ang[near])) if near.any() else 0.0
    edge = float(S[-1, 1])                                # bok u hrany podběhu
    if edge < yt + 16.0:
        return Curtain("Karoserie je u předního kola moc úzká, clona by foukala do pneumatiky.")
    if edge < WHEEL_Y - 3.0:
        out.note = "Karoserie je u kola o %.0f mm užší než kolo, část clony narazí do pneumatiky." % (WHEEL_Y - edge)
    inner = skin_ang > 20.0                               # výstup stěnou podběhu
    if not inner:
        rel = float(np.clip(30.0 - skin_ang, 12.0, 16.0))
        phi1 = skin_ang + rel
        xE = xa - (1.0 + 0.5 * ws / np.sin(np.radians(rel))) * np.cos(np.radians(skin_ang))
        E = np.array([xE, float(np.interp(xE, S[:, 0], np.maximum.accumulate(S[:, 1]))), zm])
        last = [E - 13.0 * _dir(phi1), E - 5.0 * _dir(phi1)]
    else:
        yE = edge - 1.4 - 0.5 * ws / np.cos(np.radians(skin_ang))
        need = np.degrees(np.arctan2(WHEEL_Y + 0.5 - (yE - 0.5 * ws), 8.0))      # aby proud minul pneumatiku
        phi1 = float(np.clip(max(need, 0.5 * skin_ang), 0.0, skin_ang))
        q = np.clip((yE - yt) / max(edge - yt, 1e-6), 0.0, 1.0)
        t = np.linspace(0.0, 1.0, 400)
        R = rin + (rout - rin) * float(np.interp(q, 1 - (1 - t) ** 4 * (1 + 4 * t), t))
        E = np.array([cx - np.sqrt(max(R * R - (zm - cz) ** 2, 1.0)), yE, zm])
        last = [None, E - 3.0 * _dir(phi1)]
    span = E[0] - 13.0 - A[0]
    if span < 18.0:
        return Curtain("Mezi čelem a předním kolem není na clonu dost místa.")
    d0 = _dir(phi0)
    start = A - (A[0] - design.xf + 2.0) / d0[0] * d0     # oba konce přesahují povrch v celé výšce
    over = 9.0
    if inner:                                             # stěna podběhu je nahoře a dole dál vzadu než u středu kola
        dz = max(abs(floor - cz), abs(floor + hs - cz))
        over = (max(cx - np.sqrt(max(rin * rin - dz * dz, 1.0)) - E[0], 0.0) + 2.0) / np.cos(np.radians(phi1))
    end = E + over * _dir(phi1)

    def inside(x, w, z):
        """Bod trasy pod povrchem boku v místě x."""
        L = _side_line(sk, z, xa) or side
        k = int(np.argmin(np.abs(L[0][:, 0] - x) + 1e3 * (L[0][:, 1] < A[1])))
        a = np.radians(L[1][k])
        return L[0][k] - np.array([-np.sin(a), np.cos(a), 0.0]) * (SKIN_WALL + 0.6 + 0.5 * w)

    def width(f):
        g = min(f / 0.7, 1.0)
        return out.inlet[0] + (ws - out.inlet[0]) * g * g * (3 - 2 * g)

    def heights(f):
        g = min(f / 0.6, 1.0)
        return z0 + (floor - z0) * g, z0 + h_in + (floor + hs - z0 - h_in) * g
    path = [A + 6.0 * d0] + [inside(A[0] + f * span, width(f), sum(heights(f)) / 2) for f in (0.4, 0.74)]
    path += [inside(E[0] - 11.0, ws, zm) if last[0] is None else last[0], last[1]]
    free = (1, 2, 3) if last[0] is None else (1, 2)       # body trasy, které se srovnají podle povrchu
    fs = np.array([0.0, 0.1, 0.22, 0.36, 0.5, 0.64, 0.76, 0.88, 1.0])
    data = {"name": CURTAIN, "a": {"p": start.tolist(), "port": None}, "b": {"p": end.tolist(), "port": None},
            "path": [q.tolist() for q in path], "mirror": True,
            "secs": [{"t": t, "pts": _slot([0.0, 1.0], [0.0, 0.0], ws, -8.0, 8.0, 1.0)} for t in (0.0, 1.0)]}
    tops = np.full(len(fs), np.inf)                       # nejvyšší místo clony podle sklonu boku (výška z)
    for turn in range(3):
        ch = Channel(data)
        ta = float(np.linalg.norm(A - start)) / ch.length
        tb = 1.0 - float(np.linalg.norm(end - E)) / ch.length
        ts = ta + fs * (tb - ta)
        secs, gaps, lim = [], [], []
        for f, t, top in zip(fs, ts, tops):
            # u výstupu podběhem se povrch měří o kousek dřív (v samotném výstupu už je podběh)
            C, T, U, V = ch.frame_at(t - 4.0 / ch.length if inner and f == 1.0 else t)
            w = width(f)
            v0, v1 = (q - C[2] for q in heights(f))
            vs = np.linspace(v0 + 0.4, v1 - 0.4, 15)
            u = _reach(sk, C, T, U, V, vs)
            ok = np.isfinite(u)
            low = np.nanmax(u[:8]) - LEAN if ok[:8].any() else np.nan
            bad = np.nonzero(~(u >= low) & (np.arange(len(vs)) > 5))[0]
            lim.append(C[2] + (vs[bad[0] - 1] if len(bad) else np.inf))
            v1 = min(v1, top - C[2])
            ok &= vs <= v1 - 0.3
            bend = np.zeros(len(vs))
            if ok.sum() >= 5 and f > 0.05:                # štěrbina kopíruje svislý tvar povrchu
                b = np.interp(vs, vs[ok], u[ok])
                b = np.convolve(np.r_[b[0], b, b[-1]], [0.25, 0.5, 0.25], "valid")
                bend = np.clip(b - np.median(b), -7.0, 5.0) * min((f - 0.05) / 0.3, 1.0)
            gaps.append(float(np.min(u[ok] - bend[ok])) - 0.5 * w if ok.any() else np.nan)
            secs.append({"t": float(t), "pts": _slot(vs, bend, w, v0, v1, 1.6)})
        data["secs"] = [dict(secs[0], t=0.0)] + secs + [dict(secs[-1], t=1.0)]
        if turn == 2:
            break
        q = np.r_[lim[0], lim, lim[-1]]                   # plynule po délce, aspoň MIN_H výšky
        tops = np.maximum(np.minimum(np.minimum(q[:-2], q[1:-1]), q[2:]), [heights(f)[0] + MIN_H for f in fs])
        h = float(min(heights(0.0)[1], tops[0]) - z0)      # nízké sání je širší
        out.inlet = (float(np.clip(INLET_AREA / h, INLET[0], 14.0)), h)
        for i in free:                                    # posunout trasu tak, aby k povrchu zbyla SKIN_WALL
            t = ch.t_of_knot(("p", i))
            C, T, U, V = ch.frame_at(t)
            e = float(np.interp(t, ts, gaps)) - SKIN_WALL
            if np.isfinite(e):
                data["path"][i] = (np.asarray(data["path"][i]) + U * e * np.array([1.0, 1.0, 0.0])).tolist()
    out.channel, out.span = Channel(data), (float(ta), float(tb))
    out.slot = (ws, float(min(heights(1.0)[1], tops[-1]) - heights(1.0)[0]))
    out.tops = tops
    g = np.asarray(gaps)
    out.wall = float(np.nanmin(g[3:7] if not inner else g[3:8]))      # u sání a u štěrbiny přechází stěna v břit
    out.gaps = g
    if out.wall < 0.8:
        return Curtain("Bok přídě je na clonu moc zakřivený, stěna kanálu by se probořila.")
    return out


# ---------------------------------------------------------------- vyhodnocení pro návrh
def _key(design):
    """Podpis všeho, na čem vířiče, clona a hřbety hrdel závisí (tvar karoserie, kanály, poloha dílů, clona, hřbety)."""
    k = design.__dict__.get("_exp_key")
    if k is None:
        import json
        d, x = design.data, data_of(design.data.get("experiments"))
        k = design._exp_key = design.body_key() + json.dumps(
            [d.get("channels"), d.get("layout"), x["curtain"]] + ([x["cowl"]] if x["cowl"]["on"] else []),
            sort_keys=True, default=str)
    return k


def _row_key(design, r):
    return _key(design), r["x"], r["s"], r["w"]


def _all_key(design, rows):
    return (_key(design), *((r["x"], r["s"], r["w"]) for r in rows))


def _clear(rows):
    """Řady bez lamel, které by zasahovaly do některé dřívější řady (dvě lamely přes sebe by rozbily síť)."""
    out, taken = [], np.zeros((0, 3))
    for row in rows:
        if not row.vanes:
            out.append(row)
            continue
        feet = np.stack([v.foot(margin=0.6) for v in row.vanes])
        if len(taken):
            near = np.array([np.linalg.norm(q[:, None] - taken[None], axis=2).min() < 2.0 for q in feet])
            if near.any():
                full, row = row, copy.copy(row)
                row.vanes = [v for v, bad in zip(full.vanes, near) if not bad]
                row.dropped, row.mesh = full.dropped + int(near.sum()), None
                if not row.vanes:
                    row.problem = "Na tomhle místě už vířiče jsou."
                feet = feet[~near]
        taken = np.vstack([taken, feet.reshape(-1, 3)])
        out.append(row)
    return out


def rows_of(design):
    """Vyhodnocené řady vířičů návrhu (Row) ve stejném pořadí jako v datech."""
    def make(r):
        try:
            return evaluate(design, r)
        except Exception:  # noqa: BLE001 – nezvyklý tvar nesmí shodit pravidla, export ani CFD
            traceback.print_exc()
            row = Row(r["x"], r["s"], r["w"])
            row.problem = "Řadu se na tomhle místě nepodařilo spočítat."
            return row
    rows = data_of(design.data.get("experiments"))["vg"]
    one = [_remember(_ROWS, _row_key(design, r), lambda r=r: make(r), 60) for r in rows]
    if len(one) < 2:
        return one
    return _remember(_ROWS, _all_key(design, rows), lambda: _clear(one), 60)


def curtain_of(design):
    """Vyhodnocená vzduchová clona návrhu (Curtain); vypnutá má channel None a problem None."""
    if not data_of(design.data.get("experiments"))["curtain"]["on"]:
        return Curtain()

    def make():
        try:
            return make_curtain(design)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return Curtain("Clonu se pro tenhle tvar přídě nepodařilo spočítat.")
    return _remember(_CURTAIN, _key(design), make, 8)


def cowls_of(design):
    """Vyhlazená sací hrdla návrhu [cowl.Cowl]; vypnuté = prázdný seznam."""
    if not data_of(design.data.get("experiments"))["cowl"]["on"]:
        return []

    def make():
        from . import cowl
        try:
            return cowl.build(design)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            c = cowl.Cowl("")
            c.problem = "Sání se na tomhle tvaru nepodařilo vyhladit."
            return [c]
    return _remember(_COWLS, _key(design), make, 8)


def ready(design):
    """(řady, clona, vyhlazená hrdla), když už jsou spočítané, jinak None – pro okno, které nesmí čekat."""
    d = data_of(design.data.get("experiments"))
    vg = d["vg"]
    rows = _ROWS.get(_all_key(design, vg)) if len(vg) > 1 else [_ROWS.get(_row_key(design, r)) for r in vg]
    c = _CURTAIN.get(_key(design)) if d["curtain"]["on"] else Curtain()
    h = _COWLS.get(_key(design)) if d["cowl"]["on"] else []
    return None if c is None or h is None or rows is None or None in rows else (rows, c, h)


def row_mesh(design, row):
    """Síť vířičů řady pro zobrazení: (body, trojúhelníky). Sedí na karoserii přesně jako v STL a CFD."""
    with _LOCK:
        if row.mesh is None:
            P, T = np.zeros((0, 3)), np.zeros((0, 3), np.int64)
            if row.vanes:
                r = max(v.len for v in row.vanes)
                sk = skin(design).part(row.x - r, row.x + r, compact=True)
                P, F, own, _n = add_vanes(sk.P, sk.F, np.full(len(sk.F), -1), row.vanes)
                ids, T = np.unique(F[own == VANE], return_inverse=True)
                P, T = P[ids], T.reshape(-1, 3)
            row.mesh = (P, T)
        return row.mesh


# ---------------------------------------------------------------- umístění řady
def _near_x(design, x):
    return float(np.clip(x, design.xf + 3.5, design.xr - 3.5))


def closest(design, p):
    """Data řady {"x", "s"} pro bod p na povrchu karoserie (klik ve 3D): vzdálenost od osy po obvodu řezu, nebo None."""
    x = _near_x(design, p[0])
    sec = skin(design).section(x)
    if sec is None:
        return None
    X, s = sec
    q = np.array([x, abs(float(p[1])), float(p[2])])
    A, B = X[:-1], X[1:]
    AB = B - A
    t = np.clip(((q - A) * AB).sum(1) / np.maximum((AB * AB).sum(1), 1e-12), 0.0, 1.0)
    k = int(np.argmin(np.linalg.norm(A + t[:, None] * AB - q, axis=1)))
    d = float(s[k] + t[k] * (s[k + 1] - s[k]))
    return {"x": round(x, 1), "s": 0.0 if d < 1.0 else round(d, 1)}


def track(design, r):
    """Čáry na karoserii, podél kterých řada r = {"x", "s", "w"} povede (obě strany auta) – značka při umísťování."""
    sec = skin(design).section(_near_x(design, r["x"]))
    if sec is None:
        return []
    X, s = sec
    a, b = max(r["s"] - r["w"] / 2, 0.0), min(r["s"] + r["w"] / 2, float(s[-1]))
    q = np.linspace(a, b, max(int((b - a) / 1.5), 2))
    L = np.column_stack([np.interp(q, s, X[:, k]) for k in range(3)])
    M = L * [1.0, -1.0, 1.0]
    return [np.vstack([M[::-1], L[1:]])] if a <= 0.0 else [L, M]


def free_width(design, x, s, tilt=25.0):
    """Vhodná šířka řady: kam až se od jejího středu povrch v příčném řezu nestáčí o víc než tilt stupňů."""
    sec = skin(design).section(_near_x(design, x))
    if sec is None:
        return 60.0
    X, d = sec
    m = max(int(round(4.0 / max(float(np.median(np.diff(d))), 0.05))), 1)          # tečna přes ±4 mm
    i = np.arange(len(X))
    a, b = X[np.maximum(i - m, 0)], X[np.minimum(i + m, len(X) - 1)]
    ang = np.degrees(np.unwrap(np.arctan2(b[:, 2] - a[:, 2], b[:, 1] - a[:, 1])))
    mid = s < 1.0
    k = int(np.argmin(np.abs(d - (8.0 if mid else s))))                              # u osy je tečna vodorovná
    off = np.nonzero(np.abs(ang - ang[k]) > tilt)[0]
    hi = d[off[off > k][0]] if (off > k).any() else d[-1]
    lo = d[off[off < k][-1]] if (off < k).any() else 0.0
    w = 2.0 * hi if mid else 2.0 * min(hi - s, s - lo if lo > 0.0 else np.inf)
    return round(float(np.clip(w, 15.0, 160.0)) / 5.0) * 5.0


def suggest(design):
    """Doporučená řada vířičů na střechu: kousek před místem, kde se záď začne svažovat víc než o TAIL_MAX (tam už se
    proud může odtrhnout). Vrací (data řady, x začátku strmé zádě, její největší sklon [°]); data None = záď je tak
    pozvolná, že na ní proud drží i bez vířičů."""
    from .geometry import TAIL_MAX
    sk = skin(design)
    loops = sk.slice(np.zeros(3), np.array([0.0, 1.0, 0.0]))
    if not loops:
        return None, 0.0, 0.0
    L = max(loops, key=lambda q: len(q[0]))[0]
    xs = np.arange(design.xf + 2.0, design.xr - 2.0, 1.0)
    z = np.full(len(xs), -np.inf)                              # horní obrys v ose auta
    a, b = L, np.roll(L, -1, axis=0)
    for k, x in enumerate(xs):
        c = (a[:, 0] < x) != (b[:, 0] < x)
        if c.any():
            t = (x - a[c, 0]) / (b[c, 0] - a[c, 0])
            z[k] = (a[c, 2] + t * (b[c, 2] - a[c, 2])).max()
    ok = np.isfinite(z)
    xs, z = xs[ok], z[ok]
    if len(xs) < 40:
        return None, 0.0, 0.0
    m = 5                                                      # sklon přes ±5 mm
    g = np.degrees(np.arctan2(z[2 * m:] - z[:-2 * m], xs[2 * m:] - xs[:-2 * m]))
    x = xs[m:-m]
    top = int(np.argmax(z[m:-m]))
    rear = (np.arange(len(x)) > top) & (x <= design.xr - 8.0)
    worst = float(-g[rear].min()) if rear.any() else 0.0
    steep = np.nonzero((g < -TAIL_MAX - 0.5) & rear)[0]
    if not len(steep):
        return None, 0.0, max(worst, 0.0)
    x0 = float(x[steep[0]])
    r = evaluate(design, {"x": x0 - 30.0, "s": 0.0, "w": 60.0})
    x1 = float(round(max(x0 - UPSTREAM_H * r.size["h"], float(x[top]) - 40.0, design.xf + 60.0)))
    return {"x": x1, "s": 0.0, "w": free_width(design, x1, 0.0)}, x0, worst
