"""Proud kolem auta a v kanálech uložený z výpočtu (results/flow_<případ>.npz): hodnota v libovolném bodě, řez
v libovolné poloze a proudnice. K tomu síť výpočtu v rovinách kolem auta (results/meshcuts.npz).

Celý objem sítě by měl stovky MB, výpočet proto ukládá několik pravidelných mřížek (export_flow v remote/car_solve.py,
rozměry z car_batch.flow_grids):
  slit  úzké kanály        (podle jejich šířky, nejméně 1 mm)
  jet   proud z clony      (čtvrtina políčka near, nejméně 1 mm)
  vg    pás za vířiči      (stejně)
  duct  kanály a heatbox   (~2,5 mm u jemné sítě)
  near  těsné okolí auta   (velikost buněk sítě u auta, u jemné sítě 3,8 mm)
  far   okolí a úplav      (dvojnásobek)
V každém políčku je hodnota z uzlu sítě nejblíž jeho středu: rychlost / v∞, tlak / q a ohřátí proti nabíhajícímu
vzduchu. Políčka bez uzlu v souboru nejsou – v okolí auta je to pevné těleso, dál od něj jen velké buňky sítě.
Soubor je v metrech, tady je všechno v mm.
"""
import os
import threading
import traceback

import numpy as np

from . import car_eval as ce

GRIDS = ("slit", "jet", "vg", "duct", "near", "far")   # od nejjemnější; hodnota se bere z první, která v bodě platí
MIN_SUPPORT = 0.5                        # nejmenší podíl platných sousedních políček, aby hodnota platila
KEEP = 4                                 # kolik načtených souborů si pamatovat
_MEM, _CUTS, _LOCK = {}, {}, threading.Lock()


class Grid:
    def __init__(self, lo, h, val, ok):
        """val (nx, ny, nz, k) hodnoty ve středech políček, ok (nx, ny, nz) platnost, lo roh [mm], h krok [mm]."""
        self.lo, self.h, self.n = np.asarray(lo, float), float(h), np.array(ok.shape)
        self.hi = self.lo + self.h * self.n
        self.ok = ok.reshape(-1).astype(np.float32)
        self.val = val.reshape(-1, val.shape[-1]).astype(np.float32)
        ny, nz = int(self.n[1]), int(self.n[2])
        self.step = np.array([ny * nz, nz, 1])
        self.corner = np.array([[a, b, c] for a in (0, 1) for b in (0, 1) for c in (0, 1)])

    def inside(self, P):
        return ((P >= self.lo) & (P <= self.hi)).all(axis=1)

    def sample(self, P):
        """(hodnoty (m, k), podíl platných sousedů 0–1) lineárně mezi středy políček; body musí ležet v mřížce."""
        g = np.clip((P - self.lo) / self.h - 0.5, 0.0, self.n - 1.0)
        i = np.minimum(g.astype(np.int64), self.n - 2)
        t = g - i
        w = np.ones((len(P), 8), np.float32)
        for a in range(3):
            w *= np.where(self.corner[:, a], t[:, a:a + 1], 1.0 - t[:, a:a + 1])
        ids = (i @ self.step)[:, None] + self.corner @ self.step
        w *= self.ok[ids]
        s = w.sum(axis=1)
        return np.einsum("ij,ijk->ik", w, self.val[ids]) / np.maximum(s, 1e-6)[:, None], s


def _neighbours(a):
    """Součet přes šest sousedů stěnou."""
    out = np.zeros(a.shape, np.float32)
    for ax in range(3):
        lo, hi = [slice(None)] * a.ndim, [slice(None)] * a.ndim
        lo[ax], hi[ax] = slice(None, -1), slice(1, None)
        out[tuple(lo)] += a[tuple(hi)]
        out[tuple(hi)] += a[tuple(lo)]
    return out


