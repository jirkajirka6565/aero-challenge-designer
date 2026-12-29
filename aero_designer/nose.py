"""Automatické zaoblení a zjemnění přídě (soft_nose) a jak ostré hrany příď má (edges).

Za ostrou hranou přídě se proud snadno odtrhne. Čím je její poloměr větší, tím spíš zůstane přilnutý, a malý model ho
potřebuje poměrně větší než skutečné auto. Po přední části bočního obrysu, půdorysu a průřezů se proto zevnitř odvalí
koule o poloměru R_NOSE: kam se nevejde (hrana, roh), tam se povrch ubere na její poloměr, jinde zůstane, jak je.
- Hrany čela dělají přesné oblouky (side["round_front"], dole side["round_front_low"]), další tvar řídicí body: posunou
  se na nový obrys a ty, které by ležely v oblouku, zmizí.
- Spodní oblouk nesmí odkrýt přední hranu desky podvozku, spodní hrana proto mívá poloměr menší.
- Do klínové špičky se větší koule nevejde. Když vychází poloměr pod R_TIP, špička o pár milimetrů zesílí. Nízká špička
  přes celou šířku by měla v půdorysu ostré rohy, dostane proto oblou náběžnou hranu (_Ball.taper).
- Průřezy před předním kolem dostanou kulatější ramena a dolní rohy. Krajní průřez Příď je řez skutečným zaobleným
  tělesem kousek za špičkou (_Ball.ring): oblouky v boku a v půdorysu by se jinak v rozích přídě potkaly v šikmé hraně.
Když by zaoblení odkrylo podvozek, interiér nebo heatbox (_Keep), zkusí se znovu mírněji. Délka auta, největší výška
a šířka se nemění. Druhé použití už nic nezmění.
"""
import copy

import numpy as np

from .fairing import _follow, _heatbox_points, _mm
from .geometry import (ROUND_MIN, Design, _corner_dense, _fillet, _front_end, _smoothstep, firm_lines, hermite,
                       is_end, loose_lines, migrate_sections, profile_dense, section_corners, section_flags,
                       store_flags)
from .interior import Slices, skin

R_NOSE = 25.0          # poloměr hran přídě, o který se usiluje [mm]
R_TIP = 12.0           # kvůli menšímu poloměru klínová špička zesílí ...
TIP_UP = 4.0           # ... nahoře i dole nejvýš o tolik, do vzdálenosti TIP_LEN od ní [mm]
TIP_LEN = 40.0
R_ARCH = 10.0          # poloměr ramen průřezů těsně před předním kolem [mm]
SOFT = 8.0             # od tohoto poloměru se hrana bere jako zaoblená ...
SHARP = 4.0            # ... a pod tímto jako ostrá [mm]
BARE = 2.0             # o tolik smí zaoblení v půdorysu nejvýš odkrýt přední rohy desky podvozku [mm]
CLEAR = 1.65           # vůle interiéru a heatboxu, kterou zaoblení nechá [mm]
STEP = 0.25            # krok, se kterým se koule odvaluje [mm]
WINDOW = 4.0           # na jaké délce křivky se při vyrovnávání měří její poloměr [mm]
TIP = ("Zaoblí hrany přídě co největším poloměrem do %.0f mm, zjemní přední část obrysu a půdorysu\n"
       "a zakulatí průřezy před předním kolem. Délka auta, největší výška ani šířka se nezmění.\n"
       "Vrátit jde jedním krokem Zpět." % R_NOSE)


# ------------------------------------------------------------------ odvalování koule po křivce
def _rolled(z, r0, R):
    """Výšky z (po STEP mm od svislé stěny čela) po odvalení koule zevnitř. U stěny má koule poloměr r0, dál od ní
    roste až na R. Posledních R mm výsledku neplatí (chybí, co je za nimi)."""
    n, m = len(z), int(round(R / STEP))
    dx = np.arange(-m, m + 1) * STEP
    i = np.arange(max(int(round(r0 / STEP)), 1), n)
    Ri = np.minimum(i * STEP, R)[:, None]
    inside = np.abs(dx) <= Ri + 1e-9
    ball = np.sqrt(np.maximum(Ri ** 2 - dx ** 2, 0.0))
    ext = np.r_[np.full(m, np.inf), z, np.full(m, np.inf)]
    win = np.lib.stride_tricks.sliding_window_view(ext, 2 * m + 1)[i]
    c = np.where(inside, win - ball, np.inf).min(axis=1)             # střed koule: co nejvýš pod obrysem
    top = np.where(inside, c[:, None] + ball, -np.inf)
    out = np.full(n + 2 * m, -np.inf)
    for k in range(2 * m + 1):
        out[i + k] = np.maximum(out[i + k], top[:, k])
    return out[m:n + m]


def _seat(z, r):
    """Koule o poloměru r opřená o svislou stěnu čela a co nejvýš pod obrysem z: (výška středu, jak daleko od stěny se
    obrysu dotýká)."""
    d = np.arange(min(int(round(2 * r / STEP)) + 1, len(z))) * STEP
    c = z[: len(d)] - np.sqrt(np.maximum(r * r - (d - r) ** 2, 0.0))
    k = int(np.argmin(c))
    return float(c[k]), float(d[k])


