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


def hermite_cols(xk, Y, xq, tight=None):
    """Catmull-Rom (nemonotónní) interpolace více sloupců najednou: Y (n, k) -> (len(xq), k). tight = váhy 0–1 bodů,
    kolem kterých křivka nesmí překmitnout (1 = tečna PCHIP)."""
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
        if tight is not None and np.any(tight[1:-1]):
            w1, w2 = 2 * h1 + h0, h1 + 2 * h0
            with np.errstate(divide="ignore", invalid="ignore"):
                hm = (w1 + w2) / (w1 / sec[:-1] + w2 / sec[1:])
            w = np.asarray(tight, float)[1:-1, None]
            m[1:-1] = m[1:-1] * (1 - w) + np.where(sec[:-1] * sec[1:] > 0, hm, 0.0) * w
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
# Křivka jde body plynule. Nepovinné položky průřezu z ní dělají hrany (chybí nebo nesedí počet = vše plynulé):
#   "sharp"[j] = 1  ostrá hrana v bodě j, křivky k sousedním bodům zůstanou
#   "line"[j]  = 1  ostré spojení bodů j a j+1: rovná úsečka s rohy na obou koncích
# Průřezy s u = 0 a u = 1 jsou koncové (příď, záď): dávají tvar čela a zádě (end_sections).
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
PER_SEG = 16                    # bodů husté křivky na úsek mezi řídicími body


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
    dense = profile_dense(pts, PER_SEG)
    k = iw * PER_SEG
    low = _resample(dense[: k + 1], N_LOW)
    high = _resample(dense[k:], N_HIGH)
    return np.vstack([low, high[1:]])


# ---------------------------------------------------------------- ostré hrany a ostrá spojení
def section_flags(st):
    """(ostrá hrana v bodě, ostré spojení bodu s dalším) průřezu st – pole bool podle počtu bodů."""
    n = len(st["pts"])
    a, b = st.get("sharp") or [], st.get("line") or []
    return (np.array(a, bool) if len(a) == n else np.zeros(n, bool),
            np.array(b, bool) if len(b) == n - 1 else np.zeros(max(n - 1, 0), bool))


def section_corners(st):
    """Body průřezu, ve kterých je roh: ostrá hrana nebo konec ostrého spojení."""
    sharp, line = section_flags(st)
    c = sharp.copy()
    c[:-1] |= line
    c[1:] |= line
    return c


def store_flags(st, sharp, line):
    """Zapíše ostré hrany a spojení do průřezu (bez nich položky zmizí – data jako dřív)."""
    for key, v in (("sharp", sharp), ("line", line)):
        v = [int(bool(q)) for q in v]
        if any(v):
            st[key] = v
        else:
            st.pop(key, None)


def insert_point(st, j, p):
    """Vloží do průřezu bod p na místo j (mezi body j−1 a j). Rozdělené ostré spojení zůstane rovné z obou stran."""
    sharp, line = (list(v) for v in section_flags(st))
    st["pts"].insert(j, [round(float(p[0]), 4), round(float(p[1]), 4)])
    sharp.insert(j, False)
    line.insert(j, line[j - 1])
    store_flags(st, sharp, line)
    if j <= st["iw"]:
        st["iw"] += 1


def remove_point(st, j):
    """Odebere z průřezu bod j. Sousední body zůstanou ostře spojené, jen když byla ostrá obě spojení."""
    sharp, line = (list(v) for v in section_flags(st))
    st["pts"].pop(j)
    sharp.pop(j)
    line[j - 1] = line[j - 1] and line[j]
    line.pop(j)
    store_flags(st, sharp, line)
    if j < st["iw"]:
        st["iw"] -= 1


def _corner_dense(pts, corner, line):
    """Hustá křivka průřezu s rohy. Plynulé body mají stejnou tečnu jako profile_dense, v rohu se úsek narovná
    (přirozený konec křivky) a mezi dvěma rohy je úsečka."""
    P = np.asarray(pts, float)
    E = np.vstack([[-P[1, 0], P[1, 1]], P, [-P[-2, 0], P[-2, 1]]])      # zrcadlení v ose: vodorovná tečna
    D = np.diff(E, axis=0)
    h = np.sqrt(np.maximum(np.linalg.norm(D, axis=1), 1e-6))
    s = D / h[:, None]
    V = s[:-1] - (E[2:] - E[:-2]) / (h[:-1] + h[1:])[:, None] + s[1:]
    t = np.linspace(0.0, 1.0, PER_SEG, endpoint=False)[:, None]
    t2, t3 = t * t, t * t * t
    out = []
    for j in range(len(P) - 1):
        p0, p1, sec, hj = P[j], P[j + 1], s[j + 1], h[j + 1]
        if line[j] or (corner[j] and corner[j + 1]):
            out.append(p0 + t * (p1 - p0))
            continue
        va, vb = V[j], V[j + 1]
        if corner[j]:
            va = 1.5 * sec - 0.5 * vb
        elif corner[j + 1]:
            vb = 1.5 * sec - 0.5 * va
        out.append((2 * t3 - 3 * t2 + 1) * p0 + (t3 - 2 * t2 + t) * hj * va
                   + (-2 * t3 + 3 * t2) * p1 + (t3 - t2) * hj * vb)
    out = np.vstack(out + [P[-1:]])
    out[:, 0] = np.clip(out[:, 0], 0.0, ETA_MAX)
    out[:, 1] = np.clip(out[:, 1], 0.0, ZETA_MAX)
    return out


CREASE_JUMP = 0.3     # hrany sousedních průřezů na sebe navážou, když se na obvodu liší nejvýš o tento podíl délky


def _crease_tracks(cuts, us):
    """Hrany průřezů spojené do čar podél auta. cuts[i] = vzestupné polohy hran průřezu i (podíl délky oblouku), us[i] =
    jeho poloha na délce. -> (K, S) polohy K čar ve všech průřezech; čáry se nekříží, a kde průřez hranu nemá, vede čára
    mezi sousedními průřezy (hrana tam plynule zmizí)."""
    tracks = []                                   # [{průřez: poloha}] v pořadí po obvodu
    for i, cut in enumerate(cuts):
        pos = [t[max(t)] for t in tracks]         # poloha v posledním průřezu, který hranu má
        pos = list(np.minimum.accumulate(pos[::-1])[::-1]) if pos else []
        m, k = len(cut), len(pos)
        # nejlevnější přiřazení se zachováním pořadí (nová čára stojí CREASE_JUMP)
        C = np.zeros((m + 1, k + 1))
        C[:, 0] = np.arange(m + 1) * CREASE_JUMP
        for a in range(1, m + 1):
            for b in range(1, k + 1):
                C[a, b] = min(C[a - 1, b] + CREASE_JUMP, C[a, b - 1], C[a - 1, b - 1] + abs(cut[a - 1] - pos[b - 1]))
        a, b, out = m, k, []
        while a > 0 or b > 0:
            d = abs(cut[a - 1] - pos[b - 1]) if a > 0 and b > 0 else np.inf
            if d < CREASE_JUMP and C[a, b] == C[a - 1, b - 1] + d:
                tracks[b - 1][i] = cut[a - 1]
                out.append(tracks[b - 1])
                a, b = a - 1, b - 1
            elif b > 0 and C[a, b] == C[a, b - 1] and (a == 0 or pos[b - 1] >= cut[a - 1]
                                                       or C[a, b] != C[a - 1, b] + CREASE_JUMP):
                out.append(tracks[b - 1])
                b -= 1
            else:
                out.append({i: cut[a - 1]})
                a -= 1
        tracks = out[::-1]
    F = np.zeros((len(tracks), len(us)))
    for k, t in enumerate(tracks):
        i = sorted(t)
        F[k] = np.interp(us, [us[q] for q in i], [t[q] for q in i])
    K = len(tracks)
    for i in range(len(us)):                      # pořadí čar v každém průřezu; skutečné hrany zůstanou na místě
        fix = [-1] + [k for k in range(K) if i in tracks[k]] + [K]
        val = (lambda k: 0.0 if k < 0 else (1.0 if k >= K else F[k, i]))
        for a, b in zip(fix[:-1], fix[1:]):
            m = b - a - 1
            if m > 0:
                lo, hi = val(a), val(b)
                g = min(0.01, (hi - lo) / (m + 1))
                f = np.clip(F[a + 1:b, i], lo + g * np.arange(1, m + 1), hi - g * np.arange(m, 0, -1))
                for q in range(1, m):
                    f[q] = max(f[q], f[q - 1] + g)
                F[a + 1:b, i] = f
    return F


