"""Automatické úpravy karoserie: aby se do ní vešel interiér a odporu přitom přibylo co nejméně (fit_interior).

Nejdřív se hledá to, co odpor nepřidá: posunout interiér po ose auta nebo na výšku (jen kam do ničeho nenarazí)
a stáhnout podběhy těsněji ke kolům, nejvýš na hodnoty nových modelů. Zbytek udělá tvar: posunou se body, které v návrhu
už jsou – výšky bodů střechy, šířky půdorysu a body průřezů. O kolik se při posunu každého z nich pohne povrch auta, se
změří na prstencích (Skin.D) a hledané posuny jsou řešením úlohy nejmenších čtverců s omezeními (Program):
- interiér musí mít od povrchu vůli aspoň AIM, heatbox nesmí být k povrchu blíž než teď pod tuto vůli,
- karoserie se jinde nesmí zúžit a k zádi klesat strměji, než proud udrží (Design.tail_max),
- cena = přírůstek čelní plochy auta (rozhoduje o odporu nejvíc) + zvlnění povrchu, hlavně podél auta.
Povrch se s posuny bodů mění jen přibližně lineárně, proto se výsledek změří na skutečném tvaru a úloha se zopakuje.
Stejnou cenou se porovnávají i polohy interiéru.
"""
import copy

import numpy as np

from .geometry import (FRESH_ARCHES, PROFILE_N, ZETA_MAX, Design, firm_lines, is_end, loose_lines,
                       migrate_sections)
from .interior import Slices, skin

CLEAR = 1.5                # vůle interiéru k povrchu karoserie, která zbude na stěnu [mm] (rules.WALL_MIN)
AIM = CLEAR + 0.15         # na jakou se míří (zaokrouhlení bodů) [mm]
SPARE = 0.6                # o kolik větší vůle je dobrá v podběhu (kontrola pravidel tam měří po 1 mm) [mm]
RING = 5.0                 # rozteč prstenců, na kterých se hlídá tvar [mm]
RAYS = 60                  # po kolika paprscích se měří čelní plocha
REACH = 25.0               # nejvýš o tolik se smí bod posunout [mm]
BEND, ROUND = 3000.0, 8.0  # cena zvlnění podél auta a po obvodu [mm² čelní plochy]
KEEP = 5e-4                # cena samotného posunutí povrchu
FIRM, STEEP, LOOSE = 2e4, 5e3, 100.0   # jak draho se platí nedodržení vůle, sklonu zádě a zúžení [mm² za mm²]
SHRINK = 0.3               # o tolik se karoserie zúžit smí [mm]
SAFE = 0.7                 # o kolik stupňů pod mezí sklonu má záď zůstat
UP = 10.0                  # nejvýš o tolik se interiér zvedne nad desku podvozku [mm]
MOVE = (2.0, 4.0)          # cena posunu interiéru o 1 mm podél auta a na výšku (když je to jinak jedno, zůstane)
MISS, TIGHT = 1e4, 150.0   # cena 1 mm, o který interiér zůstane v podběhu, a 1 mm chybějící rezervy SPARE
TIP = ("Posune interiér, stáhne podběhy ke kolům a upraví tvar karoserie jen o tolik,\n"         # u tlačítek Opravit
       "aby se do ní interiér vešel a odpor vzrostl co nejméně. Vrátit jde jedním krokem Zpět.")


# ------------------------------------------------------------------ posuny bodů
def plain(design):
    """Data návrhu s průřezy v novém formátu, seřazenými a bez automatických koncových – čísla bodů v nich platí."""
    data = dict(design.data)
    sec = migrate_sections(copy.deepcopy(data["sections"]))
    sec["stations"] = sorted((s for s in sec["stations"] if not s.get("auto")), key=lambda s: s["u"])
    data["sections"] = sec
    return data