def _bend(P, window=WINDOW):
    """Křivost lomené čáry P (n, 2) měřená na délce window: (vzdálenost v první souřadnici, křivost). Kladná je na
    vypuklé straně čáry, která jde od čela dozadu a materiál má pod sebou."""
    s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(P, axis=0).T))]
    q = np.arange(0.0, s[-1], STEP)
    k = int(window / STEP)
    if len(q) < k + 3:
        return P[:1, 0], np.zeros(1)
    X, Z = np.interp(q, s, P[:, 0]), np.interp(q, s, P[:, 1])
    a = np.unwrap(np.arctan2(np.diff(Z), np.diff(X)))
    return X[k // 2 + 1: k // 2 + 1 + len(a) - k], -(a[k:] - a[:-k]) / window


class _Outline:
    """Jedna křivka přídě: horní obrys (sg = 1), spodní obrys převrácený na výšku (−1) nebo půdorys (plan). Začíná
    svislou stěnou čela v x = x0, její hranu zaobluje oblouk o poloměru r (v půdorysu stažení boku,
    Design._plan_round)."""

    def __init__(self, x0, r, plan=False, knots=None):
        self.x0, self.r, self.plan = float(x0), float(r), plan
        self.knots = knots or (lambda P: P)

    def draw(self, P, xs):
        """(výšky křivky s řídicími body P v místech xs, lomená čára od čela dál)"""
        P = self.knots(np.asarray(P, float))
        z = hermite(P[:, 0], P[:, 1], xs)
        r, x0 = self.r, self.x0
        if self.plan:
            if r >= ROUND_MIN:
                fine = x0 + r * (1.0 - np.cos(np.linspace(0.0, np.pi / 2, 60)))
                line = np.unique(np.r_[fine, xs[xs > x0 + r]])
                Z = self._pinch(line, hermite(P[:, 0], P[:, 1], line))
                return self._pinch(xs, z), np.vstack([[[x0, 0.0]], np.column_stack([line, Z])])
            return z, np.vstack([[[x0, 0.0]], np.column_stack([xs, z])])
        start = np.array([[x0, P[0, 1]]])
        if r >= ROUND_MIN:
            w = min(0.45 * (P[-1, 0] - x0), max(12.0 * r, 30.0))
            C = x0 + np.linspace(0.0, w, 700)
            kind, arc, _tl = _fillet(P[0], P[0] - [0.0, 1000.0], np.column_stack([C, hermite(P[:, 0], P[:, 1], C)]), r)
            if kind == "ok":
                X = np.maximum.accumulate(arc[:, 0])
                z = np.where(xs < X[-1], np.interp(xs, X, arc[:, 1]), z)
                start = np.column_stack([X, arc[:, 1]])
        late = xs > start[-1, 0] + 1e-6
        return z, np.vstack([start[:1] - [0.0, 12.0], start, np.column_stack([xs[late], z[late]])])

    def cut(self, X):
        """O kolik zaoblení čela stáhne v místech X bok dovnitř."""
        t = np.clip((X - self.x0) / max(self.r, 1e-6), 0.0, 1.0)
        return self.r * (1.0 - np.sqrt(np.maximum(1.0 - (1.0 - t) ** 2, 0.0)))

    def _pinch(self, X, W):
        return np.maximum(W - self.cut(X), 0.04 * W)


def _fit(line, P, xs, goal, r0, R, lo=-np.inf, least=-np.inf, must=False):
    """Posune řídicí body P (první leží na stěně čela) tak, aby křivka line vedla po výškách goal v místech xs a nikde
    pod výškami least. Body schované v oblouku vynechá a za oblouk nebo tam, kde tvar nesedí, může nějaký přidat.
    lo = nejnižší výška bodů. Když už křivka sedí nebo by to nepomohlo, vrátí P beze změny (must: jen když to nejde)."""
    least = np.broadcast_to(np.asarray(least, float), xs.shape)
    slope = np.gradient(goal, xs)
    weight = 1.0 / np.hypot(1.0, slope)
    use = np.unique(np.r_[np.arange(0, min(24, len(xs))), np.arange(0, len(xs), 3)])
    x, g, w, under = xs[use], goal[use], weight[use], least[use]

    def grade(P):
        """(známka křivky, 0 = v pořádku; odchylka od goal)"""
        z, poly = line.draw(P, xs)
        dev = np.abs(z - goal) * weight
        X, k = _bend(poly)
        sharp = float((k * np.clip(X - line.x0, r0, R))[X < xs[-1] - WINDOW].max(initial=0.0))
        cost = max(sharp - 1.15, 0.0) + max(float(dev.max()) - 0.5, 0.0)
        return cost + 5.0 * max(float((least - z).max()) - 0.02, 0.0), dev

    def solve(P):
        P = [list(map(float, p)) for p in P]
        X = np.array([p[0] for p in P])
        off = np.nonzero(np.abs(line.draw(P, xs)[0] - goal) * weight > 0.08)[0]
        free = []
        if len(off):                                              # hýbou se jen body u míst, která nesedí
            a, b = xs[off[0]], xs[off[-1]]
            free = [k for k in range(len(P))
                    if X[k] < xs[-1] and X[min(k + 1, len(X) - 1)] > a and X[max(k - 1, 0)] < b]

        def err(v):
            Q = [list(p) for p in P]
            for k, q in zip(free, v):
                Q[k][1] = float(q)
            z = line.draw(Q, x)[0]
            return ((z - g) - 4.0 * np.maximum(under + 0.05 - z, 0.0)) * w
        v = np.array([P[k][1] for k in free])
        e = err(v)
        for _ in range(10 if free else 0):
            J = np.column_stack([(err(v + 0.2 * q) - e) / 0.2 for q in np.eye(len(v))])
            dv = np.clip(np.linalg.solve(J.T @ J + 2e-3 * np.eye(len(v)), -J.T @ e), -8.0, 8.0)
            for f in (1.0, 0.5, 0.25, 0.1):
                q = np.maximum(v + f * dv, lo)
                e2 = err(q)
                if (e2 ** 2).sum() < (e ** 2).sum():
                    break
            else:
                break
            done = np.abs(q - v).max() < 0.02
            v, e = q, e2
            if done:
                break
        for k, q in zip(free, v):
            P[k][1] = round(float(q), 1)
        return (P,) + grade(P)

    def at(q):
        """Bod, kterým má křivka v místě q vést (v půdorysu i s tím, co tam ubere zaoblení)."""
        z = float(np.interp(q, xs, goal))
        return [round(float(q), 1), z + (float(line.cut(q)) if line.plan else 0.0)]
    before = 1e9 if must else grade(P)[0]
    if before < 0.25:
        return P
    r, tries = line.r, [(0, P)]
    if r >= ROUND_MIN and line.x0 + 1.05 * r < xs[-1]:
        if line.plan:
            end, extra, first = line.x0 + 0.6 * r, line.x0 + 0.5 * r, at(line.x0)
        else:                                                      # rohový bod na prodloužení křivky za obloukem
            end, extra = line.x0 + 1.05 * r, line.x0 + max(1.3 * r, r + 4.0)
            first = [line.x0, float(np.interp(end, xs, goal) - (end - line.x0) * np.interp(end, xs, slope))]
        first[1], late = max(first[1], lo), [p for p in P[1:] if p[0] > end]
        tries.append((len(P) - len(late), [first] + late))
        if extra < xs[-1] and all(abs(extra - p[0]) > max(0.4 * r, 4.0) for p in late):
            tries.append((1 + len(P) - len(late), sorted([first, at(extra)] + late)))
    best = (P, before, None)
    for changes, Q in tries:
        if len(Q) >= 2:
            Q, cost, dev = solve(Q)
            if cost + 0.05 * changes < best[1]:
                best = (Q, cost + 0.05 * changes, dev)
    for _ in range(2):
        if best[1] < 0.3 or best[2] is None:
            break
        X = np.array([p[0] for p in best[0]])
        far = (np.abs(xs[:, None] - X).min(axis=1) > max(0.35 * r, 5.0)) & (line.plan | (xs > line.x0 + 1.05 * r))
        if not far.any():
            break
        Q, cost, dev = solve(sorted(best[0] + [at(xs[int(np.argmax(np.where(far, best[2], -1.0)))])]))
        if cost + 0.1 > best[1] - 0.05:
            break
        best = (Q, cost + 0.1, dev)
    return best[0] if best[1] < before - 0.1 else P


# ------------------------------------------------------------------ co zaoblení nesmí odkrýt
def _deck(plat):
    """Přední část desky podvozku: její nejmenší x, body jejího obrysu (x, polovina šířky) a body hran (n, 3)."""
    E = []
    for p in plat.parts_of("podvozek"):
        V, T = np.asarray(p.points, float), np.asarray(p.tris)
        E.append(V[np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])])
    if not E:
        return np.inf, np.zeros((0, 2)), np.zeros((0, 3))
    E = np.concatenate(E)
    x0 = float(E[..., 0].min())
    X = x0 + np.r_[0.1, 0.5, np.arange(1.0, 12.0), np.arange(12.0, 60.0, 4.0)]
    a, b = E[:, 0], E[:, 1]
    out = []
    for x in X:
        m = (a[:, 0] - x) * (b[:, 0] - x) <= 0
        t = (x - a[m, 0]) / np.where(np.abs(b[m, 0] - a[m, 0]) > 1e-9, b[m, 0] - a[m, 0], 1.0)
        out.append([x, float((a[m, 1] + t * (b[m, 1] - a[m, 1])).max())])
    out = np.array(out)
    z = np.array([E[..., 2].min(), E[..., 2].max()])
    front = np.column_stack([np.full(12, x0), np.linspace(0.0, out[0, 1], 12)])
    P = np.vstack([front, out])
    return x0, out, np.vstack([np.column_stack([P, np.full(len(P), q)]) for q in z])


