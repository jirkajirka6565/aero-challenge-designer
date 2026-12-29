"""Odtržení proudu na povrchu auta z výsledků CFD.

Rozhoduje, kterým směrem teče vzduch u povrchu. Hodnota na povrchu je smykové napětí ve směru jízdního proudu
v tisícinách dynamického tlaku: nad HOLD proud drží, mezi 0 a HOLD skoro stojí (slábne) a pod nulou teče zpátky k předku
auta – je odtržený. Směr dává přímo vektor smykového napětí; výsledky do 28. 12. 2026 mají jen jeho velikost, směr se
u nich bere z proudu uloženého pro 3D (car_flow) NEAR mm nad povrchem. Ověřeno na uzlech sítě v řezu středem auta: směr
z uloženého proudu sedí všude kromě bublin tenčích než asi 2 mm.

Nehodnotí se (NaN, šedě): zadní stěna, protože za ní je proud odtržený vždycky, vnitřky podběhů a jiné díly než
karoserie. Na čelní ploše přídě proud drží vždycky, jen se od místa nárazu rozbíhá na všechny strany.
"""
import numpy as np

from . import car_eval as ce
from . import car_flow as cf

HOLD = 1.0                       # od jakého smykového napětí [tisíciny dyn. tlaku] proud bezpečně drží
NEAR = (2.0, 4.0)                # jak daleko od povrchu [mm] se bere směr; druhá, kde první nevyjde
BACK_FACE, NOSE_FACE = 0.7, -0.6         # od jaké podélné složky normály je plocha zadní stěna a čelo přídě
ISLAND, PATCH = 40.0, 100.0      # nejmenší ostrůvek [mm²], který se kreslí, a který se počítá jako odtržení
ARROW_STEP, ARROW = 11.0, 7.0    # rozestup a délka šipek [mm]
BACK_FLOW = -0.02                # rychlost podél auta / v∞, od které je vzduch v prostoru „zpětný proud“
NAMES = ("teče zpátky", "slábne", "drží")                       # červená, žlutá, zelená
COLORS = ("#EE6352", "#F0C94A", "#5FB58A")
PLACES = (("hood", "Příď a kapota"), ("roof", "Střecha"), ("left", "Levý bok"), ("right", "Pravý bok"))
_MEM = {}


def color_map():
    """Tři barvy v mezích stupnice −HOLD až 2·HOLD, takže hranice leží na 0 a na HOLD."""
    from matplotlib import colormaps
    from matplotlib.colors import ListedColormap
    name = "aero_odtrzeni"
    if name not in colormaps:
        colormaps.register(ListedColormap(COLORS, name))
    return name


def category(val):
    return NAMES[0 if val < 0 else 1 if val < HOLD else 2]


def _unit(v):
    return v / np.maximum(np.linalg.norm(v, axis=1), 1e-9)[:, None]


def _areas(P, F):
    n = 0.5 * np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    a = np.linalg.norm(n, axis=1)
    return a, n / np.maximum(a, 1e-12)[:, None]


def _body(item):
    """Karoserie: {"P" (všechny body auta), "F" (trojúhelníky karoserie), "n" (normály v bodech), "rated" (body, které
    se hodnotí), "area", "place" (číslo místa z PLACES trojúhelníku, −1 = žádné), "end" (x konce)} nebo None."""
    surf = ce.car_surface(item)
    if surf is None or "car_body" not in surf[3]:
        return None
    P, F, zone, names = surf
    B = F[zone == names.index("car_body")]
    area, tn = _areas(P, B)
    n = np.zeros_like(P)
    for k in range(3):
        for i in range(3):
            n[:, i] += np.bincount(B[:, k], area * tn[:, i], len(P))
    n, used = _unit(n), np.zeros(len(P), bool)
    used[B] = True
    x0, x1 = P[used, 0].min(), P[used, 0].max()
    back = (n[:, 0] > 0.85) | (n[:, 0] > BACK_FACE) & (P[:, 0] > x1 - 0.15 * (x1 - x0))
    hidden = np.zeros(len(P), bool)
    for w in ("car_wheels_f", "car_wheels_r"):
        W = P[np.unique(F[zone == names.index(w)])] if w in names else ()
        if len(W):                                       # kolo a vnitřek jeho podběhu
            lo, hi = W.min(axis=0), W.max(axis=0)
            r = 0.5 * (hi[0] - lo[0])
            d = np.array([0.5 * (lo[0] + hi[0]), lo[2] + r]) - P[:, (0, 2)]
            far = np.linalg.norm(d, axis=1)
            hidden |= (far < r + 14.0) & ((n[:, (0, 2)] * d).sum(axis=1) > 0.6 * far)
            hidden |= (far < r + 1.0) & (np.abs(P[:, 1]) < 85.0)
    c = P[B].mean(axis=1)
    top = P[used & (np.abs(P[:, 1]) < 15.0) & (n[:, 2] > 0.5)]           # střecha začíná v 80 % největší výšky
    start = top[top[:, 2] > 0.8 * top[:, 2].max(), 0].min() if len(top) else x0
    side, place = np.abs(tn[:, 1]) > np.abs(tn[:, 2]), np.full(len(B), -1)
    place[~side & (tn[:, 2] > 0) & (c[:, 0] < start)] = 0
    place[~side & (tn[:, 2] > 0) & (c[:, 0] >= start)] = 1
    place[side & (tn[:, 1] < 0)] = 2
    place[side & (tn[:, 1] > 0)] = 3
    return {"P": P, "F": B, "n": n, "rated": used & ~back & ~hidden, "area": area, "place": place, "end": x1}


