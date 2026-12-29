"""Vyhlazení sání do konce zádě: oblá obruba hrdla a hladký hřbet, který z něj vede až na konec karoserie.

Hrdlo na střeše nebo na boku má jinak ostrou rovnou obrubu. Do ústí se vejde jen část vzduchu, který na něj míří,
zbytek ji musí obtéct, a na ostrém břitu se proud hned odtrhne: ve výsledcích `20261229_001612` (jemná síť) se za
hrdlem 35–70 mm vracel zpátky a pomalá vrstva z něj ležela na střeše až do konce zádě. Hrdlo navíc končilo hrbem
uprostřed klesající střechy. Tady se proto

  * obruba zaoblí: dovnitř kousek, ven do čtvrt elipsy vysoké LIP_H výšky ústí a LIP_L krát delší. Podle výpočtu
    potenciálního proudění kolem hrany nad stěnou a Stratfordova kritéria se na břitu 1,5 mm proud odtrhne vždy, na
    téhle elipse drží, když ústím projde aspoň polovina vzduchu, který na něj míří. Otvor sání zůstane stejně velký;
  * za obrubou pokračuje hřbet: horní čára jde plynulým obloukem dolů, nikde strměji než SLOPE, šířku má jako hrdlo
    a do karoserie přechází oblým bokem. Na střeše vede rovně dozadu, na boku po povrchu karoserie tak, jak kolem něj
    teče vzduch (_follow). Končí ostrou hranou v rovině zadní stěny.

Meze sklonu: nejmenší odpor zužující se zádě je kolem 12–15°, nad 16° se proud trhá už na jejím začátku (CLAUDE.md,
oddíl Průřezy, konec karoserie a odtržení proudu); bok za zadním kolem snese jen SIDE_MAX. Když by hřbet musel klesat
víc, skončí raději výš nad zádí.

Hřbet je součást karoserie jako vířiče a clona: vloží ho cut._build (zobrazení, STL i CFD auta). Tvar karoserie
(body_key) nemění, takže auto s ním a bez něj dostane v jedné dávce stejnou síť.
"""
import copy

import numpy as np

from .geometry import SIDE_MAX, _smoothstep

SLOPE = 15.0                     # největší sklon hřbetu na střeše [°], na boku SIDE_MAX
RAMP = 70.0                      # na téhle délce se sklon plynule zvětší z nuly na největší [mm]
STEP = 4.0                       # o kolik má konec hřbetu být nejmíň nad hranou zádě [mm]
LIP_H, LIP_L, LIP_IN = 0.28, 3.0, 0.1    # zaoblení ven / výška ústí, jeho délka / výška, zaoblení dovnitř / výška ústí
LIP_LIM, IN_LIM = (2.0, 5.0), (1.1, 1.8)         # meze výšky zaoblení ven a dovnitř [mm]
IN_L = 2.5                       # délka zaoblení dovnitř / jeho výška
MIN_UP = 2.5                     # níž než tolik mm nad povrchem hrdlo hřbet nepotřebuje
WIDER = 1.2                      # nejvýš tolikrát širší než hrdlo smí hřbet být
FOOT = 3.0                       # o kolik mm pod povrch sahá oblý bok hřbetu
DEEP = 5.0                       # spodek tělesa hřbetu pod povrchem [mm]
BLEND = 90.0                     # na téhle délce se průřez hrdla změní na oblý hřbet [mm]
COVER = 1.5                      # nejmenší stěna mezi kanálem a povrchem hřbetu [mm]
PAST = 3.0                       # těleso přesahuje rovinu zádě, ve které se uřízne [mm]
TALL = (0.4, 0.9)                # výška hřbetu / polovina šířky, mezi kterými se průřez mění z paraboly na elipsu
TAIL = 4.0                       # posledních pár mm před koncem se povrch karoserie jen prodlouží (stěna je šikmá)