def _gap(design, P):
    """Vůle bodů P od povrchu karoserie [mm], záporná = vyčnívají."""
    if not len(P):
        return np.zeros(0)
    return Slices(design, P[:, 0].min() - 1.0, P[:, 0].max() + 1.0, arches=False).clearance(P)


class _Keep:
    """Co má zůstat uvnitř karoserie: interiér a heatbox s vůlí CLEAR (nebo dnešní, když je menší) a deska podvozku."""

    def __init__(self, design, plat, col, x1):
        P = skin(plat)[0]
        P = P[P[:, 1] >= -1e-6] + np.asarray(design.layout["interier"], float) if len(P) else np.zeros((0, 3))
        P = np.vstack([P, _heatbox_points(design, col)])
        P = P[P[:, 0] < x1]
        self.x_deck, self.deck, edge = _deck(plat)
        self.z_deck = float(edge[:, 2].min()) if len(edge) else np.inf
        self.part = np.arange(len(P) + len(edge)) < len(P)
        self.P = np.vstack([P, edge])
        now = _gap(design, self.P)
        self.need = np.where(self.part, np.minimum(now, CLEAR) - 0.02, np.minimum(now, 0.0) - BARE - 0.2)
        self.spare = (now - self.need)[self.part]                 # o kolik smí povrch u jednotlivých bodů klesnout

    def floor(self, xs):
        """O kolik se v místech xs smí povrch nejvýš snížit [mm]."""
        near = self.spare < 15.0
        if not near.any():
            return np.full(len(xs), np.inf)
        d = np.abs(xs - self.P[self.part][near, 0][:, None])
        return (self.spare[near][:, None] + 0.4 * np.maximum(d - 3.0, 0.0)).min(axis=0)

    def ok(self, design):
        """Zůstalo v karoserii s novým tvarem všechno, co v ní bylo? Když ne, povrch se v těch místech příště sníží
        míň."""
        short = self.need - _gap(design, self.P)
        s = short[self.part]
        self.spare = np.maximum(self.spare - np.where(s > 0, 1.2 * s + 0.05, 0.0), -1.0)
        return bool((short <= 0).all())


