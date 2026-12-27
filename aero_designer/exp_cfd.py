"""Síť CFD auta u vířičů a vzduchových clon: velikost buněk na lamelách a místa, kde má být síť jemnější.

Vír za lamelou má průměr jen pár milimetrů a proud z clony 3,5 mm, běžná síť auta (na zádi buňky 1,9 mm) by je hned
rozmazala. Za řadou vířičů proto vede podél povrchu pás jemnějších buněk až k zádi a proud z clony má svůj kolem štěrbiny
a podél vnějšího boku kola. Buňky jsou vždy zlomkem buněk v okolí auta (polovina na stupeň, jinak to hexcore neumí),
takže se se sítí zmenšují a jejich poměr zůstává.

Pás za vířiči se skládá z kvádrů, protože jiný tvar zjemnění ve Fluentu vyzkoušený není. Rozdělí se tak, aby co nejlíp
sledovaly klesající záď a zaoblení boků a přidaly co nejmíň buněk (_cover).
"""
import numpy as np
from matplotlib.path import Path

from . import experiments as ex

VANE_CELLS, VANE_MAX = 12.0, (0.25, 0.4)     # buněk na výšku lamely a meze největší z nich [mm]
VANE_MIN = 0.2                               # nejmenší buňka na lamele [mm], na tloušťku 0,8 mm vyjdou tři až čtyři
FRESH, TRAIL = 3, 2                          # stupně zjemnění: u lamel a štěrbiny (osmina), dál po proudu (čtvrtina)
FRESH_H, TRAIL_H = 8.0, 40.0                 # kam až za lamely sahají, v násobcích jejich výšky
# Výška pásu: násobek výšky lamely a přírůstek na milimetr délky. Proud od povrchu cestou k zádi stoupá: u C1 je stopa
# z výšky 6 mm po 90 mm ve 13 mm a u konce zádě ve 28 mm. Do stran se nerozšiřuje, na zádi se proud sbíhá k ose auta.
TOP_H, TOP_GROW, SIDE_H = 2.0, 0.1, 1.5
BOX_CELLS = 2.0e4                            # kolik buněk musí další kvádr ušetřit, aby se vyplatil
NEAR = 3.8                                   # buňka v okolí auta [mm], se kterou se rozdělení na kvádry počítá
GRID = 2.0                                   # rastr, ve kterém se počítá objem vzduchu a plocha v kvádru [mm]
JET = (8.0, 22.0)                            # clona: jemné místo sahá tolik mm před štěrbinu a za ni


def vane_cell(rows):
    """(nejmenší, největší) buňka na povrchu lamel [mm], stejná na všech sítích."""
    h = min(r.size["h"] for r in rows if r.vanes)
    return VANE_MIN, round(float(np.clip(h / VANE_CELLS, *VANE_MAX)), 3)


def zones(design):
    """Místa s jemnější sítí: [{"kind": "vg" (za vířiči) / "jet" (clona), "box": [x0, y0, z0, x1, y1, z1] [mm], "level":
    stupeň zjemnění, "free": objem vzduchu [mm³], "area": povrch auta v něm [mm²]}]."""
    out = []
    for row in ex.rows_of(design):
        if row.vanes:
            out += _wake(design, row)
    c = ex.curtain_of(design)
    if c.channel is not None:
        out += _jet(design, c)
    return out


def merged(lists):
    """Místa z několika návrhů dohromady, stejná jen jednou."""
    out = {}
    for z in (z for zs in lists for z in zs):
        out.setdefault((z["level"],) + tuple(round(v, 1) for v in z["box"]), z)
    return list(out.values())


def _mirror(z):
    b = z["box"]
    return dict(z, box=[b[0], -b[4], b[2], b[3], -b[1], b[5]])


# ---------------------------------------------------------------- pás za vířiči
def _path(sk, p, n, xs):
    """Kudy po povrchu vede proud přes bod p s normálou n (řez rovinou, ve které leží n a osa x): body a normály
    v polohách xs, NaN za koncem karoserie."""
    m = ex._unit(np.cross([1.0, 0.0, 0.0], n))
    L, k = min(((L, int(np.argmin(np.linalg.norm(L - p, axis=1)))) for L, _c in sk.slice(p, m)),
               key=lambda q: np.linalg.norm(q[0][q[1]] - p))
    i = (np.arange(len(L)) + k) % len(L)
    fwd, back = L[i], L[(2 * k - i) % len(L)]                     # od p oběma směry kolem auta
    if fwd[min(3, len(L) - 1), 0] < back[min(3, len(L) - 1), 0]:
        fwd, back = back, fwd

    def run(X, sg):
        """Úsek, na kterém x roste (sg 1) nebo klesá (−1)."""
        stop = np.nonzero(sg * (X[:, 0] - np.maximum.accumulate(sg * X[:, 0]) * sg) < -0.5)[0]
        X = X[: stop[0]] if len(stop) else X
        keep = np.r_[True, sg * np.diff(X[:, 0]) > 1e-6]
        return X[keep]
    A, B = run(back, -1.0)[::-1], run(fwd, 1.0)
    Q = np.vstack([A[:-1], B])
    Q = Q[np.r_[True, np.diff(Q[:, 0]) > 1e-6]]
    P = np.column_stack([np.interp(xs, Q[:, 0], Q[:, i], left=np.nan, right=np.nan) for i in range(3)])
    N = np.cross(m, np.gradient(P, xs, axis=0))
    N /= np.maximum(np.linalg.norm(N, axis=1), 1e-9)[:, None]
    N[~np.isfinite(N).all(axis=1)] = n
    return P, N * np.where((N @ n)[:, None] < 0, -1.0, 1.0)