def shape_vars(design, data, x0, x1, width):
    """Body, které se smí posunout, aby se změnil tvar mezi x0 a x1: [(co, dolní, horní mez posunu [mm])]. Co = ("top",
    bod), ("plan", bod) nebo ("sec", průřez, bod, 0 do strany / 1 na výšku, kolik je 1 mm v souřadnicích průřezu).
    width = největší pološířka auta."""
    out = []
    top = data["side"]["top"]
    for k in range(1, len(top) - 1):
        if top[k - 1][0] < x1 and top[k + 1][0] > x0:
            out.append((("top", k), -REACH, REACH))
    pts = data["plan"]["pts"]
    X = [float(design.x_of(q[0])) for q in pts]
    for k, q in enumerate(pts):
        if X[max(k - 1, 0)] < x1 and X[min(k + 1, len(X) - 1)] > x0 and width - q[1] > 0.05:
            out.append((("plan", k), -REACH, min(width - float(q[1]), REACH)))
    st = data["sections"]["stations"]
    X = [float(design.x_of(s["u"])) for s in st]
    for i, s in enumerate(st):
        if is_end(s) or X[max(i - 1, 0)] >= x1 or X[min(i + 1, len(X) - 1)] <= x0:
            continue
        _xt, zt, _xb, zb = (float(v) for v in design.ring_frame(X[i]))
        unit = (1.0 / float(design.bhalf(X[i])), 1.0 / max(zt - zb, 1.0))
        for j in range(1, len(s["pts"]) - 1):
            if j < s["iw"] and design.low_own(X[i]) < 0.02:       # dolní roh určuje hrana podvozku
                continue
            eta, zeta = s["pts"][j]
            if j != s["iw"]:
                out.append((("sec", i, j, 0, unit[0]), -min(REACH, eta / unit[0]), min(REACH, (1.0 - eta) / unit[0])))
            out.append((("sec", i, j, 1, unit[1]), -min(REACH, zeta / unit[1]),
                        min(REACH, (ZETA_MAX - zeta) / unit[1])))
    return out


def moved(data, vs, q, exact=False):
    """Data návrhu s body posunutými o q mm (vs z shape_vars), zaokrouhlená jako v editoru (exact: bez zaokrouhlení)."""
    out = dict(data)
    for (what, *ix), v in zip([v[0] for v in vs], q):
        if abs(v) < 1e-6:
            continue
        stage = {"top": "side", "plan": "plan", "sec": "sections"}[what]
        if out[stage] is data[stage]:
            out[stage] = copy.deepcopy(data[stage])
        if what == "sec":
            i, j, ax, unit = ix
            p = out[stage]["stations"][i]["pts"][j]
            p[ax] = float(p[ax] + v * unit) if exact else round(float(p[ax] + v * unit), 4)
        else:
            p = out[stage]["top" if what == "top" else "pts"][ix[0]]
            p[1] = float(p[1] + v) if exact else round(float(p[1] + v), 1)
    return out


# ------------------------------------------------------------------ úloha nejmenších čtverců s omezeními
class Program:
    """Hledá x s nejmenším ½ x'Hx + g'x, pro které A x ≥ b. Omezení i smí nevyjít, stojí to stiff[i] za mm² (inf =
    nesmí). Řeší se duální úloha (Lawson–Hanson): postupně se přidávají omezení, která řešení porušuje nejvíc."""

    def __init__(self, H, g, A, b, stiff):
        self.H, self.g = H, g
        self.Li = np.linalg.inv(np.linalg.cholesky(H))
        self.y = self.Li @ g
        self.fixed = self._rows(A, b, stiff)

    def _rows(self, A, b, stiff):
        B = A @ self.Li.T
        return B, b + B @ self.y, np.maximum(1.0 / stiff, 1e-9)

    def solve(self, A, b, stiff, on=(), tol=1e-3):
        """(x, cena, omezení, která řešení drží). A, b, stiff = další omezení (mají první čísla), on = odhad výsledku,
        třeba z podobné úlohy."""
        B, d, reg = (np.concatenate(v) for v in zip(self._rows(A, b, stiff), self.fixed))
        size = np.sqrt((B * B).sum(axis=1) + reg)
        lam, on, skip = np.zeros(len(d)), list(on), set()

        def best(on):
            return np.linalg.solve(B[on] @ B[on].T + np.diag(reg[on]), d[on])
        while on:
            z = best(on)
            if z.min() > 0:
                lam[on] = z
                break
            on = [k for k, v in zip(on, z) if v > 0]
        for _ in range(6 * len(self.y) + 200):
            w = (d - B @ (lam[on] @ B[on]) - reg * lam) / size
            w[on + sorted(skip)] = -np.inf
            j = int(np.argmax(w))
            if not w[j] > tol:
                break
            on.append(j)
            while on:
                z, old = best(on), lam[on]
                neg = z <= 0
                if not neg.any():
                    lam[on] = z
                    break
                new = old + float(np.min(old[neg] / (old[neg] - z[neg]))) * (z - old)
                lam[on] = np.where(new > 1e-12, new, 0.0)
                on = [k for k, v in zip(on, new) if v > 1e-12]
            skip = {j} if j not in on else set()           # omezení, které hned vypadlo, by se přidávalo pořád dokola
        x = self.Li.T @ (lam[on] @ B[on] - self.y)
        return x, float(0.5 * x @ self.H @ x + self.g @ x), on