# ------------------------------------------------------------------ boční obrys a půdorys
def _upright(T, B):
    """Body obrysu se svislou stěnou čela: ze šikmé se stane část křivky, která sahá dál dozadu."""
    x0 = min(T[0][0], B[0][0])
    for P, other in ((T, B), (B, T)):
        if P[0][0] - x0 > 3.0:
            P.insert(0, [x0, float(other[0][1])])
        P[0][0] = x0
    return x0


def _side(design, keep, R, x1):
    """Boční obrys se zaoblenou přídí: data["side"] (nebo None, když se nic měnit nemusí)."""
    side = copy.deepcopy(design.data["side"])
    T, B = ([list(map(float, p)) for p in side[k]] for k in ("top", "bottom"))
    x0 = _upright(T, B)
    plate = side.get("glue_plate") if side.get("glue_bottom") else None
    knots = (lambda P: Design._glued_knots(side, np.asarray(P, float) * [1.0, -1.0]) * [1.0, -1.0])
    xs = np.arange(x0, x1 + R + 1.0, STEP)
    top = hermite(*np.array(T).T, xs)
    K = knots([[x, -z] for x, z in B])
    low = hermite(*K.T, xs)                                        # spodek převrácený na výšku: materiál má pod sebou
    room = max(keep.x_deck - x0, 0.0) if not plate else max(float(plate[0]) - x0, 0.0)
    floor = -(float(plate[2]) if plate else min(keep.z_deck, min(p[1] for p in B)))

    def radii(up):
        """Největší poloměry (horní, dolní), se kterými se obě koule vejdou nad sebe, když špička zesílí o up."""
        f = np.clip(1.0 - (xs - x0) / TIP_LEN, 0.0, 1.0) ** 2
        t, b = top + up * f, np.maximum(low, np.minimum(low + up * f, floor))
        tall = max(float(t[0] + b[0]), 1.0)
        for r in np.arange(R, 1.9, -0.5):
            rb = r
            while rb >= 1.0 and _seat(b, rb)[1] > room + 0.1:
                rb -= 0.5
            rb = rb if rb >= 1.0 else 0.0
            cb = _seat(b, rb)[0] if rb else float(b[0])
            if _seat(t, r)[0] + cb >= 0.03 * tall:
                return r, rb, t, b
        return 0.0, 0.0, t, b
    for up in np.arange(0.0, TIP_UP + 0.1, 0.5):
        r, rb, t, b = radii(up)
        if r >= min(R_TIP, R):
            break
    if r < 2.0:
        return None
    old = design.round_front_eff
    if abs(r - old) <= 1.0 and design.top[0, 0] == design.bottom[0, 0]:
        r = old                                                    # už zaoblená příď: kvůli drobnostem se neposouvá
        rb = design.round_low if design.round_low is not None else rb
    n = int(np.searchsorted(xs, x1))
    least = (design.ztop(xs) - keep.floor(xs))[:n]
    goal = np.maximum(_rolled(t, r, R)[:n], least)
    goal_low = _rolled(b, max(rb, STEP), max(rb, STEP))[:n]
    near = xs[:n] <= max(x0 + max(room, 2.0), x0 + 2.0)
    line, under = _Outline(x0, r), _Outline(x0, rb, knots=knots)
    T1, Q0 = _fit(line, T, xs[:n], goal, r, R, least=least, must=up > 0), [[x, -z] for x, z in B]
    Q = _fit(under, Q0, xs[:n][near], goal_low[near], max(rb, 1.0), max(rb, 1.0), must=up > 0)
    B1 = B if Q is Q0 else [[x, round(max(-z, -floor), 1) + 0.0] for x, z in Q]
    side["top"], side["bottom"], side["round_front"] = T1, B1, round(float(r), 1)
    side.pop("round_front_low", None)
    if abs(rb - r) > 0.05:
        side["round_front_low"] = round(float(rb), 1)
    return side