def _direction(item, row, b, idx):
    """(jednotkový směr proudu u povrchu v bodech idx, smykové napětí / q v tisícinách, přesný) nebo None. Nulový směr =
    v tom místě ho nejde zjistit."""
    P, n = b["P"][idx], b["n"][idx]
    vec = ce.wall_shear(item, row["name"])
    if vec is not None:
        k, d = ce.nearest_points(P, vec[0])
        v = vec[1][k]
        size, exact = np.linalg.norm(v, axis=1), True
    else:
        tau, flow = ce.surface_field(item, row["name"], "wall-shear"), cf.load(item, row["name"])
        if tau is None or flow is None:
            return None
        k, d = ce.nearest_points(P, tau[0])
        size, exact = np.abs(tau[1][k]), False
        v, todo = np.zeros((len(P), 3)), np.arange(len(P))
        for h in NEAR:
            val, sup, _h = flow.sample(P[todo] + h * n[todo], 0.02)
            v[todo[sup > 0]] = val[sup > 0, :3]
            todo = todo[sup <= 0]
    v = _unit(v - (v * n).sum(axis=1)[:, None] * n)
    v[d > 8.0] = 0.0
    return v, 1000.0 * size / row["q"], exact


def _smooth(val, F, passes=4):
    """Hodnoty v bodech zprůměrované se sousedy (NaN se nepočítá), ať hranice nekopíruje políčka mřížky."""
    e = np.concatenate([F[:, (0, 1)], F[:, (1, 2)], F[:, (2, 0)]])
    e = np.concatenate([e, e[:, ::-1]])
    e = e[np.isfinite(val[e[:, 0]]) & np.isfinite(val[e[:, 1]])]
    many = np.bincount(e[:, 0], minlength=len(val))
    for _ in range(passes):
        val = (val + np.bincount(e[:, 0], val[e[:, 1]], len(val))) / (1.0 + many)
    return val


def _patches(P, F, area):
    """Souvislé plochy z trojúhelníků F: (číslo plochy trojúhelníku, velikosti [mm²])."""
    import pyvista as pv
    if not len(F):
        return np.zeros(0, int), np.zeros(0)
    ids, back = np.unique(F, return_inverse=True)
    m = pv.PolyData(P[ids], np.column_stack([np.full(len(F), 3), back.reshape(-1, 3)]).ravel())
    reg = np.asarray(m.connectivity("all").cell_data["RegionId"]).astype(int)
    return reg, np.bincount(reg, area)


def state(item, row):
    """Proud u povrchu auta při rychlosti row: {"val" (hodnota ve všech bodech povrchu auta, NaN = nehodnotí se),
    "dir" (směr proudu v bodech), "where" {místo z PLACES: None (drží), nebo (kolik mm před koncem auta odtržení
    začíná, plocha [mm²])}, "exact" (směr je přímo ze sítě výpočtu), "body"} nebo None, když ho z výsledků nejde určit.
    Pamatuje se."""
    key = cf._stamp(item, "surface_%s.npz" % row["name"])
    if key is None:
        return None
    if key not in _MEM:
        _MEM[key] = _state(item, row)
        while len(_MEM) > 6:
            _MEM.pop(next(iter(_MEM)))
    return _MEM[key]