def _runs(row, X, s):
    """Souvislé úseky řady na pravé straně [(od, do)] – vzdálenosti od osy po obvodu řezu, i s okrajem."""
    q = np.sort([s[int(np.argmin(np.linalg.norm(X - v.O, axis=1)))] for v in row.vanes if v.O[1] > -1e-6])
    h = row.size["h"]
    out = [(g[0] - SIDE_H * h, g[-1] + SIDE_H * h) for g in np.split(q, np.nonzero(np.diff(q) > 6.0 * h)[0] + 1)]
    return [(0.0 if a < 2.0 * h and row.center else max(a, 0.0), min(b, float(s[-1]))) for a, b in out]


def _wake(design, row):
    """Pás za řadou vířičů: kousek před lamelami začne, jemnější část sahá FRESH_H výšek za ně, zbytek až k zádi."""
    h, half = row.size["h"], 0.5 * row.size["len"]
    sk = ex.skin(design)
    X, s = sk.section(row.x)
    x0, x1, x2 = row.x - half - h, row.x + half + FRESH_H * h, min(row.x + half + TRAIL_H * h, design.xr)
    x1 = min(x1, x2)
    n1, n2 = (max(int(round((b - a) / 5.0)), 1) if b - a > 2.0 else 0 for a, b in ((x0, x1), (x1, x2)))
    xs = np.concatenate([np.linspace(x0, x1, 2 * n1 + 1), np.linspace(x1, x2, 2 * n2 + 1)[1:]])
    top = TOP_H * h + TOP_GROW * np.maximum(xs - row.x - half, 0.0)
    near, part = sk.part(row.x - 10.0, row.x + 10.0), sk.part(x0 - 5.0, 1e9, compact=True)
    out = []
    for a, b in _runs(row, X, s):
        pts = []
        for q in np.linspace(a, b, max(int(np.ceil((b - a) / 5.0)), 1) + 1):
            p = ex._at(X, s, q)
            P, N = _path(part, p, near.normal(p, 4.0), xs)
            flat = np.maximum(np.linalg.norm(N[:, 1:], axis=1), 0.5)      # pás se nekloní dozadu, kvádry by se překrývaly
            N = N * [0.0, 1.0, 1.0] / np.maximum(np.linalg.norm(N[:, 1:], axis=1), 1e-6)[:, None]
            pts.append(np.stack([P - 0.5 * N, P + (top / flat)[:, None] * N]))
        pts = np.array(pts)                                        # (stopa, dole / nahoře, x, 3)
        room = _Room(design, sk, pts)
        for i0, n, level in ((0, n1, FRESH), (2 * n1, n2, TRAIL)):
            for z in _cover(pts[:, :, i0:i0 + 2 * n + 1], a <= 0.0, room, level) if n else ():
                out += [z] if z["box"][1] < 0.0 else [z, _mirror(z)]
    return out


class _Room:
    """Objem vzduchu a plocha karoserie v libovolném kvádru s y ≥ 0, sečtené v rastru GRID."""

    def __init__(self, design, sk, pts):
        q = pts.reshape(-1, 3)
        self.lo = np.floor(np.nanmin(q, axis=0) / GRID) * GRID - GRID
        self.lo[1] = 0.0
        n = np.ceil((np.nanmax(q, axis=0) - self.lo) / GRID).astype(int) + 2
        c = [self.lo[i] + (np.arange(n[i]) + 0.5) * GRID for i in range(3)]
        yz = np.stack(np.meshgrid(c[1], c[2], indexing="ij"), axis=-1).reshape(-1, 2)
        free = np.ones(n)
        ok = (c[0] > design.xf) & (c[0] < design.xr)
        for i, ring in zip(np.nonzero(ok)[0], design.slice_grid(c[0][ok])):
            free[i] = ~Path(ring[:, 1:3]).contains_points(yz).reshape(n[1], n[2])
        k = np.floor((sk.M - self.lo) / GRID).astype(int)
        m = ((k >= 0) & (k < n)).all(axis=1)
        area = np.bincount(np.ravel_multi_index(k[m].T, n), sk.area[m], int(np.prod(n))).reshape(n)
        self.sum = [np.pad(v, ((1, 0),) * 3).cumsum(0).cumsum(1).cumsum(2) for v in (free * GRID ** 3, area)]
        self.n = n

    def __call__(self, lo, hi):
        """(objem vzduchu [mm³], plocha karoserie [mm²])."""
        a, b = (np.clip(np.round((v - self.lo) / GRID).astype(int), 0, self.n) for v in (lo, hi))
        return [float(sum((-1) ** (i + j + k) * S[(b, a)[i][0], (b, a)[j][1], (b, a)[k][2]]
                          for i in (0, 1) for j in (0, 1) for k in (0, 1))) for S in self.sum]