class _Ball:
    """Kam se do přídě vejdou koule obou zaoblení čela (rt nahoře, rb dole): svislými řezy podél auta, po 1 mm od špičky
    dozadu (X) i od osy do strany (y). half = polovina šířky auta v místech xs."""

    def __init__(self, design, half, xs, rt, rb):
        self.r = rt, rb
        self.X = X = np.arange(xs[0], min(xs[0] + 90.0, xs[-1]), 1.0)
        self.b = b = np.interp(X, xs, half)
        self.y = y = np.arange(0.0, b.max() + 2.0)
        zb, tall = design.zbot_ctrl(X), design.ztop_ctrl(X) - design.zbot_ctrl(X)
        lo, hi = np.empty((2, len(X), len(y)))
        for i, Q in enumerate(design.profiles(X)):
            k, eta = int(np.argmax(Q[:, 0])), np.minimum(y / b[i], 1.0)
            over = np.maximum(y - b[i], 0.0)                       # za bokem tloušťka spojitě klesá pod nulu
            lo[i] = zb[i] + tall[i] * np.interp(eta, Q[: k + 1, 0], Q[: k + 1, 1]) + over
            hi[i] = zb[i] + tall[i] * np.interp(eta, Q[k:, 0][::-1], Q[k:, 1][::-1]) - over
        # střed horní koule co nejvýš, dolní co nejníž, když se čela dotýkají v místě X
        self.up, self.down = self._centres(hi, rt), -self._centres(-lo, rb)
        room = self.up - self.down + 0.6
        last = np.argmax(np.column_stack([room, np.full(len(X), -1.0)])[:, 1:] < 0, axis=1)
        i, after = np.arange(len(X)), np.minimum(last + 1, len(y) - 1)
        f = np.clip(room[i, last] / np.maximum(room[i, last] - room[i, after], 1e-6), 0.0, 1.0)
        self.edge = np.where(room[:, 0] < 0, -1.0, y[last] + f)    # až kam do strany se vejdou

    @staticmethod
    def _centres(S, r):
        m = int(round(r))
        E = np.vstack([S, np.repeat(S[-1:], 2 * m + 1, axis=0)])
        return np.min([E[k: k + len(S)] - np.sqrt(max(r * r - (k - m) ** 2, 0.0)) for k in range(2 * m + 1)], axis=0)

    def taper(self, xs):
        """O kolik má být příď v místech xs na každé straně užší, aby její náběžná hrana nebyla ostrá. Kde je špička
        k bokům nízká, začíná tam karoserie dál od čela a hrana je v půdorysu oblá."""
        X, r = self.X, max(self.r)
        cut = np.maximum(self.b - np.maximum.accumulate(np.maximum(self.edge, 0.0)), 0.0)
        cut = np.minimum.accumulate(cut)                           # dál od špičky jen míň, boky už zaoblují průřezy
        cut = np.maximum(cut - cut[-1], 0.0) * (1.0 - _smoothstep((X - X[0] - r) / (1.5 * r)))
        return np.interp(xs, X, cut, right=0.0)

    def ring(self, d):
        """Pravá polovina příčného řezu d mm za špičkou (y, z) od spodku k vrchu v ose: obal všech koulí, které se do
        přídě vejdou. None, když se tam nevejde žádná."""
        balls = []                                                 # (středy do strany, výšky, poloměr v řezu)
        for t in np.arange(0.0, d + 1e-6, 0.125):
            k = min(int(t), len(self.X) - 2)
            f = t - k
            edge = (1 - f) * self.edge[k] + f * self.edge[k + 1]
            if min(self.edge[k], edge) < 0:
                continue
            size = [np.sqrt(max(r * r - max(r - (d - t), 0.0) ** 2, 0.0)) for r in self.r]
            y = np.unique(np.r_[self.y[self.y < edge], edge])
            both = []
            for c, s in zip((self.up, -self.down), size):          # menší koule sahá do strany stejně daleko jako větší
                more = np.arange(edge, edge + max(size) - s, 1.0)
                q = np.r_[y, more, edge + max(size) - s]
                both.append((q, np.interp(np.minimum(q, edge), self.y, (1 - f) * c[k] + f * c[k + 1]), s))
            balls.append((edge + max(size), both))
        end = max((b[0] for b in balls), default=0.0)
        if end < 1.0:
            return None
        Y = end * np.sin(np.linspace(0.0, np.pi / 2, 121))
        hi, lo = np.full(len(Y), -np.inf), np.full(len(Y), -np.inf)
        for _end, both in balls:
            for out, (y, c, s) in zip((hi, lo), both):
                far = max(s, 1.0)                                  # mezi středy po 1 mm nesmí zůstat mezery
                near = y < far                                     # u osy přesahují i koule z druhé strany
                q, c = np.r_[y, -y[near]], np.r_[c, c[near]] - (far - s)
                v = far * far - (Y[:, None] - q) ** 2
                np.maximum(out, np.where(v >= -1e-9, c + np.sqrt(np.maximum(v, 0.0)), -np.inf).max(axis=1), out=out)
        lo = -lo
        ok = np.isfinite(hi) & np.isfinite(lo)
        Y, hi, lo = Y[ok], hi[ok], lo[ok]
        mid = (hi + lo) / 2
        hi, lo = np.maximum(hi, mid), np.minimum(lo, mid)
        return np.vstack([np.column_stack([Y, lo]), np.column_stack([Y, hi])[::-1]])