def _state(item, row):
    b = _body(item)
    if b is None:
        return None
    P, F, n, idx = b["P"], b["F"], b["n"], np.flatnonzero(b["rated"])
    got = _direction(item, row, b, idx)
    if got is None:
        return None
    v, size, exact = got
    along = np.array([1.0, 0.0, 0.0]) - n[idx, :1] * n[idx]
    s = size * (v * _unit(along)).sum(axis=1)
    s = np.where(n[idx, 0] < NOSE_FACE, np.maximum(np.abs(s), 1.01 * HOLD), s)
    s[~v.any(axis=1)] = np.nan
    val, vel = np.full(len(P), np.nan), np.zeros_like(P)
    val[idx], vel[idx] = s, v
    val = _smooth(val, F)
    for low, instead in ((0.0, 0.5 * HOLD), (HOLD, 1.01 * HOLD)):           # drobné ostrůvky pryč
        t = np.flatnonzero(np.nan_to_num(val[F], nan=9.0).max(axis=1) < low)
        reg, size = _patches(P, F[t], b["area"][t])
        small = np.unique(F[t[size[reg] < ISLAND]])
        val[small] = np.maximum(val[small], instead)
    red, where = np.nan_to_num(val[F], nan=9.0).mean(axis=1) < 0, {}
    for i, (name, _label) in enumerate(PLACES):
        t = np.flatnonzero(red & (b["place"] == i))
        reg, size = _patches(P, F[t], b["area"][t])
        where[name] = None
        if len(size) and size.max() >= PATCH:
            t = t[reg == size.argmax()]
            x = P[F[t]].mean(axis=1)[:, 0]
            o = np.argsort(x)
            start = x[o][np.searchsorted(np.cumsum(b["area"][t][o]), 0.03 * size.max())]
            where[name] = float(b["end"] - start), float(size.max())
    return {"val": val, "dir": vel, "where": where, "exact": exact, "body": b}


def arrows(st):
    """Šipky směru proudu na karoserii (PolyData z čar), přibližně po ARROW_STEP mm."""
    import pyvista as pv
    P, n = st["body"]["P"], st["body"]["n"]
    i = np.flatnonzero(np.isfinite(st["val"]) & st["dir"].any(axis=1))
    if not len(i):
        return None
    cell = np.floor(P[i] / ARROW_STEP).astype(int)
    off = ((P[i] - (cell + 0.5) * ARROW_STEP) ** 2).sum(axis=1)
    o = np.lexsort((off, cell[:, 2], cell[:, 1], cell[:, 0]))
    p = i[o[np.r_[True, (np.diff(cell[o], axis=0) != 0).any(axis=1)]]]
    d, m = st["dir"][p], n[p]
    q = np.cross(m, d)
    a = P[p] + 1.2 * m - 0.5 * ARROW * d
    b = a + ARROW * d
    k = 4 * np.arange(len(p))
    lines = np.concatenate([np.column_stack([np.full(len(p), 2), k, k + 1]).ravel(),
                            np.column_stack([np.full(len(p), 3), k + 2, k + 1, k + 3]).ravel()])
    return pv.PolyData(np.stack([a, b, b - 2.4 * d + 1.5 * q, b - 2.4 * d - 1.5 * q], axis=1).reshape(-1, 3),
                       lines=lines)


def border(st):
    """Čára, na které se proud odtrhává (hranice mezi žlutou a červenou), kousek nad povrchem."""
    import pyvista as pv
    b = st["body"]
    f = b["F"][np.isfinite(st["val"][b["F"]]).all(axis=1)]
    if not len(f):
        return None
    ids, back = np.unique(f, return_inverse=True)
    m = pv.PolyData(b["P"][ids] + 0.3 * b["n"][ids], np.column_stack([np.full(len(f), 3), back.reshape(-1, 3)]).ravel())
    m["v"] = st["val"][ids]
    line = m.contour([0.0], scalars="v")
    line.clear_data()
    return line if line.n_cells else None


def back_flow(item, row):
    """Prostor kolem auta, kde vzduch teče zpátky (plocha, která ho ohraničuje), nebo None."""
    import pyvista as pv
    flow, step = cf.load(item, row["name"]), 3.5
    if flow is None:
        return None
    lo, hi = (np.array(b) for b in item["info"]["bounds"])
    lo, hi = lo - [10.0, 40.0, 0.0], hi + [250.0, 40.0, 40.0]
    lo[2] = item["info"]["box"]["z0"] + 1.0
    img = pv.ImageData(dimensions=((hi - lo) / step).astype(int) + 1, spacing=[step] * 3, origin=lo)
    val, sup, _h = flow.sample(np.asarray(img.points))
    img["u"] = np.where(sup > 0, val[:, 0], 0.05)
    m = img.contour([BACK_FLOW], scalars="u")
    m.clear_data()
    return m if m.n_cells else None