class Cowl:
    """Zaoblená obruba a hřbet jednoho hrdla (nebo hrdla a jeho zrcadla, když se dotýkají u osy auta)."""

    def __init__(self, name):
        self.name, self.problem, self.members = name, None, []
        self.slope = self.step = self.length = self.lip = self.up = 0.0
        self.roof = True                     # na střeše (jinak na boku)
        self.steep = False                   # nejnižší možný konec je kvůli meznímu sklonu výš, než by musel
        self.whole = True                    # vede až na konec zádě (jinak zapadne do karoserie dřív)
        self.rings = self.end = self._solid = self._sdf = None

    def mirrored(self, key, g, r):
        """Stejný hřbet na druhé straně auta pro kopii kanálu g."""
        out = copy.copy(self)
        M = np.array([1.0, -1.0, 1.0])
        rings, start = _lip(g, r)
        out.members = [{"key": key, "lip": rings, "start": start, "side": -self.members[0]["side"]}]
        out.rings, out._solid, out._sdf = self.rings[:, ::-1] * M, None, None
        return out

    def member(self, ci, gi):
        return next((m for m in self.members if m["key"] == (ci, gi)), None)

    @property
    def solid(self):
        """(body, trojúhelníky) uzavřeného tělesa i s vnitřkem hrdla; zadní konec přesahuje rovinu zádě."""
        if self._solid is None:
            X = self.rings
            n, m, _ = X.shape
            i, k = np.arange(n - 1)[:, None] * m, np.arange(m)
            q = (k + 1) % m
            a, b, c, d = (v.ravel() for v in (i + k, i + m + k, i + m + q, i + q))
            P, F = [X.reshape(-1, 3)], [np.column_stack([a, b, c]), np.column_stack([a, c, d])]
            base = n * m

            def fan(ids, flip):
                nonlocal base
                P.append(P[0][ids].mean(axis=0)[None])
                t = np.column_stack([ids, np.roll(ids, -1), np.full(len(ids), base)])
                F.append(t[:, ::-1] if flip else t)
                base += 1
            if len(self.members) == 2:       # ústí hrdla a zrcadla leží ve dvou rovinách, které se potkají v ose auta
                h = m // 2
                fan(np.arange(0, h + 1), False)
                fan(np.r_[np.arange(h, m), 0], False)
            else:
                fan(k, False)
            fan((n - 1) * m + k, True)
            self._solid = np.vstack(P), np.vstack(F)
        return self._solid

    @property
    def mesh(self):
        import pyvista as pv
        P, F = self.solid
        return pv.PolyData(P, np.column_stack([np.full(len(F), 3), F]).ravel())

    def field(self, P):
        """Vzdálenost bodů P od hřbetu i s vnitřkem hrdla (záporná uvnitř). Za rovinou zádě už hřbet není; body ležící
        přímo v ní jsou o vlásek venku, aby ze zadní stěny karoserie neubylo."""
        return np.maximum(self.inside(P), self.beyond(P) + 0.01)

    def inside(self, P):
        """Vzdálenost bodů P od tělesa, které rovinu zádě přesahuje (záporná uvnitř)."""
        if self._sdf is None:
            from .cut import _Sdf
            self._sdf = _Sdf(self.mesh)
        return self._sdf(P)

    def visible(self, design):
        """Body hřbetu, které vyčnívají z karoserie, i s okrajem zadní stěny."""
        from .cut import body_field
        P = self.rings.reshape(-1, 3)
        if self.whole:
            Q = self.rings[-1]
            P = np.vstack([P, np.column_stack([np.interp(Q[:, 2], *self.end[::-1]), Q[:, 1:]])])
        P = P[self.beyond(P) < 1e-6]
        return P[body_field(design, P - [0.05, 0.0, 0.0]) > 0.0]

    def outline(self, design, axes):
        """Obrys vyčnívající části při pohledu podél vynechané osy: body (n, 2) v osách axes, např. (0, 2) z boku."""
        P = self.visible(design)[:, axes]
        if axes[0]:
            return _hull(P)
        k = np.round(P[:, 0] / 2.5)
        lo, hi = [], []
        for v in np.unique(k):
            q = P[k == v]
            lo.append([q[:, 0].mean(), q[:, 1].min()])
            hi.append([q[:, 0].mean(), q[:, 1].max()])
        return np.array(lo + hi[::-1])

    def beyond(self, P):
        """O kolik jsou body P za rovinou zádě (záporné = před ní)."""
        x, z = self.end
        return P[:, 0] - np.interp(P[:, 2], z, x) if self.whole else np.full(len(P), -1e3)

    def sheet(self, step=1.5):
        """Rovina zádě za hřbetem jako síť [(body, trojúhelníky)] – vyřízne se z ní zadní stěna hřbetu."""
        Q = self.rings[-1]
        lo, hi = Q[:, 1:].min(axis=0) - 1.0, Q[:, 1:].max(axis=0) + 1.0
        y, z = (np.linspace(a, b, int(np.ceil((b - a) / step)) + 1) for a, b in zip(lo, hi))
        z = np.unique(np.r_[z, [v for v in self.end[1] if lo[1] < v < hi[1]]])
        Y, Z = np.meshgrid(y, z, indexing="ij")
        P = np.column_stack([np.interp(Z.ravel(), self.end[1], self.end[0]), Y.ravel(), Z.ravel()])
        a = (np.arange(len(y) - 1)[:, None] * len(z) + np.arange(len(z) - 1)).ravel()
        b = a + len(z)
        return P, np.vstack([np.column_stack([a, b, b + 1]), np.column_stack([a, b + 1, a + 1])])