def _close_holes(val, ok, passes=2, need=4):
    """Ojedinělá prázdná políčka v proudu (větší buňka sítě) doplní průměrem sousedů; vnitřek auta zůstane prázdný."""
    for _ in range(passes):
        cnt = _neighbours(ok.astype(np.float32))
        new = ~ok & (cnt >= need)
        if not new.any():
            break
        val[new] = (_neighbours(val * ok[..., None])[new] / cnt[new][:, None])
        ok = ok | new
    return val, ok


def _coarse(val, ok):
    """Mřížka s dvojnásobným krokem: průměry platných políček po 2 × 2 × 2."""
    m = [(k + 1) // 2 for k in ok.shape]
    pad = [(0, 2 * b - a) for a, b in zip(ok.shape, m)]
    shape = (m[0], 2, m[1], 2, m[2], 2)
    w = np.pad(ok, pad).reshape(shape).sum((1, 3, 5)).astype(np.float32)
    f = np.pad(val * ok[..., None], pad + [(0, 0)]).reshape(shape + (-1,)).sum((1, 3, 5))
    return f / np.maximum(w, 1.0)[..., None], w > 0


def _fill(val, ok):
    """Všechna prázdná políčka doplní z hrubších úrovní (průměry 2 × 2 × 2); naměřené hodnoty nechá."""
    if ok.all() or not ok.any() or max(ok.shape) == 1:
        return val
    n = ok.shape
    up = _fill(*_coarse(val, ok))
    up = up.repeat(2, 0).repeat(2, 1).repeat(2, 2)[:n[0], :n[1], :n[2]]
    out = np.where(ok[..., None], val, up)
    for _ in range(3):                                   # doplněná místa uhladit, ať nejsou vidět kostky
        s = _neighbours(out) / _neighbours(np.ones(n, np.float32))[..., None]
        out = np.where(ok[..., None], out, s)
    return out


class Flow:
    """Proud jednoho auta při jedné rychlosti. Hodnoty: rychlost (3) / v∞, tlak / q a ohřátí [K] (když je uložené)."""

    def __init__(self, d):
        self.grids = []
        self.heated = "far_t" in d or "near_t" in d
        for name in GRIDS:
            if name + "_i" not in d or not len(d[name + "_i"]):
                continue
            n = [int(k) for k in d[name + "_n"]]
            val = np.zeros((int(np.prod(n)), 5), np.float32)
            ok = np.zeros(len(val), bool)
            i = d[name + "_i"].astype(np.int64)
            val[i, :3], val[i, 3] = d[name + "_u"], d[name + "_p"]
            if name + "_t" in d:
                val[i, 4] = d[name + "_t"]
            ok[i] = True
            val, ok, h = val.reshape(n + [5]), ok.reshape(n), float(d[name + "_h"]) * 1000.0
            if name == "far":
                val, ok = _fill(val, ok), np.ones(n, bool)
            else:
                val, ok = _close_holes(val, ok)
                # auto zabírá v mřížce near asi pětinu; víc prázdných políček = buňky sítě jsou větší než políčka
                while name == "near" and ok.mean() < 0.55 and min(ok.shape) > 8:
                    (val, ok), h = _coarse(val, ok), 2.0 * h
            self.grids.append((name, Grid(d[name + "_lo"] * 1000.0, h, val, ok)))
        self.names = [n for n, _g in self.grids]

    def bounds(self):
        g = self.grids[-1][1]
        return g.lo, g.hi

    def sample(self, P, need=MIN_SUPPORT):
        """(hodnoty (m, 5), podíl platných sousedů, krok použité mřížky) v bodech P [mm]; podíl 0 = pevné těleso
        (platných sousedů je méně než need) nebo místo mimo uloženou oblast."""
        P = np.asarray(P, float).reshape(-1, 3)
        val, sup = np.zeros((len(P), 5), np.float32), np.zeros(len(P), np.float32)
        h = np.full(len(P), self.grids[-1][1].h)
        todo = np.ones(len(P), bool)
        for name, g in self.grids:
            idx = np.flatnonzero(todo & g.inside(P))
            if not len(idx):
                continue
            v, s = g.sample(P[idx])
            good = s >= need
            val[idx[good]], sup[idx[good]], h[idx[good]] = v[good], s[good], g.h
            todo[idx[good]] = False
            if name == "near":                           # u auta prázdné políčko = těleso, hrubou mřížkou ho nepřekrýt
                todo[idx] = False
        return val, sup, h


def _stamp(item, name):
    """(cesta, čas změny) souboru s výsledky jako klíč paměti, nebo None, když soubor není."""
    path = os.path.join(item["dir"], name)
    try:
        return path, os.path.getmtime(path)
    except OSError:
        return None


def load(item, case):
    """Uložený proud auta při dané rychlosti, nebo None (starší výsledky nebo selhaný export)."""
    key = _stamp(item, "flow_%s.npz" % case)
    if key is None:
        return None
    with _LOCK:
        if key not in _MEM:
            with np.load(key[0]) as z:
                f = Flow({k: z[k] for k in z.files})
            _MEM[key] = f if f.grids else None
            while len(_MEM) > KEEP:
                _MEM.pop(next(iter(_MEM)))
        return _MEM[key]


def values(val, field, row, t_inf):
    """Veličina z hodnot Flow.sample v jednotkách stránky s řezy (rychlost m/s, součinitele tlaku, teplota °C)."""
    if field in ("cp", "cp0"):
        cp = val[:, 3] - ce.reference_pressure(row) / row["q"]
        return cp if field == "cp" else cp + (val[:, :3] ** 2).sum(axis=1)
    if field == "temperature":
        return val[:, 4] + t_inf
    return np.linalg.norm(val[:, :3], axis=1) * row["v"]


def at_points(flow, P, field, row, t_inf, need=MIN_SUPPORT):
    """Veličina v bodech P [mm]; NaN = těleso nebo místo mimo uložený proud."""
    val, sup, _h = flow.sample(P, need)
    v = values(val, field, row, t_inf).astype(float)
    v[sup <= 0] = np.nan
    return v


def plane(flow, axis, pos, field, row, t_inf, step=2.0):
    """Řez kolmý na osu axis v poloze pos [mm] jako mřížka s polem "v" (NaN = těleso)."""
    import pyvista as pv
    lo, hi = flow.bounds()
    k = "xyz".index(axis)
    n = np.maximum(np.floor((hi - lo) / step).astype(int), 1) + 1
    n[k] = 1
    org = lo + 0.5 * ((hi - lo) - (n - 1) * step)
    org[k] = pos
    img = pv.ImageData(dimensions=n, spacing=[step] * 3, origin=org)
    img["v"] = at_points(flow, np.asarray(img.points), field, row, t_inf)
    return img


def _by_wall(key, wall):
    """Které čtverce (celočíselné polohy key) leží u stěny: samy, nebo některý jejich soused mají bod na stěně."""
    lo = key.min(axis=0) - 1
    near = np.zeros(key.max(axis=0) - lo + 2, bool)
    at = np.unique(key[wall], axis=0) - lo
    for d in np.ndindex(3, 3, 3):
        near[tuple((at + d - 1).T)] = True
    return near[tuple((key - lo).T)]


def compare_slice(item, row, plane_name="auto", cell=6.0):
    """Kontrola uloženého proudu proti řezu na síti výpočtu (slice_<řez>_<případ>.npz): {"median", "p95" odchylky
    rychlosti / v∞, "cover" podíl bodů řezu, ve kterých proud je}, nebo None. Z každého čtverce cell mm jeden bod, jinak
    by převážila hustá mezní vrstva. Odchylky se berou jen dál od stěn: v mezní vrstvě se rychlost mění na desetinách
    milimetru, což mřížka zachytit nemá."""
    flow, path = load(item, row["name"]), os.path.join(item["dir"], "slice_%s_%s.npz" % (plane_name, row["name"]))
    if flow is None or not os.path.isfile(path):
        return None
    with np.load(path) as z:
        P = np.column_stack([z[k + "-coordinate"] for k in "xyz"]).astype(float) * 1000.0
        U = np.column_stack([z[k + "-velocity"] for k in "xyz"]).astype(float) / row["v"]
    lo, hi = flow.bounds()
    ok = ((P > lo) & (P < hi)).all(axis=1)
    P, U = P[ok], U[ok]
    if not len(P):
        return None
    key = np.floor(P / cell).astype(int)
    pick = np.unique(key, axis=0, return_index=True)[1]
    val, sup, _h = flow.sample(P[pick])
    use = (sup > 0) & ~_by_wall(key, ~U.any(axis=1))[pick]
    if not use.any():
        return None
    e = np.linalg.norm(val[:, :3] - U[pick], axis=1)[use]
    return {"median": float(np.median(e)), "p95": float(np.percentile(e, 95)), "cover": float((sup > 0).mean())}


# ====================================================================== síť výpočtu v rovinách kolem auta
def cuts(item):
    """Roviny, ve kterých je uložená síť výpočtu: {"x": [(poloha [mm], zdroj), …], "y": …, "z": …} podle polohy.
    Zdroj je jméno řezu (slicemesh_<jméno>.npz, výchozí poloha), nebo pořadí roviny v meshcuts.npz."""
    out = {a: [] for a in "xyz"}
    for p in item["info"]["planes"]:
        if p.get("export", True) and _stamp(item, "slicemesh_%s.npz" % p["name"]):
            out[p["field"][0]].append((1000.0 * p["value"], p["name"]))
    key = _stamp(item, "meshcuts.npz")
    if key is not None and key not in _CUTS:
        _CUTS[key] = []
        try:
            with np.load(key[0]) as z:
                _CUTS[key] = [("xyz"[a], 1000.0 * v) for a, v in zip(z["axis"].tolist(), z["pos"].tolist())]
        except Exception:  # noqa: BLE001 – poškozený soubor: zůstanou řezy ve výchozí poloze
            traceback.print_exc()
    for i, (a, pos) in enumerate(_CUTS.get(key, ())):
        out[a].append((pos, i))
    return {a: sorted(v, key=lambda c: c[0]) for a, v in out.items()}


def cut(item, i):
    """Síť v i-té rovině meshcuts.npz: (body [mm] (N, 3), počty vrcholů buněk, propojení)."""
    with np.load(os.path.join(item["dir"], "meshcuts.npz")) as z:
        a, uv = int(z["axis"][i]), z["p%d" % i]
        P = np.full((len(uv), 3), 1000.0 * z["pos"][i])
        P[:, [k for k in range(3) if k != a]] = 1e-3 * uv
        return P, z["c%d" % i].astype(int), z["i%d" % i].astype(int)


# ====================================================================== proudnice
def car_seeds(info, n):
    """Rovnoměrná mřížka bodů před autem, o něco větší než jeho čelní průmět."""
    lo, hi, z0 = info["bounds"][0], info["bounds"][1], info["box"]["z0"]
    W, z1 = max(-lo[1], hi[1]) + 30.0, hi[2] + 35.0
    H = z1 - z0 - 4.0
    nz = max(2, int(round(np.sqrt(n * H / (2.0 * W)))))
    ny = max(2, int(round(n / nz)))
    y = ((np.arange(ny) + 0.5) / ny * 2.0 - 1.0) * W
    z = z0 + 4.0 + (np.arange(nz) + 0.5) / nz * H
    Y, Z = np.meshgrid(y, z, indexing="ij")
    return np.column_stack([np.full(Y.size, lo[0] - 170.0), Y.ravel(), Z.ravel()])


def duct_seeds(info, n):
    """Body rozložené po průřezech vstupů kanálů (když auto vstup nemá, po otvorech heatboxu)."""
    from matplotlib.path import Path
    pr = [p for p in info["probes"] if p["kind"] == "inlet"] or [p for p in info["probes"] if p["kind"] == "hole"]
    total = sum(p["area_mm2"] for p in pr)
    out = []
    for p in pr:
        poly = np.asarray(p["poly"], float)
        m = poly.mean(axis=0)
        poly = m + 0.88 * (poly - m)
        a = np.sqrt(0.77 * p["area_mm2"] / max(n * p["area_mm2"] / total, 1.0))
        lo, hi = poly.min(axis=0), poly.max(axis=0)
        k = np.maximum(np.round((hi - lo) / a).astype(int), 1)
        g = [lo[i] + (np.arange(k[i]) + 0.5) / k[i] * (hi[i] - lo[i]) for i in (0, 1)]
        q = np.stack(np.meshgrid(*g, indexing="ij"), axis=-1).reshape(-1, 2)
        q = q[Path(poly).contains_points(q)]
        q = q if len(q) else m[None]
        out.append(np.asarray(p["point"], float) + q[:, :1] * np.asarray(p["u"]) + q[:, 1:] * np.asarray(p["v"]))
    return np.vstack(out) if out else np.zeros((0, 3))


class Walls:
    """Povrch auta pro proudnice. Proud stěnou neprochází, ale hodnoty z mřížky čáru u stěny kousek posunou do ní;
    krok, který by povrch protnul, se proto povede podél něj."""

    def __init__(self, locator, points, tris):
        """locator = vtkStaticCellLocator povrchu z bodů points a trojúhelníků tris."""
        from vtkmodules.vtkCommonCore import mutable
        a, b, c = (points[tris[:, k]] for k in range(3))
        n = np.cross(b - a, c - a)
        self.hit = locator.IntersectWithLine
        self.nrm = (n / np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None]).tolist()
        self.lo, self.hi = points.min(axis=0) - 3.0, points.max(axis=0) + 3.0
        self.t, self.sub, self.cell = mutable(0.0), mutable(0), mutable(0)
        self.x, self.pc = [0.0] * 3, [0.0] * 3

    def step(self, p, d, ds):
        """Nový bod z p po kroku ds ve směru d (jednotkový), nebo None, když se není kam pohnout."""
        for _ in range(4):
            q = [p[k] + ds * d[k] for k in (0, 1, 2)]
            far = [p[k] + (ds + 0.05) * d[k] for k in (0, 1, 2)]
            if not self.hit(p, far, 1e-4, self.t, self.x, self.pc, self.sub, self.cell):
                return q
            n = self.nrm[int(self.cell)]
            c = d[0] * n[0] + d[1] * n[1] + d[2] * n[2]
            d = [d[k] - c * n[k] for k in (0, 1, 2)]                     # směr podél stěny …
            s = (d[0] ** 2 + d[1] ** 2 + d[2] ** 2) ** 0.5
            if s < 1e-3:
                return None
            c = -0.15 if c > 0 else 0.15                                # … a trochu od ní
            d = [d[k] / s + c * n[k] for k in (0, 1, 2)]
            s = (d[0] ** 2 + d[1] ** 2 + d[2] ** 2) ** 0.5
            d = [k / s for k in d]
        return None