def _plan(design, base, keep, x1):
    """Půdorys pro návrh design s novým bočním obrysem: dnešní obrys (base) po odvalení koule, u nízké špičky s oblou
    náběžnou hranou (_Ball.taper). Zaoblení čela stahuje boky samo (Design._plan_round), body se proto u špičky rozšíří
    o to, co by ubralo navíc. data["plan"] nebo None."""
    x0, r = design.xf, design.round_front
    P = [[float(design.x_of(u)), float(y)] for u, y in design.plan]
    xs = np.arange(x0, x1 + R_NOSE + 1.0, STEP)
    now, poly = _Outline(x0, base.round_front, plan=True).draw(P, xs)
    n = int(np.searchsorted(xs, x1))
    X, bend = _bend(poly)
    want = now
    if bend[X < x0 + 60.0].max() * R_NOSE > 1.25:                  # oblý půdorys už se znovu nezužuje
        want = now - _Ball(design, now, xs, r, r if design.round_low is None else design.round_low).taper(xs)
        want = np.maximum(want, np.minimum(now, 1.0))
    if len(keep.deck):                                             # rohy desky podvozku smí odkrýt nejvýš o BARE
        D, Y = keep.deck[keep.deck[:, 0] >= x0].T
        least = np.minimum(np.interp(D, xs, now), Y) - BARE
        want = np.maximum(want, np.where((xs >= D[0]) & (xs <= D[-1]), np.interp(xs, D, least), 0.0))
        want = np.minimum(want, now)
    R = R_NOSE
    while len(keep.deck) and R > 3.0 and (np.interp(D, xs, _rolled(want, min(R, max(want[0], 1.0)), R)) < least).any():
        R -= 1.0
    r0 = min(R, max(want[0], 1.0))
    goal = np.maximum(_rolled(want, r0, R)[:n], now[:n] - np.maximum(keep.floor(xs[:n]), 0.0))
    line = _Outline(x0, r, plan=True)
    new = _fit(line, P, xs[:n], goal, r0, R, lo=1.0)
    if new is P:
        return None
    plan = copy.deepcopy(design.data["plan"])
    plan["pts"] = [[round(float(design.u_of(x)), 4), round(float(min(y, design.plan[:, 1].max())), 1)] for x, y in new]
    return plan


# ------------------------------------------------------------------ průřezy
def _soft_section(Q, low, up):
    """Pravá polovina průřezu Q (y, z) [mm] od spodku k vrchu v ose po odvalení koule zevnitř. Poloměr koule roste
    plynule od low dole k up nahoře."""
    s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(Q, axis=0).T))]
    q = np.linspace(0.0, s[-1], max(int(s[-1] / 0.4), 40))
    D = np.column_stack([np.interp(q, s, Q[:, 0]), np.interp(q, s, Q[:, 1])])
    full = np.vstack([D, (D[::-1] * [-1.0, 1.0])[1:-1]])
    t = np.roll(full, -1, axis=0) - np.roll(full, 1, axis=0)
    n = np.column_stack([-t[:, 1], t[:, 0]]) / np.maximum(np.hypot(*t.T), 1e-9)[:, None]
    z = (full[:, 1] - full[:, 1].min()) / max(float(np.ptp(full[:, 1])), 1e-6)
    E = full[None] - full[:, None]
    ahead = (E * n[:, None]).sum(axis=-1)                          # u protější stěny jen koule, která se tam vejde
    wall = (n @ n.T < -0.3) & (ahead > 1e-6)
    room = np.where(wall, (E ** 2).sum(axis=-1) / np.maximum(2.0 * ahead, 1e-6), np.inf).min(axis=1)
    r = np.maximum(np.minimum(low + (up - low) * _smoothstep(z), 0.98 * room), 0.4)
    C = full + r[:, None] * n
    fits = np.sqrt(((C[:, None] - full[None]) ** 2).sum(axis=-1)).min(axis=1) > r - 0.05
    if not fits.any():
        return D
    C, r = C[fits], r[fits]
    V = D[:, None] - C[None]
    d = np.sqrt((V ** 2).sum(axis=-1))
    k = np.argmin(d - r, axis=1)                                   # nejbližší koule
    i = np.arange(len(k))
    d, r, V = d[i, k], r[k], V[i, k]
    return np.where((d > r + 0.02)[:, None], C[k] + (r / np.maximum(d, 1e-9))[:, None] * V, D)


def _curve(st):
    corner = section_corners(st)
    return _corner_dense(st["pts"], corner, section_flags(st)[1]) if corner.any() else profile_dense(st["pts"])


def _to_line(P, L):
    """Vzdálenosti bodů P od lomené čáry L."""
    A, V = L[:-1], np.diff(L, axis=0)
    t = np.clip(((P[:, None] - A) * V).sum(-1) / np.maximum((V * V).sum(-1), 1e-12), 0.0, 1.0)
    return np.linalg.norm(A + t[..., None] * V - P[:, None], axis=-1).min(axis=1)