# ---------------------------------------------------------------- obruba
def _at(g, s):
    """Průřez trubky v délce s od začátku: (C, T, U, V, R)."""
    d = np.r_[0.0, np.linalg.norm(np.diff(g["C"], axis=0), axis=1).cumsum()]
    i = int(np.clip(np.searchsorted(d, s, "right") - 1, 0, len(d) - 2))
    f = np.clip((s - d[i]) / max(d[i + 1] - d[i], 1e-9), 0.0, 1.0)
    out = [g[k][i] * (1.0 - f) + g[k][i + 1] * f for k in ("C", "T", "U", "V", "R")]
    for k in (1, 2, 3):
        out[k] = out[k] / max(np.linalg.norm(out[k]), 1e-12)
    return out


def _lip(g, r):
    """Vnitřní půlka obruby: prstence (délka, obvod, 3) od stěny kanálu k náběžné hraně a kanál, který teprve za ní
    začíná. r = o kolik se ústí u náběžné hrany rozšíří."""
    from .cut import _offset
    depth, rings, first = IN_L * r, [], None
    for a in np.linspace(0.0, np.pi / 2, 9):
        C, T, U, V, R = _at(g, depth * (1.0 - np.sin(a)))
        first = first or (C, T, U, V, R)
        q = _offset(R[None], r * (1.0 - np.cos(a)))[0]
        rings.append(C + q[:, :1] * U + q[:, 1:] * V)
    d = np.r_[0.0, np.linalg.norm(np.diff(g["C"], axis=0), axis=1).cumsum()]
    keep = d > depth + 0.3
    return np.array(rings), {k: np.concatenate([np.asarray(v)[None], g[k][keep]])
                             for k, v in zip(("C", "T", "U", "V", "R"), first)}


# ---------------------------------------------------------------- hřbet
def _grown(Q, c, th, o):
    """Vzdálenost obrysu Q zvětšeného o o od bodu c ve směrech th (rovnoběžná křivka, vrub mezi hrdly se zaplní)."""
    u = np.column_stack([np.cos(th), np.sin(th)])
    A, B = Q - c, np.roll(Q, -1, axis=0) - c
    den = u[:, :1] * (B - A)[:, 1] - u[:, 1:] * (B - A)[:, 0]
    den = np.where(np.abs(den) < 1e-12, 1e-12, den)
    t = (A[:, 0] * (B - A)[:, 1] - A[:, 1] * (B - A)[:, 0]) / den
    w = (A[:, 0] * u[:, 1:] - A[:, 1] * u[:, :1]) / den
    r = np.where((w >= -1e-9) & (w <= 1.0 + 1e-9) & (t > 0), t, 0.0).max(axis=1)
    if o <= 0:
        return r
    n = np.maximum(np.ceil(np.linalg.norm(B - A, axis=1) / 0.15).astype(int), 1)
    fr = np.concatenate([np.arange(k) / k for k in n])
    D = np.repeat(A, n, axis=0) + np.repeat(B - A, n, axis=0) * fr[:, None]
    along = D @ u.T
    side = (D ** 2).sum(axis=1)[:, None] - along ** 2
    return np.maximum(r, np.where(side < o * o, along + np.sqrt(np.maximum(o * o - side, 0.0)), 0.0).max(axis=0))


def _hull(Q):
    """Konvexní obal bodů Q (proti směru hodinových ručiček)."""
    P = Q[np.lexsort((Q[:, 1], Q[:, 0]))]
    half = []
    for pts in (P, P[::-1]):
        h = []
        for p in pts:
            while len(h) > 1 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) <= (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]):
                h.pop()
            h.append(p)
        half += h[:-1]
    return np.array(half)


def _ray(Q, th):
    """Vzdálenost konvexního obrysu Q (kolem počátku) ve směrech th."""
    return _grown(Q, np.zeros(2), th, 0.0)