def trace(flow, seeds, sense=1.0, walls=None, length=2600.0, slow=0.01, cancel=None):
    """Čáry po proudu (sense 1) nebo proti němu (-1) z bodů seeds. Krok je polovina políčka mřížky, směr z poloviny
    kroku (Runge–Kutta 2). Čára skončí na okraji oblasti, ve stojícím vzduchu (|u| < slow · v∞) nebo v těsném koutě.
    Vrací (číslo čáry, body, hodnoty) seřazené po čarách."""
    need = 0.02 if walls is not None else MIN_SUPPORT     # se skutečným povrchem stačí jediné platné políčko
    ids, X = np.arange(len(seeds)), np.asarray(seeds, float).copy()
    val, sup, h = flow.sample(X, need)
    out, done = [], np.zeros(len(X))
    for _ in range(6000):
        speed = np.linalg.norm(val[:, :3], axis=1)
        go = (sup > 0) & (speed > slow) & (done < length)
        ids, X, val, sup, h, speed, done = (a[go] for a in (ids, X, val, sup, h, speed, done))
        if not len(ids) or (cancel is not None and cancel()):
            break
        out.append((ids, X, val))
        ds = 0.5 * h
        d = sense * val[:, :3] / speed[:, None]
        vm, sm, _h = flow.sample(X + 0.5 * ds[:, None] * d, need)
        sp = np.linalg.norm(vm[:, :3], axis=1)
        ok = (sm > 0) & (sp > slow)
        d[ok] = sense * vm[ok, :3] / sp[ok, None]
        new = X + ds[:, None] * d
        if walls is not None:
            for i in np.flatnonzero(((X > walls.lo) & (X < walls.hi)).all(axis=1)):
                q = walls.step(X[i].tolist(), d[i].tolist(), float(ds[i]))
                new[i] = np.inf if q is None else q
        X, done = new, done + ds
        val, sup, h = flow.sample(X, need)
    if not out:
        return np.zeros(0, int), np.zeros((0, 3)), np.zeros((0, 5))
    ids, X, val = (np.concatenate([o[k] for o in out]) for k in range(3))
    o = np.argsort(ids, kind="stable")
    return ids[o], X[o], val[o]


