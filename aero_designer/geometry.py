"""Parametrická geometrie karoserie: boční obrys, půdorys a volné průřezy opřené o obrysy."""
import copy

import numpy as np


def hermite(xk, yk, xq, monotone=True):
    """Hladká interpolační křivka y(x) přes řídicí body.
    monotone=True: PCHIP (bez překmitů, obrysy), False: Catmull-Rom (plynulé, bez schodů v řídicích bodech)."""
    xk = np.asarray(xk, float)
    yk = np.asarray(yk, float)
    xq = np.asarray(xq, float)
    n = len(xk)
    if n == 1:
        return np.full_like(xq, yk[0])
    hk = np.maximum(np.diff(xk), 1e-9)
    sec = np.diff(yk) / hk
    m = np.empty(n)
    m[0], m[-1] = sec[0], sec[-1]
    if n > 2 and not monotone:
        h0, h1 = hk[:-1], hk[1:]
        m[1:-1] = (sec[:-1] * h1 + sec[1:] * h0) / (h0 + h1)
    elif n > 2:
        d0, d1 = sec[:-1], sec[1:]
        h0, h1 = hk[:-1], hk[1:]
        w1, w2 = 2 * h1 + h0, h1 + 2 * h0
        same = d0 * d1 > 0
        with np.errstate(divide="ignore", invalid="ignore"):
            hm = (w1 + w2) / (w1 / d0 + w2 / d1)
        m[1:-1] = np.where(same, hm, 0.0)
        # krajní tečny: tříbodový odhad, který nemění monotonii
        for e, (dA, dB, hA, hB) in ((0, (sec[0], sec[1], hk[0], hk[1])), (n - 1, (sec[-1], sec[-2], hk[-1], hk[-2]))):
            t = ((2 * hA + hB) * dA - hA * dB) / (hA + hB)
            if np.sign(t) != np.sign(dA):
                t = 0.0
            elif np.sign(dA) != np.sign(dB) and abs(t) > abs(3 * dA):
                t = 3 * dA
            m[e] = t
    xc = np.clip(xq, xk[0], xk[-1])
    i = np.clip(np.searchsorted(xk, xc, side="right") - 1, 0, n - 2)
    h = xk[i + 1] - xk[i]
    t = (xc - xk[i]) / np.maximum(h, 1e-9)
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * yk[i] + (t3 - 2 * t2 + t) * h * m[i]
            + (-2 * t3 + 3 * t2) * yk[i + 1] + (t3 - t2) * h * m[i + 1])


def hermite_cols(xk, Y, xq):
    """Catmull-Rom (nemonotónní) interpolace více sloupců najednou: Y (n, k) -> (len(xq), k)."""
    xk = np.asarray(xk, float)
    Y = np.asarray(Y, float)
    xq = np.asarray(xq, float)
    n = len(xk)
    hk = np.maximum(np.diff(xk), 1e-9)
    sec = np.diff(Y, axis=0) / hk[:, None]
    m = np.empty_like(Y)
    m[0], m[-1] = sec[0], sec[-1]
    if n > 2:
        h0, h1 = hk[:-1, None], hk[1:, None]
        m[1:-1] = (sec[:-1] * h1 + sec[1:] * h0) / (h0 + h1)
    xc = np.clip(xq, xk[0], xk[-1])
    i = np.clip(np.searchsorted(xk, xc, side="right") - 1, 0, n - 2)
    h = (xk[i + 1] - xk[i])[:, None]
    t = ((xc - xk[i])[:, None]) / np.maximum(h, 1e-9)
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * Y[i] + (t3 - 2 * t2 + t) * h * m[i]
            + (-2 * t3 + 3 * t2) * Y[i + 1] + (t3 - t2) * h * m[i + 1])


# ---------------------------------------------------------------- průřezy jako volné křivky
# Průřez je pravá polovina křivky v normovaných souřadnicích (eta, zeta):
#   eta  = y / pološířka z půdorysu      (0 = osa auta, 1 = půdorys)
#   zeta = (z - spodek) / (vrch - spodek) (0 = spodní obrys, 1 = horní obrys v ose)
# Body jdou od spodku v ose (0,0) přes bod napojení na půdorys (1, zeta_w) až na vrch v ose (0,1).
# Pevné jsou jen body napojení na obrysy: (0,0), (0,1) a eta=1 u bodu napojení na půdorys.
ETA_MAX, ZETA_MAX = 1.0, 2.0
N_LOW, N_HIGH = 36, 90          # počet vzorků pod a nad bodem napojení na půdorys
PROFILE_N = N_LOW + N_HIGH - 1


def _cr_segment(p0, p1, p2, p3, n):
    """Centripetální Catmull-Rom mezi p1 a p2 (n vzorků bez koncového bodu)."""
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


def profile_dense(pts, per_seg=16):
    """Hustá křivka průřezu přes řídicí body. Na ose (spodek a vrch) je tečna vodorovná (zrcadlení)."""
    P = np.asarray(pts, float)
    first = np.array([-P[1, 0], P[1, 1]])
    last = np.array([-P[-2, 0], P[-2, 1]])
    ext = np.vstack([first, P, last])
    segs = [_cr_segment(ext[i - 1], ext[i], ext[i + 1], ext[i + 2], per_seg) for i in range(1, len(ext) - 2)]
    out = np.vstack(segs + [P[-1:]])
    out[:, 0] = np.clip(out[:, 0], 0.0, ETA_MAX)
    out[:, 1] = np.clip(out[:, 1], 0.0, ZETA_MAX)
    return out


def _resample(poly, n):
    d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(poly, axis=0), axis=1))]
    if d[-1] < 1e-9:
        return np.repeat(poly[:1], n, axis=0)
    s = np.linspace(0, d[-1], n)
    return np.column_stack([np.interp(s, d, poly[:, 0]), np.interp(s, d, poly[:, 1])])


_PS_CACHE = {}