def _surface(design, xs, o, e, n, xi):
    """Výška povrchu karoserie nad bodem o ve směru n podél čáry xi ve směru e, ve svislých řezech xs; −inf = vedle.
    o, e, n = pro každý řez zvlášť (řezy, 2)."""
    X = np.clip(xs, design.xf + TAIL, design.xr - TAIL)
    over = xs > X + 1e-9
    if over.any():
        D = _surface(design, design.xr - TAIL * np.array([2.0, 1.0]), *(v[[-1, -1]] for v in (o, e, n)), xi)
        D = D[1] + (D[1] - D[0]) * (xs[over, None] - X[over, None]) / TAIL
    G = design.slice_grid(X, arches=False)[:, :, 1:] - o[:, None]
    a, b = (np.einsum("ijk,ik->ij", G, v) for v in (e, n))
    a2, b2 = np.roll(a, -1, axis=1), np.roll(b, -1, axis=1)
    out = np.full((len(xs), len(xi)), -np.inf)
    for k, q in enumerate(xi):
        hit = (a <= q) != (a2 <= q)
        f = (q - a) / np.where(hit, a2 - a, 1.0)
        out[:, k] = np.where(hit, b + f * (b2 - b), -np.inf).max(axis=1)
    if over.any():
        out[over] = np.where(np.isfinite(D), D, -np.inf)
    return out