class Lines:
    """Proudnice: mesh (PolyData s polem "v"), body jdou v každé čáře po proudu. Nakreslit jde i jen jejich začátek."""

    def __init__(self, ids, X, v):
        """ids = číslo čáry každého bodu (neklesá), X body, v hodnoty pro barvu; každá čára má aspoň dva body."""
        import pyvista as pv
        self.start = np.flatnonzero(np.diff(ids, prepend=-1))
        self.n = np.diff(self.start, append=len(ids))
        x = X[:, 0] - X[:, 0].min()
        size = float(x.max())
        off = 2.0 * size * np.repeat(np.arange(len(self.n)), self.n)       # každá čára zvlášť
        self.part = (np.maximum.accumulate(x + off) - off) / size          # nejdál po proudu, kam už čára došla (0–1)
        self.mesh, self.shown = pv.PolyData(X, lines=self._cells(1.0)), 1.0
        self.mesh["v"] = v

    def _cells(self, part):
        keep = self.part <= part + 1e-6
        n = np.add.reduceat(keep.astype(int), self.start)
        some = n > 1
        ids, n = np.flatnonzero(keep & np.repeat(some, self.n)), n[some]
        return np.insert(ids, np.cumsum(n) - n, n)

    def show(self, part):
        """Nakreslí čáry jen do místa part podél auta: 0 = začátek před ním, 1 = konec za ním."""
        if part != self.shown:
            self.shown = part
            self.mesh.lines = self._cells(part)


def streamlines(item, row, kind, n, color, t_inf, walls=None, cancel=None):
    """Proudnice (Lines). kind: "car" = kolem auta, "duct" = kanály a heatbox; None = není z čeho. walls = Walls
    povrchu auta."""
    flow, info = load(item, row["name"]), item["info"]
    if flow is None:
        return None
    seeds, parts = duct_seeds(info, n) if kind == "duct" else car_seeds(info, n), []
    if kind == "duct":                                   # od ústí nejdřív proti proudu; body otočit, ústí je i ve druhé
        ids, X, val = trace(flow, seeds, -1.0, walls, cancel=cancel)
        rest = np.diff(ids, prepend=-1) == 0
        parts.append([a[rest][::-1] for a in (ids, X, val)])
    parts.append(trace(flow, seeds, 1.0, walls, cancel=cancel))
    ids, X, val = (np.concatenate(p) for p in zip(*parts))
    o = np.argsort(ids, kind="stable")
    o = o[np.bincount(ids)[ids[o]] > 1] if len(ids) else o
    if not len(o):
        return None
    return Lines(ids[o], X[o], values(val[o], color, row, t_inf).astype(float))