def section_profiles(stations):
    """Všechny průřezy převzorkované na PROFILE_N bodů a indexy vzorků, na kterých leží hrany: (S, PROFILE_N, 2), [i].
    Hrany, které na sebe v sousedních průřezech navazují, mají stejný index – jdou podél auta jednou ostrou čárou
    a roh průřezu leží přesně na vzorku. Průřezy bez hran se vzorkují rovnoměrně jako vždy."""
    if not stations:
        return np.zeros((0, PROFILE_N, 2)), []
    corners = [section_corners(s) for s in stations]
    if not any(c.any() for c in corners):
        return np.array([profile_samples(s["pts"], s["iw"]) for s in stations]), []
    dense = [_corner_dense(s["pts"], c, section_flags(s)[1]) if c.any() else profile_dense(s["pts"], PER_SEG)
             for s, c in zip(stations, corners)]
    us = [float(s["u"]) for s in stations]
    out, creases = [], []
    for part, n in (("low", N_LOW - 1), ("high", N_HIGH - 1)):
        polys, cuts = [], []
        for s, c, D in zip(stations, corners, dense):
            iw, last = int(s["iw"]), len(s["pts"]) - 1
            j0, j1 = (0, iw) if part == "low" else (iw, last)
            Q = D[j0 * PER_SEG: j1 * PER_SEG + 1]
            a = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(Q, axis=0), axis=1))]
            polys.append((Q, a))
            cuts.append([float(a[(j - j0) * PER_SEG] / max(a[-1], 1e-9)) for j in range(j0 + 1, j1) if c[j]])
        F = _crease_tracks(cuts, us)
        K = len(F)
        if K > n // 3:                             # víc hran než vzorků: zůstanou ty, které má nejvíc průřezů
            F, K = F[np.linspace(0, K - 1, n // 3).astype(int)], n // 3
        idx = np.rint(n * F.mean(axis=1)).astype(int) if K else np.zeros(0, int)
        for k in range(K):
            idx[k] = max(idx[k], (idx[k - 1] if k else 0) + 2)
        for k in range(K - 1, -1, -1):
            idx[k] = min(idx[k], (idx[k + 1] if k < K - 1 else n) - 2)
        knots = np.r_[0, idx, n]
        rows = []
        for i, (Q, a) in enumerate(polys):
            q = np.interp(np.arange(n + 1), knots, np.r_[0.0, F[:, i] * a[-1], a[-1]])
            rows.append(np.column_stack([np.interp(q, a, Q[:, 0]), np.interp(q, a, Q[:, 1])]))
        out.append(np.array(rows))
        creases += [int(k) + (0 if part == "low" else N_LOW - 1) for k in idx]
    # rohy v bodě napojení na půdorys a v ose auta leží na vzorku vždycky, jen se podle nich musí lomit i stínování
    for k, at in ((0, lambda s: 0), (N_LOW - 1, lambda s: int(s["iw"])), (PROFILE_N - 1, lambda s: -1)):
        if any(c[at(s)] for s, c in zip(stations, corners)):
            creases.append(k)
    return np.concatenate([out[0], out[1][:, 1:]], axis=1), sorted(creases)


# ---------------------------------------------------------------- koncové průřezy (příď, záď)
END_U = 0.002          # průřez blíž ke konci auta (podíl délky) je koncový


def is_end(st):
    """-1 = průřez na přídi, 1 = na zádi, 0 = kdekoli mezi nimi."""
    return -1 if st["u"] <= END_U else (1 if st["u"] >= 1.0 - END_U else 0)


def end_sections(stations):
    """Průřezy seřazené po délce a doplněné o koncové. Koncový průřez, který návrh nemá, je automatický ("auto"): bere
    tvar nejbližšího průřezu a na karoserii nic nemění, dokud ho někdo neupraví (Controller.edit). Do projektu se
    automatické neukládají."""
    st = sorted((s for s in stations if not s.get("auto")), key=lambda s: s["u"])
    if not st:
        return st

    def auto(src, u):
        s = {k: copy.deepcopy(src[k]) for k in ("pts", "iw", "sharp", "line") if k in src}
        return dict(s, u=u, auto=True)
    head = [] if is_end(st[0]) < 0 else [auto(st[0], 0.0)]
    tail = [] if is_end(st[-1]) > 0 else [auto(st[-1], 1.0)]
    return head + st + tail


def section_name(stations, i):
    """Jméno průřezu v aplikaci: Příď, S1, S2 …, Záď (číslují se jen průřezy mezi konci)."""
    e = is_end(stations[i])
    if e:
        return "Příď" if e < 0 else "Záď"
    return "S%d" % (1 + sum(not is_end(s) for s in stations[:i]))


# ---------------------------------------------------------------- podélné čáry
# Upravovací čára vede po povrchu od přídě k zádi mezi bodem napojení na půdorys a osou auta nahoře, na obou bocích
# stejně: sections["lines"] = [{"q": místo po obvodu (0 = napojení na půdorys, 1 = osa auta),
#                               "knots": [[u] nebo [u, eta, zeta], ...]}], u = podíl délky auta.
# - Volný bod [u] tvar nemění, karoserie tam vypadá podle průřezů. Nová čára na dosud netažené karoserii má volné
#   všechny body.
# - Bod s vlastní polohou [u, eta, zeta] (normované souřadnice průřezu) karoserii drží: prochází jím, i když se průřezy
#   změní. Hýbe se jen s bočním obrysem a půdorysem jako celé auto.
# Mezi body se prokládá rozdíl proti tvaru podle průřezů v milimetrech a bez překmitů, takže se karoserie nikde nehne
# o víc než tažený bod. Od čáry k čáře plynule přechází, v bodě napojení na půdorys a v ose auta mizí. Samotné průřezy
# (body v Čele, pás dole) čára nemění.
# Automatické úpravy průřezů (fairing, nose) potřebují, aby se čáry hýbaly s nimi: pracují s čarami, jejichž body nesou
# jen ten rozdíl, {"q", "pts": [[u, d_eta, d_zeta], ...]} (loose_lines), a výsledek převede zpátky firm_lines.
LINE_GAP = 6             # nejmenší odstup čar od sebe, od napojení na půdorys a od osy auta [vzorků průřezu]
LINE_DU = 0.02           # nejmenší odstup sousedních bodů čáry [podíl délky auta]
LINE_REACH = 0.2         # nová čára má bod tam, kam se kliklo, a další o tolik před ním a za ním [podíl délky auta]
LINE_TOL = 0.3           # o kolik se nová čára smí odchýlit od tvaru, který karoserii dávají ostatní čáry [mm]


def line_col(q):
    """Vzorek průřezu, kterým vede čára s místem q."""
    return N_LOW - 1 + int(round(min(max(float(q), 0.0), 1.0) * (N_HIGH - 1)))


def line_free(lines, col, skip=None):
    """Volné místo pro čáru nejblíž ke vzorku col (stranou od ostatních čar kromě skip a od krajů) nebo None."""
    taken = [N_LOW - 1, PROFILE_N - 1] + [line_col(q["q"]) for i, q in enumerate(lines) if i != skip]
    ok = [c for c in range(N_LOW, PROFILE_N - 1) if min(abs(c - t) for t in taken) >= LINE_GAP]
    return min(ok, key=lambda c: abs(c - col)) if ok else None


def add_line_point(sec, i, u, spot=None):
    """Nový bod čáry i v místě u: volný, nebo s polohou spot = (eta, zeta). Těsně vedle existujícího bodu se žádný
    nepřidá. Vrací číslo bodu."""
    pts = sec["lines"][i]["knots"]
    near = int(np.argmin([abs(p[0] - u) for p in pts]))
    if abs(pts[near][0] - u) < LINE_DU:
        return near
    k = sum(p[0] < u for p in pts)
    pts.insert(k, [round(float(v), 4) for v in (u,) + tuple(spot or ())])
    return k


def move_line_point(sec, i, j, spot):
    """Bod j čáry i dostane polohu spot = (u, eta, zeta) z Design.line_fit."""
    sec["lines"][i]["knots"][j] = [round(float(v), 4) for v in spot]


def remove_line_point(sec, i, j=None):
    """Smaže bod j čáry i, bez j celou čáru. Krajní bod zůstane, jen se uvolní."""
    if j is None:
        sec["lines"].pop(i)
        if not sec["lines"]:
            sec.pop("lines")
        return
    pts = sec["lines"][i]["knots"]
    if 0 < j < len(pts) - 1:
        pts.pop(j)
    else:
        pts[j] = pts[j][:1]


def line_shift(lines, us, size):
    """O kolik podélné čáry s body danými rozdílem ("pts") posouvají průřezy v místech us: (len(us), PROFILE_N, 2)
    v normovaných souřadnicích, nebo None, když nic. size = Design.ring_size: po délce se prokládají milimetry, jinak by
    bod na nízké přídi nebo zádi vyboulil vyšší karoserii vedle sebe."""
    if not any(p[1] or p[2] for q in lines for p in q["pts"]):
        return None
    us, a, b = np.atleast_1d(np.asarray(us, float)), N_LOW - 1, PROFILE_N - 1
    D, mm = {}, size(us)
    for q in lines:
        p = np.asarray(sorted(q["pts"]), float)
        D[line_col(q["q"])] = (hermite_cols(p[:, 0], p[:, 1:] * size(p[:, 0]), us, np.ones(len(p))) / mm).ravel()
    zero, still = np.zeros(2 * len(us)), sorted(D)
    knots = [a - 1, a] + still + [b, b + 1]                       # dvě nuly na kraji = posun tam mizí i se sklonem
    Y = np.array([zero, zero] + [D[k] for k in still] + [zero, zero])
    out = np.zeros((len(us), PROFILE_N, 2))
    out[:, a:] = hermite_cols(knots, Y, np.arange(a, b + 1), np.ones(len(knots))).reshape(-1, len(us), 2).swapaxes(0, 1)
    return out


def loose_lines(design):
    """Stejně tvarovaný návrh, ve kterém se podélné čáry hýbou s průřezy (pro automatické úpravy průřezů)."""
    sec = design.data["sections"]
    if not sec.get("lines"):
        return design
    return Design(dict(design.data, sections=dict(sec, lines=design.line_offsets())))


def firm_lines(sec):
    """Data průřezů, ve kterých mají podélné čáry místo rozdílu proti průřezům vlastní polohu bodů."""
    if not any("pts" in q for q in sec.get("lines") or ()):
        return sec
    # tvar podle průřezů na obrysech nezávisí, stačí jakékoli
    d = Design({"side": {"top": [[0, 1], [1, 1]], "bottom": [[0, 0], [1, 0]]}, "plan": {"pts": [[0, 1], [1, 1]]},
                "sections": sec})
    return dict(sec, lines=[d.firm_line(q["q"], q["pts"]) for q in d.line_offsets()])


def _sample_of(prof, Q):
    """Poloha bodů Q na průřezu prof jako (necelé) číslo vzorku."""
    A, V = prof[:-1], np.diff(prof, axis=0)
    t = np.clip(((Q[:, None] - A) * V).sum(-1) / np.maximum((V * V).sum(-1), 1e-12), 0.0, 1.0)
    d = np.linalg.norm(A + t[..., None] * V - Q[:, None], axis=-1)
    k = np.argmin(d, axis=1)
    return k + t[np.arange(len(Q)), k]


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
        "experiments": {"vg": [], "curtain": {"on": False}},
    }


def fresh_defaults(plat, lift=0.0):
    """Výchozí etapy nového modelu (zapíšou se do jeho kořenového uzlu): spodek přilepený k podvozku (celý na spodní
    ploše desky, průřezy končí na její hraně), podběhy těsně kolem kol (FRESH_ARCHES) a střecha o lift mm výš –
    o tolik je interiér ve výchozím rozmístění zvednutý (collision.default_layout). Střecha klesá k zádi nejvýš o 11°,
    ať proud zůstane přilnutý až k její hraně (TAIL_MAX)."""
    d = default_design(plat)
    zb = round(plat.z_bottom, 1)
    side = d["side"]
    roof = max(q[1] for q in side["top"])
    side["top"][-1][1] = round(roof - 0.25 * (roof - plat.z_top), 1)
    for q in side["top"][1:]:                  # krajní bod vpředu je dolní roh čela
        q[1] = round(q[1] + lift, 1)
    for q in side["bottom"]:
        q[1] = zb
    side["glue_bottom"] = True
    side["glue_plate"] = [round(plat.x_min, 2), round(plat.x_max, 2), round(plat.z_bottom, 2), round(plat.z_top, 2)]
    return {"side": side, "arches": dict(FRESH_ARCHES)}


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


def fit_controls(prof, creases=()):
    """Převod průběhu průřezu (PROFILE_N vzorků) na řídicí body – použito při úpravě sítě ve 3D. creases = indexy
    vzorků na hranách (Design.creases): kde se průřez opravdu lomí, bude ostrý bod."""
    j = N_LOW - 1
    idx = [0, N_LOW // 3, 2 * N_LOW // 3, j] + [j + int(round(k * (N_HIGH - 1) / 6)) for k in range(1, 7)]
    sharp = []
    for c in creases:
        a, b = prof[c] - prof[max(c - 1, 0)], prof[min(c + 1, PROFILE_N - 1)] - prof[c]
        turn = abs(np.degrees(np.arctan2(a[0] * b[1] - a[1] * b[0], float(np.dot(a, b)))))
        if 0 < c < PROFILE_N - 1 and turn > 6.0:
            sharp.append(c)
            idx = [k for k in idx if abs(k - c) > 5 or k in (0, j, PROFILE_N - 1)] + [c]
    idx = sorted(set(idx))
    pts = [[round(float(prof[k, 0]), 4), round(float(prof[k, 1]), 4)] for k in idx]
    pts[0], pts[-1] = [0.0, 0.0], [0.0, 1.0]
    iw = idx.index(j)
    pts[iw][0] = 1.0
    st = {"pts": pts, "iw": iw}
    store_flags(st, [k in sharp for k in idx], [False] * (len(idx) - 1))
    return st


def _smoothstep(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------- konce bočního obrysu (čelo, záď)
# Krajní body horní a spodní křivky jsou nezávislé: konec obrysu je úsečka mezi nimi (svislá i šikmá).
# Kratší křivka se k ní protáhne – v místech před (za) jejím krajním bodem je obrys tvořen úsečkou konce.
# Zaoblení konců = oblouky o poloměru r v rozích bočního obrysu (úsečka konce / křivka) a zaoblení
# v půdorysu (bok se u konce stáhne dovnitř o čtvrtkruh podle vodorovné vzdálenosti od úsečky konce).
# Úsečka konce je v prostoru rovná plocha a její obrys je koncový průřez. Karoserie se staví z prstenců – průřezů
# po délce: mimo šikmé konce jsou svislé, k šikmému konci se jejich rovina plynule natáčí, až poslední prstenec leží
# celý v rovině konce (ring_frame). Bez natáčení by se svislé průřezy pod úsečkou jen zplošťovaly v plné šířce a na
# konci zůstal tenký hrot s přehybem.
ROUND_MIN = 0.1        # menší poloměr zaoblení se nebere
TILT_LEN = 4.0         # délka úseku natáčení prstenců = násobek šikmosti konce (rozdílu x horního a spodního rohu)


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


def _front_end(top, bot, r, bot_room=np.inf, low=None):
    """Přední konec obrysu (konec vlevo). -> (horní kus, spodní kus, poloměr, x špičky, (horní oblouk, spodní oblouk));
    kus = body vzestupně v x (platí od špičky po poslední bod, dál je křivka), None = konec křivku nemění. Oblouky
    zaoblení (nebo None) jdou od dotyku na úsečce konce k dotyku na křivce.
    bot_room: jak daleko od krajního spodního bodu smí sahat oblouk na spodní křivce (přilepený spodek ho nesmí
    zvednout nad deskou podvozku). low: poloměr spodního rohu, když je jiný než horní."""
    T0, B0 = top[0], bot[0]
    tip = float(min(T0[0], B0[0]))
    if max(r, low or 0.0) < ROUND_MIN or np.hypot(*(T0 - B0)) < 1e-6:
        if abs(T0[0] - B0[0]) < 1e-9:
            return None, None, 0.0, tip, (None, None)
        if B0[0] < T0[0]:
            return np.array([B0, T0]), None, 0.0, tip, (None, None)
        return None, np.array([T0, B0]), 0.0, tip, (None, None)

    def samples(pts, x0):
        w = min(0.45 * (pts[-1, 0] - x0), max(12.0 * max(r, low or 0.0), 30.0))
        xs = x0 + np.linspace(0.0, max(w, 1.0), 700)
        return np.column_stack([xs, hermite(pts[:, 0], pts[:, 1], xs)])

    Ct, Cb = samples(top, T0[0]), samples(bot, B0[0])
    L = float(np.hypot(*(T0 - B0)))
    flat = ("rovny", None, 0.0)
    rt, rb = r, min(r if low is None else low, max(bot_room, 0.0))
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
    return (upper if len(upper) > 1 else None, lower if len(lower) > 1 else None, rr, float(xs.min()),
            tuple(q[1] if q[0] == "ok" else None for q in (ft, fb)))


# Odtržení proudu na zádi: na ploše, která se od proudu odklání nejvýš o TAIL_MAX, zůstane proud přilnutý až k hraně
# konce. Podle měření zužujících se zádí je nejmenší odpor při 12–15° a nad 16° se proud trhá už na začátku zúžení,
# na místě, které se mění s rychlostí. Boky za zadním kolem mají přísnější mez SIDE_MAX: v úplavu kola se proud trhá
# dřív (ve výpočtech C1 a C4 do 10° nikde, při 10–13° na 3–6 % plochy, při 16–20° na 31–46 %). Rovná plocha konce musí
# být naopak dost strmá: pod FACE_MIN (0 = vodorovná) na ní proud může chvílemi držet (u Ahmedova tělesa je zlom u 30°)
# a místo odtržení přeskakuje.
TAIL_MAX, SIDE_MAX = 12.0, 10.0
FACE_MIN = 45.0

DEFAULT_ARCHES = {"enabled": True, "gap": 2.0, "extra": 3.0, "lip": 5.0, "fender": 0.0}    # i starší projekty
FRESH_ARCHES = dict(DEFAULT_ARCHES, extra=0.0, lip=2.0, fender=1.0)                        # nové modely
FENDER_BLEND = 8.0     # přechod lemu blatníku do tvaru podle průřezů [mm]


class Design:
    """Vyhodnocený stav návrhu (výsledek průchodu historií)."""

    GRID_N = 321   # vzorky po délce pro interpolaci a zjemnění průřezů
    CROWD = 9.0    # poměr sousedních rozestupů průřezů, od kterého se hlídá překmit

    def __init__(self, data):
        self.data = data
        self.top = np.array(data["side"]["top"], float)
        self.bottom = np.array(data["side"]["bottom"], float)
        self._bot_knots = self._glued_knots(data["side"], self.bottom)
        self.plan = np.array(data["plan"]["pts"], float)
        self.round_front = float(data["side"].get("round_front", 0.0))
        low = data["side"].get("round_front_low")              # poloměr spodní hrany čela, None = stejný jako horní
        self.round_low = None if low is None else float(low)
        self.round_rear = float(data["side"].get("round_rear", 0.0))
        self._build_ends()
        # průřezy i s koncovými; automatické koncové (auto) do tvaru nevstupují a kopírují souseda
        self.stations = st = end_sections(migrate_sections(data["sections"])["stations"])
        self.smooth = float(data["sections"].get("smooth", 0.0))
        self.st_u = np.array([s["u"] for s in st], float)
        self.st_blend = np.array([float(s.get("blend", 0.0)) for s in st], float)
        self.real = np.array([i for i, s in enumerate(st) if not s.get("auto")], int)
        prof, self.creases = section_profiles([st[i] for i in self.real])
        self.st_prof = prof[[int(np.argmin(np.abs(self.real - i))) for i in range(len(st))]] if st else prof
        self.lines = data["sections"].get("lines") or []                       # podélné čáry
        lay = data.get("layout") or {}
        self.layout = {k: np.array(lay.get(k, [0, 0, 0]), float) for k in ("interier", "heatbox")}
        self.hb_rot = np.array(lay.get("heatbox_rot", [0, 0, 0]), float)
        arch = dict(DEFAULT_ARCHES)
        arch.update(data.get("arches") or {})
        self.arches = arch
        self.wheels = (data.get("_platform") or {}).get("wheels", [])
        self.channel_data = data.get("channels") or {"items": []}
        self._channels = None
        self._grid = self._plain = self._offsets = None
        self._halves = {}

    def surface_point_normal(self, P):
        """Nejbližší bod povrchu karoserie v řezu x bodu P a vnější normála v něm."""
        x = float(np.clip(P[0], self.xf + 1.5, self.xr - 1.5))
        cache = self.__dict__.setdefault("_sp_cache", {})
        kx = round(x * 2.0) / 2.0             # NACA hrdlo se ptá víckrát skoro na stejné x – řez stačí jednou
        if kx not in cache:
            if len(cache) > 64:
                cache.clear()
            cache[kx] = self.slice_grid([kx - 1.0, kx, kx + 1.0])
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

    # --- experimentální prvky (experiments.py): vířiče a vzduchové clony
    @property
    def vg_rows(self):
        """Vyhodnocené řady vířičů [experiments.Row] ve stejném pořadí jako v datech."""
        from .experiments import rows_of
        if self.__dict__.get("_vg_rows") is None:
            self._vg_rows = rows_of(self)
        return self._vg_rows

    @property
    def vanes(self):
        """Všechny lamely vířičů, které na karoserii opravdu jsou."""
        return [v for r in self.vg_rows for v in r.vanes]

    @property
    def curtain(self):
        """Vzduchová clona jako kanál (souměrný, channels.Channel) nebo None (vypnutá, na karoserii se nevejde)."""
        from .experiments import curtain_of
        return curtain_of(self).channel

    @property
    def cowls(self):
        """Vyhlazená sací hrdla, která jdou postavit (oblá obruba a hřbet do konce zádě, cowl.Cowl)."""
        from .experiments import cowls_of
        return [c for c in cowls_of(self) if c.problem is None]

    @property
    def tubes(self):
        """Trubice, které se vyříznou z karoserie: kanály chlazení a za nimi vzduchová clona."""
        c = self.curtain
        return self.channels + ([c] if c is not None else [])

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
        fu, fl, self.round_front_eff, tip_f, arc_f = _front_end(T, B, self.round_front, room_f, self.round_low)
        M = np.array([-1.0, 1.0])
        ru, rl, self.round_rear_eff, tip_r, arc_r = _front_end(T[::-1] * M, B[::-1] * M, self.round_rear, room_r)
        back = (lambda p: None if p is None else p[::-1] * M)
        self._pieces = {"top": (fu, back(ru)), "bottom": (fl, back(rl))}
        self._xf, self._xr = tip_f, -tip_r
        # rozsah parametru u (půdorys, průřezy): krajní řídicí body, nezávisle na zaoblení
        self._u0 = float(min(T[0, 0], B[0, 0]))
        self._u1 = float(max(T[-1, 0], B[-1, 0]))
        self._build_tilt((arc_f, tuple(back(a) for a in arc_r)))

    # --- natáčení prstenců k šikmému konci ---
    def _build_tilt(self, arcs):
        """Úseky u šikmých konců, kde se rovina prstenců natáčí: self._tilt = [(délka, podíl plynulého náběhu)] pro příď
        a záď (délka 0 = konec je svislý) nebo None. arcs[konec] = (horní, spodní oblouk zaoblení)."""
        T, B, u0, u1 = self.top, self._bot_knots, self._u0, self._u1
        L = max(u1 - u0, 1e-6)
        D = [abs(float(T[k, 0] - B[k, 0])) for k in (0, -1)]
        self._tilt, self._arcs = None, {"top": [None, None], "bottom": [None, None]}
        self.ring_range = (self._xf, self._xr)
        if max(D) < 1e-6:
            return
        want, need = [0.0, 0.0], [0.0, 0.0]
        for k, (end, u, sg) in enumerate(((0, u0, 1.0), (-1, u1, -1.0))):
            if D[k] < 1e-6:
                continue
            reach = 0.0                            # jak daleko od konce sahají oblouky zaoblení
            for which, pts, arc in zip(("top", "bottom"), (T, B), arcs[k]):
                if arc is None:
                    continue
                A = arc if sg > 0 else arc[::-1]                 # od dotyku na úsečce konce k dotyku na křivce
                e = sg * (A[:, 0] - self._end_line_x(A[:, 1], sg < 0))
                xc, xp = float(A[-1, 0]), float(pts[end, 0])     # dotyk na křivce, roh obrysu
                q = xp + (xc - xp) * np.maximum.accumulate(np.maximum(e, 0.0)) / max(float(e.max()), 1e-9)
                self._arcs[which][k] = (q, A) if sg > 0 else (q[::-1], A[::-1])
                reach = max(reach, sg * (xc - u))
            want[k] = max(TILT_LEN * D[k], 2.0 * reach, 12.0)
            need[k] = max(1.9 * D[k], 1.2 * reach)
        lam = 1.0
        if sum(want) > L:
            if sum(need) <= L:
                f = (L - sum(need)) / max(sum(want) - sum(need), 1e-9)
                want = [n + (w - n) * f for w, n in zip(want, need)]
            else:                                  # skoro celé auto tvoří konce: prstence se natáčejí rovnoměrně
                want, lam = [L if d >= 1e-6 else 0.0 for d in D], 0.0
        self._tilt = [(w, lam) for w in want]
        self.ring_range = (u0 if want[0] else self._xf, u1 if want[1] else self._xr)

    def _on_path(self, which, q):
        """Bod (x, z) horní / spodní křivky pro parametr q: na křivce q = x, na oblouku zaoblení šikmého konce ubývá
        q úměrně vzdálenosti od úsečky konce."""
        pts = self.top if which == "top" else self._bot_knots
        x, z = np.array(q, float), hermite(pts[:, 0], pts[:, 1], q)
        for k in (0, 1):
            tilted, arc, piece = self._tilt[k][0] > 0, self._arcs[which][k], self._pieces[which][k]
            if tilted and arc is not None:
                m = q < arc[0][-1] if k == 0 else q > arc[0][0]
                x = np.where(m, np.interp(q, arc[0], arc[1][:, 0]), x)
                z = np.where(m, np.interp(q, arc[0], arc[1][:, 1]), z)
            elif not tilted and piece is not None:
                m = q < piece[-1, 0] if k == 0 else q > piece[0, 0]
                z = np.where(m, np.interp(q, piece[:, 0], piece[:, 1]), z)
        return x, z

    def ring_frame(self, s):
        """Horní a spodní bod prstenců v ose auta (x, z, x, z) pro jmenovité polohy s. Mimo šikmé konce je prstenec
        svislý v x = s; k šikmému konci se natáčí, poslední (s = krajní x karoserie) leží v úsečce konce."""
        s = np.asarray(s, float)
        if self._tilt is None:
            return s, self.ztop(s), s, self.zbot(s)
        qt, qb = s, s
        for (Z, lam), k, u in zip(self._tilt, (0, -1), (self._u0, self._u1)):
            if Z > 0:
                t = np.clip(1.0 - np.abs(s - u) / Z, 0.0, 1.0)
                w = (1.0 - lam) * t + lam * _smoothstep(t)
                qt = qt + w * (self.top[k, 0] - u)
                qb = qb + w * (self._bot_knots[k, 0] - u)
        return self._on_path("top", qt) + self._on_path("bottom", qb)

    def ring_size(self, u):
        """Pološířka a výška průřezů v místech u [mm], tedy jednotky normovaných souřadnic: (len(u), 2)."""
        s = self.x_of(np.atleast_1d(u))
        _xt, zt, _xb, zb = self.ring_frame(s)
        return np.column_stack([self.bhalf(s), np.maximum(zt - zb, 0.2)])

    def ring_x(self, s, z):
        """x bodů ve výšce z na prstenci s (rovina prstence; nad horním a pod spodním rohem svisle)."""
        xt, zt, xb, zb = self.ring_frame(s)
        return xb + np.clip((np.asarray(z, float) - zb) / np.maximum(zt - zb, 0.2), 0.0, 1.0) * (xt - xb)

    def ring_of(self, x, z):
        """Jmenovitá poloha prstence, který prochází bodem (x, z)."""
        if self._tilt is None:
            return float(x)
        s = np.linspace(*self.ring_range, 1500)
        return float(np.interp(x, np.maximum.accumulate(self.ring_x(s, z)), s))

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
        for k, (rear, r) in enumerate(((False, max(self.round_front, self.round_low or 0.0)), (True, self.round_rear))):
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
    def _plain_grid(self):
        """Tvar podle průřezů (bez podélných čar) v GRID_N místech rovnoměrně po délce."""
        if self._plain is not None:
            return self._plain
        ug = np.linspace(0, 1, self.GRID_N)
        su, prof = self.st_u[self.real], self.st_prof[self.real]
        S = len(su)
        if S == 0:
            base = profile_samples(make_profile()["pts"], 2)
            P = np.repeat(base[None], len(ug), axis=0)
        elif S == 1:
            P = np.repeat(prof[:1], len(ug), axis=0)
        else:
            uc = np.clip(ug, su[0], su[-1])
            # Krátký úsek s jiným tvarem by křivku v dlouhém sousedním úseku vychýlil na opačnou stranu. Nesmí to
            # udělat vlastní průřez zádě a přídě (leží těsně za S7 / před S1) ani průřezy nahuštěné přes CROWD.
            hk = np.maximum(np.diff(su), 1e-9)
            tight = np.zeros(S)
            tight[1:-1] = np.clip(np.maximum(hk[1:] / hk[:-1], hk[:-1] / hk[1:]) / self.CROWD - 1.0, 0.0, 1.0)
            for k, j in ((0, 1), (-1, S - 2)):
                if S > 2 and is_end(self.stations[self.real[k]]):
                    tight[j] = 1.0
            out = hermite_cols(su, prof.reshape(S, -1), uc, tight)
            P = out.reshape(len(ug), PROFILE_N, 2)
            P = self._smooth_grid(ug, P)
        self._plain = self._limited(P)
        return self._plain

    def _line_grid(self):
        """Tvar podle průřezů a podélných čar ve stejných místech."""
        if self._grid is None:
            self._grid = self._with_lines(np.linspace(0, 1, self.GRID_N), self._plain_grid())
        return self._grid

    @staticmethod
    def _along(P, u):
        """Průřezy z mřížky P (_plain_grid, _line_grid) v místech u."""
        f = np.clip(np.atleast_1d(np.asarray(u, float)), 0, 1) * (len(P) - 1)
        i0 = np.clip(np.floor(f).astype(int), 0, len(P) - 2)
        t = (f - i0)[:, None, None]
        return P[i0] * (1 - t) + P[i0 + 1] * t

    @staticmethod
    def _limited(P):
        """Průřezy P (n, PROFILE_N, 2) ořezané na meze a připnuté k obrysům."""
        P[:, :, 0] = np.clip(P[:, :, 0], 0, ETA_MAX)
        P[:, :, 1] = np.clip(P[:, :, 1], 0, ZETA_MAX)
        P[:, 0] = (0.0, 0.0)
        P[:, -1] = (0.0, 1.0)
        P[:, N_LOW - 1, 0] = 1.0
        return P

    def _with_lines(self, u, P):
        """Průřezy P v místech u posunuté podélnými čarami."""
        shift = self._line_shift(u)
        return P if shift is None else self._limited(P + shift)

    def _line_shift(self, u):
        return line_shift(self.line_offsets(), u, self.ring_size)

    def _smooth_grid(self, ug, P):
        """Zjemnění po délce: celkové (smooth) a pro jednotlivé přechody mezi průřezy (blend)."""
        sig = np.full(len(ug), 0.06 * self.smooth)
        for i, k in zip(self.real[:-1], self.real[1:]):
            b = self.st_blend[i]
            if b <= 0:
                continue
            u0, u1 = self.st_u[i], self.st_u[k]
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

    def profiles(self, xs, lines=True):
        """Normované průřezy (len(xs), PROFILE_N, 2) v místech xs (u přilepeného spodku se spodním rohem na hraně
        podvozku); lines=False: jen podle průřezů, bez podélných čar."""
        xs = np.atleast_1d(np.asarray(xs, float))
        P = self._line_grid() if lines else self._plain_grid()
        return self._plate_corner(xs, self._along(P, self.u_of(xs)))

    def _plate_corner(self, xs, P):
        """Přilepený spodek: průřez končí na hraně podvozku. Spodek je rovný až k boku (plná šířka z půdorysu) a bok
        jde svisle nahoru k bodu napojení na půdorys – nad deskou aspoň k její horní ploše, takže bok karoserie lícuje
        s bokem desky. Tvar průřezu nad bodem napojení se nemění. Příď si může nechat vlastní dolní roh (low_own)."""
        side = self.data["side"]
        plate = side.get("glue_plate")
        if not side.get("glue_bottom") or not plate or len(plate) < 4:
            return P
        _xt, zt, xb, zb = self.ring_frame(np.atleast_1d(np.asarray(xs, float)))
        h = np.maximum(zt - zb, 0.2)
        over = (xb >= plate[0] - 1e-6) & (xb <= plate[1] + 1e-6)
        zj = np.where(over, np.clip((plate[3] - zb) / h, 0.0, 0.9), 0.0)
        own, P = P, np.array(P, float, copy=True)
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
        w = self.low_own(xb)
        return P + w[:, None, None] * (own - P) if w.max() > 0 else P

    def _fender(self, X, P, zb, h):
        """Lem blatníku (arches["fender"] mm): v pásu kolem oblouku podběhu (do poloměru R_vnější + lem) zůstane
        karoserie v plné šířce z půdorysu, dál plynule přejde do tvaru podle průřezů – kolo je shora zakryté.
        Mění jen část průřezu nad bodem napojení na půdorys (šířku, ne výšku). X = x bodů (nx, 1 nebo PROFILE_N)."""
        T = float(self.arches.get("fender", 0.0) or 0.0)
        arches = self.arch_params()
        if T <= 0 or not arches:
            return P
        P = np.array(P, float, copy=True)
        j = N_LOW - 1
        E = P[:, j:, 0]
        Z = zb[:, None] + P[:, j:, 1] * h[:, None]
        X = X[:, j:] if X.shape[1] > 1 else X
        w = np.zeros_like(E)
        for cx, cz, rin, rout, yt in arches:
            t = np.clip((np.hypot(X - cx, Z - cz) - (rout + T)) / FENDER_BLEND, 0.0, 1.0)
            w = np.maximum(w, 1.0 - t * t * (3 - 2 * t))
        P[:, j:, 0] = E + (1.0 - E) * w
        return P

    def to_world(self, x, prof):
        """Normovaný průřez -> (y, z) pravé poloviny prstence s jmenovitou polohou x."""
        xt, zt, xb, zb = (float(v) for v in self.ring_frame(x))
        b = float(self.bhalf(x)) if xt == xb else self.bhalf(xb + np.clip(prof[:, 1], 0.0, 1.0) * (xt - xb))
        return np.column_stack([prof[:, 0] * b, zb + prof[:, 1] * max(zt - zb, 0.2)])

    def from_world(self, x, y, z):
        """Bod (y, z) na prstenci x -> (eta, zeta): opak to_world, ořezaný na meze průřezu."""
        _xt, zt, _xb, zb = (float(v) for v in self.ring_frame(x))
        eta = abs(float(y)) / float(self.bhalf(self.ring_x(x, z)))
        return min(eta, ETA_MAX), min(max((float(z) - zb) / max(zt - zb, 1e-6), 0.0), ZETA_MAX)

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
        """Pravá polovina tvaru průřezu i (bez podélných čar). Pamatuje se: při každém tažení ji kreslí Čelo i pás
        průřezů."""
        half = self._halves.get(i)
        if half is None:
            x = self.station_x(i)
            half = self._halves[i] = self.to_world(x, self._plate_corner([x], self.st_prof[i][None])[0])
        return half

    def station_name(self, i):
        return section_name(self.stations, i)

    def station_envelope(self, i):
        """Největší průřez, který v místě i dovolí obrysy (šířka z půdorysu, výška z bočního obrysu), pravá polovina."""
        side = [[1.0, z] for z in np.linspace(0.0, 1.0, 5)]
        return self.to_world(self.station_x(i), np.array([[0.0, 0.0]] + side + [[0.0, 1.0]]))

    @property
    def plate_corner(self):
        """Průřezy končí na hraně podvozku (přilepený spodek) – body pod bodem napojení na půdorys tvar nemění."""
        side = self.data["side"]
        return bool(side.get("glue_bottom")) and len(side.get("glue_plate") or []) >= 4

    def low_own(self, x):
        """Podíl vlastního tvaru dolního rohu průřezů v místech x: 1 = platí body průřezu, 0 = roh je na hraně podvozku
        (přilepený spodek). Mezi přídí a předním kolem je deska užší než karoserie. Když má krajní průřez "free"
        (zaoblená příď, nose.py), je tam dolní roh podle průřezů a k podběhu plynule přejde na hranu podvozku."""
        x = np.asarray(x, float)
        if not self.plate_corner:
            return np.ones(x.shape)
        x0 = float(self._bot_knots[0, 0])
        end = min([w[0] - w[2] for w in self.wheels] + [a[0] - a[3] for a in self.arch_params()], default=x0)
        if not self.stations or not self.stations[0].get("free") or end - x0 < 1.0:
            return np.zeros(x.shape)
        return _smoothstep((end - x) / (end - x0))

    def low_locked(self, i):
        """Body průřezu i pod bodem napojení na půdorys tvar nemění, určuje ho hrana podvozku (přilepený spodek)."""
        return bool(self.low_own(self.station_x(i)) < 0.02)

    def station_controls(self, i, lines=False):
        """Řídicí body průřezu i (y, z); lines: posunuté podélnými čarami, tedy na povrchu karoserie."""
        pts = np.asarray(self.stations[i]["pts"], float)
        return self.to_world(self.station_x(i), pts + self.section_shift(i) if lines else pts)

    # --- podélné čáry
    def line_offsets(self):
        """Podélné čáry s body danými rozdílem proti tvaru podle průřezů: [{"q", "pts": [[u, d_eta, d_zeta], ...]}]."""
        if self._offsets is None:
            self._offsets = []
            for line in self.lines:
                pts = line.get("pts")
                if pts is None:
                    knots = line["knots"]
                    base = self._along(self._plain_grid(), [p[0] for p in knots])[:, line_col(line["q"])]
                    pts = [[p[0]] + [float(v) for v in (np.subtract(p[1:], b) if len(p) > 1 else (0.0, 0.0))]
                           for p, b in zip(knots, base)]
                self._offsets.append({"q": line["q"], "pts": pts})
        return self._offsets

    def firm_line(self, q, pts):
        """Čára vedená místem q s body pts [[u, d_eta, d_zeta], ...]: kde je rozdíl proti průřezům nulový, bude bod volný,
        jinde dostane vlastní polohu."""
        base = self._along(self._plain_grid(), [p[0] for p in pts])[:, line_col(q)]
        spots = np.clip(base + [p[1:] for p in pts], 0.0, [ETA_MAX, ZETA_MAX])
        return {"q": q, "knots": [[p[0]] + ([round(float(v), 4) for v in s] if p[1] or p[2] else [])
                                  for p, s in zip(pts, spots)]}

    def new_line(self, col, u):
        """Data nové čáry vedené vzorkem průřezu col s bodem v místě u. Karoserie se nezmění: body jsou volné, a kde ji
        v tom místě už posouvají jiné čáry, dostane jich čára s dnešní polohou tolik, aby od ní neutekla (LINE_TOL)."""
        u = round(min(max(float(u), 2 * LINE_DU), 1.0 - 2 * LINE_DU), 4)
        us, grid = [0.0, u, 1.0], np.linspace(0.0, 1.0, 201)
        shift = self._line_shift(grid)
        if shift is not None:
            want = shift[:, col] * self.ring_size(grid)
            while True:                                         # další bod vždycky tam, kde je odchylka největší
                t = np.sort(us)
                have = hermite_cols(t, np.column_stack([np.interp(t, grid, w) for w in want.T]), grid, np.ones(len(t)))
                off = np.linalg.norm(have - want, axis=1)
                off[np.abs(grid[:, None] - t).min(axis=1) < LINE_DU - 1e-9] = 0.0
                if off.max() <= LINE_TOL:
                    break
                us.append(round(float(grid[np.argmax(off)]), 4))
        for v in (u - LINE_REACH, u + LINE_REACH):              # opora, ať tažení bodu u nemění celou délku auta
            if 0.0 < v < 1.0 and min(abs(v - w) for w in us) >= LINE_REACH / 2:
                us.append(round(v, 4))
        q = round((col - N_LOW + 1) / (N_HIGH - 1), 4)
        return {"q": q, "knots": [[v] + list(self._line_spot(col, v) or ()) for v in sorted(us)]}

    def moved_line(self, i, col):
        """Data čáry i vedené vzorkem průřezu col; body s vlastní polohou si nechají rozdíl proti tvaru podle průřezů."""
        return self.firm_line(round((col - N_LOW + 1) / (N_HIGH - 1), 4), self.line_offsets()[i]["pts"])

    def line_spot(self, i, u):
        """Poloha (eta, zeta) čáry i v místě u, nebo None, když tam má karoserie tvar podle průřezů."""
        return self._line_spot(line_col(self.lines[i]["q"]), u)

    def _line_spot(self, col, u):
        shift = self._line_shift([u])
        if shift is None or np.abs(shift[0, col]).max() < 1e-4:
            return None
        spot = self._along(self._plain_grid(), [u])[0, col] + shift[0, col]
        return tuple(round(float(v), 4) for v in np.clip(spot, 0.0, [ETA_MAX, ZETA_MAX]))

    def line_place(self, i, j):
        """Místo (x, y, z) na pravém boku, kterým karoserie prochází v bodě j čáry i, než do ní zasáhnou podběhy a lem
        blatníku."""
        line = self.lines[i]
        return self.half_grid([self.x_of(line["knots"][j][0])], arches=False)[0, line_col(line["q"])]

    def line_fit(self, i, j, P):
        """Poloha (u, eta, zeta) bodu j čáry i, se kterou karoserie projde místem P = (x, y, z) na pravém boku. Krajní
        body zůstávají na koncích auta, ostatní mezi svými sousedy."""
        (x, y, z), pts, k = (float(v) for v in P), self.lines[i]["knots"], line_col(self.lines[i]["q"])
        u = pts[j][0]
        if 0 < j < len(pts) - 1:
            u = min(max(float(self.u_of(self.ring_of(x, z))), pts[j - 1][0] + LINE_DU), pts[j + 1][0] - LINE_DU)
        s = float(self.x_of(u))
        _xt, zt, _xb, zb = (float(v) for v in self.ring_frame(s))
        h = max(zt - zb, 0.2)
        zeta = min(max((z - zb) / h, 0.0), ZETA_MAX)
        E, G = self.profiles([s])[0, :, 0], self.half_grid([s], arches=False)[0]
        wide = E * self.bhalf(G[:, 0])
        m = k if wide[k] > 1.0 else int(np.argmax(wide))
        shrink = min(G[m, 1] / max(wide[m], 1e-6), 1.0)               # zaoblení konce v půdorysu povrch zužuje
        eta = max(y, 0.0) / max(float(self.bhalf(self.ring_x(s, zb + zeta * h))) * shrink, 1e-6)
        return u, min(eta, ETA_MAX), zeta

    def section_shift(self, i):
        """O kolik podélné čáry posouvají řídicí body průřezu i (n, 2) v normovaných souřadnicích."""
        pts, shift = np.asarray(self.stations[i]["pts"], float), self._line_shift(self.st_u[i:i + 1])
        if shift is None:
            return np.zeros_like(pts)
        return self._at_sample(shift[0], _sample_of(self.st_prof[i], pts))

    @staticmethod
    def _at_sample(V, f):
        return np.column_stack([np.interp(f, np.arange(PROFILE_N), V[:, c]) for c in (0, 1)])

    def to_section(self, i, y, z):
        """Místo (y, z) na povrchu karoserie v rovině průřezu i -> (eta, zeta) na samotném průřezu, tedy bez posunu
        podélnými čarami."""
        eta, zeta = self.from_world(self.station_x(i), y, z)
        shift = self._line_shift(self.st_u[i:i + 1])
        if shift is not None:
            shape = self._with_lines(self.st_u[i:i + 1], self.st_prof[i][None])[0]
            de, dz = self._at_sample(shift[0], _sample_of(shape, np.array([[eta, zeta]])))[0]
            eta, zeta = min(max(eta - de, 0.0), ETA_MAX), min(max(zeta - dz, 0.0), ZETA_MAX)
        return eta, zeta

    def half_grid(self, s, arches=True):
        """Povrch pravé poloviny auta na prstencích s: (len(s), PROFILE_N, 3), sloupec = pořád stejný vzorek průřezů.
        arches=False: bez podběhů a lemu blatníku."""
        s = np.atleast_1d(np.asarray(s, float))
        xt, zt, xb, zb = self.ring_frame(s)
        h, P = np.maximum(zt - zb, 0.2), self.profiles(s)
        X = xb[:, None] + np.clip(P[..., 1], 0.0, 1.0) * (xt - xb)[:, None]
        if arches:
            P = self._fender(X, P, zb, h)
        Z = zb[:, None] + P[..., 1] * h[:, None]
        G = np.stack([X, self._plan_round(X, P[..., 0] * self.bhalf(X), Z), Z], axis=-1)
        return self.apply_arches(G) if arches else G

    def line_curves(self):
        """Podélné čáry na povrchu pravého boku: [(body křivky (n, 3), její řídicí body (m, 3))]."""
        if "_curves" not in self.__dict__:
            self._curves, lines = [], self.line_offsets()
            if lines:
                at = [self.x_of([p[0] for p in q["pts"]]) for q in lines]
                s = np.unique(np.concatenate([np.linspace(*self.ring_range, 120)] + at))
                G = self.half_grid(s)
                self._curves = [(G[:, line_col(q["q"])], G[np.searchsorted(s, x), line_col(q["q"])])
                                for q, x in zip(lines, at)]
        return self._curves

    def surface_col(self, P):
        """Vzorek průřezu nad napojením na půdorys, který je na povrchu nejblíž bodu P: (vzorek, místo po délce u)."""
        s = float(np.clip(self.ring_of(P[0], P[2]), *self.ring_range))
        G = self.half_grid([s])[0, N_LOW - 1:]
        return (N_LOW - 1 + int(np.argmin(np.hypot(G[:, 1] - abs(P[1]), G[:, 2] - P[2]))), float(self.u_of(s)))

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
        x0, x1 = self.ring_range
        xs = x0 + (x1 - x0) * (1 - np.cos(np.pi * s)) / 2
        extra = [self.station_x(i) for i in range(len(self.st_u))]
        k = 1 - np.cos(np.linspace(0, np.pi / 2, 14 if coarse else 28))       # hustě u špičky
        for a, b_ in self.end_zones():
            extra.extend(a + (b_ - a) * k if a <= x0 + 1e-6 else b_ - (b_ - a) * k)
        for (Z, _lam), u, sg in zip(self._tilt or [], (self._u0, self._u1), (1.0, -1.0)):
            if Z > 0:                   # natáčení prstenců k šikmému konci
                extra.extend(u + sg * np.linspace(0.0, Z, 10 if coarse else max(24, int(Z / 3.0))))
        for cx, cz, rin, rout, yt in self.arch_params():
            n = 30 if coarse else 110
            for a, b_ in self._ring_spans(cx - rout - 3, cx + rout + 3, cz + rout):
                extra.extend(np.linspace(a, b_, int(round(n * np.clip((b_ - a) / (2 * rout + 6), 1.0, 2.0)))))
            if not coarse:              # svislé části obruby: hustší řezy (hrana podběhu bez zubů)
                for a, b_ in ((cx - rout - 0.5, cx - rin + 0.5), (cx + rin - 0.5, cx + rout + 0.5)):
                    for c, d in self._ring_spans(a, b_, cz + 0.7 * rin):
                        extra.extend(np.linspace(c, d, int(round(24 * np.clip((d - c) / (b_ - a), 1.0, 2.0)))))
        xs = np.sort(np.concatenate([xs, np.clip(extra, x0, x1)]))
        keep = np.r_[True, np.diff(xs) > 0.12]
        keep[-1] = True
        xs = xs[keep]
        if len(xs) > 2 and xs[-1] - xs[-2] <= 0.12:
            xs = np.delete(xs, -2)
        return xs

    def _ring_spans(self, a, b, z):
        """[(od, do)] jmenovitých poloh prstenců, které v pásu od spodku do výšky z procházejí úsekem x a–b. Mimo
        natáčení je to a–b."""
        if self._tilt is None:
            return [(a, b)]
        s = np.linspace(*self.ring_range, 1500)
        lo, hi = self.ring_x(s, -1e3), self.ring_x(s, z)
        m = np.nonzero((np.minimum(lo, hi) <= b) & (np.maximum(lo, hi) >= a))[0]
        if not len(m):
            return []
        c, d = float(s[m[0]]), float(s[m[-1]])
        return [(a, b)] if max(abs(c - a), abs(d - b)) < 0.5 else [(c, d)]

    def body_grid(self, xs=None, coarse=False, arches=True):
        """Body karoserie jako mřížka (len(xs), R, 3) – prstence průřezů po délce (arches=False: bez podběhů). xs jsou
        jmenovité polohy prstenců (u šikmého konce jsou natočené); svislé řezy v daných x dává slice_grid."""
        return self._rings(xs, coarse, arches)[0]

    def _rings(self, xs=None, coarse=False, arches=True, fender=True):
        """(mřížka jako body_grid, indexy hran v prstenci); fender=False: i bez lemu blatníku"""
        xs = self.mesh_xs(coarse=coarse) if xs is None else np.asarray(xs, float)
        xt, zt, xb, zb = self.ring_frame(xs)
        h, b, tilt = np.maximum(zt - zb, 0.2), self.bhalf(xs), np.abs(xt - xb) > 1e-9

        def place(P):
            """x a pološířka z půdorysu v bodech průřezů P (u svislých prstenců stačí jedna hodnota na prstenec)."""
            if not tilt.any():
                return xs[:, None], b[:, None]
            X, W = (np.repeat(v[:, None], P.shape[1], axis=1) for v in (xs, b))
            X[tilt] = xb[tilt, None] + np.clip(P[tilt, :, 1], 0.0, 1.0) * (xt - xb)[tilt, None]
            W[tilt] = self.bhalf(X[tilt])
            return X, W
        prof = self.profiles(xs)
        if fender:
            prof = self._fender(place(prof)[0], prof, zb, h)
        crease = np.array(self.creases, int)
        if coarse:
            keep = np.unique(np.r_[np.arange(0, PROFILE_N, 2), N_LOW - 1, PROFILE_N - 1, crease])
            prof, crease = prof[:, keep], np.searchsorted(keep, crease)
        prof, crease = self._refine_arch_band(*place(prof), prof, zb, h, 2 if coarse else 3, crease)
        X, W = place(prof)
        half_y = prof[:, :, 0] * W
        half_z = zb[:, None] + prof[:, :, 1] * h[:, None]
        left_y = -half_y[:, -2:0:-1]
        left_z = half_z[:, -2:0:-1]
        Y = np.hstack([half_y, left_y])
        Z = np.hstack([half_z, left_z])
        X = np.hstack([X, X[:, -2:0:-1]]) if X.shape[1] > 1 else np.repeat(X, Y.shape[1], axis=1)
        m = prof.shape[1]
        crease = sorted(set(crease.tolist()) | {2 * (m - 1) - c for c in crease.tolist() if 0 < c < m - 1})
        # zaoblení konců v půdorysu: bok se u čela / zádě stáhne dovnitř o δ (čtvrtkruh o poloměru r podle vodorovné
        # vzdálenosti od úsečky konce); zaoblení v boku dělají oblouky v obrysu (ztop / zbot)
        Y = self._plan_round(X, Y, Z)
        G = np.stack([X, Y, Z], axis=-1)
        if not arches:
            return G, crease
        # podběhy: přesný přechod (síť je v pásu oblouku zhuštěná, vyhlazování by hranu zubilo)
        G = self.apply_arches(G)
        # vyhlazení nesmí vrátit body do 2mm obálky kola: tvrdé omezení uvnitř r + mezera
        for cx, cz, rin, rout, yt in self.arch_params():
            rh = rin - max(float(self.arches.get("extra", 0.0)), 0.0) + 0.05
            m = np.hypot(G[..., 0] - cx, G[..., 2] - cz) < rh
            ay = np.abs(G[..., 1])
            G[..., 1] = np.where(m & (ay > yt), np.sign(G[..., 1]) * yt, G[..., 1])
        return G, crease

    def slice_grid(self, xs, arches=True):
        """Svislé příčné řezy karoserií v místech xs jako mřížka (len(xs), R, 3). Mimo šikmé konce jsou to rovnou
        prstence. U konce se řez skládá z bodů natočených prstenců ve stejném x; kde karoserie před x už skončila,
        uzavře ho vodorovná úsečka v rovině konce."""
        xs = np.atleast_1d(np.asarray(xs, float))
        if self._tilt is None:
            return self.body_grid(xs, arches=arches)
        (Zf, _), (Zr, _) = self._tilt
        L = self._u1 - self._u0
        zones = [(self._u0, self._u1)] if max(Zf, Zr) > 0.99 * L else [z for z, on in (
            ((self._u0, self._u0 + Zf), Zf > 0), ((self._u1 - Zr, self._u1), Zr > 0)) if on]
        which = np.full(len(xs), -1)
        for k, (a, b) in enumerate(zones):
            which[(xs > a if a > self._u0 else xs > -np.inf) & (xs < b if b < self._u1 else xs < np.inf)] = k
        if (which < 0).all():
            return self.body_grid(xs, arches=arches)
        dense = [np.linspace(a, b, int(np.clip((b - a) / 0.6, 40, 500))) for a, b in zones]
        G = self.body_grid(np.concatenate([np.clip(xs, *self.ring_range)] + dense), arches=arches)
        out, start = G[:len(xs)].copy(), len(xs)
        for k, s in enumerate(dense):
            D = G[start: start + len(s)]
            start += len(s)
            for i in np.nonzero(which == k)[0]:
                out[i] = self._zone_slice(D, xs[i])
        return out

    @staticmethod
    def _zone_slice(D, x):
        """Svislý řez v x sloupci mřížky D (n, R, 3) natočených prstenců."""
        X = D[:, :, 0]
        n, R = X.shape
        x = float(np.clip(x, X.min() + 1e-6, X.max() - 1e-6))
        low, col = X < x, np.arange(R)

        def cross(i, c):
            """Body sloupců c mezi prstenci i a i + 1 ve svislé rovině x."""
            P, Q = D[i, c], D[i + 1, c]
            t = (x - P[:, 0]) / np.where(np.abs(Q[:, 0] - P[:, 0]) > 1e-9, Q[:, 0] - P[:, 0], np.inf)
            return P + np.clip(t, 0.0, 1.0)[:, None] * (Q - P)
        up, down = low[:-1] & ~low[1:], ~low[:-1] & low[1:]
        out, gone = cross(np.argmax(up, axis=0), col), ~up.any(axis=0)
        if gone.any() and not gone.all():
            for f in np.nonzero(gone & ~np.roll(gone, 1))[0]:
                # souvislý úsek m sloupců od f, které rovinou x neprocházejí: řez tu uzavírá konec karoserie
                m = int(np.argmin(np.roll(gone, -f)))
                front = not low[0, f]
                ring, miss = (D[0], ~low[0]) if front else (D[-1], low[-1])
                path = []
                for start, step in ((f - 1, -1), (f + m, 1)):
                    k = (start + step * np.arange(R - m)) % R             # od kraje úseku dovnitř řezu
                    q = R - m if miss[k].all() else int(np.argmin(miss[k]))
                    # oblouk zaoblení přesahuje rovinu konce: sloupec ji protíná podruhé
                    part = cross(np.argmax(down[:, k[:q]], axis=0), k[:q])
                    if q < R - m:                                         # obrys konce protíná rovinu x
                        P, Q = ring[k[q]], ring[(k[q] - step) % R]
                        w = np.clip((x - P[0]) / (Q[0] - P[0]), 0.0, 1.0) if abs(Q[0] - P[0]) > 1e-9 else 0.0
                        part = np.vstack([part, P + w * (Q - P)])
                    path.append(part)
                    if q == R - m:
                        break
                path = np.vstack([path[0]] + [p[::-1] for p in path[1:]])
                a = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))]
                w = np.linspace(0.0, a[-1], m) if m > 1 else [0.5 * a[-1]]
                out[(f + np.arange(m)) % R] = np.column_stack([np.interp(w, a, path[:, q]) for q in range(3)])
        out[:, 0] = x
        return out

    def _refine_arch_band(self, X, W, prof, zb, h, k, crease):
        """Zhuštění průřezu (po obvodu) v pásu podběhů – hrana podběhu bez schodů.
        Horní oblouk (téměř vodorovná hrana) k×, zbytek výšky podběhu 2×. X, W = x a pološířka z půdorysu v bodech
        průřezů, crease = indexy hran; vrací (průřezy, indexy hran v nich)."""
        arches = self.arch_params()
        if not arches or k <= 1:
            return prof, crease
        hz = zb[:, None] + prof[:, :, 1] * h[:, None]
        hy = prof[:, :, 0] * W
        fac = np.ones(prof.shape[1], int)
        for cx, cz, rin, rout, yt in arches:
            side = (np.abs(X - cx) < rout + 3) & (hy > yt - 1)
            if not side.any():
                continue
            whole = (side & (hz > cz - rout - 2) & (hz < cz + rout + 2)).any(axis=0)
            top = (side & (hz > cz + 0.6 * rin) & (hz < cz + rout + 2)).any(axis=0)
            fac = np.maximum(fac, np.where(top, k, np.where(whole, min(k, 2), 1)))
        if fac.max() == 1:
            return prof, crease
        # dělení intervalu i..i+1 podle většího z faktorů krajních bodů
        seg = np.maximum(fac[:-1], fac[1:])
        pos = np.concatenate([np.linspace(i, i + 1, n, endpoint=False) for i, n in enumerate(seg)]
                             + [[prof.shape[1] - 1]])
        j = np.clip(np.floor(pos).astype(int), 0, prof.shape[1] - 2)
        f = (pos - j)[None, :, None]
        return prof[:, j] * (1 - f) + prof[:, j + 1] * f, np.searchsorted(pos, crease)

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
        """Síť karoserie (body, plochy pro PyVista). Podél ostrých hran a na okraji čela a zádě jsou body dvakrát, aby
        se plochy na obou stranách stínily každá zvlášť; kdo potřebuje uzavřenou síť, shodné body sloučí."""
        G, crease = self._rings(xs, coarse=coarse)
        nx, R, _ = G.shape
        pts = G.reshape(-1, 3)
        idx = np.arange(R)
        nxt = (idx + 1) % R
        faces = []
        if crease:
            twin = np.arange(R)                                   # druhá kopie sloupců na hranách
            twin[crease] = np.arange(len(crease))
            dup = np.zeros(R, bool)
            dup[crease] = True
            pts = np.vstack([pts, G[:, crease].reshape(-1, 3)])
        for i in range(nx - 1):
            a, c = i * R, (i + 1) * R
            if crease:                                            # plocha za hranou začíná jejími druhými body
                a2, c2 = (np.where(dup, nx * R + q * len(crease) + twin, q * R + idx) for q in (i, i + 1))
                faces.append(np.column_stack([np.full(R, 4), a2, a + nxt, c + nxt, c2]).ravel())
                continue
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
                G = self.slice_grid(xs, arches=False)
                ay = np.abs(G[..., 1])
                zin = np.where(ay > yt + 0.3, G[..., 2], -np.inf).max(axis=1)
                zout = np.where(ay > self.bhalf(xs)[:, None] - 1.0, G[..., 2], -np.inf).max(axis=1)
                nan = (lambda z: np.where(np.isfinite(z), z, np.nan))
                out.append((xs, nan(zin), nan(zout), a))
            cache[n] = out
        return cache[n]

    def tail(self):
        """Jak strmě se karoserie k zádi zužuje: {"roof" | "side" | "bottom": (největší sklon plochy k ose auta [°],
        x)} a "face": (sklon rovné plochy konce, 90 = svislá, x). Bere se zadní část auta od nejvyššího místa střechy
        (nejméně 45 % délky) bez podběhů, lemu blatníku a zaoblení hrany zádě; rozhoduje sklon, který překročí desetina
        obvodu dané plochy, a to v místě, kde mez (tail_max) překračuje nejvíc."""
        if "_tail" in self.__dict__:
            return self._tail
        L = self._u1 - self._u0
        sx, sz = self.silhouette_top(200)
        x0 = min(max(float(sx[int(np.argmax(sz))]), self._u0 + 0.2 * L), self._u1 - 0.45 * L)
        x1 = min(self.ring_range[1], self._u1 - self.round_reach(True))
        G = self._rings(np.linspace(x0, max(x1, x0 + 5.0), 72), coarse=True, arches=False, fender=False)[0]
        G = G[:, : G.shape[1] // 2 + 1]                         # pravá polovina, levá je stejná
        around, along = np.diff(G, axis=1), np.diff(G, axis=0)
        t, a = (around[1:] + around[:-1]) / 2, (along[:, 1:] + along[:, :-1]) / 2
        n = np.cross(t, a)
        ang = np.degrees(np.arcsin(np.clip(n[..., 0] / np.maximum(np.linalg.norm(n, axis=-1), 1e-12), -1.0, 1.0)))
        width = np.linalg.norm(t, axis=-1)
        X = (G[1:, 1:, 0] + G[:-1, :-1, 0]) / 2
        ny, nz = np.abs(n[..., 1]), n[..., 2]
        out = {}
        for name, m in (("roof", nz > ny), ("bottom", -nz > ny), ("side", np.abs(nz) <= ny)):
            w = np.where(m, width, 0.0)
            order = np.argsort(-ang, axis=1)
            share = np.cumsum(np.take_along_axis(w, order, 1), axis=1)
            k = np.argmax(share >= np.maximum(0.1 * share[:, -1:], 1e-9), axis=1)[:, None]
            top = np.take_along_axis(np.take_along_axis(ang, order, 1), k, 1)[:, 0]
            top = np.where(share[:, -1] > 3.0, top, 0.0)       # plocha užší než 3 mm nerozhoduje
            top = np.convolve(np.pad(top, 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid")
            i = int(np.argmax(top - self.tail_max(name, X.mean(axis=1))))
            out[name] = (max(float(top[i]), 0.0), float(np.average(X[i], weights=w[i])) if w[i].any() else x0)
        (xt, zt), (xb, zb) = self.top[-1], self._bot_knots[-1]
        out["face"] = (float(np.degrees(np.arctan2(zt - zb, abs(xt - xb)))), float(self._u1))
        self._tail = out
        return out

    def tail_max(self, part, x):
        """Nejvíc o kolik stupňů se plocha part ("roof", "side", "bottom") smí v místě x zužovat, aby na ní proud
        spolehlivě držel."""
        wheel = max((w[0] + w[2] for w in self.wheels), default=-np.inf)              # konec zadního kola
        return np.where((part == "side") & (np.asarray(x) > wheel), SIDE_MAX, TAIL_MAX)

    def _tail_curve(self, which):
        """Silueta střechy (which = "top"), spodek ("bottom") nebo půdorys ("plan") od nejširšího místa k zádi bez
        zaoblení její hrany: (x, poloha kladně ven z auta, sklon k ose auta [°], x konce). None, když je moc krátká."""
        if which == "plan":
            end = float(self._u1)
            x1 = end - (self.round_rear if self.round_rear >= ROUND_MIN else 0.0)
            xs = np.linspace(self.xf, x1, 300)
            z = self.bhalf(xs)
        else:
            end = float((self.top if which == "top" else self._bot_knots)[-1, 0])
            arc, piece = self._arcs[which][1], self._pieces[which][1]
            if arc is not None and self._tilt[1][0] > 0:
                x1 = float(arc[0][0])
            else:
                x1 = float(piece[0, 0]) if piece is not None and self.round_rear >= ROUND_MIN else end
            if which == "top":
                xs, z = self.silhouette_top(200)
            else:
                xs = np.linspace(self.xf, x1, 600)
                z = -self.zbot(xs)
        m = xs <= x1 + 1e-6
        x = np.linspace(max(float(xs[m][int(np.argmax(z[m]))]), self._u0 + 0.2 * (self._u1 - self._u0)), x1, 240)
        if x[-1] - x[0] < 3.0:
            return None
        v = np.interp(x, xs, z)
        return x, v, np.degrees(np.arctan(-np.gradient(v, x))), end

    def tail_angles(self, which, angles, least):
        """Místa, od kterých se křivka which (_tail_curve) zužuje k zádi strměji než pod danými úhly: [(úhel, x, z)],
        v půdorysu y místo z. Všechna patří k jednomu úseku, tomu nejstrmějšímu; posledních least mm před koncem
        nerozhoduje. Úhly, kterých křivka nedosáhne, chybí."""
        curve = self._tail_curve(which)
        if curve is None or curve[0][0] > curve[3] - least:
            return []
        x, v, slope, end = curve
        k, out = int(np.argmax(np.where(x <= end - least, slope, -np.inf))), []
        for a in angles:
            if slope[k] > a:
                i = int(np.append(-1, np.nonzero(slope[:k] <= a)[0])[-1]) + 1
                out.append((a, float(x[i]), float(-v[i] if which == "bottom" else v[i])))
        return out

    def tail_guide(self, which, spare=0.0):
        """Kudy by křivka which (_tail_curve) musela od místa, kde se začne k zádi zužovat víc, než proud udrží
        (tail_max zmenšené o spare stupňů), vést, aby na ní držel: (x od, z od, x do, z do, největší sklon křivky [°]),
        v půdorysu y místo z. None, když strmější není."""
        curve = self._tail_curve(which)
        if curve is None:
            return None
        x, v, slope, end = curve
        steep = np.nonzero(slope > self.tail_max("side" if which == "plan" else "roof", x) - spare + 0.5)[0]
        if not len(steep):
            return None
        a, b = float(x[steep[0]]), float(v[steep[0]])
        sg, limit = -1.0 if which == "bottom" else 1.0, (SIDE_MAX if which == "plan" else TAIL_MAX) - spare
        return a, sg * b, end, sg * (b - (end - a) * float(np.tan(np.radians(limit)))), float(slope.max())

    def round_reach(self, rear):
        """Jak daleko od konce karoserie sahá zaoblení jeho hrany [mm] (0 = ostrá hrana)."""
        r, k = (self.round_rear, 1) if rear else (self.round_front, 0)
        if r < ROUND_MIN:
            return 0.0
        end, reach = (self._u1 if rear else self._u0), r
        tilted = self._tilt is not None and self._tilt[k][0] > 0
        for which in ("top", "bottom"):
            arc, piece = self._arcs[which][k], self._pieces[which][k]
            if tilted and arc is not None:
                reach = max(reach, abs(float(arc[0][-1] - arc[0][0])))
            elif not tilted and piece is not None:
                reach = max(reach, abs(end - float(piece[0, 0] if rear else piece[-1, 0])))
        return reach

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
            s = xs if self._tilt is None else np.unique(np.r_[xs, np.linspace(*self.ring_range, n)])
            xt, zt, xb, zb = self.ring_frame(s)
            top = self.profiles(s)[:, :, 1].max(axis=1)
            zmax = zb + top * np.maximum(zt - zb, 0.2)
            if self._tilt is not None:                # za horním rohem šikmého konce vede silueta po jeho ploše
                q = np.maximum.accumulate(xb + np.minimum(top, 1.0) * (xt - xb))
                a, b = int(xb[0] < q[0] - 1e-6), int(xb[-1] > q[-1] + 1e-6)
                zmax = np.interp(xs, np.r_[xb[:a], q, xb[len(xb) - b:]], np.r_[zb[:a], zmax, zb[len(zb) - b:]])
            if len(_SIL) > 16:
                _SIL.clear()
            _SIL[key] = (xs, zmax)
        return _SIL[key]


_SIL = {}


def gentle_tail(design):
    """Pozvolný konec s ostrou hranou: upravená data etap {"side": …, "plan": …} (jen ty, které se mění). Body, které
    u zádě klesají pod čáru tail_guide, se na ni zvednou, v půdorysu rozšíří a u spodku sníží, zaoblení hrany zádě
    zmizí. Délka, příď, největší výška i šířka zůstanou. Rozhoduje sklon plochy (tail): v rozích průřezu se sklony
    střechy a boků sčítají, mez pro obrysy se proto zpřísňuje, dokud to pomáhá."""
    def fitted(spare):
        data = dict(design.data, side=copy.deepcopy(design.data["side"]), plan=copy.deepcopy(design.data["plan"]))
        data["side"]["round_rear"] = 0.0
        curves = [(which, pts, sg, float(np.tan(np.radians(limit - spare))), max(sg * float(q[1]) for q in pts))
                  for which, pts, sg, limit in (
                      ("top", data["side"]["top"], 1.0, TAIL_MAX), ("plan", data["plan"]["pts"], 1.0, SIDE_MAX),
                      ("bottom", data["side"]["bottom"], -1.0, TAIL_MAX))]
        for _ in range(60):
            d, moved = Design(data), False
            for which, pts, sg, k, most in curves:
                g = d.tail_guide(which, spare)
                if g is None:
                    continue
                X = np.array([float(d.x_of(q[0])) if which == "plan" else float(q[0]) for q in pts])
                late = np.nonzero(X > g[0] + 1e-6)[0]
                want = g[1] - sg * k * (X - g[0])
                have = np.interp(X, *d.silhouette_top(200)) if which == "top" else np.array([float(q[1]) for q in pts])
                up = np.where(sg * (want - have) > 0.02, want - have, 0.0)
                if len(late) and not up[late].any():            # strmý je jen kus křivky mezi body: zmírnit její tětivu
                    i = late[0]
                    dx = X[i] - X[max(i - 1, 0)]
                    up[i] = sg * max((np.tan(np.radians(g[4])) - k) * dx / 1.5, 0.1)
                for i in late:
                    v = min(float(np.ceil(sg * (float(pts[i][1]) + up[i]) * 10 - 1e-6)) / 10, most)
                    if up[i] and v > sg * float(pts[i][1]) + 1e-6:
                        pts[i][1] = sg * v + 0.0
                        moved = True
            if not moved:
                break
        d = Design(data)
        t = d.tail()
        return max(t[part][0] - float(d.tail_max(part, t[part][1])) for part in ("roof", "side", "bottom")), data

    best = None
    for spare in (0.5, 2.0, 3.5, 5.0):
        res = fitted(spare)
        if best is None or res[0] < best[0] - 0.3:
            best = res
        if best[0] <= 0.5:
            break
    return {k: best[1][k] for k in ("side", "plan") if best[1][k] != design.data[k]}


def deep(d):
    return copy.deepcopy(d)