def profile_samples(pts, iw):
    """Průřez převzorkovaný na pevný počet bodů; bod napojení na půdorys má vždy index N_LOW-1."""
    key = (tuple(tuple(map(float, p)) for p in pts), int(iw))
    r = _PS_CACHE.get(key)
    if r is None:
        if len(_PS_CACHE) > 512:
            _PS_CACHE.clear()
        r = _PS_CACHE[key] = _profile_samples(pts, iw)
        r.setflags(write=False)
    return r


def _profile_samples(pts, iw):
    per = 16
    dense = profile_dense(pts, per)
    k = iw * per
    low = _resample(dense[: k + 1], N_LOW)
    high = _resample(dense[k:], N_HIGH)
    return np.vstack([low, high[1:]])


def make_profile(zw=0.12, n=3.0, tumble=0.15, flat=0.85):
    """Výchozí tvar průřezu (podobný superelipse) jako řídicí body."""
    pts = [[0.0, 0.0], [round(flat, 3), 0.0], [1.0, round(zw, 3)]]
    for q in (0.45, 0.78, 0.95):
        eta = (1 - q ** n) ** (1.0 / n) * (1 - tumble * q * q)
        pts.append([round(eta, 3), round(zw + (1 - zw) * q, 3)])
    pts.append([0.0, 1.0])
    return {"pts": pts, "iw": 2}


def default_design(plat):
    """Výchozí tvar odvozený z rozměrů platformy – základ pro etapy, které model ještě neupravil (i u starších
    projektů, proto se nemění). Nové modely dostanou navíc fresh_defaults v kořenovém uzlu."""
    xf, xr = plat.x_lim
    L = xr - xf
    zb = plat.z_bottom
    roof = plat.top_of_payload() + 12.0
    zt0 = plat.z_top
    top_u = [0.0, 0.05, 0.18, 0.38, 0.6, 0.82, 1.0]
    top_z = [zt0 + 14, zt0 + 0.45 * (roof - zt0), zt0 + 0.86 * (roof - zt0), roof, roof - 2, roof - 0.12 * (roof - zt0), roof - 0.3 * (roof - zt0)]
    w = plat.half_width
    stations = []
    for u in (0.04, 0.18, 0.34, 0.5, 0.66, 0.82, 0.96):
        st = make_profile(zw=0.1, n=2.4 + 3.0 * u, tumble=0.15)
        st["u"] = u
        stations.append(st)
    return {
        "side": {
            "top": [[round(xf + u * L, 1), round(z, 1)] for u, z in zip(top_u, top_z)],
            "bottom": [[round(xf, 1), round(zb + 8, 1)], [round(plat.x_min + 30, 1), round(zb, 1)],
                       [round(plat.x_max - 30, 1), round(zb, 1)], [round(xr, 1), round(zb + 6, 1)]],
        },
        "plan": {"pts": [[0.0, round(0.62 * w, 1)], [0.06, round(0.9 * w, 1)], [0.16, round(w, 1)],
                         [0.86, round(w, 1)], [1.0, round(0.94 * w, 1)]]},
        "sections": {"stations": stations, "smooth": 0.0},
        "arches": dict(DEFAULT_ARCHES),
        "layout": {"interier": [0.0, 0.0, 0.0], "heatbox": [0.0, 0.0, 0.0]},
        "channels": {"items": []},
    }


def fresh_defaults(plat):
    """Výchozí etapy nového modelu (zapíšou se do jeho kořenového uzlu): spodek přilepený k podvozku (celý na spodní
    ploše desky, průřezy končí na její hraně) a lem blatníku nad podběhy."""
    d = default_design(plat)
    zb = round(plat.z_bottom, 1)
    side = d["side"]
    for q in side["bottom"]:
        q[1] = zb
    side["glue_bottom"] = True
    side["glue_plate"] = [round(plat.x_min, 2), round(plat.x_max, 2), round(plat.z_bottom, 2), round(plat.z_top, 2)]
    return {"side": side, "arches": dict(DEFAULT_ARCHES, fender=5.0)}


def migrate_sections(sec):
    """Převod starého formátu průřezu (n, tumble) na volné body."""
    out = []
    for s in sec.get("stations", []):
        if "pts" in s:
            out.append(s)
        else:
            p = make_profile(zw=0.1, n=s.get("n", 3.0), tumble=s.get("tumble", 0.15))
            p["u"] = s["u"]
            out.append(p)
    res = {k: v for k, v in sec.items() if k != "stations"}
    res["stations"] = out
    return res