def _cover(pts, mid, room, level):
    """Kvádry kolem pásu pts (stopa, dole / nahoře, x, 3) s nejmenším počtem buněk: délka se rozdělí na úseky a v každém
    úseku se stopy rozdělí na nejvýš čtyři skupiny. mid = pás vede přes osu auta (první skupina je na obou stranách)."""
    size, m = NEAR / 2.0 ** level, len(pts)

    def boxes(i, j):
        """(buněk, kvádry) nejlepšího rozdělení úseku mezi i-tým a j-tým řezem."""
        best = (np.inf, [])
        for g in range(1, min(4, m - 1) + 1):
            cut = np.round(np.linspace(0, m - 1, g + 1)).astype(int)
            cells, out = 0.0, []
            for a, b in zip(cut[:-1], cut[1:]):
                q = pts[a:b + 1, :, i:j + 1].reshape(-1, 3)
                q = q[np.isfinite(q).all(axis=1)]
                if len(q) < 4:
                    continue
                lo, hi = q.min(axis=0), q.max(axis=0)
                both = mid and a == 0
                lo[1] = 0.0 if both else max(lo[1], 0.0)
                free, area = room(lo, hi)
                cells += 2.0 * (free / size ** 3 + 21.0 * area / size ** 2) + (1 if both else 2) * BOX_CELLS
                lo[1] = -hi[1] if both else lo[1]
                k = 2.0 if both else 1.0
                out.append({"kind": "vg", "box": [round(float(v), 2) for v in (*lo, *hi)], "level": level,
                            "free": k * free, "area": k * area})
            best = min(best, (cells, out), key=lambda t: t[0]) if out else best
        return best if best[1] else (0.0, [])
    n = (pts.shape[2] - 1) // 2
    cost, how = [0.0] + [np.inf] * n, [None] * (n + 1)              # nejlevnější pokrytí prvních k úseků
    for j in range(1, n + 1):
        for i in range(j):
            c, out = boxes(2 * i, 2 * j)
            if cost[i] + c < cost[j]:
                cost[j], how[j] = cost[i] + c, (i, out)
    out, j = [], n
    while j:
        j, more = how[j]
        out = more + out
    return out


# ---------------------------------------------------------------- proud z clony
def _jet(design, c):
    """Štěrbina clony s kouskem proudu za ní a dál proud podél vnějšího boku kola (obě strany auta)."""
    g = c.channel.geoms()[0]
    rings = g["C"][:, None] + g["U"][:, None] * g["R"][:, :, 0:1] + g["V"][:, None] * g["R"][:, :, 1:2]
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(g["C"], axis=0), axis=1))])
    end = np.linalg.norm(c.channel.frame_at(c.span[1])[0] - g["C"], axis=1).argmin()       # kde štěrbina vychází ven
    R = rings[(s >= s[end] - JET[0]) & (s <= s[end])]
    R = (R * [1.0, np.sign(R[..., 1].mean()), 1.0]).reshape(-1, 3)                         # pravá strana
    lo, hi = R.min(axis=0), R.max(axis=0)
    x = float(g["C"][end, 0])
    cx, cz, rin, _rout, _yt = min(design.arch_params())
    wheel = next((w for w in (design.data.get("_platform") or {}).get("wheels") or [] if abs(w[0] - cx) < 5.0), None)
    r = float(wheel[2]) if wheel else rin - 5.0
    out = max(hi[1], ex.WHEEL_Y)
    fresh = [x - JET[0], lo[1] - 3.0, lo[2] - 2.0, x + JET[1], out + 5.0, hi[2] + 3.0]
    trail = [x + JET[1], ex.WHEEL_Y - 7.0, lo[2] - 4.0, cx + r + 10.0, out + 10.0, hi[2] + 8.0]
    tall = hi[2] - lo[2]
    res = []
    for box, level, area in ((fresh, FRESH, 40.0 * tall), (trail, TRAIL, 65.0 * tall)):     # plocha: odhad
        d = np.subtract(box[3:], box[:3])
        z = {"kind": "jet", "box": [round(float(v), 2) for v in box], "level": level, "free": 0.7 * float(d.prod()),
             "area": area}
        res += [z, _mirror(z)]
    return res