# ------------------------------------------------------------------ povrch auta a jeho citlivost na posuny bodů
class Skin:
    """Karoserie bez podběhů na prstencích po RING mm: body G (prstence, obvod, 3), vnější normály N a D (prstence,
    obvod, posuny) – o kolik mm se povrch pohne kolmo ven na 1 mm posunu bodu z vs. q = posuny, se kterými se měří."""

    def __init__(self, design, data, vs, q=None):
        a, b = design.ring_range
        self.s = np.linspace(a, b, max(int(round((b - a) / RING)), 20) + 1)
        q = np.zeros(len(vs)) if q is None else np.asarray(q, float)
        self.G = self.grid(moved(data, vs, q, exact=True))
        along, around = np.gradient(self.G, axis=0), np.gradient(self.G, axis=1)
        N = np.cross(around, along)
        self.N = N / np.maximum(np.linalg.norm(N, axis=-1, keepdims=True), 1e-9)
        mid = self.G.mean(axis=1, keepdims=True) * [1.0, 0.0, 1.0]
        self.N *= np.sign(((self.G - mid) * self.N).sum(axis=(1, 2)))[:, None, None]
        D = [((self.grid(moved(data, vs, q + e, exact=True)) - self.G) * self.N).sum(axis=-1) for e in np.eye(len(vs))]
        self.D = np.stack(D, axis=-1) if D else np.zeros(self.G.shape[:2] + (0,))
        self.zc = (self.G[:, 0, 2] + self.G[:, -1, 2]) / 2         # střed prstence pro měření úhlu
        self.phi = np.maximum.accumulate(np.arctan2(self.G[..., 2] - self.zc[:, None], self.G[..., 1]), axis=1)
        z = self.zc[len(self.s) // 4: -(len(self.s) // 4)]
        self.axis = float(np.median(z))                            # výška, kolem které se měří čelní plocha

    def grid(self, data):
        return Design(dict(data, arches={"enabled": False})).body_grid(self.s)[:, :PROFILE_N]

    def at(self, P):
        """Řádky D v místech P (n, 3) na povrchu auta (nebo těsně u něj)."""
        f = np.interp(P[:, 0], self.s, np.arange(len(self.s)))
        i = np.minimum(f.astype(int), len(self.s) - 2)
        out = 0.0
        for k, w in ((i, 1.0 - (f - i)), (i + 1, f - i)):
            a = np.arctan2(P[:, 2] - self.zc[k], np.abs(P[:, 1]))
            c = np.clip((self.phi[k] <= a[:, None]).sum(axis=1) - 1, 0, PROFILE_N - 2)
            p0, p1 = self.phi[k, c], self.phi[k, c + 1]
            t = np.clip((a - p0) / np.maximum(p1 - p0, 1e-9), 0.0, 1.0)[:, None]
            out = out + w[:, None] * (self.D[k, c] * (1 - t) + self.D[k, c + 1] * t)
        return out

    def roughness(self):
        """Matice ceny zvlnění a posunutí povrchu: q' M q."""
        c = np.unique(np.r_[np.arange(0, PROFILE_N, 3), PROFILE_N - 1])
        D, G, m = self.D[:, c], self.G[:, c], self.D.shape[-1]
        dx = float(np.diff(self.s).mean())
        ds = np.linalg.norm(np.diff(G, axis=1), axis=-1)
        width = np.zeros(G.shape[:2])
        width[:, 1:] += ds / 2
        width[:, :-1] += ds / 2
        area = width * dx

        def add(E, w):
            E = (E * np.sqrt(w)[..., None]).reshape(-1, m)
            return E.T @ E
        h0, h1 = np.maximum(ds[:, :-1], 0.5)[..., None], np.maximum(ds[:, 1:], 0.5)[..., None]
        curl = 2 * (D[:, 2:] / (h1 * (h0 + h1)) - D[:, 1:-1] / (h0 * h1) + D[:, :-2] / (h0 * (h0 + h1)))
        return (KEEP * add(D, area) + BEND * add((D[2:] - 2 * D[1:-1] + D[:-2]) / dx ** 2, area[1:-1])
                + ROUND * add(curl, area[:, 1:-1]))

    def steeper(self, design):
        """Omezení (A, b) na další posuny: kde povrch k zádi klesá a proud na něm ještě drží, nesmí začít klesat moc
        strmě. Řádek = o kolik se povrch zvedne na 10 mm délky auta."""
        c = np.arange(4, PROFILE_N, 8)
        N, X = (self.N[1:, c] + self.N[:-1, c]) / 2, (self.G[1:, c, 0] + self.G[:-1, c, 0]) / 2
        slope = np.degrees(np.arcsin(np.clip(N[..., 0], -1.0, 1.0)))
        side = np.abs(N[..., 2]) <= np.abs(N[..., 1])
        limit = np.where(side, design.tail_max("side", X), design.tail_max("roof", X))
        m = (slope > limit - 8.0) & (slope < limit + 3.0)
        A = (self.D[1:, c] - self.D[:-1, c]) * (10.0 / float(np.diff(self.s).mean()))
        return A[m], -10.0 * np.tan(np.radians(np.maximum(limit - SAFE - slope, 0.0)))[m]

    def radii(self, D=False):
        """Čelní průmět: vzdálenost prstenců od osy auta v paprscích (prstence, RAYS) a (D) jak se mění s posuny."""
        th = np.linspace(-np.pi / 2, np.pi / 2, RAYS + 1)
        th = (th[1:] + th[:-1]) / 2
        e = np.column_stack([np.cos(th), np.sin(th)])
        rho = np.full((len(self.s), RAYS), -np.inf)
        rate = np.zeros((len(self.s), RAYS, self.D.shape[-1])) if D else None
        for i in np.nonzero((self.G[:, 0, 2] < self.axis - 5) & (self.G[:, :, 2].max(axis=1) > self.axis + 5))[0]:
            Y, Z = self.G[i, :, 1], self.G[i, :, 2] - self.axis
            a = np.maximum.accumulate(np.arctan2(Z, Y))
            c = np.clip(np.searchsorted(a, th, side="right") - 1, 0, PROFILE_N - 2)
            v = np.column_stack([Y[c + 1] - Y[c], Z[c + 1] - Z[c]])
            det = e[:, 0] * v[:, 1] - e[:, 1] * v[:, 0]
            det = np.where(np.abs(det) > 1e-9, det, 1e-9)
            rho[i] = (Y[c] * v[:, 1] - Z[c] * v[:, 0]) / det
            if D:
                t = np.clip((Y[c] * e[:, 1] - Z[c] * e[:, 0]) / det, 0.0, 1.0)[:, None]
                n = self.N[i, c, 1:] * (1 - t) + self.N[i, c + 1, 1:] * t
                out = np.maximum((n * e).sum(axis=1), 0.3)[:, None]
                rate[i] = (self.D[i, c] * (1 - t) + self.D[i, c + 1] * t) / out
        return rho, rate


class Shape:
    """Úloha o tvaru karoserie: jak posunout body z vs, aby měly body P vůli AIM. q = dosavadní posuny."""

    def __init__(self, design, data, x0, x1, width):
        self.design, self.data = design, data
        self.vs = shape_vars(design, data, x0, x1, width)
        self.q = np.zeros(len(self.vs))
        self.R = None
        self.prepare()
        self.first = self.skin

    def prepare(self):
        """Změří citlivost tvaru kolem současných posunů a sestaví úlohu bez interiéru."""
        self.skin = sk = Skin(self.design, self.data, self.vs, self.q)
        m, K = len(self.vs), RAYS
        rho, rate = sk.radii(D=True)
        if self.R is None:
            self.R = np.maximum(rho.max(axis=0), 1.0)
        cost = 2 * self.R * np.pi / RAYS                           # o kolik mm² přibude čelní plochy na 1 mm poloměru
        H = np.zeros((m + K, m + K))
        H[:m, :m] = 2 * sk.roughness() + 0.3 * np.eye(m)
        H[m:, m:] = np.diag(0.2 * cost)
        i, k = np.nonzero(rho > self.R - 12.0)
        keep = sk.D[1:-1:3, ::6].reshape(-1, m)
        As, bs = sk.steeper(self.design)
        lo, hi = (np.array([v[n] for v in self.vs]) for n in (1, 2))
        Z = (lambda A: np.hstack([A, np.zeros((len(A), K))]))
        ray = np.hstack([-rate[i, k], np.eye(K)[k]])
        grow = np.hstack([np.zeros((K, m)), np.eye(K)])
        rows = [(ray, rho[i, k] - self.R[k] - rate[i, k] @ self.q, np.inf), (grow, np.zeros(K), np.inf),
                (Z(np.eye(m)), lo, np.inf), (Z(-np.eye(m)), -hi, np.inf),
                (Z(keep), np.full(len(keep), -SHRINK), LOOSE), (Z(As), bs + As @ self.q, STEEP)]
        self.program = Program(H, np.r_[np.zeros(m), cost], np.vstack([r[0] for r in rows]),
                               np.concatenate([r[1] for r in rows]),
                               np.concatenate([np.full(len(r[1]), r[2]) for r in rows]))

    def solve(self, P, need, on=()):
        """Posuny bodů, po kterých se povrch v místech P odsune ještě aspoň o need mm: (posuny, cena, omezení, která
        řešení drží)."""
        A = self.skin.at(P)
        x, cost, on = self.program.solve(np.hstack([A, np.zeros((len(A), RAYS))]), need + A @ self.q,
                                         np.full(len(A), FIRM), on)
        return x[:len(self.vs)], cost, on

    def compare(self, data):
        """Karoserie s daty data proti původní: (o jaký podíl vzrostla čelní plocha, největší posun ven [mm])."""
        def area(skin):
            return float((np.maximum(skin.radii()[0].max(axis=0), 0.0) ** 2).sum())
        new = Skin(self.design, data, [])
        grow = float(((new.G - self.first.G) * self.first.N).sum(-1).max())
        return area(new) / max(area(self.first), 1.0) - 1.0, grow


# ------------------------------------------------------------------ hledání polohy interiéru
def _farthest(v, *keys):
    """V každé skupině bodů se stejnými celými čísly keys index toho s největším v."""
    o = np.lexsort((v,) + keys)
    new = np.zeros(len(o) - 1, bool)
    for k in keys:
        new |= np.diff(k[o]) != 0
    return o[np.r_[np.nonzero(new)[0], len(o) - 1]]


def _support(P, lo, hi, n):
    """Body P (pravá polovina), které v řezech po 2 mm vyčnívají nejvíc do některého z n směrů od lo do hi [°, 0 = do
    strany, 90 = nahoru]."""
    k = np.round(P[:, 0] / 2.0).astype(int)
    return np.unique(np.concatenate([_farthest(P[:, 1] * np.cos(a) + P[:, 2] * np.sin(a), k)
                                     for a in np.radians(np.linspace(lo, hi, n))]))


def _outer(P):
    """Body P na horních a bočních plochách po 6 × 6 mm: obrys řezu nestačí, střecha může být uprostřed prohnutá."""
    x, y, z = np.round(P / 6.0).astype(int).T
    high = P[:, 2] > np.median(P[:, 2])
    return np.unique(np.r_[_farthest(P[:, 2], x, y), np.nonzero(high)[0][_farthest(P[high, 1], x[high], z[high])]])


def _arches(design, t):
    """Podběhy stažené ke kolům: t = 0 beze změny, 1 = jako u nových modelů (když už nejsou těsnější)."""
    a = dict(design.arches)
    for k in ("extra", "lip"):
        a[k] = round(a[k] + t * (min(FRESH_ARCHES[k], a[k]) - a[k]), 1)
    return a


def _arch_room(design, arches, P, X, Z):
    """Vůle bodů P od podběhů v polohách posunutých o X a Z (stejně dlouhá pole): kolik mm zbývá do podběhu."""
    out = np.full(len(X), np.inf)
    probe = copy.copy(design)
    probe.arches = arches
    s = np.linspace(0.0, 1.0, 60)
    rise = 1 - (1 - s) ** 4 * (1 + 4 * s)                          # tvar přechodu podběhu (Design.apply_arches)
    for cx, cz, rin, rout, yt in probe.arch_params():
        Q = P[np.abs(P[:, 1]) > yt - CLEAR]
        if len(Q):
            wide = max(float(design.bhalf(cx)) - yt, 1.0)
            r = rin + (rout - rin) * np.interp((np.abs(Q[:, 1]) - yt) / wide, rise, s)
            d = np.hypot(Q[:, 0] + X[:, None] - cx, Q[:, 2] + Z[:, None] - cz) - r
            out = np.minimum(out, d.min(axis=1))
    return out


_LABELS = {"podvozek": "deska podvozku", "drzaky": "držák nápravy", "kola": "kolo", "ostatni": "díl podvozku"}


def _wall_points(ch):
    """Body na vnějším povrchu stěny kanálu a jeho zrcadla. Stěna (rules.CH_WALL) musí mezi kanálem a interiérem
    zbýt, jinak auto nejde postavit."""
    from .cut import _offset
    from .rules import CH_WALL
    R = _offset(ch.R, CH_WALL)[::2, ::2]
    P = (ch.C[::2, None] + ch.U[::2, None] * R[..., :1] + ch.V[::2, None] * R[..., 1:]).reshape(-1, 3)
    return np.concatenate([P, ch.mirror_pts(P)]) if ch.mirror else P


class _Obstacles:
    """Do čeho interiér v návrhu nesmí: podvozek, heatbox, kanály a clona. Do kanálů nesmí víc, než v nich je teď,
    s ostatními díly se smí jen dotýkat (strict), nebo do nich nezasáhnout víc než teď."""

    def __init__(self, design, col, strict):
        from . import collision
        self.col, self.poses, self.mod = col, collision.poses_of(design), collision
        self.now = np.asarray(design.layout["interier"], float)
        depth = {k: v[0] for k, v in col.depths(self.poses, "interier").items()}
        self.clean = max(depth.values(), default=0.0) <= collision.TOL       # teď nikam nezasahuje
        self.lim = {k: collision.TOL if strict else max(collision.TOL, v) for k, v in depth.items()}
        self.strict = strict
        self.names = [ch.name if ch.name else "K" for ch in design.tubes if ch is not None]
        self.tubes = [_wall_points(ch) for ch in design.tubes if ch is not None]
        self.in_tube = [self._inside(T, self.now) for T in self.tubes]
        hb = self.poses["heatbox"].off[0] + col.pivot[0]
        self.hb_side = np.sign(hb - self.now[0] - np.mean([(s.lo[0] + s.hi[0]) / 2 for s in col.solids["interier"]]))
        self.hits, self.memo = [], {}

    def _inside(self, T, off):
        """Kolik bodů stěny kanálu leží v interiéru."""
        return sum(int((s.sdf(T - off) < -self.mod.TOL).sum()) for s in self.col.solids["interier"])

    def hit(self, off):
        """Název překážky, do které by interiér v poloze off zasáhl, nebo None."""
        if np.abs(off - self.now).max() < 0.01 and (self.clean or not self.strict):
            return None
        key = (round(float(off[0]), 1), round(float(off[2]), 1))
        if key not in self.memo:
            self.memo[key] = self._hit(off)
        return self.memo[key]

    def _hit(self, off):
        from .pose import Pose
        for (x, z), what in self.hits:                 # co stojí v cestě o kousek dřív, stojí v ní i dál
            if what == "heatbox" and self.hb_side * (off[0] - x) >= 0.3 * abs(off[2] - z):
                return what
            if what in self.mod.CHASSIS and abs(off[0] - x) < 0.05 and off[2] <= z:
                return what
        for name, T, n in zip(self.names, self.tubes, self.in_tube):
            if self._inside(T, off) > n:
                return "kanál " + name
        what = self.mod._blocked(self.col, self.poses, "interier", Pose(off), self.lim)
        if what is not None:
            self.hits.append(((off[0], off[2]), what))
        return what


def _grid(a, b, step):
    return np.linspace(a, b, max(int(np.ceil((b - a) / step)), 1) + 1)


def _mm(v):
    return ("%.1f" % abs(v)).replace(".", ",") + " mm"


class Fit:
    """Výsledek fit_interior: data = upravené etapy {jméno: data} (prázdné = není co měnit), shift = posun interiéru
    [mm], arches = nové hodnoty podběhů nebo None, area = o kolik vzrostla čelní plocha (podíl), grow = největší posun
    povrchu ven [mm], room = vůle interiéru k povrchu [mm] (záporná = o tolik vyčnívá), arch = nejmenší je v podběhu,
    stop = co brání lepší poloze interiéru nebo None."""
    data, shift, arches, area, grow, room, arch, stop = {}, np.zeros(3), None, 0.0, 0.0, np.inf, False, None

    @property
    def ok(self):
        return self.room >= CLEAR - 0.05

    def headline(self):
        """Výsledek jednou větou."""
        if self.ok:
            a = ("%+.1f %%" % (100 * self.area)).replace("-", "−").replace(".", ",")
            return "Interiér se vejde, čelní plocha " + (a if abs(self.area) >= 5e-4 else "beze změny")
        where = " v podběhu" if self.arch else ""
        text = "Interiér%s ještě přesahuje o %s" if self.room < 0 else "Interiér má%s vůli jen %s"
        return text % (where, _mm(self.room))

    def steps(self):
        """Co se změnilo a co dál brání, pár slov ke každé věci."""
        out, (dx, dy, dz) = [], self.shift
        way = ["o %s %s" % (_mm(v), a if v < 0 else b) for v, a, b in ((dx, "dopředu", "dozadu"), (dz, "níž", "výš"))
               if abs(v) > 0.04]
        if way or abs(dy) > 0.04:
            out.append("interiér " + (" a ".join(way) if way else "ve středu auta"))
        if self.arches:
            out.append("podběhy těsněji ke kolům")
        if self.grow > 0.2:
            out.append("karoserie místy o %s větší" % _mm(self.grow))
        if self.stop:
            out.append("lepší poloze interiéru brání " + self.stop)
        return out


def fit_interior(design, plat, col, tick=lambda text: None):
    """Úprava návrhu, po které se interiér vejde do karoserie s vůlí CLEAR (Fit). col = collision.Collider. Trvá
    jednotky sekund, patří do vlákna."""
    out, given, design = Fit(), design.data, loose_lines(design)
    P, now = skin(plat)[0], np.array(design.layout["interier"], float)
    now[1] = 0.0
    if not len(P):
        return out
    S = np.vstack([s.samples for s in col.solids["interier"]])
    S = S[S[:, 1] >= 0.0]
    low = S[S[:, 2] < 75.0]
    low = low[_support(low, -80.0, 10.0, 6)]
    outline = _support(S, -20.0, 90.0, 12)
    top = S[outline]

    # kde může interiér být: mezi dnešní polohou a středem mezi koly (a kousek dál), ode dna výš
    tick("Hledám polohu interiéru…")
    mid = now[0] if col.middle is None else col.middle
    x0 = max(min(now[0], mid) - 10.0, plat.x_min - S[:, 0].min())
    x1 = min(max(now[0], mid) + 10.0, plat.x_max - S[:, 0].max())
    z0 = min(float(plat.z_top - S[:, 2].min()), now[2])
    data = plain(design)
    data["layout"] = copy.deepcopy(data.get("layout") or {})
    data["layout"]["interier"] = [float(v) for v in now]
    shape = Shape(Design(data), data, S[:, 0].min() + x0, S[:, 0].max() + x1, plat.half_width)
    cuts = Slices(design, S[:, 0].min() + x0 - 2, S[:, 0].max() + x1 + 2, res=2.0, arches=False)
    hb = _heatbox_points(design, col)

    def need(cuts, off):
        """(body na povrchu interiéru a heatboxu, o kolik mm se k nim povrch musí odsunout)"""
        Q = np.vstack([top + off, hb])
        gap = cuts.clearance(Q)
        gap[len(top):] = np.maximum(gap[len(top):], AIM)            # heatbox jen nesmí být blíž
        return Q, AIM - gap
    gx, gz = _grid(x0, x1, 9.0), _grid(z0, z0 + UP, 3.4)
    C, on = np.zeros((len(gz), len(gx))), ()
    for i in range(len(gz)):
        for j in (range(len(gx)) if i % 2 == 0 else range(len(gx) - 1, -1, -1)):
            Q, n = need(cuts, np.array([gx[j], 0.0, gz[i]]))
            _q, C[i, j], on = shape.solve(Q, n, on)
    Z, X = (v.ravel() for v in np.meshgrid(np.r_[now[2], _grid(z0, z0 + UP, 0.5)], np.r_[now[0], _grid(x0, x1, 1.0)],
                                           indexing="ij"))
    X, Z = np.round(X, 1), np.round(Z, 1)
    cost = _bicubic(gz, gx, C, Z, X) + MOVE[0] * np.abs(X - now[0]) + MOVE[1] * np.abs(Z - now[2])
    levels = [_arches(design, t) for t in ((0.0, 0.25, 0.5, 0.75, 1.0) if design.arch_params() else (0.0,))]
    room = np.array([_arch_room(design, a, low, X, Z) for a in levels])
    level = np.argmax(np.minimum(room, AIM + SPARE) > np.minimum(room.max(axis=0), AIM + SPARE) - 0.05, axis=0)
    room = room[level, np.arange(len(X))]
    total = (cost + 5.0 * level + MISS * np.maximum(AIM - room, 0.0)
             + TIGHT * np.clip(AIM + SPARE - room, 0.0, SPARE))
    same = X == round(now[0], 1), Z == round(now[2], 1)
    rough = (same[0] | (np.round(X - x0) % 4 == 0)) & (same[1] | (np.round(2 * (Z - z0)) % 4 == 0))

    def free(some):
        """Nejlevnější volná poloha z vybraných nebo None."""
        return next((int(k) for k in some[np.argsort(total[some], kind="stable")]
                     if walls.hit(np.array([X[k], 0.0, Z[k]])) is None), None)
    for strict in (True, False):                                   # když to jde, skončí interiér úplně bez kolizí
        walls = _Obstacles(design, col, strict)
        pick, last = free(np.nonzero(rough)[0]), None              # nahrubo, pak okolí nejlepší polohy
        while pick != last:
            last = pick
            near = (np.abs(X - X[pick]) < 4.0) & (np.abs(Z - Z[pick]) < 2.0) & (total < total[pick])
            pick = free(np.r_[pick, np.nonzero(near)[0]])
        if pick is not None:
            break
    ideal = int(np.argmin(total))
    if total[pick] - total[ideal] > 100.0:                         # o míň lepší poloha nestojí za řeč
        out.stop = walls.hit(np.array([X[ideal], 0.0, Z[ideal]]))
    off = np.array([X[pick], 0.0, Z[pick]])
    arches = levels[level[pick]]

    # tvar karoserie pro vybranou polohu
    tick("Upravuji tvar karoserie…")
    data["layout"]["interier"] = [float(v) for v in off]
    if level[pick]:
        out.arches = arches
        data["arches"] = dict(data.get("arches") or {}, **{k: arches[k] for k in ("extra", "lip")})
    top = S[np.union1d(outline, _outer(S))]
    P = P[P[:, 1] >= -1e-6]
    best, on = None, ()
    for step in range(10):
        new = moved(data, shape.vs, shape.q)
        cuts = Slices(Design(new), S[:, 0].min() + off[0] - 1, S[:, 0].max() + off[0] + 1, arches=False)
        gap = cuts.clearance(P + off)                              # všechny vrcholy interiéru
        worst = float(gap.min())
        if best is None or worst > best[0] + 1e-3:
            best = (worst, new)
        if worst >= CLEAR + 0.04:
            break
        if step in (3, 6):                                         # velké posuny: citlivost znovu kolem nového tvaru
            shape.prepare()
        late = np.nonzero(gap < CLEAR + 0.04)[0]
        if len(late):
            top, on = np.unique(np.vstack([top, P[late[np.argsort(gap[late])[:200]]]]), axis=0), ()
        Q, n = need(cuts, off)
        shape.q, _cost, on = shape.solve(Q, n, on)
    body, new = best
    new["channels"] = _follow(design, Design(new))
    new["sections"] = firm_lines(new["sections"])
    out.data = {k: new[k] for k in ("side", "plan", "sections", "arches", "layout", "channels")
                if new.get(k) != given.get(k)}
    out.shift = off - np.asarray(design.layout["interier"], float)
    out.area, out.grow = shape.compare(new)
    arch = float(_arch_room(design, arches, low, off[:1], off[2:])[0])
    out.room, out.arch = min(body, arch), arch < min(body, CLEAR - 0.05)
    if out.stop:
        out.stop = _LABELS.get(out.stop, out.stop)
    return out


def _follow(design, new):
    """Data kanálů po změně karoserie: zapuštěná sání a hrdla se posunou s povrchem, obyčejný volný konec jen tehdy,
    když by ho karoserie zakryla (ven se prodlužuje sám)."""
    data = copy.deepcopy(design.data.get("channels") or {"items": []})
    for item, ch in zip(data.get("items", []), design.channels):
        for which in ("a", "b") if ch is not None else ():
            if ch.end_kind(which) != "free":
                continue
            p = np.asarray(item[which]["p"], float)
            old, now = (float(Slices(d, p[0] - 2, p[0] + 2, arches=False).clearance(p)[0]) for d in (design, new))
            if abs(now - old) > 0.1 and abs(old) < 15.0 and (ch.end_mode(which) != "cut" or now > max(old, 3.0)):
                _s, n = design.surface_point_normal(p)
                item[which]["p"] = [round(float(v), 2) for v in p + n * (now - old)]
    return data


def _heatbox_points(design, col):
    """Rohy a hrany heatboxu v návrhu (pravá polovina auta), ke kterým se karoserie nesmí přiblížit."""
    if not col.solids["heatbox"]:
        return np.zeros((0, 3))
    box = col.solids["heatbox"][0]
    box = getattr(box, "members", [box])[0]
    g = np.linspace(0.0, 1.0, 6)
    U = np.array([[a, b, c] for a in g for b in g for c in g if sum(v in (0.0, 1.0) for v in (a, b, c)) >= 2])
    P = design.part_pose("heatbox").apply(box.lo + U * (box.hi - box.lo))
    return P[P[:, 1] >= -1e-6]


def _bicubic(ya, xa, C, y, x):
    """Hodnoty C (na mřížce ya × xa) v bodech (y, x), plynule a bez překmitů."""
    from .geometry import hermite_cols
    rows = hermite_cols(xa, C.T, x, np.ones(len(xa))).T            # (len(ya), body)
    out = np.empty(len(x))
    for v in np.unique(y):
        m = y == v
        out[m] = hermite_cols(ya, rows[:, m], np.array([v]), np.ones(len(ya)))[0]
    return out