def _follow(design, x0, p, n, x1):
    """Cesta po povrchu karoserie z místa p = (y, z) v řezu x0 dozadu, kudy kolem něj zhruba teče vzduch: povrch
    ustupuje jen ve směru své kolmice. (x, počátek, n) po řezech; počátek se posouvá jen do stran, takže výška hřbetu
    nad ním se dá zadat jedinou čarou jako na rovné střeše."""
    x = np.linspace(x0, min(x1, design.xr - TAIL), max(int((x1 - x0) / 2.5), 2) + 1)
    G = design.slice_grid(x, arches=False)[:, :, 1:]
    h = fall = 0.0
    O, N, m = [], [], G.shape[1]
    for i, Q in enumerate(G):
        t = _surface_hit(Q, p, n)
        if t is None:
            break
        p = p + t * n
        h, fall = (-t, 0.0) if i == 0 else (h, fall - t)             # h = o kolik je začátek nad povrchem
        k = int(np.argmin(np.linalg.norm(Q - p, axis=1)))            # kolmice z okolí ±8 mm
        near = [Q[(k + s * np.arange(m // 3)) % m] for s in (1, -1)]
        ends = [q[min(int(np.searchsorted(np.linalg.norm(np.diff(q, axis=0), axis=1).cumsum(), 8.0)) + 1, len(q) - 1)]
                for q in near]
        d = ends[0] - ends[1]
        v = np.array([d[1], -d[0]]) / max(np.linalg.norm(d), 1e-9)
        v = v if v @ n > 0 else -v
        n = n if i == 0 else 0.8 * n + 0.2 * v
        n = n / np.linalg.norm(n)
        O.append(p + n * (fall + h))
        N.append(n)
    return x[:len(O)], np.array(O), np.array(N)


def _surface_hit(Q, p, n):
    """Kde přímka p + t·n protne obrys Q (t nejblíž nule), nebo None."""
    e = np.array([n[1], -n[0]])
    a, b = (Q - p) @ e, (Q - p) @ n
    a2, b2 = np.roll(a, -1), np.roll(b, -1)
    hit = (a <= 0) != (a2 <= 0)
    if not hit.any():
        return None
    t = b[hit] - a[hit] * (b2 - b)[hit] / (a2 - a)[hit]
    return float(t[np.argmin(np.abs(t))])


def _tail_plane(design):
    """(x, z) čáry, ve které leží zadní stěna karoserie; nad její horní hranou už dozadu nepokračuje."""
    ring = design.body_grid(np.array([design.ring_range[1]]), arches=False)[0]
    lo, hi = ring[np.argmin(ring[:, 2])], ring[np.argmax(ring[:, 2])]
    k = (hi[0] - lo[0]) / max(hi[2] - lo[2], 1e-6)
    top = min(hi[0] + 200.0 * k, hi[0])
    return np.array([lo[0] - 200.0 * k, lo[0], hi[0], top]), np.array([lo[2] - 200.0, lo[2], hi[2], hi[2] + 200.0])


def _drop(u, ramp, slope):
    """Pokles čáry, která za u = 0 plynule přejde do sklonu slope (tečna úhlu)."""
    u = np.maximum(u, 0.0)
    return slope * np.where(u < ramp, u * u / (2.0 * ramp), u - 0.5 * ramp)


def _smooth(E, n):
    """Zvětší a potom uhladí kladné hodnoty E (délka, obvod) tak, že nikde neklesnou."""
    for ax, k in enumerate(n):
        pad = [(k, k) if a == ax else (0, 0) for a in (0, 1)]
        Q = np.pad(E, pad, mode="edge" if ax == 0 else "wrap")
        E = np.max([np.roll(Q, s, axis=ax) for s in range(-k, k + 1)], axis=0)
        w = np.hanning(2 * k + 3)[1:-1]
        E = np.sum([v * np.roll(E, s, axis=ax) for s, v in zip(range(-k, k + 1), w / w.sum())], axis=0)
        E = E[k:-k] if ax == 0 else E[:, k:-k]
    return E


def make(design, name, members):
    """Cowl pro hrdla members = [(číslo kanálu, číslo kopie, tvar kanálu g)]: jedno, nebo dvě zrcadlová u osy auta."""
    out = Cowl(name)
    pair = len(members) == 2
    ring0 = [_at(g, 0.0) for _c, _i, g in members]
    mouth = [C + R[:, :1] * U + R[:, 1:] * V for C, _T, U, V, R in ring0]
    P = np.vstack(mouth)
    mid = P.mean(axis=0)
    # místní osy v příčném řezu: n od karoserie, e napříč hrdlem
    if pair:
        n = np.array([0.0, 1.0])
    else:
        n = design.surface_point_normal(mid)[1][1:]
        n = n / max(np.linalg.norm(n), 1e-9)
        n = np.array([0.0, 1.0]) if n[1] > 0.97 else n
    e = np.array([n[1], -n[0]])
    o = np.array([0.0, mid[2]]) if pair else mid[1:]
    x0 = float(P[:, 0].mean())
    a, b = (P[:, 1:] - o) @ e, (P[:, 1:] - o) @ n
    base = _surface(design, np.array([x0]), o[None], e[None], n[None], np.linspace(a.min(), a.max(), 25))[0]
    if not np.isfinite(base).all():
        out.problem = "Hrdlo %s stojí mimo karoserii." % name
        return out
    out.up = up = float(b.max() - np.median(base))
    if up < MIN_UP:
        return None
    out.roof = roof = bool(n[1] > 0.7)
    H, out.inner = float(np.clip(LIP_H * up, *LIP_LIM)), float(np.clip(LIP_IN * up, *IN_LIM))
    if pair:
        out.inner = max(out.inner, float(min(np.abs(m[:, 1]).min() for m in mouth)) + 0.3)   # přepážka se zaoblí celá
    L = LIP_L * H
    for (ci, gi, g) in members:
        rings, start = _lip(g, out.inner)
        out.members.append({"key": (ci, gi), "lip": rings, "start": start,
                            "side": float(np.sign(rings[-1][:, 1].mean()))})

    # náběžná hrana kolem celého ústí jako jeden obrys [x, napříč, od karoserie], začíná nahoře v ose
    loops = []
    for m in out.members:
        q = m["lip"][-1]
        loops.append(np.column_stack([q[:, 0], (q[:, 1:] - o) @ e, (q[:, 1:] - o) @ n]))
    edge = _union(loops) if pair else loops[0]
    if edge is None:
        out.problem = "Hrdlo %s a jeho zrcadlo se u osy auta kříží." % name
        return out
    edge = _dense(edge)
    c0 = 0.5 * (edge[:, 1:].min(axis=0) + edge[:, 1:].max(axis=0))
    c0[0] = 0.0 if pair else c0[0]
    th = np.unwrap(np.arctan2(edge[:, 2] - c0[1], edge[:, 1] - c0[0]))
    if th[-1] < th[0]:
        edge, th = np.r_[edge[:1], edge[:0:-1]], np.r_[th[:1], th[:0:-1]]
        th = np.unwrap(th)
    if (np.diff(th) <= 0).any():
        out.problem = "Ústí hrdla %s má tvar, na který hřbet nejde navázat." % name
        return out
    shift = edge[:, 0] - x0                                          # šikmé ústí: poloha bodu hrany proti středu

    # --- horní čára
    out.end = _tail_plane(design)
    x_end = float(out.end[0][1:3].max())
    t = np.linspace(0.0, np.pi / 2, 14)
    n_lip = len(t)
    m = max(int((x_end - x0 - L) / 2.5), 8)
    xs = np.r_[x0 + L * (1.0 - np.cos(t)), np.linspace(x0 + L, x_end + PAST, m + 1)[1:]]
    grow = np.r_[H * np.sin(t), np.full(len(xs) - n_lip, H)]
    # rámec: na střeše hřbet vede rovně dozadu, jinde jde po povrchu karoserie
    O, N = np.tile(o, (len(xs), 1)), np.tile(n, (len(xs), 1))
    if n[1] < 1.0:
        fx, fo, fn = _follow(design, x0, o, n, x_end)
        O, N = (np.column_stack([np.interp(xs, fx, v[:, k]) for k in (0, 1)]) for v in (fo, fn))
        N /= np.linalg.norm(N, axis=1)[:, None]
    E2 = np.column_stack([N[:, 1], -N[:, 0]])

    def local(W):
        """Body (x, y, z) v rámci hřbetu: [x, napříč, od karoserie]."""
        q = W[:, 1:] - np.column_stack([np.interp(W[:, 0], xs, O[:, k]) for k in (0, 1)])
        u, v = (np.column_stack([np.interp(W[:, 0], xs, A[:, k]) for k in (0, 1)]) for A in (E2, N))
        return np.column_stack([W[:, 0], (q * u).sum(axis=1), (q * v).sum(axis=1)])
    half = 0.5 * float(np.ptp(edge[:, 1])) + H
    xi = np.linspace(-WIDER * half, WIDER * half, 47)
    skin = _surface(design, xs, O, E2, N, c0[0] + xi)
    skin[skin < np.max(skin[:, 21:26], axis=1)[:, None] - DEEP - 1.5 * half] = -np.inf              # druhá strana auta
    for j in range(1, len(xs)):                                      # řez, který už karoserii mine: jako ten před ním
        if not np.isfinite(skin[j]).any():
            skin[j] = skin[j - 1]
    ok = np.isfinite(skin)
    side = np.array([[xi[v][0], xi[v][-1]] if v.any() else [-half, half] for v in ok]) * [-0.97, 0.97]
    side = _even(np.clip(side, 0.3 * half, WIDER * half))            # kam až je na každé straně karoserie
    crest = float(edge[:, 2].max())
    limit = np.tan(np.radians(SLOPE if roof else SIDE_MAX))
    # kanál pod hřbetem: body jeho stěny, které vyčnívají z karoserie, musí zůstat COVER pod povrchem hřbetu
    need = []
    for _c, _i, g in members:
        from .cut import _offset, body_field
        W = g["C"][:, None] + g["U"][:, None] * (R := _offset(g["R"], COVER))[..., :1] + g["V"][:, None] * R[..., 1:]
        W = W.reshape(-1, 3)
        W = W[(W[:, 0] > x0 + 2.0) & (W[:, 0] < x_end)]
        W = W[body_field(design, W) > -0.5]
        need.append(local(W))
    need = np.vstack(need)
    x1 = x0 + 0.7 * L
    for _ in range(40):                                              # klesat začne, až to kanál pod ním dovolí
        total = _drop(np.array([x_end - x1]), RAMP, 1.0)[0]
        want = crest + H - (skin[-1].max() + STEP)
        slope = float(np.clip(want / max(total, 1e-6), 0.0, limit))
        top = crest + grow - _drop(xs - x1, RAMP, slope)
        if not len(need) or (np.interp(need[:, 0], xs, top) - need[:, 2]).min() > -1.0 or x1 > x_end - RAMP:
            break
        x1 += 4.0
    out.slope, out.lip, out.length = float(np.degrees(np.arctan(slope))), H, x_end - x0

    # --- průřezy
    rings = np.zeros((len(xs), len(th), 3))
    radius, angle, centre = np.zeros(rings.shape[:2]), np.zeros(rings.shape[:2]), np.zeros(len(xs))
    floor0, u0 = float(edge[:, 2].min()), np.column_stack([np.cos(th), np.sin(th)])
    r0, r1 = np.linalg.norm(edge[:, 1:] - c0, axis=1), _ray(_hull(edge[:, 1:] - c0), th)
    for j, x in enumerate(xs):
        under = skin[j][ok[j]]
        low = min(floor0 - grow[j] - (crest + grow[j] - top[j]), float(under.min()) - DEEP * _smoothstep((x - x0) / L))
        c = top[j] - (crest + grow[j] - c0[1])
        fill = r0 + (r1 - r0) * _smoothstep((x - x0) / L)             # rýha mezi hrdlem a jeho zrcadlem se zaplní
        Q = u0 * _grown(u0 * fill[:, None], np.zeros(2), th, grow[j])[:, None]        # průřez hrdla zvětšený o obrubu
        down = Q[:, 1] < 0
        Q[down, 1] *= (c - low) / max(c0[1] - floor0 + grow[j], 1e-6)
        ang, rad = np.unwrap(np.arctan2(Q[:, 1], Q[:, 0])), np.linalg.norm(Q, axis=1)
        # boky hrdla sejdou za obrubou k povrchu svisle, ať pod nimi nezůstane převis
        wall = np.minimum(np.where(Q[:, 0] > 0, Q[:, 0].max(), -Q[:, 0].min()) / np.maximum(np.abs(np.cos(ang)), 1e-6),
                          (c - low) / np.maximum(np.abs(np.sin(ang)), 1e-6))
        rad = rad + np.maximum(wall - rad, 0.0) * _smoothstep(-np.sin(ang) / 0.35) * _smoothstep((x - x0) / (1.5 * L))
        w = float(_smoothstep((x - x0 - 0.5 * L) / BLEND))
        if w > 0:                                                    # oblý hřbet: parabola od středu k bokům
            q = np.sin(np.linspace(-0.5 * np.pi, 0.5 * np.pi, 81))
            wide = np.minimum(half, side[j])
            for _ in range(2):                                       # kde vychází z karoserie, je široký jako hrdlo
                foot = np.interp([-wide[0], wide[1]], xi[ok[j]], under) - FOOT
                deep = np.clip(top[j] - foot, 1.0, TALL[1] * wide)
                m = np.clip((deep / wide - TALL[0]) / (TALL[1] - TALL[0]), 0.0, 1.0)
                more = np.minimum((1.0 - m) / np.sqrt(np.clip(1.0 - FOOT / deep, 0.5, 1.0)) + m, WIDER)
                wide = np.minimum(half * more, side[j])
            wide, deep, m = (np.where(q < 0, v[0], v[1]) for v in (wide, deep, m))
            arc = top[j] - deep * ((1.0 - m) * q * q + m * (1.0 - np.sqrt(1.0 - q * q)))
            D = np.column_stack([np.r_[wide * q, wide[-1], -wide[0]], np.r_[arc, low, low] - c])
            rad = (1.0 - w) * rad + w * _ray(D, ang)
        radius[j], angle[j], centre[j] = rad, ang, c
    if len(need):                                                    # kanál, který by ze hřbetu koukal, ho nadzvedne
        j = np.clip(np.searchsorted(xs, need[:, 0]), 1, len(xs) - 1)
        E = np.zeros_like(radius)
        for i, jj in zip(np.arange(len(need)), j):
            q = need[i, 1:] - [c0[0], centre[jj]]
            ang = angle[jj]
            f = (np.arctan2(q[1], q[0]) - ang[0]) % (2.0 * np.pi) + ang[0]
            k = min(int(np.searchsorted(ang, f)), len(ang) - 1)
            for jk in (jj - 1, jj):
                E[jk, k] = max(E[jk, k], np.hypot(*q) - radius[jk, k])
        out.bulge = float(E.max())
        if out.bulge > 0.02:
            radius = radius + _smooth(E, (6, 6)) * _smoothstep((xs - x0) / L)[:, None]
    for j, x in enumerate(xs):
        Q = np.column_stack([np.cos(angle[j]), np.sin(angle[j])]) * radius[j][:, None] + [c0[0], centre[j]]
        if j == 0:
            Q = edge[:, 1:]
        rings[j, :, 0] = x + shift * (1.0 - _smoothstep((x - x0) / (2.0 * L)))
        rings[j, :, 1:] = O[j] + Q[:, :1] * E2[j] + Q[:, 1:] * N[j]
    # hřbet, který celý zapadne do karoserie (střecha za hrdlem stoupá), skončí tam
    from .cut import body_field
    out_ = body_field(design, rings[n_lip:].reshape(-1, 3)).reshape(len(xs) - n_lip, -1)
    out_[xs[n_lip:] > design.xr - 0.5] = 1.0
    gone = np.nonzero(out_.max(axis=1) < -1.0)[0]
    if len(gone):
        rings, out.whole = rings[:n_lip + gone[0] + 1], False
    out.steep = out.whole and want / max(total, 1e-6) > 1.15 * limit
    out.step = float(top[-1] - skin[-1].max()) if out.whole else 0.0
    out.rings = _keep_wheels(design, rings)
    return out


def _even(V, k=5):
    """Klouzavý průměr sloupců V po délce."""
    Q = np.pad(V, ((k, k), (0, 0)), mode="edge")
    return np.mean([Q[i: i + len(V)] for i in range(2 * k + 1)], axis=0)


def _dense(Q, step=1.2):
    """Obrys s vloženými body, sousední nejvýš asi step mm od sebe."""
    D = np.roll(Q, -1, axis=0) - Q
    n = np.maximum(np.ceil(np.linalg.norm(D, axis=1) / step).astype(int), 1)
    fr = np.concatenate([np.arange(k) / k for k in n])
    return np.repeat(Q, n, axis=0) + np.repeat(D, n, axis=0) * fr[:, None]


def _union(loops):
    """Společný obrys dvou zrcadlových ústí, která se u osy auta překrývají: [x, napříč, nahoru], od horního v ose."""
    q = max(loops, key=lambda v: v[:, 1].mean())
    k = np.nonzero((q[:, 1] > 0) != (np.roll(q[:, 1], -1) > 0))[0]
    if len(k) != 2:
        return None
    cross = []
    for i in k:
        a, b = q[i], q[(i + 1) % len(q)]
        cross.append(a + (b - a) * a[1] / (a[1] - b[1]))
    m = q[:, 1] > 0
    first = int(np.nonzero(m & ~np.roll(m, 1))[0][0])
    run = np.roll(q, -first, axis=0)[: int(m.sum())]
    ends = cross if np.linalg.norm(cross[0] - run[0]) < np.linalg.norm(cross[1] - run[0]) else cross[::-1]
    if ends[0][2] < ends[1][2]:
        run, ends = run[::-1], ends[::-1]
    ends = [v * [1.0, 0.0, 1.0] for v in ends]
    run = run[(np.linalg.norm(run - ends[0], axis=1) > 0.02) & (np.linalg.norm(run - ends[1], axis=1) > 0.02)]
    return np.vstack([ends[0], run, ends[1], run[::-1] * [1.0, -1.0, 1.0]])


def _keep_wheels(design, X):
    """Hřbet nesmí přes bok podvozku ani zakrýt kolo: v podběhu se stáhne stejně jako karoserie, o kousek hlouběji."""
    X = X.copy()
    lim = max(float(design.bhalf(np.linspace(design.xf, design.xr, 200)).max()), float(np.abs(X[0, :, 1]).max()))
    X[1:, :, 1] = np.clip(X[1:, :, 1], -lim, lim)
    for cx, cz, rin, rout, yt in design.arch_params():
        y, yt = np.abs(X[..., 1]), yt - 1.0
        s = np.clip((np.hypot(X[..., 0] - cx, X[..., 2] - cz) - rin) / max(rout - rin, 1e-6), 0.0, 1.0)
        s = 1.0 - (1.0 - s) ** 4 * (1.0 + 4.0 * s)
        X[..., 1] = np.sign(X[..., 1]) * np.where(y > yt, yt + (y - yt) * s, y)
    return X


# ---------------------------------------------------------------- návrh
def build(design):
    """Hřbety všech sacích hrdel návrhu, která vyčnívají z karoserie."""
    out = []
    for ci, ch in enumerate(design.channels):
        if ch is None or ch.end_kind("a") != "free" or ch.end_mode("a") != "scoop":
            continue
        gs = ch.geoms()
        if gs[0]["T"][0][0] < 0.5:                                   # hrdlo nemíří proti jedoucímu proudu
            out.append(Cowl(ch.name))
            out[-1].problem = "Hrdlo %s nemíří dopředu, hřbet se za něj nedá." % ch.name
            continue
        near = len(gs) == 2 and gs[0].get("divider") and np.abs(gs[0]["C"][0, 1]) < 60.0
        c = make(design, ch.name, [(ci, i, g) for i, g in enumerate(gs[:2 if near else 1])])
        if c is not None:
            out.append(c)
            if len(gs) == 2 and not near and c.problem is None:
                out.append(c.mirrored((ci, 1), gs[1], c.inner))
    for c in out:
        if c.problem is None:
            hid = [n for n in _covered(design, c) if n]
            if hid:
                c.problem = "Hřbet za hrdlem %s by zakryl ústí kanálu %s." % (c.name, ", ".join(hid))
    return out


def _covered(design, c):
    """Jména kanálů, jejichž ústí by hřbet zakryl: místo, kde kanál vychází z karoserie, leží uvnitř hřbetu."""
    from .cut import body_field
    names = []
    for ci, ch in enumerate(design.tubes):
        for gi, g in enumerate(ch.geoms() if ch is not None else ()):
            if c.member(ci, gi) is not None:
                continue
            for w in ("a", "b"):
                if ch.end_kind(w) != "free":
                    continue
                s = 1 if w == "a" else -1
                C, U, V, R = (g[k][::s] for k in ("C", "U", "V", "R"))
                k = 0 if w in g["scoop"] else int(np.argmax(body_field(design, C) < 0.0))
                j = [k, max(k - 1, 0)]                                       # průřezy těsně uvnitř a těsně venku
                W = C[j, None] + U[j, None] * R[j][..., :1] + V[j, None] * R[j][..., 1:]
                W = np.vstack([C[j], W.reshape(-1, 3)])
                W = W[body_field(design, W) > 0.3]
                if len(W) and (c.field(W) < 0.0).any():
                    names.append(ch.name)
    return sorted(set(names))