def fit_controls(prof):
    """Převod průběhu průřezu (PROFILE_N vzorků) na řídicí body – použito při úpravě sítě ve 3D."""
    low = [0, N_LOW // 3, 2 * N_LOW // 3, N_LOW - 1]
    high = [N_LOW - 1 + int(round(k * (N_HIGH - 1) / 6)) for k in range(1, 7)]
    idx = low + high
    pts = [[round(float(prof[k, 0]), 4), round(float(prof[k, 1]), 4)] for k in idx]
    pts[0] = [0.0, 0.0]
    pts[-1] = [0.0, 1.0]
    pts[3][0] = 1.0
    return {"pts": pts, "iw": 3}


def _smoothstep(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------- konce bočního obrysu (čelo, záď)
# Krajní body horní a spodní křivky jsou nezávislé: konec obrysu je úsečka mezi nimi (svislá i šikmá).
# Kratší křivka se k ní protáhne – v místech před (za) jejím krajním bodem je obrys tvořen úsečkou konce.
# Zaoblení konců = oblouky o poloměru r v rozích bočního obrysu (úsečka konce / křivka) a zaoblení
# v půdorysu (bok se u konce stáhne dovnitř o čtvrtkruh podle vodorovné vzdálenosti od úsečky konce).
ROUND_MIN = 0.1        # menší poloměr zaoblení se nebere


def _fillet(P, E, C, r):
    """Oblouk o poloměru r v rohu P mezi úsečkou P–E a křivkou C (C[0] = P, hustě od rohu dál).
    -> ("ok", oblouk od dotyku na úsečce k dotyku na křivce, vzdálenost dotyku od P po úsečce),
    ("rovny", ...) když roh není, ("nevejde", ...) když se oblouk nevejde (úsečka nebo okno křivky krátké)."""
    d = E - P
    Ld = float(np.hypot(d[0], d[1]))
    if Ld < 1e-6 or len(C) < 3:
        return "rovny", None, 0.0
    d = d / Ld
    t = np.gradient(C, axis=0)
    t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
    c0 = t[0]
    if abs(d[0] * c0[1] - d[1] * c0[0]) < 1e-4 and np.dot(d, c0) < 0:
        return "rovny", None, 0.0
    n = np.column_stack([-t[:, 1], t[:, 0]])
    n0 = n[0] if np.dot(n[0], d) > 0 else -n[0]
    n *= np.sign(n @ n0)[:, None]                  # normála křivky do vnitřku rohu (k úsečce)
    m = np.array([-d[1], d[0]])
    if np.dot(m, c0) < 0:                          # normála úsečky do vnitřku rohu (ke křivce)
        m = -m
    O = C + r * n                                  # kandidáti středu: r od křivky ...
    s = (O - P) @ m - r                            # ... a vzdálenost od úsečky − r
    k = np.nonzero(s >= 0)[0]
    if not len(k) or k[0] == 0:
        return "nevejde", None, 0.0
    k = int(k[0])
    f = -s[k - 1] / max(s[k] - s[k - 1], 1e-12)
    ctr = O[k - 1] + f * (O[k] - O[k - 1])
    Qc = C[k - 1] + f * (C[k] - C[k - 1])
    tl = float(np.dot(ctr - P, d))
    if tl <= 0 or tl > Ld:
        return "nevejde", None, 0.0
    Ql = P + tl * d
    a0 = np.arctan2(Ql[1] - ctr[1], Ql[0] - ctr[0])
    a1 = np.arctan2(Qc[1] - ctr[1], Qc[0] - ctr[0])
    da = (a1 - a0 + np.pi) % (2 * np.pi) - np.pi
    a = a0 + da * np.linspace(0.0, 1.0, max(8, int(abs(da) * r / 0.2) + 1))
    arc = ctr + r * np.column_stack([np.cos(a), np.sin(a)])
    arc[0], arc[-1] = Ql, Qc
    return "ok", arc, tl


def _front_end(top, bot, r, bot_room=np.inf):
    """Přední konec obrysu (konec vlevo). -> (horní kus, spodní kus, poloměr, x špičky); kus = body vzestupně v x
    (platí od špičky po poslední bod, dál je křivka), None = konec křivku nemění.
    bot_room: jak daleko od krajního spodního bodu smí sahat oblouk na spodní křivce (přilepený spodek ho nesmí
    zvednout nad deskou podvozku)."""
    T0, B0 = top[0], bot[0]
    tip = float(min(T0[0], B0[0]))
    if r < ROUND_MIN or np.hypot(*(T0 - B0)) < 1e-6:
        if abs(T0[0] - B0[0]) < 1e-9:
            return None, None, 0.0, tip
        if B0[0] < T0[0]:
            return np.array([B0, T0]), None, 0.0, tip
        return None, np.array([T0, B0]), 0.0, tip

    def samples(pts, x0):
        w = min(0.45 * (pts[-1, 0] - x0), max(12.0 * r, 30.0))
        xs = x0 + np.linspace(0.0, max(w, 1.0), 700)
        return np.column_stack([xs, hermite(pts[:, 0], pts[:, 1], xs)])

    Ct, Cb = samples(top, T0[0]), samples(bot, B0[0])
    L = float(np.hypot(*(T0 - B0)))
    flat = ("rovny", None, 0.0)
    rt, rb = r, min(r, max(bot_room, 0.0))
    for _ in range(30):
        ft = _fillet(T0, B0, Ct, rt) if rt >= ROUND_MIN else flat
        fb = _fillet(B0, T0, Cb, rb) if rb >= ROUND_MIN else flat
        if fb[0] == "ok" and fb[1][-1, 0] - B0[0] > bot_room + 1e-6:
            rb *= 0.8                                   # oblouk by zvedl přilepený spodek nad deskou
            continue
        bad_t, bad_b = ft[0] == "nevejde", fb[0] == "nevejde"
        if not bad_t and not bad_b and ft[2] + fb[2] <= 0.98 * L:
            break
        if bad_t or not bad_b:
            rt *= 0.8
        if bad_b or not bad_t:
            rb *= 0.8
    else:
        ft = fb = flat
        rt = rb = 0.0
    rr = max(rt, rb)
    chain = np.vstack([fb[1][::-1] if fb[0] == "ok" else B0[None], ft[1] if ft[0] == "ok" else T0[None]])
    xs = chain[:, 0]
    at = np.nonzero(xs <= xs.min() + 1e-9)[0]
    lower, upper = chain[: at[0] + 1][::-1].copy(), chain[at[-1]:].copy()
    for piece in (lower, upper):
        piece[:, 0] = np.maximum.accumulate(piece[:, 0])
    return (upper if len(upper) > 1 else None, lower if len(lower) > 1 else None, rr, float(xs.min()))


DEFAULT_ARCHES = {"enabled": True, "gap": 2.0, "extra": 3.0, "lip": 5.0, "fender": 0.0}
FENDER_BLEND = 8.0     # přechod lemu blatníku do tvaru podle průřezů [mm]


class Design:
    """Vyhodnocený stav návrhu (výsledek průchodu historií)."""

    GRID_N = 321   # vzorky po délce pro interpolaci a zjemnění průřezů

    def __init__(self, data):
        self.data = data
        self.top = np.array(data["side"]["top"], float)
        self.bottom = np.array(data["side"]["bottom"], float)
        self._bot_knots = self._glued_knots(data["side"], self.bottom)
        self.plan = np.array(data["plan"]["pts"], float)
        self.round_front = float(data["side"].get("round_front", 0.0))
        self.round_rear = float(data["side"].get("round_rear", 0.0))
        self._build_ends()
        sec = migrate_sections(data["sections"])
        st = sorted(sec["stations"], key=lambda s: s["u"])
        self.stations = st
        self.smooth = float(data["sections"].get("smooth", 0.0))
        self.st_u = np.array([s["u"] for s in st], float)
        self.st_blend = np.array([float(s.get("blend", 0.0)) for s in st], float)
        self.st_prof = np.array([profile_samples(s["pts"], s["iw"]) for s in st]) if st else np.zeros((0, PROFILE_N, 2))
        lay = data.get("layout") or {}
        self.layout = {k: np.array(lay.get(k, [0, 0, 0]), float) for k in ("interier", "heatbox")}
        self.hb_rot = np.array(lay.get("heatbox_rot", [0, 0, 0]), float)
        arch = dict(DEFAULT_ARCHES)
        arch.update(data.get("arches") or {})
        self.arches = arch
        self.wheels = (data.get("_platform") or {}).get("wheels", [])
        self.channel_data = data.get("channels") or {"items": []}
        self._channels = None
        self._grid = None

    def surface_point_normal(self, P):
        """Nejbližší bod povrchu karoserie v řezu x bodu P a vnější normála v něm."""
        x = float(np.clip(P[0], self.xf + 1.5, self.xr - 1.5))
        cache = self.__dict__.setdefault("_sp_cache", {})
        kx = round(x * 2.0) / 2.0             # NACA hrdlo se ptá víckrát skoro na stejné x – řez stačí jednou
        if kx not in cache:
            if len(cache) > 64:
                cache.clear()
            cache[kx] = self.body_grid([kx - 1.0, kx, kx + 1.0])
        G = cache[kx]
        ring = G[1]
        k = int(np.argmin(np.hypot(ring[:, 1] - P[1], ring[:, 2] - P[2])))
        R = len(ring)
        t1 = ring[(k + 1) % R] - ring[(k - 1) % R]
        t2 = G[2][k] - G[0][k]
        n = np.cross(t2, t1)
        if np.linalg.norm(n) < 1e-9:
            n = np.array([0.0, 0.0, 1.0])
        n /= np.linalg.norm(n)
        if np.dot(n, ring[k] - ring.mean(axis=0)) < 0:
            n = -n
        return ring[k].copy(), n

    # --- rozmístění dílů
    def part_pose(self, cat):
        """Poloha dílu v návrhu (pose.Pose): interiér jen posun, heatbox posun + otočení kolem svého středu."""
        from .pose import Pose
        off = self.layout.get(cat, np.zeros(3))
        if cat != "heatbox":
            return Pose(off)
        box = (self.data.get("_platform") or {}).get("hb_box")
        pivot = (np.asarray(box[0], float) + np.asarray(box[1], float)) / 2 if box is not None else np.zeros(3)
        return Pose(off, self.hb_rot, pivot)

    # --- kanály
    @property
    def channels(self):
        """Vyhodnocené kanály (seznam channels.Channel, u vadného kanálu None)."""
        if self._channels is None:
            from .channels import build_channels
            pl = self.data.get("_platform") or {}
            body_sig = self.body_key()
            self._channels = build_channels(self.channel_data, pl.get("ports", []), self.part_pose("heatbox"),
                                            pl.get("hb_box"), surface=self.surface_point_normal, body_sig=body_sig)
        return self._channels

    # --- konce obrysu (čelo, záď) ---
    @staticmethod
    def _glued_knots(side, B):
        """Uzly spodní křivky. Přilepený spodek (side["glue_bottom"], deska side["glue_plate"] = [x od, x do, z]):
        nad deskou leží body na spodní ploše podvozku, v přesahu za deskou smí být výš; když je tam bod, přidá se uzel
        na hraně desky – křivka nad deskou zůstane rovná a za hranou plynule (vodorovně) naváže."""
        plate = side.get("glue_plate")
        if not side.get("glue_bottom") or not plate or len(B) < 2:
            return B
        x0, x1, zb = map(float, plate[:3])
        K = B.copy()
        over = (K[:, 0] < x0 - 1e-6) | (K[:, 0] > x1 + 1e-6)
        K[:, 1] = np.where(over, np.maximum(K[:, 1], zb), zb)
        extra = [[xe, zb] for xe, outside in ((x0, K[:, 0] < x0 - 0.05), (x1, K[:, 0] > x1 + 0.05))
                 if outside.any() and not (np.abs(K[:, 0] - xe) < 0.05).any()]
        if extra:
            K = np.vstack([K, extra])
            K = K[np.argsort(K[:, 0], kind="stable")]
        return K

    def _build_ends(self):
        """Kusy horní a spodní křivky u konců (úsečka konce, oblouky zaoblení) a skutečný začátek a konec karoserie."""
        T, B = self.top, self._bot_knots
        plate = self.data["side"].get("glue_plate")
        room_f = room_r = np.inf
        if plate and self.data["side"].get("glue_bottom"):
            room_f, room_r = max(plate[0] - B[0, 0], 0.0), max(B[-1, 0] - plate[1], 0.0)
        fu, fl, self.round_front_eff, tip_f = _front_end(T, B, self.round_front, room_f)
        M = np.array([-1.0, 1.0])
        ru, rl, self.round_rear_eff, tip_r = _front_end(T[::-1] * M, B[::-1] * M, self.round_rear, room_r)
        back = (lambda p: None if p is None else p[::-1] * M)
        self._pieces = {"top": (fu, back(ru)), "bottom": (fl, back(rl))}
        self._xf, self._xr = tip_f, -tip_r
        # rozsah parametru u (půdorys, průřezy): krajní řídicí body, nezávisle na zaoblení
        self._u0 = float(min(T[0, 0], B[0, 0]))
        self._u1 = float(max(T[-1, 0], B[-1, 0]))

    def _end_line_x(self, Z, rear):
        """x úsečky konce (čela / zádě) ve výškách Z – pro zaoblení v půdorysu."""
        P, Q = (self.top[-1], self._bot_knots[-1]) if rear else (self.top[0], self._bot_knots[0])
        if abs(P[1] - Q[1]) < 1e-6:
            return np.full(np.shape(Z), max(P[0], Q[0]) if rear else min(P[0], Q[0]))
        lo, hi = (Q, P) if Q[1] < P[1] else (P, Q)
        return np.interp(Z, [lo[1], hi[1]], [lo[0], hi[0]])

    def end_zones(self):
        """[(x od, x do)] úseků u čela a zádě, kde obrys tvoří úsečka konce nebo zaoblení (zhuštění sítě)."""
        out = []
        for k, (rear, r) in enumerate(((False, self.round_front), (True, self.round_rear))):
            r = r if r >= ROUND_MIN else 0.0
            ends = [p[0 if rear else -1, 0] for p in (self._pieces["top"][k], self._pieces["bottom"][k]) if p is not None]
            if rear:
                a = min(ends + [min(self.top[-1, 0], self.bottom[-1, 0]) - r])
                if self._xr - a > 0.05:
                    out.append((a, self._xr))
            else:
                b = max(ends + [max(self.top[0, 0], self.bottom[0, 0]) + r])
                if b - self._xf > 0.05:
                    out.append((self._xf, b))
        return out

    # --- rozměry ---
    @property
    def xf(self):
        """Skutečný začátek karoserie (špička čela)."""
        return self._xf

    @property
    def xr(self):
        """Skutečný konec karoserie (špička zádě)."""
        return self._xr

    def u_of(self, x):
        return (np.asarray(x, float) - self._u0) / max(self._u1 - self._u0, 1e-6)

    def x_of(self, u):
        return self._u0 + np.asarray(u, float) * (self._u1 - self._u0)

    def _curve(self, which, x):
        pts = self.top if which == "top" else self._bot_knots
        x = np.asarray(x, float)
        z = hermite(pts[:, 0], pts[:, 1], x)
        f, r = self._pieces[which]
        if f is not None:
            z = np.where(x < f[-1, 0], np.interp(x, f[:, 0], f[:, 1]), z)
        if r is not None:
            z = np.where(x > r[0, 0], np.interp(x, r[:, 0], r[:, 1]), z)
        return z

    def ztop(self, x):
        """Horní obrys v ose (i s úsečkou konce a zaoblením)."""
        return self._curve("top", x)

    def zbot(self, x):
        """Spodní obrys v ose (i s úsečkou konce a zaoblením)."""
        return self._curve("bottom", x)

    def ztop_ctrl(self, x):
        """Horní křivka jen z řídicích bodů (bez konců a zaoblení) – pro kontrolu obrysu."""
        return hermite(self.top[:, 0], self.top[:, 1], x)

    def zbot_ctrl(self, x):
        return hermite(self._bot_knots[:, 0], self._bot_knots[:, 1], x)

    def bhalf(self, x):
        return np.maximum(hermite(self.plan[:, 0], self.plan[:, 1], self.u_of(x)), 0.5)

    def station_x(self, i):
        return float(self.x_of(self.st_u[i]))

    # --- průřezy po délce: plynulá interpolace + zjemnění ---
    def _profile_grid(self):
        if self._grid is not None:
            return self._grid
        ug = np.linspace(0, 1, self.GRID_N)
        S = len(self.st_u)
        if S == 0:
            base = profile_samples(make_profile()["pts"], 2)
            P = np.repeat(base[None], len(ug), axis=0)
        elif S == 1:
            P = np.repeat(self.st_prof[:1], len(ug), axis=0)
        else:
            uc = np.clip(ug, self.st_u[0], self.st_u[-1])
            out = hermite_cols(self.st_u, self.st_prof.reshape(S, -1), uc)
            P = out.reshape(len(ug), PROFILE_N, 2)
            P = self._smooth_grid(ug, P)
        P[:, :, 0] = np.clip(P[:, :, 0], 0, ETA_MAX)
        P[:, :, 1] = np.clip(P[:, :, 1], 0, ZETA_MAX)
        P[:, 0] = (0.0, 0.0)
        P[:, -1] = (0.0, 1.0)
        P[:, N_LOW - 1, 0] = 1.0
        self._grid = (ug, P)
        return self._grid

    def _smooth_grid(self, ug, P):
        """Zjemnění po délce: celkové (smooth) a pro jednotlivé přechody mezi průřezy (blend)."""
        sig = np.full(len(ug), 0.06 * self.smooth)
        for i in range(len(self.st_u) - 1):
            b = self.st_blend[i]
            if b <= 0:
                continue
            u0, u1 = self.st_u[i], self.st_u[i + 1]
            gap = u1 - u0
            inside = (ug >= u0) & (ug <= u1)
            bump = np.sin(np.pi * np.clip((ug - u0) / max(gap, 1e-9), 0, 1))
            sig = np.where(inside, np.maximum(sig, 0.35 * gap * b * bump), sig)
        if sig.max() < 1e-4:
            return P
        D = ug[None, :] - ug[:, None]
        s = np.maximum(sig, 1e-6)[:, None]
        W = np.exp(-0.5 * (D / s) ** 2)
        W[sig < 1e-4] = 0.0
        W[np.arange(len(ug)), np.arange(len(ug))] += (sig < 1e-4).astype(float)
        W /= W.sum(axis=1, keepdims=True)
        flat = P.reshape(len(ug), -1)
        return (W @ flat).reshape(P.shape)

    def profiles(self, xs):
        """Normované průřezy (len(xs), PROFILE_N, 2) v místech xs (u přilepeného spodku se spodním rohem na hraně
        podvozku)."""
        xs = np.atleast_1d(np.asarray(xs, float))
        ug, P = self._profile_grid()
        u = np.clip(self.u_of(xs), 0, 1)
        f = u * (len(ug) - 1)
        i0 = np.clip(np.floor(f).astype(int), 0, len(ug) - 2)
        t = (f - i0)[:, None, None]
        return self._plate_corner(xs, P[i0] * (1 - t) + P[i0 + 1] * t)

    def _plate_corner(self, xs, P):
        """Přilepený spodek: průřez končí na hraně podvozku. Spodek je rovný až k boku (plná šířka z půdorysu) a bok
        jde svisle nahoru k bodu napojení na půdorys – nad deskou aspoň k její horní ploše, takže bok karoserie lícuje
        s bokem desky. Tvar průřezu nad bodem napojení se nemění."""
        side = self.data["side"]
        plate = side.get("glue_plate")
        if not side.get("glue_bottom") or not plate or len(plate) < 4:
            return P
        xs = np.atleast_1d(np.asarray(xs, float))
        zb = self.zbot(xs)
        h = np.maximum(self.ztop(xs) - zb, 0.2)
        over = (xs >= plate[0] - 1e-6) & (xs <= plate[1] + 1e-6)
        zj = np.where(over, np.clip((plate[3] - zb) / h, 0.0, 0.9), 0.0)
        P = np.array(P, float, copy=True)
        j = N_LOW - 1
        zw = P[:, j, 1].copy()
        k1 = (3 * j) // 4                                  # vzorky po spodku, zbytek po svislém boku
        P[:, : k1 + 1, 0] = np.linspace(0.0, 1.0, k1 + 1)
        P[:, : k1 + 1, 1] = 0.0
        P[:, k1: j + 1, 0] = 1.0
        P[:, k1: j + 1, 1] = np.linspace(0.0, 1.0, j - k1 + 1)[None, :] * zw[:, None]
        zv = np.maximum(zw, zj)                            # bod napojení pod horní plochou desky: bok svisle až k ní
        hi = P[:, j:]
        hi[..., 0] = np.where(hi[..., 1] < zv[:, None], 1.0, hi[..., 0])
        return P

    def _fender(self, xs, P, zb, h):
        """Lem blatníku (arches["fender"] mm): v pásu kolem oblouku podběhu (do poloměru R_vnější + lem) zůstane
        karoserie v plné šířce z půdorysu, dál plynule přejde do tvaru podle průřezů – kolo je shora zakryté.
        Mění jen část průřezu nad bodem napojení na půdorys (šířku, ne výšku)."""
        T = float(self.arches.get("fender", 0.0) or 0.0)
        arches = self.arch_params()
        if T <= 0 or not arches:
            return P
        P = np.array(P, float, copy=True)
        j = N_LOW - 1
        E = P[:, j:, 0]
        Z = zb[:, None] + P[:, j:, 1] * h[:, None]
        X = np.asarray(xs, float)[:, None]
        w = np.zeros_like(E)
        for cx, cz, rin, rout, yt in arches:
            t = np.clip((np.hypot(X - cx, Z - cz) - (rout + T)) / FENDER_BLEND, 0.0, 1.0)
            w = np.maximum(w, 1.0 - t * t * (3 - 2 * t))
        P[:, j:, 0] = E + (1.0 - E) * w
        return P

    def to_world(self, x, prof):
        """Normovaný průřez -> (y, z) pravé poloviny v místě x."""
        b, zb, zt = float(self.bhalf(x)), float(self.zbot(x)), float(self.ztop(x))
        return np.column_stack([prof[:, 0] * b, zb + prof[:, 1] * max(zt - zb, 0.2)])

    @staticmethod
    def ring(half):
        """Celý uzavřený průřez z pravé poloviny (spodek v ose -> vrch v ose)."""
        left = half[-2:0:-1] * np.array([-1.0, 1.0])
        return np.vstack([half, left])

    def section_at(self, x):
        return self.ring(self.to_world(x, self.profiles([x])[0]))

    def actual_half(self, x):
        """Skutečný tvar karoserie v místě x (po interpolaci a zjemnění)."""
        return self.to_world(x, self.profiles([x])[0])

    def station_half(self, i):
        x = self.station_x(i)
        prof = profile_samples(self.stations[i]["pts"], self.stations[i]["iw"])
        return self.to_world(x, self._plate_corner([x], prof[None])[0])

    @property
    def plate_corner(self):
        """Průřezy končí na hraně podvozku (přilepený spodek) – body pod bodem napojení na půdorys tvar nemění."""
        side = self.data["side"]
        return bool(side.get("glue_bottom")) and len(side.get("glue_plate") or []) >= 4

    def station_controls(self, i):
        x = self.station_x(i)
        return self.to_world(x, np.asarray(self.stations[i]["pts"], float))

    # --- podběhy kol ---
    def arch_params(self):
        """[(cx, cz, R_vnitřní, R_vnější, y_cíl)] pro každé kolo, pokud jsou podběhy zapnuté."""
        a = self.arches
        if not a.get("enabled", True):
            return []
        out = []
        for w in self.wheels:
            cx, cz, r, y_in = w
            rin = r + a["gap"] + a["extra"]
            out.append((cx, cz, rin, rin + max(a["lip"], 0.1), y_in - a["gap"]))
        return out

    def apply_arches(self, P, band=False):
        """P (..., 3) body karoserie -> body s vtlačenými podběhy kol (+ maska přechodového pásu)."""
        arches = self.arch_params()
        if not arches:
            return (P, np.zeros(P.shape[:-1], bool)) if band else P
        P = P.copy()
        y = P[..., 1]
        ay = np.abs(y)
        mask_band = np.zeros(P.shape[:-1], bool)
        for cx, cz, rin, rout, yt in arches:
            dist = np.hypot(P[..., 0] - cx, P[..., 2] - cz)
            t = (dist - rin) / max(rout - rin, 1e-6)
            tc = np.clip(t, 0, 1)                      # hladký začátek i konec, k plné šířce stoupá rychle
            s = 1 - (1 - tc) ** 4 * (1 + 4 * tc)
            s = np.where(t <= 0, 0.0, np.where(t >= 1, 1.0, s))
            mask = ay > yt
            ay = np.where(mask, yt + (ay - yt) * s, ay)
            mask_band |= mask & (dist > rin - 3) & (dist < rout + 3)
        P[..., 1] = np.sign(y) * ay
        return (P, mask_band) if band else P

    @staticmethod
    def _smooth_band(G, band, iters=10):
        """Vyhlazení hrany podběhu: Laplace na mřížce jen v pásu přechodu (odstraní schodky)."""
        if not band.any():
            return G
        Y = G[..., 1].copy()
        w = band.astype(float) * 0.5
        for _ in range(iters):
            nb = (np.roll(Y, 1, axis=1) + np.roll(Y, -1, axis=1))
            nx = np.vstack([Y[:1], Y[:-1]]) + np.vstack([Y[1:], Y[-1:]])
            avg = (nb + nx) / 4.0
            Y = Y + w * (avg - Y)
        G = G.copy()
        G[..., 1] = Y
        return G

    # --- 3D síť karoserie ---
    def mesh_xs(self, nx=170, coarse=False):
        if coarse:
            nx = 80
        s = np.linspace(0, 1, nx)
        xs = self.xf + (self.xr - self.xf) * (1 - np.cos(np.pi * s)) / 2
        extra = [self.station_x(i) for i in range(len(self.st_u))]
        k = 1 - np.cos(np.linspace(0, np.pi / 2, 14 if coarse else 28))       # hustě u špičky
        for a, b_ in self.end_zones():
            extra.extend(a + (b_ - a) * k if a <= self.xf + 1e-6 else b_ - (b_ - a) * k)
        for cx, cz, rin, rout, yt in self.arch_params():
            extra.extend(np.linspace(cx - rout - 3, cx + rout + 3, 30 if coarse else 110))
            if not coarse:              # svislé části obruby: hustší řezy (hrana podběhu bez zubů)
                for a, b_ in ((cx - rout - 0.5, cx - rin + 0.5), (cx + rin - 0.5, cx + rout + 0.5)):
                    extra.extend(np.linspace(a, b_, 24))
        xs = np.sort(np.concatenate([xs, np.clip(extra, self.xf, self.xr)]))
        keep = np.r_[True, np.diff(xs) > 0.12]
        keep[-1] = True
        xs = xs[keep]
        if len(xs) > 2 and xs[-1] - xs[-2] <= 0.12:
            xs = np.delete(xs, -2)
        return xs

    def body_grid(self, xs=None, coarse=False, arches=True):
        """Body karoserie jako mřížka (len(xs), R, 3) – prstence průřezů po délce (arches=False: bez podběhů)."""
        xs = self.mesh_xs(coarse=coarse) if xs is None else np.asarray(xs, float)
        zt, zb, b = self.ztop(xs), self.zbot(xs), self.bhalf(xs)
        h = np.maximum(zt - zb, 0.2)
        prof = self._fender(xs, self.profiles(xs), zb, h)
        if coarse:
            keep = np.unique(np.r_[np.arange(0, PROFILE_N, 2), N_LOW - 1, PROFILE_N - 1])
            prof = prof[:, keep]
        prof = self._refine_arch_band(xs, prof, zb, h, b, 2 if coarse else 3)
        half_y = prof[:, :, 0] * b[:, None]
        half_z = zb[:, None] + prof[:, :, 1] * h[:, None]
        left_y = -half_y[:, -2:0:-1]
        left_z = half_z[:, -2:0:-1]
        Y = np.hstack([half_y, left_y])
        Z = np.hstack([half_z, left_z])
        X = np.repeat(xs[:, None], Y.shape[1], axis=1)
        # zaoblení konců v půdorysu: bok se u čela / zádě stáhne dovnitř o δ (čtvrtkruh o poloměru r podle vodorovné
        # vzdálenosti od úsečky konce); zaoblení v boku dělají oblouky v obrysu (ztop / zbot)
        Y = self._plan_round(X, Y, Z)
        G = np.stack([X, Y, Z], axis=-1)
        if not arches:
            return G
        # podběhy: přesný přechod (síť je v pásu oblouku zhuštěná, vyhlazování by hranu zubilo)
        G = self.apply_arches(G)
        # vyhlazení nesmí vrátit body do 2mm obálky kola: tvrdé omezení uvnitř r + mezera
        for cx, cz, rin, rout, yt in self.arch_params():
            rh = rin - max(float(self.arches.get("extra", 0.0)), 0.0) + 0.05
            m = np.hypot(G[..., 0] - cx, G[..., 2] - cz) < rh
            ay = np.abs(G[..., 1])
            G[..., 1] = np.where(m & (ay > yt), np.sign(G[..., 1]) * yt, G[..., 1])
        return G

    def _refine_arch_band(self, xs, prof, zb, h, b, k):
        """Zhuštění průřezu (po obvodu) v pásu podběhů – hrana podběhu bez schodů.
        Horní oblouk (téměř vodorovná hrana) k×, zbytek výšky podběhu 2×."""
        arches = self.arch_params()
        if not arches or k <= 1:
            return prof
        hz = zb[:, None] + prof[:, :, 1] * h[:, None]
        hy = prof[:, :, 0] * b[:, None]
        fac = np.ones(prof.shape[1], int)
        for cx, cz, rin, rout, yt in arches:
            xm = np.abs(xs - cx) < rout + 3
            if not xm.any():
                continue
            side = hy[xm] > yt - 1
            whole = (side & (hz[xm] > cz - rout - 2) & (hz[xm] < cz + rout + 2)).any(axis=0)
            top = (side & (hz[xm] > cz + 0.6 * rin) & (hz[xm] < cz + rout + 2)).any(axis=0)
            fac = np.maximum(fac, np.where(top, k, np.where(whole, min(k, 2), 1)))
        if fac.max() == 1:
            return prof
        # dělení intervalu i..i+1 podle většího z faktorů krajních bodů
        seg = np.maximum(fac[:-1], fac[1:])
        pos = np.concatenate([np.linspace(i, i + 1, n, endpoint=False) for i, n in enumerate(seg)]
                             + [[prof.shape[1] - 1]])
        j = np.clip(np.floor(pos).astype(int), 0, prof.shape[1] - 2)
        f = (pos - j)[None, :, None]
        return prof[:, j] * (1 - f) + prof[:, j + 1] * f

    def _plan_round(self, X, Y, Z):
        """Zaoblení konců v půdorysu: prstence (nx, R) zúžené u konce o δ (čtvrtkruh o poloměru r) podle vodorovné
        vzdálenosti bodu od úsečky konce ve své výšce (u svislého konce = vzdálenost od čela)."""
        delta = np.zeros_like(Y)
        for r, rear in ((self.round_front, False), (self.round_rear, True)):
            if r < ROUND_MIN:
                continue
            xe = self._end_line_x(Z, rear)
            dist = (xe - X) if rear else (X - xe)
            t = np.clip(dist / r, 0, 1)
            delta = np.maximum(delta, r * (1 - np.sqrt(np.clip(1 - (1 - t) ** 2, 0, 1))))
        if delta.max() < 1e-6:
            return Y
        hw = np.maximum(np.abs(Y).max(axis=1), 1e-6)[:, None]
        return Y * np.clip((hw - delta) / hw, 0.04, 1.0)

    def body_mesh(self, xs=None, coarse=False):
        G = self.body_grid(xs, coarse=coarse)
        nx, R, _ = G.shape
        pts = G.reshape(-1, 3)
        idx = np.arange(R)
        nxt = (idx + 1) % R
        faces = []
        for i in range(nx - 1):
            a, c = i * R, (i + 1) * R
            faces.append(np.column_stack([np.full(R, 4), a + idx, a + nxt, c + nxt, c + idx]).ravel())
        # čelo a záď: vlastní body (rovná plocha se stíní rovnoměrně) ze soustředných zmenšených prstenců –
        # krátké trojúhelníky místo dlouhého vějíře ze středu (řez kanálem přes ně vede hladce)
        extra = []
        levels = np.linspace(1.0, 0.0, 13)[:-1]
        for i in (0, nx - 1):
            base = len(pts) + sum(len(e) for e in extra)
            c = G[i].mean(axis=0, keepdims=True)
            rings = [G[i]] + [c + (G[i] - c) * f for f in levels[1:]]     # vnější prstenec přesně = bok
            cap = np.vstack(rings + [c])
            extra.append(cap)
            fl = []
            for k in range(len(levels) - 1):
                a, b_ = base + k * R, base + (k + 1) * R
                fl.append(np.column_stack([np.full(R, 4), a + nxt, a + idx, b_ + idx, b_ + nxt]).ravel())
            last = base + (len(levels) - 1) * R
            ctr = base + len(levels) * R
            fan = np.column_stack([np.full(R, 3), last + nxt, last + idx, np.full(R, ctr)]).ravel()
            if i == nx - 1:                       # záď: opačná orientace
                fl = [q.reshape(-1, 5)[:, [0, 4, 3, 2, 1]].ravel() for q in fl]
                fan = fan.reshape(-1, 4)[:, [0, 2, 1, 3]].ravel()
            faces.extend(fl + [fan])
        pts = np.vstack([pts] + extra)
        return pts, np.concatenate(faces)

    def outline_xs(self, n):
        """x pro kreslení obrysu: rovnoměrně, v řídicích bodech (i strmý úsek mezi blízkými body u konce) a v bodech
        úseček konců a oblouků zaoblení."""
        xs = [np.linspace(self.xf, self.xr, n), self.top[:, 0], self._bot_knots[:, 0]]
        for pair in self._pieces.values():
            xs.extend(p[:, 0] for p in pair if p is not None)
        return np.unique(np.clip(np.concatenate(xs), self.xf, self.xr))

    def side_samples(self, n=240):
        """Boční obrys (x, horní, spodní)."""
        xs = self.outline_xs(n)
        return xs, self.ztop(xs), self.zbot(xs)

    def arch_track(self, n=56):
        """Výška boku karoserie v místě kol (i s lemem blatníku, bez vtlačení podběhu):
        [(xs, z_in, z_out, (cx, cz, rin, rout, yt))]; z_in = nejvyšší bod vně vnitřního boku pneumatiky − mezera
        (|y| > y_cíl), z_out = nejvyšší bod v plné šířce z půdorysu (nad vnějším bokem kola), NaN = bok tam nesahá.
        Boční obrys je v ose auta; průřez bývá u kraje nižší, takže nad kolem zůstane materiál jen pod z_in a shora
        je kolo zakryté jen pod z_out."""
        cache = self.__dict__.setdefault("_track", {})
        if n not in cache:
            out = []
            for a in self.arch_params():
                cx, cz, rin, rout, yt = a
                xs = np.linspace(max(cx - rout - 6, self.xf), min(cx + rout + 6, self.xr), n)
                if len(xs) < 2 or xs[-1] <= xs[0]:
                    continue
                G = self.body_grid(xs, arches=False)
                ay = np.abs(G[..., 1])
                zin = np.where(ay > yt + 0.3, G[..., 2], -np.inf).max(axis=1)
                zout = np.where(ay > self.bhalf(xs)[:, None] - 1.0, G[..., 2], -np.inf).max(axis=1)
                nan = (lambda z: np.where(np.isfinite(z), z, np.nan))
                out.append((xs, nan(zin), nan(zout), a))
            cache[n] = out
        return cache[n]

    def body_key(self):
        """Podpis tvaru karoserie (obrys, půdorys, průřezy, podběhy, kola) – pro paměť odvozených tvarů."""
        k = self.__dict__.get("_body_key")
        if k is None:
            import json
            k = self._body_key = json.dumps([self.data.get(q) for q in ("side", "plan", "sections", "arches")]
                                            + [(self.data.get("_platform") or {}).get("wheels")],
                                            sort_keys=True, default=str)
        return k

    def silhouette_top(self, n=200):
        """Skutečná nejvyšší výška karoserie po délce (může být nad obrysem, pokud průřez jde nad osu).
        Pamatuje se podle tvaru karoserie – úpravy kanálů ji nemění."""
        key = (self.body_key(), n)
        if key not in _SIL:
            xs = self.outline_xs(n)
            prof = self.profiles(xs)
            zt, zb = self.ztop(xs), self.zbot(xs)
            zmax = zb + prof[:, :, 1].max(axis=1) * np.maximum(zt - zb, 0.2)
            if len(_SIL) > 16:
                _SIL.clear()
            _SIL[key] = (xs, zmax)
        return _SIL[key]


_SIL = {}


def deep(d):
    return copy.deepcopy(d)