def _controls(Q, old, size):
    """Průřez s řídicími body na křivce Q (y, z od spodku v mm). Body průřezu old, které na ní zůstaly, se nehnou,
    zbytek se doplní tam, kde se křivka liší nejvíc. size = (polovina šířky, výška) [mm] pro old."""
    b, h = float(Q[:, 0].max()), float(Q[-1, 1])
    j = int(np.nonzero(Q[:, 0] >= b - 0.02)[0][0])
    E = np.column_stack([Q[:, 0] / b, Q[:, 1] / h])
    P = np.asarray(old["pts"], float) * size
    sharp, line = section_flags(old)
    keep = {}                                                      # vzorek křivky: bod starého průřezu
    for k in range(1, len(P) - 1):
        d = np.hypot(*(Q - P[k]).T)
        i = int(np.argmin(d))
        far = min(np.hypot(*(Q[i] - Q[m])) for m in list(keep) + [0, j, len(Q) - 1])
        if d[i] < 0.35 and k != old["iw"] and far > 3.0:
            keep[i] = k
    idx = sorted({0, j, len(Q) - 1} | set(keep))
    while True:
        pts = [[round(float(E[i, 0]), 4), round(float(E[i, 1]), 4)] for i in idx]
        pts[0], pts[-1] = [0.0, 0.0], [0.0, 1.0]
        iw = idx.index(j)
        pts[iw][0] = 1.0
        st = {"pts": pts, "iw": iw}
        was = [keep.get(i, -9) for i in idx]
        store_flags(st, [k >= 0 and sharp[k] for k in was],
                    [a >= 0 and b == a + 1 and line[a] for a, b in zip(was[:-1], was[1:])])
        dev = _to_line(Q, _curve(st) * [b, h])
        dev[[min(max(i + q, 0), len(Q) - 1) for i in idx for q in (-3, -2, -1, 0, 1, 2, 3)]] = 0.0
        k = int(np.argmax(dev))
        if dev[k] < 0.25 or len(idx) >= 12:
            return st
        idx = sorted(idx + [k])


def _sections(design, base, keep, r, rb):
    """Průřezy před předním kolem zaoblené koulí: data["sections"] nebo None. design = návrh s novým obrysem
    a půdorysem, base = původní."""
    sec = migrate_sections(copy.deepcopy(base.data["sections"]))
    st = sorted((s for s in sec["stations"] if not s.get("auto")), key=lambda s: s["u"])
    if not st:
        return None
    x0, wheels = design.xf, [a[0] - a[3] for a in base.arch_params()] or [w[0] - w[2] for w in base.wheels]
    stop = min(wheels) if wheels else x0 + 0.15 * (design.xr - x0)
    stop = max(stop, x0 + 20.0)
    glued, changed = base.plate_corner, False
    free = glued and rb >= 2.0                                     # vlastní dolní roh i nad přilepeným spodkem

    def shaped(s, Q, b, h):
        """Průřez s nastavením s a tvarem Q."""
        return dict({k: v for k, v in s.items() if k not in ("pts", "iw", "sharp", "line")}, **_controls(Q, s, [b, h]))

    def soften(s, b, h, low, up):
        """Průřez s poloměry low a up při pološířce b a výšce h, nebo None, když už je dost kulatý."""
        def rolled(s):
            Q = old = _curve(s) * [b, h]
            for _ in range(4):                                    # po zaoblení má zůstat stejně široký i vysoký
                out = _soft_section(Q, low, up)
                out = out - [0.0, out[0, 1]]
                k = np.array([b, h]) / [out[:, 0].max(), out[-1, 1]]
                if np.abs(k - 1.0).max() < 0.004:
                    break
                Q = Q * k
            return out, float(_to_line(old, out).max())
        out, move = rolled(s)
        if move < max(0.8, 0.06 * up):                            # větší poloměr snese větší odchylku
            return None
        out[0, 0] = out[-1, 0] = 0.0
        new = shaped(s, out, b, h)
        return new if rolled(new)[1] < 0.7 * move else None
    for i, s in enumerate(st):
        x = float(design.x_of(s["u"]))
        if is_end(s) or x > stop - 2.0:
            continue
        t = (x - x0) / (stop - x0)
        b, h = float(design.bhalf(x)), float(design.ztop(x) - design.zbot(x))
        side = np.interp(x, *keep.deck.T) if len(keep.deck) and x > keep.x_deck - 3.0 else 0.0
        low = min(rb + t * (4.0 - rb), max(b - side, 0.0)) if free or not glued else 0.0
        new = soften(s, b, h, low, r + t * (R_ARCH - r))
        if new is not None:
            st[i], changed = new, True
    # krajní průřez podle řezu kousek za špičkou (d), na ní samotné je příď jen tenký proužek
    own = is_end(st[0]) < 0
    first = st[0] if own else dict({k: copy.deepcopy(st[0][k]) for k in ("pts", "iw", "sharp", "line") if k in st[0]},
                                   u=0.0)
    d = max(0.5 * r, 1.5)
    xs = np.arange(x0, x0 + 120.0, STEP)
    half = _Outline(x0, r, plan=True).draw([[float(design.x_of(u)), float(y)] for u, y in design.plan], xs)[0]
    b, h = float(np.interp(x0 + d, xs, half)), float(design.ztop(x0 + d) - design.zbot(x0 + d))
    Q = _Ball(design, half, xs, r, rb).ring(d) if rb >= 2.0 else None
    if Q is None:                                                  # ostrá spodní hrana: zaoblí se jen ramena
        end = soften(first, b, h, 0.0, min(np.sqrt(r * r - max(r - d, 0.0) ** 2), 0.48 * h))
    else:
        Q = (Q - [0.0, Q[0, 1]]) * [b / Q[:, 0].max(), h / (Q[-1, 1] - Q[0, 1])]
        far = float(_to_line(_curve(first) * [b, h], Q).max())
        end = shaped(first, Q, b, h) if far > max(0.8, 0.06 * r) else None
    if end is None and free and not first.get("free"):
        end = dict(first)
    if end is not None:
        if free:
            end["free"] = 1
        st = [end] + st[1 if own else 0:]
        changed = True
    if not changed:
        return None
    sec["stations"] = st
    return sec


# ------------------------------------------------------------------ výsledek
def edges(design):
    """Nejmenší poloměry hran přídě [mm] do 60 mm od špičky (spodní hrana do 40 mm): {"top": horní hrana čela a kapota,
    "low": spodní hrana, "side": boky v půdorysu}. Měří se na délce 2 mm, ostrý roh tam vychází pod SHARP."""
    T, B = design.top, design._bot_knots
    plate = design.data["side"].get("glue_plate") if design.data["side"].get("glue_bottom") else None
    room = max(plate[0] - B[0, 0], 0.0) if plate else np.inf
    _up, _down, _r, tip, arcs = _front_end(T, B, design.round_front, room, design.round_low)
    E = [a[0] if a is not None else p for a, p in zip(arcs, (T[0], B[0]))]     # odkud čelo přechází do křivek
    mid = (E[0] + E[1]) / 2
    out = {}
    for key, P, arc, f, reach, sg in (("top", T, arcs[0], design.ztop, 60.0, 1.0),
                                      ("low", B, arcs[1], design.zbot, 40.0, -1.0)):
        start = np.array(arc) if arc is not None else P[:1]
        xs = np.arange(start[-1, 0] + STEP, tip + reach, STEP)
        L = np.vstack([mid[None], start, np.column_stack([xs, f(xs)])]) * [1.0, sg]
        out[key] = _bend(L, 2.0)[1]
    line = _Outline(design.xf, design.round_front, plan=True)
    P = [[float(design.x_of(u)), float(y)] for u, y in design.plan]
    out["side"] = _bend(line.draw(P, np.arange(design.xf, design.xf + 60.0, STEP))[1], 2.0)[1]
    return {k: 1.0 / max(float(v.max()), 1e-3) for k, v in out.items()}


def size(r, many=False):
    """Poloměr hrany slovy (na půl milimetru), many = množné číslo."""
    if r < SHARP:
        return "ostré" if many else "ostrá"
    return "R %s" % ("%g" % (round(2 * min(r, R_NOSE)) / 2)).replace(".", ",")


def overhang(design, plat):
    """O kolik příď přesahuje přední hranu desky podvozku [mm]."""
    return min((float(p.points[:, 0].min()) for p in plat.parts_of("podvozek")), default=np.inf) - design.xf


def obstacle(design, plat, low):
    """Co brání většímu zaoblení spodní hrany s poloměrem low, nebo prázdný text."""
    room = overhang(design, plat)
    if low >= SOFT or room >= SOFT:
        return ""
    return ("Spodní hranu nejde víc zaoblit, příď desku podvozku %s. Pravidla dovolují 20 mm."
            % ("přesahuje jen o %s" % _mm(room) if room >= 0.5 else "nepřesahuje"))


class Nose:
    """Výsledek soft_nose: data = upravené etapy {jméno: data} (prázdné = není co měnit), before a after = poloměry hran
    (edges) předtím a potom, note = co brání lepšímu zaoblení, tries = kolikátý pokus prošel."""

    def __init__(self, before):
        self.data, self.before, self.after, self.note, self.tries = {}, before, before, "", 0

    def headline(self):
        if self.data:
            return "Příď je zaoblená: nahoře %s, dole %s, boky %s" % (
                size(self.after["top"]), size(self.after["low"]), size(self.after["side"], True))
        if min(self.after["top"], self.after["side"]) >= SOFT:
            return "Příď už je zaoblená, není co měnit"
        return "Příď nejde zaoblit, aniž by odkryla podvozek, interiér nebo heatbox"


def soft_nose(design, plat, col):
    """Zaoblí a zjemní příď návrhu (Nose). col = collision.Collider. Trvá desetiny sekundy."""
    out, given, design = Nose(edges(design)), design.data, loose_lines(design)
    sx, sz = design.silhouette_top(200)
    L = design.xr - design.xf
    x1 = min(max(float(sx[int(np.argmax(sz))]), design.xf + 0.3 * L), design.xf + 0.5 * L)
    keep = _Keep(design, plat, col, x1 + 60.0)
    out.note = obstacle(design, plat, out.after["low"])
    for R in [q * R_NOSE for q in (1.0, 1.0, 1.0, 1.0, 0.7, 0.7, 0.45, 0.45)]:
        side = _side(design, keep, R, x1)
        if side is None:
            return out
        data = dict(design.data, side=side)
        new = Design(data)
        plan = _plan(new, design, keep, x1)
        if plan is not None:
            data = dict(data, plan=plan)
            new = Design(data)
        rb = new.round_front if new.round_low is None else new.round_low
        sec = _sections(new, design, keep, new.round_front, rb)
        if sec is not None:
            data = dict(data, sections=sec)
            new = Design(data)
        out.tries += 1
        if keep.ok(new):
            break
    else:
        return out
    data["channels"] = _follow(design, new)
    data["sections"] = firm_lines(data["sections"])
    out.data = {k: data[k] for k in ("side", "plan", "sections", "channels") if data.get(k) != given.get(k)}
    out.after = edges(new)
    out.note = obstacle(new, plat, out.after["low"])
    return out
