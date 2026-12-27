"""Tab Výsledky: stažení výsledků dávky, srovnání soustav (K, průtokový součinitel, průtok), řezy heatboxem
ve třech rovinách a 3D proudnice celou soustavou.

Veličiny (pro každý návrh a rychlost):
  ṁ      průtok vstupy [kg/s]
  Δp     hnací rozdíl tlaků = p0 vstupu − p výstupu (u více výstupů vážený průtokem) [Pa]
  u_ref  = ṁ / (ρ · A_ref), A_ref = otvor heatboxu Ø16
  K      = Δp / (½ ρ u_ref²)      součinitel ztrát celé soustavy – nižší = propustnější tvar
  φ      = u_ref / v∞            průtokový součinitel – podíl rychlosti volného proudu, který projde otvorem
"""
import gzip
import json
import os
import threading
import traceback

import numpy as np
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QStackedWidget, QTabWidget,
                               QVBoxLayout, QWidget)

from . import cfd_batch as cb
from .theme import K

SPEED_COLORS = {25.0: K["teal"], 35.0: K["acc"], 45.0: K["amber"]}
SERIES = [K["acc"], K["chan"], K["amber"], K["teal"], "#C77DDB", K["lime"], K["red"], "#E8E8E8", "#7FB7A8", "#D68A4A"]
FIELDS = {"velocity-magnitude": ("Rychlost |u|", "m/s"), "temperature": ("Teplota", "°C"),
          "pressure": ("Statický tlak", "Pa"), "total-pressure": ("Celkový tlak", "Pa"),
          "turb-kinetic-energy": ("Turbulentní energie k", "m²/s²")}
FIELD_SHIFT = {"temperature": -273.15}      # Fluent exportuje kelviny
HOT_FIELDS = {"heat-flux": ("Tepelný tok z povrchu", "W/m²"), "y-plus": ("y+ první buňky", "–")}


# ------------------------------------------------------------------ data
def load_item(batch, slug_):
    """{"info": case.json, "summary": summary.json nebo None, "dir": složka výsledků}."""
    d = cb.item_dir(batch, slug_)
    out = {"info": None, "summary": None, "dir": os.path.join(d, "results"), "slug": slug_}
    for name, key in (("case.json", "info"), (os.path.join("results", "summary.json"), "summary")):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    out[key] = json.load(fh)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
    try:                                # stav při stažení (run_item.sh): rozpracovaný výpočet nehlásit jako spadlý
        with open(os.path.join(out["dir"], "state.json"), encoding="utf-8") as fh:
            out["state"] = json.load(fh)
    except (OSError, ValueError):
        out["state"] = None
    if (out["state"] or {}).get("stage") in RUNNING_STAGES and out["summary"]:
        for c in out["summary"].get("cases", []):
            if c.get("transient_running"):
                c["_running"] = True
    return out


RUNNING_STAGES = ("meshing", "solving", "packing")     # state.json z run_item.sh: výpočet ještě běží


HB_KIND_LABEL = {"hotend": "s hotendem (nový heatbox)", "dutina": "prázdná dutina (starý heatbox)"}


def heatbox_kind(item):
    """S jakým heatboxem se návrh počítal: "hotend" nebo "dutina" (dávky bez údaje = starý heatbox)."""
    return ((item.get("info") or {}).get("heatbox") or {}).get("model", "dutina")


def download_state(batch):
    """(staženo, celkem, hotovo na clusteru a nestaženo) podle summary.json a posledního stavu dávky."""
    st = (batch.get("last_status") or {}).get("items") or {}
    have = ready = 0
    for it in batch["items"]:
        if os.path.isfile(os.path.join(cb.item_dir(batch, it["slug"]), "results", "summary.json")):
            have += 1
        else:
            s_ = (st.get(it["slug"]) or {}).get("state")
            ready += isinstance(s_, dict) and s_.get("stage") == "done"
    return have, len(batch["items"]), ready


def fin_heat(fin, q_iso, area_m2, k, dT):
    """Teplo, které odvede šroub jako žebro. CFD drží jeho povrch na teplotě bloku (Q_iso); vedení ocelí sníží
    teplotu ke konci: h = Q_iso / (A·ΔT), m = sqrt(h·P / (k·A_c)), Lc = L (+ A_c/P u volného konce),
    η = tanh(m·Lc) / (m·Lc), Q = η·Q_iso. Šroub je tenký a ocelový (Bi = h·r/k ~ 0,01), takže teplota napříč
    průřezem je stejná a rovnice žebra platí. Vrací (Q, η, h)."""
    A = area_m2 or fin.get("A_s_mm2", 0.0) * 1e-6
    if not (A > 0 and dT > 0 and q_iso > 0):
        return 0.0, None, None
    h = q_iso / (A * dT)
    if k <= 0:
        return 0.0, 0.0, h
    P, Ac, L = fin["P_mm"] * 1e-3, fin["A_c_mm2"] * 1e-6, fin["L_mm"] * 1e-3
    m = np.sqrt(h * P / (k * Ac))
    Lc = L + (Ac / P if fin.get("tip") == "free" else 0.0)
    eta = float(np.tanh(m * Lc) / (m * Lc)) if m * Lc > 1e-9 else 1.0
    return eta * q_iso, eta, h


def thermal_metrics(info, c, m_in, m_out, rho):
    """Přenos tepla z hotendu pro jeden případ (None u výpočtu bez energie – starší dávky průtoku).
    Q   teplo odvedené z bloku [W] = výkon topení potřebný k udržení 60 °C (to měří pravidla soutěže): povrch
        hotendu + šroub M5 jako žebro (fin_heat),
    G   tepelná vodivost soustavy Q / (T_bloku − T∞) [W/K] – nezávislá na teplotním rozdílu,
    h   střední součinitel přestupu tepla na povrchu hotendu [W/(m²·K)],
    eps účinnost využití vzduchu Q / (ṁ·cp·(T_bloku − T∞)) – 1 = vzduch odchází ohřátý na teplotu bloku,
    D   odhad odporu od vnitřního proudění [N] (hybnostní ztráta ṁ·v∞ − Σ(ṁ·u + p·A) na výstupech, výstupy
        ve směru proudu; bez vlivu na vnější obtékání), Q/D [W/N] – teplo na jednotku přidaného odporu."""
    th = c.get("thermal") or {}
    if th.get("q_hot") is None:
        return None
    ti = info.get("thermal") or {}
    Q_iso = abs(float(th["q_hot"]))                  # všechny teplé stěny v CFD (hotend + šroub na teplotě bloku)
    t_inf, t_hot = float(th.get("t_inf", 293.15)), float(th.get("t_hot", 333.15))
    dT = t_hot - t_inf
    qz = th.get("q_zones") or {}
    az = th.get("area_zones") or {}
    A_all = float(th.get("area_hot_m2") or 0.0)
    doubled = False
    if qz and not th.get("sum_fixed"):
        # Fluent 2025 R1 vrací u dotazu přes víc zón i jejich součet – solve.py do 19. 12. 2026 ho přičetl
        # k zónám, takže teplo i plocha teplých stěn vyšly dvakrát (bilance vzduchu sedí na součet po zónách)
        sz = sum(abs(float(v)) for v in qz.values())
        if sz > 0 and 1.8 < Q_iso / sz < 2.2:
            Q_iso, doubled = Q_iso / 2.0, True
        sa = sum(float(v) for v in az.values())
        if sa > 0 and 1.8 < A_all / sa < 2.2:
            A_all /= 2.0
    Q_hotend, Q_bolt, etas = Q_iso, None, []
    if qz.get("hotend"):
        f = Q_iso / sum(qz.values())                 # po zónách poslední hodnota, celek průměr posledních kontrol
        Q_hotend = qz["hotend"] * f
        Q_bolt = 0.0
        for fin in ti.get("fins") or []:
            qi = qz.get(fin["zone"])
            if qi:
                qf, eta, _h = fin_heat(fin, qi * f, (th.get("area_zones") or {}).get(fin["zone"]),
                                       float(ti.get("bolt_k") or 0.0), dT)
                Q_bolt += qf
                etas.append(eta)
    Q = Q_hotend + (Q_bolt or 0.0)
    cp = float(ti.get("cp") or 1006.43)
    # h̄ hotendu: jeho teplo na jeho plochu (plocha všech teplých stěn obsahuje i šroub)
    A = float(az.get("hotend") or 0.0) or A_all or float(ti.get("hot_area_mm2") or 0.0) * 1e-6
    b = c.get("boundaries") or {}
    pos = {n: v for n, v in m_out.items() if v > 0}
    mp = sum(pos.values())
    t_out = (sum(v * b.get(n, {}).get("t", np.nan) for n, v in pos.items()) / mp) if mp > 0 else np.nan
    q_air = th.get("q_air")
    areas = {bb["zone"]: float(bb.get("area_mm2") or 0.0) * 1e-6 for bb in info.get("bounds") or []}
    D = float(c["v"]) * m_in
    for n, me in m_out.items():
        Ae = areas.get(n, 0.0)
        if Ae <= 0:
            D = np.nan
            break
        pe = b.get(n, {}).get("ps", (c.get("p_out") or {}).get(n, 0.0))
        D -= me * abs(me) / (rho * Ae) + pe * Ae
    return {"Q": Q, "G": Q / dT if dT else np.nan, "h": Q_hotend / (A * dT) if A > 0 and dT else np.nan,
            "Q_hotend": Q_hotend, "Q_bolt": Q_bolt, "eta_bolt": [e for e in etas if e is not None],
            "eps": Q / (m_in * cp * dT) if m_in > 0 and dT else np.nan,
            "T_out": t_out - 273.15 if np.isfinite(t_out) else np.nan, "dT": dT,
            # bilance proti teplu, které v CFD skutečně dostal vzduch (šroub tam má teplotu bloku)
            "bal": abs(float(q_air) - Q_iso) / Q_iso if q_air is not None and Q_iso > 0 else None, "q_air": q_air,
            "D": D, "QD": Q / D if np.isfinite(D) and D > 0 else np.nan, "A_hot": A,
            "q_osc": th.get("q_osc"), "q_drift": th.get("q_drift"), "t_inf": t_inf - 273.15, "t_hot": t_hot - 273.15,
            "Q_steady": _halved(((c.get("steady") or {}).get("thermal") or {}).get("q_hot"), doubled),
            "doubled": doubled}


def _halved(v, doubled):
    return None if v is None else (abs(float(v)) / 2.0 if doubled else v)


def _finite(v, lim=1e6):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return False
    return bool(np.isfinite(v)) and abs(v) < lim


DIVERGED_FIELDS = "pole (řezy, mapa hotendu, objem, y+) jsou z divergovaného řešení a neplatí"


def step_runs(item):
    """Pokles reziduí v krocích dopočtů návrhu z results/log.solve (cfd_batch.step_residuals), jednou na návrh."""
    if "_steps" not in item:
        item["_steps"] = []
        p = os.path.join(item.get("dir") or "", "log.solve")
        if os.path.isfile(p):
            try:
                from .cfd_batch import step_residuals
                with open(p, encoding="utf-8", errors="replace") as fh:
                    item["_steps"] = step_residuals(fh.read())
            except Exception:  # noqa: BLE001
                pass
    return item["_steps"]


def _transient_info(tr, run=None):
    """Popis numeriky nestacionárního dopočtu do nápovědy (okno, krok, spřažení, iterace na krok, pokles reziduí
    v kroku z log.solve – run z step_runs)."""
    tr = tr or {}
    tau, dt = tr.get("tau"), tr.get("dt")
    parts = []
    win = tr.get("window_tau")
    if win is None and tau and dt and tr.get("window_steps"):
        win = tr["window_steps"] * dt / tau
    if win:
        parts.append("okno %.1f τ" % win)
    if tau and dt:
        parts.append("krok τ/%.0f" % (tau / dt))
    parts.append("%s, %s iterací na krok" % (tr.get("pv_scheme") or "SIMPLE", tr.get("inner") or 6))
    if run:
        from .cfd_batch import residual_text
        parts.append("rezidua v kroku klesnou: %s" % residual_text(run))
    return "Dopočet: " + ", ".join(parts) + "."


def effective_case(c):
    """(případ k vyhodnocení, stav): stav None = v pořádku; "steady_fallback" = nestacionární dopočet divergoval,
    hodnoty z ustáleného výpočtu (solve.py je uložil před dopočtem), exportovaná pole neplatí (dávky do 19. 12. 2026,
    kde solve.py divergenci nehlídal, a nové výpočty, u kterých nešlo obnovit ustálené řešení); "retried_steady" =
    divergoval i opakovaný opatrný dopočet, výsledek i pole jsou z obnoveného ustáleného řešení; "crashed" =
    výpočet spadl během dopočtu (Fluent skončil, časový limit) – hodnoty z ustáleného výpočtu, které solve.py zapsal
    před dopočtem (od 20. 12. 2026), pole se neuložila; "running" = totéž, ale výsledky se stáhly během výpočtu
    (state.json: dopočet ještě běží, load_item označí případ "_running"); "invalid" = divergoval už ustálený výpočet."""
    th = c.get("thermal") or {}

    def ok(cc):
        t = cc.get("thermal") or {}
        return _finite(cc.get("mdot_avg")) and (t.get("q_hot") is None or _finite(t["q_hot"]))

    st = c.get("steady") or {}
    if c.get("mode") == "transient" and not ok(c) and st and ok(st):
        c = dict(c, mode="steady", mdot_avg=st.get("mdot_avg"), mdot_osc=st.get("mdot_osc"),
                 converged=bool(st.get("converged")), boundaries=st.get("boundaries") or {},
                 thermal=dict(st.get("thermal") or th), yplus=None)
        c.pop("transient", None)
        c.pop("steady", None)
        return c, "steady_fallback"
    if not ok(c):
        return c, "invalid"
    if c.get("transient_running"):           # předběžný zápis solve.py před dopočtem: dopočet běží, nebo spadl
        return dict(c, yplus=None), "running" if c.get("_running") else "crashed"
    if c.get("diverged"):
        return dict(c, yplus=None), "steady_fallback"
    if c.get("transient_failed") and c.get("mode") != "transient":
        return c, "retried_steady"
    return c, None


FIELDS_WHY = {"steady_fallback": "nestacionární dopočet divergoval a uložená pole jsou z divergovaného řešení",
              "invalid": "výpočet diverguje",
              "crashed": "výpočet spadl během nestacionárního dopočtu a pole se neuložila (soubory ve složce jsou "
                         "ze staršího výpočtu)",
              "running": "při stažení ještě běžel nestacionární dopočet, pole se uloží až na konci výpočtu"}


def fields_invalid(item, case):
    """Proč exportovaná pole případu (řezy, hotend, objem) neplatí (text), nebo None."""
    c = next((c for c in ((item or {}).get("summary") or {}).get("cases", []) if c["name"] == case), None)
    return FIELDS_WHY.get(effective_case(c)[1]) if c is not None else None


def metrics(item):
    """Odvozené veličiny pro každý případ: [dict]."""
    info, summ = item["info"], item["summary"]
    if not info or not summ:
        return []
    hot = heatbox_kind(item) == "hotend"
    rho = float(info.get("rho", 1.204))
    a_ref = float(info.get("a_ref_mm2", np.pi * 64)) * 1e-6
    inlets = list((summ.get("inlets") or {}).keys())
    outlets = list((summ.get("outlets") or {}).keys())
    out = []
    for c0 in summ.get("cases", []):
        c, div = effective_case(c0)
        b = c.get("boundaries") or {}
        m_last = sum(abs(b.get(n, {}).get("mdot", 0.0)) for n in inlets)
        # kmitajici proudeni: prumer poslednich 200 iteraci, jinak posledni hodnota
        m_in = abs(c["mdot_avg"]) if c.get("mdot_avg") else m_last
        # výstup: kladně = vzduch odchází (Fluent počítá odtok záporně); záporně = výstupem vzduch nasává
        m_out = {n: -float(b.get(n, {}).get("mdot", 0.0)) for n in outlets}
        mo = sum(m_out.values())
        p_out = c.get("p_out") or {}
        pos = {n: max(v, 0.0) for n, v in m_out.items()}
        mp = sum(pos.values())
        p_mw = (sum(pos[n] * p_out.get(n, 0.0) for n in outlets) / mp) if mp > 0 else \
            (np.mean([p_out.get(n, 0.0) for n in outlets]) if outlets else 0.0)
        small = 0.02 * m_last if m_last > 0 else 1e-6     # pod 2 % průtoku = výstup prakticky bez proudu
        warn = ["%s nasává (%.2f g/s)" % (_zone_short(n), -v * 1000) for n, v in m_out.items() if v < -small]
        warn += ["%s téměř bez průtoku" % _zone_short(n) for n, v in m_out.items() if abs(v) <= small]
        tr = c.get("transient") or {}
        new_tr = "avg_converged" in tr                   # dopočet od 20. 12. 2026 (Coupled, okno do ustálení průměru)
        if c.get("mode") == "transient":
            pv = tr.get("pv_scheme")
            if not new_tr:
                warn.append("dopočet běžel se SIMPLE a %s iteracemi na krok (kroky nedopočítané) – časový průměr je "
                            "orientační" % (tr.get("inner") or 6))
            elif pv and str(pv).lower() != "coupled":
                warn.append("dopočet běžel se %s (%s iterací na krok)" % (pv, tr.get("inner")))
            if new_tr and not tr["avg_converged"]:
                warn.append("průměr se ani za %.1f τ neustálil (posun %.1f %%)" % (
                    tr.get("window_tau") or 0, 100 * (tr.get("avg_drift") or 0)))
            elif not new_tr and tr.get("drift") is not None and tr["drift"] >= 0.02:
                warn.append("průměr ještě driftuje o %.1f %%" % (100 * tr["drift"]))
        for n, v in m_out.items():                       # zrcadlená dvojice výstupů souměrného kanálu
            z = m_out.get(n + "_zrc")
            if z is None or n.endswith("_zrc") or v <= small or z <= small:   # nasávání / bez proudu hlásí výše
                continue
            tot = abs(v) + abs(z)
            if tot > 0 and abs(v - z) / tot > ASYM_TOL:
                warn.append("%s / zrc. nesouměrně %.0f : %.0f %%" % (_zone_short(n), 100 * v / tot, 100 * z / tot))
        if div == "steady_fallback":
            warn.insert(0, "nestacionární dopočet divergoval – Q a průtok z ustáleného výpočtu (bez průměru v čase, "
                           "Q obvykle o 0–6 %% nižší); %s" % DIVERGED_FIELDS)
        elif div == "crashed":
            warn.insert(0, "výpočet spadl během nestacionárního dopočtu – Q a průtok z ustáleného výpočtu (bez průměru "
                           "v čase, Q obvykle o 0–6 % nižší); řezy, mapa hotendu a objem se neuložily")
        elif div == "running":
            warn.insert(0, "při stažení ještě běžel nestacionární dopočet – zatím Q a průtok z ustáleného výpočtu (bez "
                           "průměru v čase, Q obvykle o 0–6 % nižší); po dokončení výsledky stáhni znovu")
        elif div == "retried_steady" and any(f.get("error") for f in c0.get("transient_failed") or []):
            warn.insert(0, "nestacionární dopočet skončil chybou (%s) – výsledek z ustáleného výpočtu (bez průměru "
                           "v čase, Q obvykle o 0–6 %% nižší)" % next(
                               f["error"] for f in c0["transient_failed"] if f.get("error"))[:120])
        elif div == "retried_steady":
            warn.insert(0, "nestacionární dopočet divergoval i opatrněji – výsledek z ustáleného výpočtu (bez průměru "
                           "v čase, Q obvykle o 0–6 % nižší)")
        elif div == "invalid":
            warn.insert(0, "výpočet diverguje – výsledek neplatí")
        th = thermal_metrics(info, c, m_in, m_out, rho) if div != "invalid" else None
        if th is not None:
            if th["bal"] is not None and th["bal"] > 0.03:
                warn.append("energetická bilance nesedí o %.0f %%" % (100 * th["bal"]))
            if c.get("mode") == "transient" and not new_tr and th.get("q_drift") is not None and th["q_drift"] >= 0.02:
                warn.append("teplo ještě driftuje o %.1f %%" % (100 * th["q_drift"]))
        elif hot and div != "invalid":
            warn.append("výsledek bez přenosu tepla")
        yp_hot = ((c.get("yplus") or {}).get("hotend") or {}).get("max")
        if yp_hot is not None and yp_hot > 3.0:          # přestup tepla chce první buňku v podvrstvě (y+ ~ 1)
            warn.append("y+ na hotendu až %.1f – zjemni mezní vrstvu" % yp_hot)
        if div == "invalid":
            m_in = float("nan")
        dp = float(c["p0_in"]) - p_mw
        u = m_in / (rho * a_ref) if m_in > 0 else 0.0
        K_ = dp / (0.5 * rho * u * u) if u > 0 else float("nan")
        # skutečná ztráta celkového tlaku mezi vstupem a výstupy (plošné průměry z Fluentu)
        p0_in_avg = np.mean([b.get(n, {}).get("p0", np.nan) for n in inlets]) if inlets else np.nan
        p0_out_avg = (sum(pos[n] * b.get(n, {}).get("p0", np.nan) for n in outlets) / mp) if mp > 0 else np.nan
        out.append({"name": c["name"], "v": float(c["v"]), "q": float(c["q"]), "mdot": m_in, "mdot_out": m_out,
                    "imbalance": abs(m_in - mo) / m_in if m_in > 0 else np.nan, "dp": dp, "u_ref": u, "K": K_,
                    "phi": u / float(c["v"]) if c["v"] else np.nan, "converged": bool(c.get("converged")),
                    "osc": c.get("mdot_osc"),
                    "iterations": c.get("iterations"), "dp0_loss": p0_in_avg - p0_out_avg,
                    "warn": warn, "files": c.get("files") or [], "mode": c.get("mode", "steady"),
                    "drift": (c.get("transient") or {}).get("drift"), "reasons": c.get("reasons") or [],
                    "tr_info": _transient_info(c.get("transient"), next(
                        (r for r in reversed(step_runs(item)) if r["case"] == c["name"]
                         and r["robust"] == bool((c.get("transient") or {}).get("robust"))), None))
                    if c.get("mode") == "transient" else "",
                    "mdot_steady": (c.get("steady") or {}).get("mdot_avg"), "thermal": th,
                    "flow_conv": c.get("flow_converged"), "diverged": div,
                    "retried": bool(c0.get("transient_failed")) and c.get("mode") == "transient",
                    # rychlost ve středu dutiny jen u prázdné dutiny (s hotendem je střed v bloku)
                    "u_hb": None if hot or div else hb_point_velocity(item, c["name"])})
    return out


ASYM_TOL = 0.15        # zrcadlené výstupy, jejichž průtoky se liší víc (vůči součtu), se hlásí jako nesouměrné


HB_POINT_R = 2.5       # poloměr okolí středu heatboxu, ze kterého se průměruje rychlost v bodě [mm]
_POINT_CACHE = {}


def hb_point_velocity(item, case):
    """Rychlost |u| [m/s] ve středu dutiny heatboxu z řezu středem (uzly do HB_POINT_R, vážené vzdáleností).
    Řezy jdou středem dutiny, takže stačí jeden; výsledek se pamatuje podle souboru a času změny."""
    hc = (item.get("info") or {}).get("hb_center")
    if hc is None:
        return None
    path = next((p for p in (os.path.join(item["dir"], "slice_%s_%s.csv" % (ax, case)) for ax in "xyz")
                 if os.path.isfile(p)), None)
    if path is None:
        return None
    key = (path, os.path.getmtime(path))
    if key not in _POINT_CACHE:
        val = None
        try:
            d = read_fluent_ascii(path)
            r = np.linalg.norm(_xyz(d) - np.asarray(hc, float), axis=1)
            U = field_of(d, "velocity-magnitude")
            for rad in (HB_POINT_R, 2 * HB_POINT_R):
                near = r < rad
                if near.any():
                    val = float(np.average(U[near], weights=1.0 / (r[near] + 0.3)))
                    break
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        _POINT_CACHE[key] = val
    return _POINT_CACHE[key]


def _zone_short(z):
    return z.replace("outlet_", "").replace("_zrc", " zrc.").upper().replace(" ZRC.", " zrc.")


def bc_suffix(info):
    """Výstupy s jinou podmínkou než výchozí Cp 0 (např. "K3 Cp -0.20") – odliší varianty stejné soustavy."""
    out = []
    for b in (info or {}).get("bounds") or []:
        bc = b.get("bc")
        if b.get("role") != "outlet" or not bc or (bc.get("type", "cp") == "cp" and not float(bc.get("value") or 0.0)):
            continue
        val = float(bc.get("value") or 0.0)
        out.append("%s %s" % (b.get("label", b.get("zone", "")).replace("outlet_", ""),
                              ("%g Pa" % val) if bc.get("type") == "p" else "Cp %+.2f" % val))
    return ", ".join(out)


def short_batch(bid):
    """20261207_134413 -> 07.12. 13:44"""
    try:
        return "%s.%s. %s:%s" % (bid[6:8], bid[4:6], bid[9:11], bid[11:13])
    except Exception:  # noqa: BLE001
        return bid


def read_fluent_ascii(path):
    """Fluent ASCII export (čárky, hlavička se jmény veličin) nebo jeho .npz z clusteru -> {jméno: pole}."""
    if path.endswith(".npz"):
        with np.load(path) as z:
            return {k: np.asarray(z[k], float) for k in z.files}
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt", errors="replace") as fh:
        head = fh.readline()
        names = [h.strip() for h in head.strip().split(",")]
        data = np.loadtxt(fh, delimiter=",", ndmin=2)
    names = names[:data.shape[1]]
    return {n: data[:, i] for i, n in enumerate(names)}


_MESH_CACHE = {}


def slice_mesh(item, axis):
    """Síť v rovině řezu (results/slicemesh_<osa>.npz, od 20. 12. 2026): (body [mm] (N, 3), počty vrcholů
    mnohoúhelníků, propojení) nebo None. Mnohoúhelníky jsou průřezy buněk sítě rovinou řezu v okolí heatboxu."""
    path = os.path.join(item["dir"], "slicemesh_%s.npz" % axis)
    if not os.path.isfile(path):
        return None
    key = (path, os.path.getmtime(path))
    if key not in _MESH_CACHE:
        val = None
        try:
            with np.load(path) as z:
                P = np.asarray(z["points"], float) * 1000.0
                cnt = np.asarray(z["counts"], int)
                conn = np.asarray(z["conn"], int)
            if len(cnt) and cnt.sum() == len(conn) and (not len(conn) or conn.max() < len(P)):
                val = (P, cnt, conn)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        _MESH_CACHE[key] = val
    return _MESH_CACHE[key]


def _mesh_keep(Q, cnt, conn, box):
    """Které mnohoúhelníky sítě řezu (aspoň trojúhelník) mají těžiště v obdélníku box (u, v v souřadnicích panelu)."""
    ends = np.cumsum(cnt)
    starts = ends - cnt
    keep = cnt >= 3
    if box is not None:
        cen = np.add.reduceat(Q[conn], starts, axis=0) / cnt[:, None]
        keep &= (cen[:, 0] >= box[0]) & (cen[:, 0] <= box[1]) & (cen[:, 1] >= box[2]) & (cen[:, 1] <= box[3])
    return keep, starts


def _project(P, proj):
    o, eu, ev = (np.asarray(x, float) for x in proj)
    return np.column_stack([(P - o) @ eu, (P - o) @ ev])


def _valid_tris(Q, tris):
    """Jen trojúhelníky s platnou topologií pro matplotlib: síť řezu ze standardní sítě (dávka 20. 12. 2026) má
    desítky zdvojených mnohoúhelníků, opakované vrcholy a nulové plochy; hrana, kterou sdílí dva trojúhelníky ve stejném
    směru (nebo víc než dva), rozbije sousednost a tricontourf se v ní zacyklí (okno CFD zamrzlo). Trojúhelníky se
    otočí proti směru hodinových ručiček (jako v matplotlib) a vypustí se ty, jejichž orientovaná hrana se opakuje –
    zůstane po nich díra o velikosti buňky."""
    tris = np.asarray(tris, np.int64)
    if not len(tris):
        return tris
    t = tris[(tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])]
    a = Q[t]
    cross = (a[:, 1, 0] - a[:, 0, 0]) * (a[:, 2, 1] - a[:, 0, 1]) - (a[:, 2, 0] - a[:, 0, 0]) * (a[:, 1, 1] - a[:, 0, 1])
    ok = np.abs(cross) > max(1e-9 * float(np.median(np.abs(cross))) if len(cross) else 0.0, 1e-14)
    t, cross = t[ok], cross[ok]
    t = np.where((cross < 0)[:, None], t[:, [0, 2, 1]], t)
    n = np.int64(len(Q))
    de = np.concatenate([t[:, 0] * n + t[:, 1], t[:, 1] * n + t[:, 2], t[:, 2] * n + t[:, 0]])
    _, inv, cnt = np.unique(de, return_inverse=True, return_counts=True)
    bad = (cnt[inv] > 1).reshape(3, -1).any(axis=0)
    return t[~bad]


def mesh_triangles(mesh, proj, box=None):
    """Mnohoúhelníky sítě řezu rozložené na trojúhelníky (vějířem z prvního vrcholu; průřezy buněk jsou konvexní):
    (uzly v souřadnicích panelu (N, 2), trojúhelníky (M, 3) – indexy uzlů, nejdelší hrana buňky p99 [mm])."""
    P, cnt, conn = mesh
    Q = _project(P, proj)
    keep, starts = _mesh_keep(Q, cnt, conn, box)
    s, n = starts[keep], cnt[keep]
    nt = n - 2
    first = np.repeat(s, nt)
    off = np.arange(int(nt.sum())) - np.repeat(np.cumsum(nt) - nt, nt) + 1
    tris = _valid_tris(Q, np.column_stack([conn[first], conn[first + off], conn[first + off + 1]]))
    nxt = np.arange(len(conn)) + 1                       # hrany mnohoúhelníků: vrchol -> další (poslední -> první)
    nxt[np.cumsum(cnt) - 1] = starts
    L = np.hypot(*(Q[conn[nxt]] - Q[conn]).T)
    lmax = np.maximum.reduceat(L, starts)[keep]
    return Q, tris, float(np.percentile(lmax, 99)) if len(lmax) else 0.0


def mesh_values(X, Y, F, Q, tol=1e-3):
    """Hodnoty pole v uzlech sítě řezu Q (N, 2) [mm]: Fluent zapisuje řez v týchž uzlech (v testu 20. 12. 2026
    shoda ~1e-6 mm), takže se každý uzel spáruje s nejbližším bodem řezu (X, Y) do tol [mm]. Nespárované uzly
    (mimo vybrané body řezu) NaN."""
    q = np.floor(np.column_stack([X, Y]) / tol).astype(np.int64)
    m = np.floor(np.asarray(Q, float) / tol).astype(np.int64)
    lo = np.minimum(q.min(axis=0), m.min(axis=0)) - 1
    q -= lo
    m -= lo
    W = int(max(q[:, 1].max(), m[:, 1].max())) + 2
    kq = q[:, 0] * W + q[:, 1]
    order = np.argsort(kq, kind="stable")
    ks = kq[order]
    Fa = np.asarray(F, float)
    v = np.full(len(m), np.nan)
    best = np.full(len(m), np.inf)
    for dx in (-1, 0, 1):                       # sousední buňky mřížky – bod těsně za hranou zaokrouhlení
        for dy in (-1, 0, 1):
            km = (m[:, 0] + dx) * W + (m[:, 1] + dy)
            i = np.clip(np.searchsorted(ks, km), 0, len(ks) - 1)
            idx = np.flatnonzero(ks[i] == km)
            jj = order[i[idx]]
            dd = np.hypot(X[jj] - Q[idx, 0], Y[jj] - Q[idx, 1])
            ok = (dd < best[idx]) & (dd <= tol)
            best[idx[ok]] = dd[ok]
            v[idx[ok]] = Fa[jj[ok]]
    return v


def mesh_path(mesh, proj, box=None):
    """Síť řezu v souřadnicích panelu jako jedna cesta ze společných hran (kreslí se rychle i při statisících
    buněk): (matplotlib Path, počet buněk). proj = (počátek, osa u, osa v) [mm], box = (umin, umax, vmin, vmax) –
    jen buňky, jejichž těžiště leží uvnitř."""
    from matplotlib.path import Path
    P, cnt, conn = mesh
    o, eu, ev = (np.asarray(x, float) for x in proj)
    Q = np.column_stack([(P - o) @ eu, (P - o) @ ev])
    ends = np.cumsum(cnt)
    starts = ends - cnt
    keep = np.ones(len(cnt), bool)
    if box is not None:
        cen = np.add.reduceat(Q[conn], starts, axis=0) / cnt[:, None]
        keep = (cen[:, 0] >= box[0]) & (cen[:, 0] <= box[1]) & (cen[:, 1] >= box[2]) & (cen[:, 1] <= box[3])
    nxt = np.arange(len(conn)) + 1
    nxt[ends - 1] = starts                      # poslední vrchol mnohoúhelníku -> první
    sel = np.repeat(keep, cnt)
    a, b = conn[sel], conn[nxt[sel]]
    lo, hi = np.minimum(a, b).astype(np.int64), np.maximum(a, b).astype(np.int64)
    key = np.unique(lo * len(P) + hi)           # každá hrana jednou (sdílí ji dvě sousední buňky)
    e = np.column_stack([key // len(P), key % len(P)])
    codes = np.tile(np.array([Path.MOVETO, Path.LINETO], np.uint8), len(e))
    return Path(Q[e].reshape(-1, 2), codes), int(keep.sum())


def _xyz(d):
    keys = [k for k in d if k.endswith("x-coordinate")], [k for k in d if k.endswith("y-coordinate")], \
        [k for k in d if k.endswith("z-coordinate")]
    if not all(keys):
        raise ValueError("v exportu chybí souřadnice")
    return np.column_stack([d[keys[0][0]], d[keys[1][0]], d[keys[2][0]]]) * 1000.0      # m -> mm


def field_of(d, name):
    for k in d:
        if k.strip() == name:
            return d[k]
    raise KeyError(name)


def _gap_triangles(tri, X, Y, lim=2.5):
    """Maska trojúhelníků, které přemosťují mezeru bez dat (u okraje dutiny, u otvorů): nejdelší hrana delší než
    lim (2,5 mm; se sítí řezu podle největších buněk – hrubé jádro hexcore má buňky až ~3 mm) a zároveň 6× medián hran. Místní měřítko tu nejde použít – rovina otočeného heatboxu řeže kvádrovou
    síť šikmo a body leží v řadách (hustě v řadě, řady po velikosti buňky)."""
    t = tri.triangles
    e = tri.edges
    Le = np.hypot(X[e[:, 0]] - X[e[:, 1]], Y[e[:, 0]] - Y[e[:, 1]])
    longest = np.max([np.hypot(X[t[:, a]] - X[t[:, b]], Y[t[:, a]] - Y[t[:, b]])
                      for a, b in ((0, 1), (1, 2), (2, 0))], axis=0)
    return longest > max(lim, 6.0 * float(np.median(Le)))


SOLID_ZONES = ("hotend", "hb_wires", "hb_bolt", "hb_bolt_top", "hb_bolt_bot")
_SOLID_CACHE = {}


def solid_triangles(item):
    """Trojúhelníky pevných dílů v heatboxu (hotend, dráty, šroub) z geometry/system.stl -> (n, 3, 3) nebo None."""
    stl = os.path.join(os.path.dirname(item["dir"]), "geometry", "system.stl")
    if not os.path.isfile(stl):
        return None
    key = (stl, os.path.getmtime(stl))
    if key not in _SOLID_CACHE:
        pts, on = [], False
        with open(stl, errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if s.startswith("endsolid"):
                    on = False
                elif s.startswith("solid"):
                    on = s[5:].strip() in SOLID_ZONES
                elif on and s.startswith("vertex"):
                    pts.append(s[6:])
        T = np.array(" ".join(pts).split(), float).reshape(-1, 3, 3) if pts else np.zeros((0, 3, 3))
        _SOLID_CACHE.clear()
        _SOLID_CACHE[key] = T
    return _SOLID_CACHE[key]


def section_paths(T, origin, normal, e1, e2, c0):
    """Obrysy pevných dílů v rovině řezu: průnik trojúhelníků T (n, 3, 3) s rovinou (bod, normála) sešitý do
    smyček -> [matplotlib Path] v souřadnicích roviny ((Q − c0)·e1, (Q − c0)·e2)."""
    from matplotlib.path import Path
    if T is None or not len(T):
        return []
    d = (T - origin) @ normal
    d = np.where(np.abs(d) < 1e-9, 1e-9, d)
    pos = d > 0
    cr = pos.any(axis=1) & ~pos.all(axis=1)
    T, d = T[cr], d[cr]
    if not len(T):
        return []
    M, Ps = [], []
    for a, b in ((0, 1), (1, 2), (2, 0)):
        M.append((d[:, a] > 0) != (d[:, b] > 0))
        t = d[:, a] / (d[:, a] - d[:, b])
        Ps.append(T[:, a] + t[:, None] * (T[:, b] - T[:, a]))
    M, Ps = np.stack(M, axis=1), np.stack(Ps, axis=1)
    first = np.argsort(~M, axis=1, kind="stable")[:, :2]
    S = Ps[np.arange(len(T))[:, None], first]                  # úsečky (n, 2, 3)
    S2 = np.stack([(S - c0) @ e1, (S - c0) @ e2], axis=-1)      # (n, 2, 2)
    keys = np.round(S2 / 1e-4).astype(np.int64)
    ids = {}
    seg = []
    for (ka, kb) in zip(map(tuple, keys[:, 0]), map(tuple, keys[:, 1])):
        ia, ib = ids.setdefault(ka, len(ids)), ids.setdefault(kb, len(ids))
        if ia != ib:
            seg.append((ia, ib))
    xy = np.zeros((len(ids), 2))
    for k, i in ids.items():
        xy[i] = np.asarray(k, float) * 1e-4
    adj = {}
    for s, (a, b) in enumerate(seg):
        adj.setdefault(a, []).append(s)
        adj.setdefault(b, []).append(s)
    used = np.zeros(len(seg), bool)
    paths = []
    for s0 in range(len(seg)):
        if used[s0]:
            continue
        used[s0] = True
        a, b = seg[s0]
        loop = [a, b]
        while True:                                            # pokračovat od konce, dokud to jde
            nxt = next((s for s in adj.get(loop[-1], []) if not used[s]), None)
            if nxt is None:
                break
            used[nxt] = True
            u, v = seg[nxt]
            loop.append(v if u == loop[-1] else u)
            if loop[-1] == loop[0]:
                break
        if len(loop) >= 3:
            paths.append(Path(xy[loop], closed=True))
    return paths


def inside_solids(paths, Q):
    """Body Q (n, 2) uvnitř některého obrysu pevného dílu. Sjednocení, ne sudý/lichý počet: hotend je blok
    s topnou patronou a snímačem jako samostatnými tělesy, jejichž obrysy se překrývají."""
    out = np.zeros(len(Q), bool)
    for p in paths:
        ext = p.get_extents()
        m = ~out & (Q[:, 0] >= ext.x0) & (Q[:, 0] <= ext.x1) & (Q[:, 1] >= ext.y0) & (Q[:, 1] <= ext.y1)
        if m.any():
            out[m] = p.contains_points(Q[m])
    return out


def _axis_plane(P, k):
    """Rovina řezu kolmá na osu auta k body P (souřadnice v rovině = souřadnice auta)."""
    e = np.eye(3)
    o = np.zeros(3)
    o[k] = float(np.mean(P[:, k]))
    ia, ib = [i for i in range(3) if i != k]
    return o, e[k], e[ia], e[ib], np.zeros(3)


# ------------------------------------------------------------------ osy heatboxu (otočený heatbox)
VEL = ("x-velocity", "y-velocity", "z-velocity")
_FRAME_CACHE = {}
_VOL_CACHE = {}


def _stl_block(path, solid):
    """Trojúhelníky jednoho bloku 'solid <jméno>' z ASCII STL -> pole (n, 3, 3)."""
    pts, on = [], False
    with open(path, errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if s.startswith("endsolid"):
                if on:
                    break
            elif s.startswith("solid"):
                on = s[5:].strip() == solid
            elif on and s.startswith("vertex"):
                pts.append(s.split()[1:4])
    return np.asarray(pts, float).reshape(-1, 3, 3)


def _axes_from_normals(T):
    """Osy kvádru z normál jeho stěn (nejčastější směr podle plochy, pak kolmý na něj). Sloupce matice = osy
    přiřazené ke x, y, z auta co nejblíž (nejmenší otočení), pravotočivé. None, když to nejde."""
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    a = np.linalg.norm(N, axis=1)
    ok = a > 1e-12
    N, a = N[ok] / a[ok, None], a[ok]
    idx = np.argsort(a)[::-1][:400]
    N, a = N[idx], a[idx]
    if len(N) < 3:
        return None
    score = (np.abs(N @ N.T) > 0.998) @ a

    def best(mask):
        if not mask.any():
            return None
        s = np.where(mask, score, -1.0)
        return N[int(np.argmax(s))]
    d1 = best(np.ones(len(N), bool))
    d2 = best(np.abs(N @ d1) < 0.05)
    if d2 is None:
        return None
    d3 = np.cross(d1, d2)
    D = [d1, d2, d3 / np.linalg.norm(d3)]
    from itertools import permutations
    perm = max(permutations(range(3)), key=lambda p: sum(abs(D[p[i]][i]) for i in range(3)))
    A = np.column_stack([D[perm[i]] * (1.0 if D[perm[i]][i] >= 0 else -1.0) for i in range(3)])
    if np.linalg.det(A) < 0:
        j = int(np.argmin(np.abs(np.diag(A))))
        A[:, j] *= -1.0
    return A


def hb_frame(item):
    """Osy dutiny heatboxu: {"c" střed [mm], "A" sloupce = osy x′ y′ z′ v souřadnicích auta, "half" poloviční
    rozměry, "rotated", "exact"}. Novější dávky je mají v case.json; u starších se odhadnou ze stěn heatboxu
    v system.stl (half pak = vnější obrys). None = neznámé (bere se, že heatbox není otočený)."""
    info = item.get("info") or {}
    fr = info.get("hb_frame")
    if fr:
        return {"c": np.asarray(fr["center"], float), "A": np.asarray(fr["axes"], float).T,
                "half": np.asarray(fr["half"], float), "rotated": bool(fr.get("rotated")), "exact": True,
                "rot": fr.get("rot")}
    hc = info.get("hb_center")
    stl = os.path.join(os.path.dirname(item["dir"]), "geometry", "system.stl")
    if hc is None or not os.path.isfile(stl):
        return None
    key = (stl, os.path.getmtime(stl))
    if key not in _FRAME_CACHE:
        fr = None
        try:
            T = _stl_block(stl, "heatbox")
            A = _axes_from_normals(T) if len(T) else None
            if A is not None:
                c = np.asarray(hc, float)
                fr = {"c": c, "A": A, "half": np.abs((T.reshape(-1, 3) - c) @ A).max(axis=0),
                      "rotated": not np.allclose(np.abs(A), np.eye(3), atol=1e-4), "exact": False, "rot": None}
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        _FRAME_CACHE[key] = fr
    return _FRAME_CACHE[key]


def volume_file(item, case):
    return next((os.path.join(item["dir"], f) for f in ("volume_%s.npz" % case, "volume_%s.csv.gz" % case,
                                                        "volume_%s.csv" % case)
                 if os.path.isfile(os.path.join(item["dir"], f))), None)


_VOLCHK = {}


def volume_gap(P, bounds, n_min=5000, tol=5.0):
    """Proč objemová data (body P v mm) nepokrývají soustavu: málo uzlů, nebo vstup / výstup (středy z case.json)
    leží mimo jejich obálku. None = v pořádku."""
    P = np.asarray(P, float)
    if len(P) < n_min:
        return "jen %d uzlů" % len(P)
    lo, hi = P.min(axis=0) - tol, P.max(axis=0) + tol
    out = [b.get("label") or b.get("zone") for b in bounds or [] if b.get("center") is not None
           and (np.any(np.asarray(b["center"], float) < lo) or np.any(np.asarray(b["center"], float) > hi))]
    return ("%d uzlů, nepokrývají %s" % (len(P), ", ".join(map(str, out[:4])))) if out else None


def volume_incomplete(item, case):
    """Objemová data, která nepokrývají celou soustavu: text důvodu, jinak None. Export do 20. 12. 2026 u sítí
    s dalšími vnitřními zónami z mezní vrstvy (hotend.1:21073, interior-19777.1 …) zapsal jen ty – stovky až tisíce
    uzlů kolem hotendu místo celé soustavy."""
    path = volume_file(item, case)
    if path is None:
        return None
    key = (path, os.path.getmtime(path))
    if key not in _VOLCHK:
        try:
            _VOLCHK[key] = volume_gap(_xyz(read_fluent_ascii(path)), (item.get("info") or {}).get("bounds"))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            _VOLCHK[key] = None
    return _VOLCHK[key]


def volume_plane(item, case, fr, k, step=0.5):
    """Řez dutinou kolmý na osu k heatboxu, dopočítaný z objemových dat (jen rychlost; jádro Gauss).
    -> (u, v, rychlosti v osách auta (n, 3)) v rovině os heatboxu, nebo None."""
    path = volume_file(item, case)
    if path is None or volume_incomplete(item, case):
        return None
    import pyvista as pv
    key = (path, os.path.getmtime(path), tuple(np.round(fr["c"], 3)))
    if key not in _VOL_CACHE:
        d = read_fluent_ascii(path)
        P = _xyz(d)
        Vw = np.column_stack([field_of(d, n) for n in VEL])
        m = np.all(np.abs((P - fr["c"]) @ fr["A"]) <= fr["half"] + 3.0, axis=1)
        if m.sum() < 50:
            _VOL_CACHE[key] = None
        else:
            cloud = pv.PolyData(P[m])
            cloud["vel"] = Vw[m]
            h = (np.prod(2 * (fr["half"] + 3.0)) / m.sum()) ** (1 / 3)
            _VOL_CACHE[key] = (cloud, h)
        if len(_VOL_CACHE) > 6:
            _VOL_CACHE.pop(next(iter(_VOL_CACHE)))
    got = _VOL_CACHE[key]
    if got is None:
        return None
    cloud, h = got
    ia, ib = [i for i in range(3) if i != k]
    us = np.arange(-fr["half"][ia] - 1.0, fr["half"][ia] + 1.0 + 1e-9, step)
    vs = np.arange(-fr["half"][ib] - 1.0, fr["half"][ib] + 1.0 + 1e-9, step)
    GU, GV = [g.ravel() for g in np.meshgrid(us, vs)]
    W = fr["c"] + GU[:, None] * fr["A"][:, ia] + GV[:, None] * fr["A"][:, ib]
    out = pv.PolyData(W).interpolate(cloud, radius=1.5 * h, sharpness=2.0, strategy="null_value",
                                     null_value=np.nan)
    vel = np.asarray(out["vel"], float)
    ok = np.isfinite(vel).all(axis=1)
    return GU[ok], GV[ok], vel[ok]


# ------------------------------------------------------------------ grafy
def _mpl():
    import matplotlib
    matplotlib.use("QtAgg")
    matplotlib.rcParams["font.family"] = ["Segoe UI", "DejaVu Sans"]       # stejné písmo jako zbytek aplikace
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
    from matplotlib.figure import Figure
    return Figure, FigureCanvasQTAgg


def style_axes(ax, title=None):
    ax.set_facecolor(K["bg"])
    for sp in ax.spines.values():
        sp.set_color(K["line"])
    ax.tick_params(colors=K["muted"], labelsize=8)
    ax.xaxis.label.set_color(K["muted"])
    ax.yaxis.label.set_color(K["muted"])
    ax.grid(True, color=K["line"], linewidth=0.6, alpha=0.8)
    ax.set_axisbelow(True)
    if title:
        ax.set_title(title, color=K["text"], fontsize=9.5, loc="left", pad=8)


NAV_TIPS = {"Home": "Původní zobrazení", "Back": "Předchozí zobrazení", "Forward": "Další zobrazení",
            "Pan": "Posun tažením (levé tlačítko), zvětšení pravým", "Zoom": "Přiblížit výběrem obdélníku",
            "Save": "Uložit obrázek"}


class Plot(QWidget):
    def __init__(self, parent=None, size=(6, 4), toolbar=False):
        super().__init__(parent)
        Figure, Canvas = _mpl()
        self.fig = Figure(figsize=size, facecolor=K["panel"])
        self.canvas = Canvas(self.fig)
        self.canvas.setStyleSheet("background: %s;" % K["panel"])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.toolbar = None
        if toolbar:                     # lupa a posun (řezy: kontrola sítě až po mezní vrstvu)
            from matplotlib.backends.backend_qtagg import NavigationToolbar2QT
            self.toolbar = NavigationToolbar2QT(self.canvas, self)
            for act in list(self.toolbar.actions()):
                if act.text() in ("Subplots", "Customize"):
                    self.toolbar.removeAction(act)
                elif act.text() in NAV_TIPS:
                    act.setToolTip(NAV_TIPS[act.text()])
            self.toolbar.setStyleSheet("background: %s; border: none;" % K["panel"])
            lay.addWidget(self.toolbar)
            self.canvas.mpl_connect("scroll_event", self._scroll_zoom)
        lay.addWidget(self.canvas)

    def _scroll_zoom(self, ev):
        """Kolečko myši: přiblížení / oddálení kolem kurzoru v grafu, nad kterým je myš."""
        ax = ev.inaxes
        if ax is None or ev.xdata is None:
            return
        f = 0.8 if ev.button == "up" else 1.25
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        ax.set_xlim(ev.xdata - (ev.xdata - x0) * f, ev.xdata + (x1 - ev.xdata) * f)
        ax.set_ylim(ev.ydata - (ev.ydata - y0) * f, ev.ydata + (y1 - ev.ydata) * f)
        self.canvas.draw_idle()

    def reset_nav(self):
        """Po novém vykreslení: tlačítko Původní zobrazení vede na nové grafy."""
        if self.toolbar is not None:
            try:
                self.toolbar.update()
            except Exception:  # noqa: BLE001
                pass

    def draw(self):
        try:
            self.fig.tight_layout()
        except Exception:  # noqa: BLE001
            pass
        self.canvas.draw_idle()
        self.reset_nav()


# ------------------------------------------------------------------ tab
class Job(QObject):
    done = Signal(object, object)
    progress = Signal(str)
    fraction = Signal(float)          # 0..1 pro ukazatel průběhu

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn

    def start(self):
        def work():
            try:
                self.done.emit(self.fn(self.progress.emit), None)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.done.emit(None, e)
        threading.Thread(target=work, daemon=True).start()
        return self


FLOW_HEAD = ["Návrh", "v∞", "ṁ [g/s]", "u střed HB", "φ", "K", "Δp [Pa]", "Ztráta p0 [Pa]", "Výstupy [g/s]",
             "Iterace", "Kolísání ṁ", "Výsledek", "Upozornění"]
THERM_HEAD = ["Návrh", "v∞", "Q [W]", "šroub [W]", "G [W/K]", "h̄ [W/m²K]", "ε", "T výst. [°C]", "ṁ [g/s]", "K", "D chl. [mN]",
              "Q/D [W/N]", "Bilance", "Iterace", "Kolísání Q", "Výsledek", "Upozornění"]
THERM_TIPS = {
    "Q [W]": "Teplo odvedené z bloku hotendu = výkon topení potřebný k udržení bloku na teplotě (pravidla měří "
             "právě tento výkon, víc = víc bodů za chlazení). Povrch hotendu + šroub M5. U dopočtu v čase časový "
             "průměr.",
    "šroub [W]": "Část Q, kterou odvede šroub M5 zašroubovaný v bloku jako žebro: CFD drží jeho povrch na teplotě "
                 "bloku, vedení oceli se započítá účinností žebra η = tanh(m·L)/(m·L) (v závorce). Materiál šroubu "
                 "se volí v Nastavení.",
    "h̄ [W/m²K]": "Střední součinitel přestupu tepla na povrchu hotendu (blok, patrona, snímač; bez šroubu).",
    "G [W/K]": "Tepelná vodivost soustavy Q / (T bloku − T vzduchu). Nezávisí na zvoleném teplotním rozdílu – "
               "Q při jiné teplotě okolí ≈ G · (60 °C − T okolí).",
    "ε": "Účinnost využití vzduchu Q / (ṁ · cp · ΔT). 1 = vzduch odchází ohřátý na teplotu bloku; malá hodnota "
         "= vzduch hotend z velké části obtéká – stojí za to proud víc nasměrovat na blok.",
    "T výst. [°C]": "Hmotnostně vážená střední teplota vzduchu na výstupech.",
    "D chl. [mN]": "Odhad odporu, který přidá vnitřní proudění: hybnostní ztráta ṁ·v∞ − Σ(ṁ·u + p·A) na výstupech "
                   "(výstupy ve směru proudu, bez vlivu na vnější obtékání karoserie).",
    "Q/D [W/N]": "Odvedené teplo na jednotku přidaného odporu – kompromis mezi body za chlazení a za odpor.",
    "Bilance": "Rozdíl tepla z hotendu a tepla, které odnese vzduch výstupy (kontrola výpočtu, má být do ~2 %).",
    "Kolísání Q": "Kolísání odvedeného tepla během posledních kontrol (ustálený výpočet) nebo pásmo 5–95 % "
                  "v čase (dopočet v čase).",
}

CMP_NOTES = {
    "thermal": "Hlavní výsledek je Q – výkon topení, který blok hotendu potřebuje k udržení teploty (blok má pevnou "
               "teplotu, dráty, šroub a stěny heatboxu jsou adiabatické). Pravidla rychlost měření chlazení neuvádějí, "
               "proto se počítají všechny rychlosti. Body za chlazení i za odpor jsou poměrné k nejlepšímu týmu – Q/D "
               "ukazuje, kolik tepla soustava odvede na jednotku odporu, který přidá. K = Δp / (½ρu²) k otvoru Ø16. "
               "Výstupy: kladně = vzduch odchází, záporně = nasává.",
    "front": "Na frontě je návrh, ke kterému není žádný jiný s aspoň stejným teplem a menším odporem. D je tu jen "
             "odhad: nebere směr ani profil proudu na výstupu a vliv na obtékání karoserie, skutečný odpor dá až CFD "
             "celého auta. Rozdíly tepla do 2 % jsou v mezích nejistoty výpočtu. Klik na bod vyznačí návrh v tabulce.",
    "flow": "K = Δp / (½ρu²) se vztahuje k otvoru heatboxu Ø16 a hnacímu rozdílu tlaků Δp = p0 vstupu − p výstupu. "
            "Nižší K = propustnější soustava; φ = u_ref / v∞ je podíl rychlosti volného proudu, který projde otvorem. "
            "Pro porovnání tvarů rozhoduje K (při stejném Cp0 a Cp výstupu i φ). Výstupy: kladně = vzduch odchází, "
            "záporně = výstup vzduch nasává. Starší výpočet průtoku se starým heatboxem (prázdná dutina) – bez přenosu "
            "tepla.",
}


class ResultsTab(QWidget):
    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        from .cooling_dialog import LIST_CSS, TAB_CSS, _section, _table
        from .pareto import FrontChart
        from .widgets import segment
        self.ctrl = ctrl
        self.batches = []
        self.items = {}
        self.jobs = []
        self._closing = False
        self.stream_cache = {}
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- levý panel: dávka a návrhy
        left = QWidget()
        left.setFixedWidth(260)
        # pozadí jen panelu samotného – pravidlo bez selektoru by se dědilo do tlačítek a přebilo jejich barvy
        left.setObjectName("ResultsLeft")
        left.setAttribute(Qt.WA_StyledBackground, True)
        left.setStyleSheet("#ResultsLeft { background: %s; }" % K["panel"])
        lv = QVBoxLayout(left)
        lv.setContentsMargins(12, 10, 12, 10)
        lv.setSpacing(6)
        lv.addWidget(_section("Dávky (zaškrtnuté = načtené)"))
        self.batch_list = QListWidget()
        self.batch_list.setStyleSheet(LIST_CSS)
        self.batch_list.setMaximumHeight(132)
        self.batch_list.setToolTip("Zaškrtni víc dávek a návrhy ze všech se objeví ve srovnání. Klik na dávku "
                                   "ukáže její nastavení.")
        lv.addWidget(self.batch_list)
        brow = QHBoxLayout()
        brow.addStretch(1)
        self.del_btn = QPushButton("Smazat dávku…")
        self.del_btn.setToolTip("Smaže označenou dávku ze složky cfd_batches a volitelně i z clusteru")
        self.del_btn.clicked.connect(self.delete_batch)
        brow.addWidget(self.del_btn)
        lv.addLayout(brow)
        self.batch_info = QLabel()
        self.batch_info.setWordWrap(True)
        self.batch_info.setStyleSheet("color: %s;" % K["dim"])
        lv.addWidget(self.batch_info)
        nrow = QHBoxLayout()
        nrow.setSpacing(4)
        nrow.addWidget(_section("Návrhy (ve srovnání)"), 1)
        self.all_chk = QCheckBox("Vše")
        self.all_chk.setTristate(True)
        self.all_chk.setToolTip("Zaškrtne nebo odškrtne všechny návrhy ze zaškrtnutých dávek")
        self.all_chk.clicked.connect(self._check_all)
        nrow.addWidget(self.all_chk)
        lv.addLayout(nrow)
        self.list = QListWidget()
        self.list.setStyleSheet(LIST_CSS)
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lv.addWidget(self.list, 1)
        vr = QHBoxLayout()
        vr.addWidget(QLabel("Objemová data"))
        self.with_volume = QComboBox()
        self.with_volume.addItem("nestahovat", "none")
        self.with_volume.addItem("jen prostřední rychlost", "mid")
        self.with_volume.addItem("všechny rychlosti", "all")
        self.with_volume.setToolTip("Rychlostní pole celé soustavy pro 3D proudnice – desítky MB na případ.")
        vr.addWidget(self.with_volume, 1)
        lv.addLayout(vr)
        self.dl_btn = QPushButton("Stáhnout výsledky")
        self.dl_btn.setProperty("primary", True)
        self.dl_btn.setMinimumHeight(30)
        self.dl_btn.setCursor(Qt.PointingHandCursor)
        # i během stahování čitelné (výchozí vypnutý stav primárního tlačítka je skoro neviditelný)
        self.dl_btn.setStyleSheet("QPushButton:disabled { background: %s; color: %s; border: 1px solid %s; }"
                                  % (K["sel"], K["muted"], K["teal"]))
        lv.addWidget(self.dl_btn)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(True)
        self.bar.setFixedHeight(16)
        self.bar.setStyleSheet("QProgressBar { background: %s; border: 1px solid %s; border-radius: 3px; color: %s; "
                               "font-size: 10px; text-align: center; } QProgressBar::chunk { background: %s; "
                               "border-radius: 2px; }" % (K["bg"], K["line"], K["text"], K["acc_dim"] if "acc_dim" in K
                                                          else K["teal"]))
        self.bar.hide()
        lv.addWidget(self.bar)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: %s;" % K["muted"])
        lv.addWidget(self.status)
        root.addWidget(left)
        sep = QWidget()
        sep.setFixedWidth(1)
        sep.setStyleSheet("background: %s;" % K["line"])
        root.addWidget(sep)

        # --- pravá část: podtaby
        self.sub = QTabWidget()
        self._slices_dirty = True       # řezy se kreslí, až když je jejich tab vidět (update_slices)
        self.sub.setDocumentMode(True)
        self.sub.setStyleSheet(TAB_CSS)
        root.addWidget(self.sub, 1)

        # srovnání
        cmp_w = QWidget()
        cv = QVBoxLayout(cmp_w)
        cv.setContentsMargins(14, 8, 14, 10)
        cv.setSpacing(6)
        self.chart_mode = "bars"                         # nebo "front" (jen výpočty s přenosem tepla)
        seg, self.chart_btns = segment((
            ("bars", "Sloupce", "Teplo, teplo na jednotku odporu a využití vzduchu pro každý návrh"),
            ("front", "Paretova fronta", "Teplo proti odporu vnitřního proudění: které návrhy nejde zlepšit v jednom, "
                                         "aniž by se zhoršilo druhé")), self._set_chart_mode, self.font())
        self.fr_label, self.fr_speed = QLabel("Rychlost"), QComboBox()
        self.fr_label.setStyleSheet("color: %s;" % K["muted"])
        self.chart_row = QWidget()
        row = QHBoxLayout(self.chart_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for w in (seg, self.fr_label, self.fr_speed):
            row.addWidget(w)
        row.addStretch(1)
        cv.addWidget(self.chart_row)
        bars = QWidget()
        top = QHBoxLayout(bars)
        top.setContentsMargins(0, 0, 0, 0)
        self.plot_K = Plot(size=(6, 3.4))
        self.plot_phi = Plot(size=(6, 3.4))
        self.plot_m = Plot(size=(5, 3.4))
        top.addWidget(self.plot_K, 4)
        top.addWidget(self.plot_phi, 4)
        top.addWidget(self.plot_m, 3)
        self.plot_front = Plot(size=(6, 3.4))
        self.front = FrontChart(self.plot_front, self._pick_row, comma=False)
        self._front_timer = QTimer(self, singleShot=True, timeout=self.draw_front)
        self.plot_front.canvas.mpl_connect("resize_event", lambda _e: self._front_timer.start(80))
        self.charts = QStackedWidget()
        self.charts.addWidget(bars)
        self.charts.addWidget(self.plot_front)
        cv.addWidget(self.charts, 3)
        self.cmp_table = _table(FLOW_HEAD, stretch=len(FLOW_HEAD) - 1)
        self.cmp_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.cmp_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.cmp_table.horizontalHeader().setHighlightSections(False)
        self.cmp_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.cmp_data, self.cmp_rows = [], []            # návrhy v grafech, (návrh, rychlost) řádků tabulky
        self._bars_dirty = False
        cmp_w.installEventFilter(self)                   # výška tabulky podle okna (_fit_table)
        self.cmp_mode = None
        cv.addWidget(self.cmp_table, 2)
        self.cmp_note = QLabel()
        self.cmp_note.setWordWrap(True)
        self.cmp_note.setStyleSheet("color: %s;" % K["dim"])
        cv.addWidget(self.cmp_note)
        self.sub.addTab(cmp_w, "Srovnání")

        # řezy
        sl_w = QWidget()
        sv = QVBoxLayout(sl_w)
        sv.setContentsMargins(14, 8, 14, 10)
        sr = QHBoxLayout()
        self.sl_item = QComboBox()
        self.sl_case = QComboBox()
        self.sl_field = QComboBox()
        for k, (lab, unit) in FIELDS.items():
            self.sl_field.addItem("%s [%s]" % (lab, unit), k)
        self.sl_vec = QCheckBox("Vektory rychlosti v rovině")
        self.sl_vec.setChecked(True)
        self.sl_mesh = QCheckBox("Síť výpočtu")
        self.sl_mesh.setToolTip("Obrysy buněk sítě v rovině řezu (průřezy buněk), přes barevné pole. Přiblížení "
                                "kolečkem myši nebo lupou nad grafy – vidět je i mezní vrstva u stěn.\nJen výpočty "
                                "od 20. 12. 2026 (starší výsledky síť v řezech nemají).")
        for w, lab in ((self.sl_item, "Návrh"), (self.sl_case, "Případ"), (self.sl_field, "Veličina")):
            sr.addWidget(QLabel(lab))
            sr.addWidget(w, 1 if w is self.sl_item else 0)
        sr.addWidget(self.sl_vec)
        sr.addWidget(self.sl_mesh)
        sv.addLayout(sr)
        self.plot_sl = Plot(size=(12, 4.2), toolbar=True)
        sv.addWidget(self.plot_sl, 1)
        self.sl_note = QLabel("Řezy středem dutiny heatboxu: rovina x (pohled zepředu), y (z boku), z (shora). "
                              "Prázdná místa jsou hotend, dráty a šroub. U starého heatboxu (prázdná dutina) kroužek "
                              "= bod, ve kterém se měří rychlost ve středu heatboxu. Přiblížení kolečkem myši nebo "
                              "lupou nad grafy (domeček = původní zobrazení).")
        self.sl_note.setWordWrap(True)
        self.sl_note.setStyleSheet("color: %s;" % K["dim"])
        sv.addWidget(self.sl_note)
        self.sub.addTab(sl_w, "Řezy heatboxem")

        # povrch hotendu: kde blok odevzdává teplo
        ht_w = QWidget()
        htv = QVBoxLayout(ht_w)
        htv.setContentsMargins(0, 0, 0, 0)
        htv.setSpacing(0)
        hbar = QWidget()
        hh = QHBoxLayout(hbar)
        hh.setContentsMargins(14, 6, 14, 6)
        self.ht_item = QComboBox()
        self.ht_case = QComboBox()
        self.ht_field = QComboBox()
        for k, (lab, unit) in HOT_FIELDS.items():
            self.ht_field.addItem("%s [%s]" % (lab, unit), k)
        self.ht_field.setToolTip("Tepelný tok: kudy blok odevzdává teplo (kam míří proud). y+: kontrola mezní "
                                 "vrstvy na hotendu – pro přestup tepla má být kolem 1 (do ~5).")
        for w, lab in ((self.ht_item, "Návrh"), (self.ht_case, "Případ"), (self.ht_field, "Veličina")):
            hh.addWidget(QLabel(lab))
            hh.addWidget(w, 1 if w is self.ht_item else 0)
        htv.addWidget(hbar)
        self.ht_info = QLabel()
        self.ht_info.setStyleSheet("color: %s; padding: 0 14px 4px 14px;" % K["muted"])
        self.ht_info.setWordWrap(True)
        htv.addWidget(self.ht_info)
        self.ht_holder = QVBoxLayout()
        htv.addLayout(self.ht_holder, 1)
        self.ht_view = None
        self._ht_shown = None
        self.sub.addTab(ht_w, "Hotend")

        # proudnice
        st_w = QWidget()
        stv = QVBoxLayout(st_w)
        stv.setContentsMargins(0, 0, 0, 0)
        stv.setSpacing(0)
        bar = QWidget()
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(14, 6, 14, 6)
        self.st_item = QComboBox()
        self.st_case = QComboBox()
        self.st_n = QComboBox()
        for n in (150, 300, 600):
            self.st_n.addItem("%d proudnic" % n, n)
        self.st_n.setCurrentIndex(1)
        self.st_color = QComboBox()
        self.st_color.addItem("barva: rychlost", "|u|")
        self.st_color.addItem("barva: teplota", "T")
        self.st_color.setToolTip("Teplota jen u výpočtů s přenosem tepla (objemová data stažená po 13. 12. 2026)")
        self._st_last = None
        self.st_btn = QPushButton("Spočítat proudnice")
        self.st_btn.setProperty("primary", True)
        for w, lab in ((self.st_item, "Návrh"), (self.st_case, "Případ")):
            bh.addWidget(QLabel(lab))
            bh.addWidget(w, 1 if w is self.st_item else 0)
        bh.addWidget(self.st_n)
        bh.addWidget(self.st_color)
        bh.addWidget(self.st_btn)
        self.st_info = QLabel()
        self.st_info.setStyleSheet("color: %s;" % K["muted"])
        bh.addWidget(self.st_info, 1)
        stv.addWidget(bar)
        self.st_holder = QVBoxLayout()
        stv.addLayout(self.st_holder, 1)
        self.st_view = None
        self.sub.addTab(st_w, "3D proudnice")

        self.batch_list.itemChanged.connect(self._batches_checked)
        self.batch_list.currentItemChanged.connect(lambda *_: self._show_batch_info())
        self.list.itemChanged.connect(lambda *_: (self._sync_all_chk(), self.update_compare()))
        self.fr_speed.currentIndexChanged.connect(lambda *_: self._front_timer.start(0))
        self.cmp_table.itemSelectionChanged.connect(lambda: self.front.select(self._front_key()))
        self.dl_btn.clicked.connect(self.download)
        for w in (self.sl_item, self.sl_case, self.sl_field):
            w.currentIndexChanged.connect(self.update_slices)
        self.sl_vec.toggled.connect(self.update_slices)
        self.sl_mesh.toggled.connect(self.update_slices)
        self.sl_item.currentIndexChanged.connect(lambda *_: self._fill_cases(self.sl_item, self.sl_case))
        self.st_item.currentIndexChanged.connect(lambda *_: self._fill_cases(self.st_item, self.st_case, volume=True))
        self.st_btn.clicked.connect(self.compute_streamlines)
        self.st_color.currentIndexChanged.connect(lambda *_: self._st_last and self.show_streamlines(*self._st_last))
        for w in (self.ht_case, self.ht_field):
            w.currentIndexChanged.connect(self.update_hotend)
        self.ht_item.currentIndexChanged.connect(lambda *_: self._fill_cases(self.ht_item, self.ht_case))
        self.sub.currentChanged.connect(self._sub_changed)
        self.reload()

    # ------------------------------------------------------------ dávky
    def activated(self):
        self.reload(keep=True)

    def reload(self, bid=None, keep=False):
        """Znovu načte seznam dávek. bid: dávka, která má být zaškrtnutá (po stažení);
        keep: ponechat zaškrtnuté dávky (jinak jen nejnovější)."""
        checked = set(self.checked_ids()) if keep or bid else set()
        if isinstance(bid, str):
            checked.add(bid)
        cur = self.batch_list.currentItem().data(Qt.UserRole) if self.batch_list.currentItem() else None
        self.batches = cb.list_batches()
        if not checked and self.batches:
            checked = {self.batches[0]["id"]}
        self.batch_list.blockSignals(True)
        self.batch_list.clear()
        for b in self.batches:
            have, n, ready = download_state(b)
            if have == n and n:
                txt, col, tip = "staženo", K["acc"], "Všechny výsledky jsou stažené."
            elif have:
                txt, col, tip = "staženo %d/%d" % (have, n), K["amber"], "Stažená je jen část návrhů."
            else:
                txt, col, tip = "nestaženo", K["dim"], "Výsledky zatím nejsou stažené."
            if ready:
                tip += " Na clusteru je podle posledního stavu hotových dalších %d – stáhni výsledky." % ready
            src = b.get("source") or {}
            if src.get("kind") == "novy_heatbox":
                txt += " · přepočet"
                tip += ("\nPřepočet s novým heatboxem – geometrie kanálů z dávek %s."
                        % ", ".join(short_batch(x) for x in src.get("from", [])))
            elif src.get("kind") == "prepocet":
                txt += " · přepočet"
                tip += ("\nPřepočet dávky %s s aktuálními skripty (nová síť i výpočet)."
                        % ", ".join(short_batch(x) for x in src.get("from", [])))
            li = QListWidgetItem("%s · %d návrhů · %s" % (short_batch(b["id"]), n, txt))
            li.setData(Qt.UserRole, b["id"])
            li.setForeground(QColor(col))
            li.setToolTip("%s\n%s" % (b["id"], tip))
            li.setFlags(li.flags() | Qt.ItemIsUserCheckable)
            li.setCheckState(Qt.Checked if b["id"] in checked else Qt.Unchecked)
            self.batch_list.addItem(li)
            if b["id"] == (cur or (bid if isinstance(bid, str) else None)):
                self.batch_list.setCurrentItem(li)
        if self.batch_list.currentItem() is None and self.batch_list.count():
            self.batch_list.setCurrentRow(0)
        self.batch_list.blockSignals(False)
        self._batches_checked()

    def checked_ids(self):
        return [self.batch_list.item(i).data(Qt.UserRole) for i in range(self.batch_list.count())
                if self.batch_list.item(i).checkState() == Qt.Checked]

    def checked_batches(self):
        ids = self.checked_ids()
        return [b for b in self.batches if b["id"] in ids]

    def batch(self):
        """Dávka označená v seznamu (pro informace)."""
        li = self.batch_list.currentItem()
        bid = li.data(Qt.UserRole) if li else None
        return next((b for b in self.batches if b["id"] == bid), None)

    def _show_batch_info(self):
        b = self.batch()
        if b is None:
            self.batch_info.setText("Zatím žádná dávka – odešli ji v tabu Odeslání." if not self.batches else "")
            return
        self.batch_info.setText("%s · vytvořeno %s · síť %s · rychlosti %s m/s · Cp0 %s\nPoslední stav: %s" % (
            b["id"], b.get("created", ""), cb.MESH_PRESETS.get(b.get("mesh"), {}).get("label", b.get("mesh")),
            ", ".join("%g" % v for v in (b.get("setup") or {}).get("speeds", [])),
            ((b.get("setup") or {}).get("inlet") or {}).get("cp0", "–"), b.get("last_status_time", "neznámý"))
            + ("\nHeatbox: %s" % self._batch_hb_label(b))
            + (("\nPřenos tepla: vzduch %g °C, blok hotendu %g °C%s" % (
                (b.get("setup") or {}).get("air_T", 20), (b.get("setup") or {}).get("hot_T"),
                {"ocel": ", šroub ocelový (žebro)", "nerez": ", šroub nerezový (žebro)",
                 "adiabaticky": ", šroub adiabatický"}.get((b.get("setup") or {}).get("bolt"), "")))
               if (b.get("setup") or {}).get("hot_T") is not None else "\nBez přenosu tepla (jen průtok)")
            + ("\nNestacionární dopočet: %s, průměr %g τ, krok τ/%d" % (
                {"auto": "jen nestabilní", "always": "vždy"}.get(((b.get("setup") or {}).get("transient") or {}).get("mode")),
                ((b.get("setup") or {}).get("transient") or {}).get("window", 3),
                ((b.get("setup") or {}).get("transient") or {}).get("steps_per_tau", 80))
               if ((b.get("setup") or {}).get("transient") or {}).get("mode") in ("auto", "always") else ""))

    def _batch_hb_label(self, b):
        kinds = {heatbox_kind(d) for d in self.items.values() if d.get("batch") is b and d.get("info")}
        if not kinds:
            kinds = {heatbox_kind(load_item(b, it["slug"])) for it in b["items"][:1]}
        return ", ".join(HB_KIND_LABEL.get(k, k) for k in sorted(kinds))

    def label_of(self, d):
        """Popisek návrhu; u víc načtených dávek s časem dávky na začátku."""
        lab = d["info"]["label"] if d["info"] else d["slug"]
        bc = bc_suffix(d["info"])
        if bc:
            lab += " · " + bc
        return ("%s · %s" % (short_batch(d["batch"]["id"]), lab)) if len(self.checked_ids()) > 1 else lab

    def chart_label(self, d):
        """Krátký popisek do grafu: model (u importu název soustavy), u víc dávek pod ním čas dávky."""
        it = next((i for i in d["batch"]["items"] if i["slug"] == d["slug"]), {})
        name = it.get("model") or d["slug"]
        if name == "Import":
            name = it.get("title") or name
        name = name if len(name) <= 18 else name[:17] + "…"
        bc = bc_suffix(d["info"])
        if bc:
            name += "\n" + bc
        return ("%s\n%s" % (name, short_batch(d["batch"]["id"]))) if len(self.checked_ids()) > 1 else name

    def _chart_labels(self, items):
        """Popisky návrhů do grafů; stejné odliší název kroku (Model A · Platforma)."""
        labs, out = [self.chart_label(d) for d in items], []
        for d, lab in zip(items, labs):
            if labs.count(lab) > 1:
                t = next((i.get("title") or "" for i in d["batch"]["items"] if i["slug"] == d["slug"]), "")
                lab += "\n" + (t if len(t) <= 14 else t[:13].rstrip(" +") + "…") if t else ""
            out.append(lab)
        return out

    def _batches_checked(self, *_):
        was = {k: self.list.item(i).checkState() for i in range(self.list.count())
               for k in [self.list.item(i).data(Qt.UserRole)]}
        self.list.blockSignals(True)
        self.list.clear()
        self.items = {}
        multi = len(self.checked_ids()) > 1
        for b in self.checked_batches():
            st = (b.get("last_status") or {}).get("items") or {}
            for it in b["items"]:
                data = load_item(b, it["slug"])
                data["batch"] = b
                key = "%s/%s" % (b["id"], it["slug"])
                self.items[key] = data
                state = (st.get(it["slug"]) or {}).get("state")
                stage = state.get("stage") if isinstance(state, dict) else None
                # spadlý výpočet má po stažení jen logy a summary.json bez případů
                have = bool(data["summary"] is not None and data["summary"].get("cases"))
                bc = bc_suffix(data["info"])
                text = "%s%s\n%s" % ((short_batch(b["id"]) + " · ") if multi else "", it.get("model", ""),
                                     it.get("title", it["label"]) + ((" · " + bc) if bc else "")) + (
                    "" if have else "  ·  %s" % (
                        "chyba (staženy logy)" if data["summary"] is not None else
                        {"done": "hotovo, nestaženo", "failed": "chyba", None: "nestaženo"}.get(stage, stage)))
                li = QListWidgetItem(text)
                li.setData(Qt.UserRole, key)
                li.setFlags(li.flags() | Qt.ItemIsUserCheckable)
                li.setCheckState(was.get(key, Qt.Checked) if have else Qt.Unchecked)
                if not have:
                    li.setForeground(QColor(K["dim"]))
                self.list.addItem(li)
        self.list.blockSignals(False)
        self._sync_all_chk()
        self._show_batch_info()
        self._refresh_all()

    def _sync_all_chk(self):
        """Stav zaškrtávátka „Vše“ podle návrhů: vše / nic / část."""
        n = self.list.count()
        on = sum(self.list.item(i).checkState() == Qt.Checked for i in range(n))
        self.all_chk.blockSignals(True)
        self.all_chk.setCheckState(Qt.Checked if n and on == n else Qt.PartiallyChecked if on else Qt.Unchecked)
        self.all_chk.setEnabled(n > 0)
        self.all_chk.blockSignals(False)

    def _check_all(self, *_):
        """Klik na „Vše“: když není zaškrtnuté všechno, zaškrtne vše, jinak vše odškrtne."""
        n = self.list.count()
        full = n and all(self.list.item(i).checkState() == Qt.Checked for i in range(n))
        st = Qt.Unchecked if full else Qt.Checked
        self.list.blockSignals(True)
        for i in range(n):
            self.list.item(i).setCheckState(st)
        self.list.blockSignals(False)
        self._sync_all_chk()
        self.update_compare()

    def _refresh_all(self):
        have = [(s, d) for s, d in self.items.items() if d["summary"] and d["summary"].get("cases")]
        for combo in (self.sl_item, self.st_item, self.ht_item):
            cur = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for s, d in have:
                combo.addItem(self.label_of(d), s)
            i = combo.findData(cur)
            combo.setCurrentIndex(max(0, i))
            combo.blockSignals(False)
        self._fill_cases(self.sl_item, self.sl_case)
        self._fill_cases(self.st_item, self.st_case, volume=True)
        self._fill_cases(self.ht_item, self.ht_case)        # _fill_cases(sl_…) už řezy překreslil
        self.update_compare()

    def _fill_cases(self, item_combo, case_combo, volume=False):
        d = self.items.get(item_combo.currentData())
        cur = case_combo.currentData()
        case_combo.blockSignals(True)
        case_combo.clear()
        if d and d["summary"]:
            for c in d["summary"].get("cases", []):
                avail = ""
                if volume:
                    has = any(os.path.isfile(os.path.join(d["dir"], f)) for f in
                              ("volume_%s.npz" % c["name"], "volume_%s.csv.gz" % c["name"],
                               "volume_%s.csv" % c["name"]))
                    avail = "" if has else "  (bez objemových dat)"
                st_ = effective_case(c)[1]
                if st_ in ("steady_fallback", "invalid"):
                    avail += "  (diverguje)"
                elif st_ == "crashed":
                    avail += "  (dopočet spadl)"
                elif st_ == "running":
                    avail += "  (dopočet běží)"
                case_combo.addItem("%s · %g m/s%s" % (c["name"], c["v"], avail), c["name"])
        i = case_combo.findData(cur)
        case_combo.setCurrentIndex(max(0, i))
        case_combo.blockSignals(False)
        if case_combo is self.sl_case:
            self.update_slices()
        elif case_combo is self.ht_case:
            self.update_hotend()

    def _view3d(self, holder):
        from pyvistaqt import QtInteractor
        v = QtInteractor(self, auto_update=False)
        v.set_background(K["vp"])
        try:
            v.enable_depth_peeling(number_of_peels=6)
            v.add_camera_orientation_widget()
        except Exception:  # noqa: BLE001
            pass
        holder.addWidget(v.interactor)
        return v

    def _sub_changed(self, i):
        tab = self.sub.tabText(i) if self.sub.widget(i) is not None else ""
        if tab == "3D proudnice" and self.st_view is None:
            self.st_view = self._view3d(self.st_holder)
        elif tab == "Hotend":
            if self.ht_view is None:
                self.ht_view = self._view3d(self.ht_holder)
            self.update_hotend()
        elif tab == "Řezy heatboxem" and self._slices_dirty:
            self.update_slices()

    # ------------------------------------------------------------ stažení
    def download(self):
        from .cfd_send import connection
        c, batches = connection(), self.checked_batches()
        if not batches:
            return
        if c is None:
            QMessageBox.information(self, "Výsledky", "Nejdřív se připoj na Chronos v tabu Odeslání.")
            return
        vol = self.with_volume.currentData()
        self.dl_btn.setEnabled(False)
        self.dl_btn.setText("Stahuji…")
        self.bar.setValue(0)
        self.bar.setFormat("Zjišťuji stav…")
        self.bar.show()
        j = Job(None, self)

        def work(progress):
            plan, got, skipped = [], set(), []
            for b in batches:
                progress("Stav dávky %s…" % b["id"])
                st = cb.batch_status(c, b)
                if "error" not in st:
                    b["last_status"] = st
                    b["last_status_time"] = __import__("time").strftime("%Y-%m-%d %H:%M:%S")
                    cb.save_batch(b)
                for it in b["items"]:
                    s_ = ((st.get("items") or {}).get(it["slug"]) or {}).get("state")
                    if not (isinstance(s_, dict) and s_.get("stage") in ("done", "packing", "solving", "failed")):
                        skipped.append(it["label"])
                        continue
                    try:
                        # objemová data až u hotového návrhu (během výpočtu jsou to rozepsaná CSV o stovkách MB,
                        # na konci se zabalí do .npz)
                        vol_it = vol if s_.get("stage") == "done" else "none"
                        for rem, dst, size in cb.results_plan(c, b, it["slug"], with_volume=vol_it):
                            plan.append((b, it, rem, dst, size))
                        got.add((b["id"], it["slug"]))
                    except FileNotFoundError:
                        skipped.append(it["label"])
            total = float(sum(p[4] for p in plan)) or 1.0
            done_b = [0.0]
            last = [-1]

            def tick(d, _t=None):
                f = (done_b[0] + d) / total
                k = int(f * 1000)
                if k != last[0]:
                    last[0] = k
                    j.fraction.emit(f)
            j.fraction.emit(0.0)
            for n, (b, it, rem, dst, size) in enumerate(plan):
                progress("%d/%d · %s: %s (%.1f MB)" % (n + 1, len(plan), it.get("model", it["label"]),
                                                     os.path.basename(dst), size / 1e6))
                c.download(rem, dst, progress=tick)
                done_b[0] += size
                tick(0)
            j.fraction.emit(1.0)
            return len(got), skipped, total if plan else 0.0

        def done(res, err):
            self.dl_btn.setEnabled(True)
            self.dl_btn.setText("Stáhnout výsledky")
            self.bar.hide()
            if err is not None:
                self.status.setText("Stažení selhalo: %s" % err)
                return
            n, skipped, total = res
            self.status.setText("Staženo: %d návrhů (%.0f MB)%s" % (n, total / 1e6, (" · zatím bez výsledků: %d"
                                                                                  % len(skipped)) if skipped else ""))
            self.reload(keep=True)

        def frac(f):
            self.bar.setValue(int(f * 1000))
            self.bar.setFormat("%.0f %%" % (100 * f))
        j.fn = work
        self.jobs.append(j)
        j.progress.connect(self.status.setText)
        j.fraction.connect(frac)
        j.done.connect(lambda r, e: (self.jobs.remove(j) if j in self.jobs else None,
                                     None if self._closing else done(r, e)))
        j.start()

    def delete_batch(self):
        b = self.batch()
        if b is None:
            return
        from .cfd_send import connection
        c = connection()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Smazat dávku")
        box.setText("Smazat dávku %s (%s, %d návrhů)?" % (short_batch(b["id"]), b["id"], len(b["items"])))
        box.setInformativeText("Smažou se stažené výsledky ve složce cfd_batches/%s. Nejde to vrátit." % b["id"])
        remote = QCheckBox("Smazat i na clusteru (sítě, .cas/.dat, výsledky)")
        remote.setChecked(c is not None)
        remote.setEnabled(c is not None)
        if c is None:
            remote.setToolTip("Nejsi připojený na Chronos – smaže se jen lokální kopie.")
        box.setCheckBox(remote)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        box.button(QMessageBox.Yes).setText("Smazat")
        if box.exec() != QMessageBox.Yes:
            return
        use_cl = c if (c is not None and remote.isChecked()) else None
        self.del_btn.setEnabled(False)
        self.status.setText("Mažu dávku %s…" % b["id"])

        def work(progress):
            if use_cl is not None:
                progress("Kontroluji, jestli dávka na clusteru neběží…")
                st = cb.batch_status(use_cl, b)
                if "error" not in st:
                    alive = [n for n, a in cb.alive_workers(use_cl, b, st).items() if a]
                    if alive:
                        raise RuntimeError("dávka na clusteru ještě běží (%s) – nejdřív ji zastav v tabu Odeslání"
                                           % ", ".join(alive))
                progress("Mažu na clusteru…")
            return cb.delete_batch(b, use_cl)

        def done(res, err):
            self.del_btn.setEnabled(True)
            if err is not None:
                self.status.setText("Dávka se nesmazala: %s" % err)
                return
            self.status.setText("Dávka %s smazána%s." % (b["id"], " i na clusteru" if use_cl is not None else
                                                          " (na clusteru zůstala)"))
            self.reload(keep=True)
        j = Job(work, self)
        self.jobs.append(j)
        j.progress.connect(self.status.setText)
        j.done.connect(lambda r, e: (self.jobs.remove(j) if j in self.jobs else None,
                                     None if self._closing else done(r, e)))
        j.start()

    # ------------------------------------------------------------ srovnání
    def compared(self):
        out = []
        for i in range(self.list.count()):
            li = self.list.item(i)
            s = li.data(Qt.UserRole)
            d = self.items.get(s)
            if li.checkState() == Qt.Checked and d and d["summary"]:
                out.append((s, d))
        return out

    def _set_cmp_mode(self, mode):
        """Sloupce srovnání: "flow" (starší výpočty průtoku) nebo "thermal" (přenos tepla z hotendu)."""
        if mode == self.cmp_mode:
            return
        from PySide6.QtWidgets import QHeaderView
        self.cmp_mode = mode
        head = THERM_HEAD if mode == "thermal" else FLOW_HEAD
        t = self.cmp_table
        t.setRowCount(0)
        t.setColumnCount(len(head))
        t.setHorizontalHeaderLabels(head)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(len(head) - 1, QHeaderView.Stretch)
        for i, h in enumerate(head):
            tip = THERM_TIPS.get(h) if mode == "thermal" else None
            if h == "u střed HB":
                tip = ("Rychlost |u| [m/s] ve středu dutiny heatboxu (průměr uzlů řezu do %.1f mm od středu; u dopočtu "
                       "v čase časový průměr). Proud ze vstupního otvoru jde obvykle středem – hodnota je rychlost "
                       "jádra proudu." % HB_POINT_R)
            if tip:
                t.horizontalHeaderItem(i).setToolTip(tip)

    def _set_chart_mode(self, mode):
        self.chart_mode = mode
        self._show_chart()

    def _show_chart(self):
        """Nad tabulkou sloupce, nebo Paretova fronta (jen výpočty s přenosem tepla)."""
        thermal = self.cmp_mode == "thermal"
        on = thermal and self.chart_mode == "front"
        self.chart_row.setVisible(thermal)
        self.charts.setCurrentIndex(int(on))
        for w in (self.fr_label, self.fr_speed):
            w.setVisible(on and self.fr_speed.count() > 1)
        self.cmp_note.setText(CMP_NOTES["front" if on else self.cmp_mode])
        self._fit_table()
        if on:
            self._front_timer.start(0)
        elif self._bars_dirty:
            self._draw_bars()

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Resize and obj is self.cmp_table.parentWidget():
            self._fit_table()
        return super().eventFilter(obj, ev)

    def _fit_table(self):
        """Výška tabulky: nejvýš 10 řádků a jen tolik, aby grafům nad ní zbylo místo (frontě víc než sloupcům).
        Upozornění zabere zbytek šířky; když se sloupce nevejdou, dostane svou šířku a tabulka jde posunout."""
        from PySide6.QtWidgets import QHeaderView
        t, page = self.cmp_table, self.cmp_table.parentWidget()
        hh, last = t.horizontalHeader(), t.columnCount() - 1
        need = min(max(t.sizeHintForColumn(last), hh.sectionSizeHint(last)) + 6, 460)
        wide = sum(hh.sectionSize(c) for c in range(last)) + need > page.width() - 48
        hh.setSectionResizeMode(last, QHeaderView.Interactive if wide else QHeaderView.Stretch)
        if wide:
            hh.resizeSection(last, need)
        frame = hh.sizeHint().height() + 2 * t.frameWidth() + 2 + (t.horizontalScrollBar().sizeHint().height() if wide
                                                                   else 0)
        used = 30 + self.cmp_note.heightForWidth(max(page.width() - 28, 200))
        used += self.chart_row.sizeHint().height() + 6 if self.cmp_mode == "thermal" else 0
        fit = (page.height() - used - frame - (380 if self.charts.currentIndex() else 320)) // 24
        n = max(1, min(t.rowCount(), 10, max(fit, 4)))
        t.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if t.rowCount() > n else Qt.ScrollBarAlwaysOff)
        t.setFixedHeight(frame + 24 * n)

    def draw_front(self):
        """Paretova fronta: teplo proti odhadu odporu vnitřního proudění při jedné rychlosti."""
        if self._closing or self.charts.currentIndex() != 1:
            return
        v, pts, f = self.fr_speed.currentData(), [], self._f
        for key, lab, name, ms in self.cmp_data:
            m = next((m for m in ms if m["v"] == v), None)
            th = (m or {}).get("thermal") or {}
            if not all(np.isfinite(th.get(k, np.nan)) for k in ("Q", "D")):
                continue
            tip = "Q %s W, D %s mN, Q/D %s W/N\nPrůtok %.2f g/s, účinnost využití vzduchu %s" % (
                f(th["Q"], "%.2f"), f(1000 * th["D"], "%.0f"), f(th["QD"], "%.0f"), 1000 * m["mdot"],
                f(th["eps"], "%.3f"))
            if not m["converged"]:
                tip += "\nVýsledek se úplně neustálil, čísla jsou méně jistá."
            pts.append({"key": (key, v), "label": lab.replace("\n", " · "), "name": name, "x": 1000 * th["D"],
                        "y": th["Q"], "tip": tip, "sure": m["converged"]})
        at = "" if v is None else ", %g m/s" % v
        miss = len(self.cmp_data) - len(pts)
        self.cmp_note.setText(CMP_NOTES["front"] + (
            " Návrhy, které v grafu nejsou (chybí teplo nebo tahle rychlost): %d." % miss if miss else ""))
        self.front.draw(pts, ["Paretova fronta: odvedené teplo proti odporu vnitřního proudění" + at,
                              "Paretova fronta: teplo proti odporu" + at, "Paretova fronta"],
                        ["Odpor chlazení D [mN], odhad – menší je lepší", "Odpor D [mN], odhad"],
                        ["Odvedené teplo Q [W] – větší je lepší", "Teplo Q [W]"], cur=self._front_key())

    def _row_key(self):
        """(návrh, rychlost) vyznačeného řádku tabulky, nebo None."""
        r = self.cmp_table.currentRow() if self.cmp_table.selectedItems() else -1
        return self.cmp_rows[r] if 0 <= r < len(self.cmp_rows) else None

    def _front_key(self):
        """Bod fronty, který patří k vyznačenému řádku: stejný návrh při rychlosti zvolené pro graf."""
        k = self._row_key()
        return k and (k[0], self.fr_speed.currentData())

    def _pick_row(self, key):
        """Klik na bod fronty: vyznačí řádek návrhu a posune na něj tabulku."""
        if key in self.cmp_rows:
            r = self.cmp_rows.index(key)
            self.cmp_table.selectRow(r)
            self.cmp_table.scrollToItem(self.cmp_table.item(r, 0), QAbstractItemView.PositionAtCenter)

    @staticmethod
    def _f(v, fmt):
        return "–" if v is None or not np.isfinite(v) else fmt % v

    def update_compare(self):
        rows, mrows, picked = [], [], self._row_key()
        comp = self.compared()
        kinds = {heatbox_kind(d) for _s, d in comp}
        mixed = ("Pozor: ve srovnání jsou návrhy se starým heatboxem (prázdná dutina) i s novým (hotend uvnitř) – "
                 "výsledky nejsou přímo srovnatelné.")
        if len(kinds) > 1:
            self.status.setText(mixed)
        elif self.status.text() == mixed:
            self.status.clear()
        all_ms = [(s, d, metrics(d)) for s, d in comp]
        thermal = any(m["thermal"] is not None for _s, _d, ms in all_ms for m in ms) or (
            not comp and self.cmp_mode == "thermal")
        self._set_cmp_mode("thermal" if thermal else "flow")
        f = self._f
        labels = self._chart_labels([d for _s, d in comp])
        self.cmp_data = [(s, short, self.label_of(d), ms) for (s, d, ms), short in zip(all_ms, labels)]
        self.cmp_rows = [(s, m["v"]) for s, _d, ms in all_ms for m in ms]
        self._fill_speeds(sorted({m["v"] for _s, _d, ms in all_ms for m in ms if m["thermal"] is not None}))
        for _s, d, ms in all_ms:
            lab = self.label_of(d)
            for m in ms:
                it_txt = str(m["iterations"]) + (" + čas" if m["mode"] == "transient" else "")
                if thermal:
                    th = m["thermal"] or {}
                    osc = th.get("q_osc")
                    qb = th.get("Q_bolt")
                    eb = th.get("eta_bolt") or []
                    rows.append((lab, "%g" % m["v"], f(th.get("Q"), "%.3f"),
                                 "–" if qb is None else ("%.3f" % qb + (" (η %.2f)" % (sum(eb) / len(eb)) if eb else "")),
                                 f(th.get("G"), "%.4f"),
                                 f(th.get("h"), "%.0f"), f(th.get("eps"), "%.3f"), f(th.get("T_out"), "%.1f"),
                                 "%.2f" % (m["mdot"] * 1000), "%.2f" % m["K"],
                                 f(None if th.get("D") is None else th["D"] * 1000, "%.1f"), f(th.get("QD"), "%.1f"),
                                 "–" if th.get("bal") is None else "%.1f %%" % (100 * th["bal"]), it_txt,
                                 "–" if osc is None else "%.2f %%" % (100 * osc),
                                 self._conv_text(m), "; ".join(m["warn"]) or "–"))
                else:
                    rows.append((lab, "%g" % m["v"], "%.2f" % (m["mdot"] * 1000),
                                 "–" if m["u_hb"] is None else "%.1f" % m["u_hb"], "%.3f" % m["phi"],
                                 "%.2f" % m["K"], "%.0f" % m["dp"], "%.0f" % m["dp0_loss"],
                                 " / ".join("%.2f" % (v * 1000) for v in m["mdot_out"].values()), it_txt,
                                 "–" if m["osc"] is None else "%.2f %%" % (100 * m["osc"]),
                                 self._conv_text(m), "; ".join(m["warn"]) or "–"))
                mrows.append(m)
        from .cooling_dialog import _fill
        _fill(self.cmp_table, rows, align_from=1, max_rows=10)
        self.cmp_table.clearSelection()                  # vyznačený zůstane návrh, ne číslo řádku
        if picked in self.cmp_rows:
            self.cmp_table.selectRow(self.cmp_rows.index(picked))
        hh = self.cmp_table.horizontalHeader()
        from PySide6.QtWidgets import QHeaderView
        for col in range(self.cmp_table.columnCount() - 1):
            hh.setSectionResizeMode(col, QHeaderView.Interactive)
            hh.resizeSection(col, max(hh.sectionSizeHint(col), self.cmp_table.sizeHintForColumn(col)) + 6)
        res_col = self.cmp_table.columnCount() - 2
        for r, m in enumerate(mrows):
            it = self.cmp_table.item(r, res_col)
            if it is not None and m["mode"] == "transient":
                q_st = (m["thermal"] or {}).get("Q_steady")
                it.setToolTip("Ustálený výpočet: %s%s (%s).\nVýsledky jsou časové průměry nestacionárního dopočtu%s." % (
                    "%.2f g/s" % (m["mdot_steady"] * 1000) if m["mdot_steady"] else "–",
                    "" if q_st is None else ", Q %.3f W" % abs(q_st), ", ".join(m["reasons"]),
                    "" if m["drift"] is None else ", rozdíl průměrů 1. a 2. poloviny %.1f %%" % (100 * m["drift"]))
                    + ("\n" + m["tr_info"] if m.get("tr_info") else "")
                    + ("\nDopočet napoprvé divergoval – výsledek je z opakování s kratším krokem a nižší relaxací."
                       if m.get("retried") else ""))
        for r, row in enumerate(rows):                   # upozornění zarovnat vlevo a zvýraznit
            it = self.cmp_table.item(r, len(row) - 1)
            if it is not None:
                it.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                if row[-1] != "–":
                    it.setForeground(QColor(K["amber"]))
                    it.setToolTip(row[-1].replace("; ", "\n"))
        self._bars_dirty = True
        self._show_chart()

    def _draw_bars(self):
        """Tři sloupcové grafy; kreslí se, jen když jsou vidět (fronta je místo nich)."""
        self._bars_dirty = False
        data = [(lab, ms) for _k, lab, _n, ms in self.cmp_data]
        if self.cmp_mode == "thermal":
            self._plot_bars(self.plot_K, data, "Q", "Odvedené teplo Q [W] (vyšší = lepší)", fmt="%.2f")
            self._plot_bars(self.plot_phi, data, "QD", "Teplo na odpor chlazení Q/D [W/N] (vyšší = lepší)",
                            fmt="%.0f")
            self._plot_bars(self.plot_m, data, "eps", "Účinnost využití vzduchu ε", fmt="%.3f")
        else:
            self._plot_bars(self.plot_K, data, "K", "Součinitel ztrát K (nižší = lepší)")
            self._plot_bars(self.plot_phi, data, "phi", "Průtokový součinitel φ = u_ref / v∞ (vyšší = víc vzduchu)")
            self._plot_bars(self.plot_m, data, "u_hb", "Rychlost ve středu heatboxu [m/s]", fmt="%.1f")

    def _fill_speeds(self, speeds):
        """Rychlosti pro frontu; zůstane zvolená, jinak 35 m/s nebo prostřední."""
        cur, c = self.fr_speed.currentData(), self.fr_speed
        c.blockSignals(True)
        c.clear()
        for v in speeds:
            c.addItem("%g m/s" % v, v)
        c.setCurrentIndex(next((speeds.index(v) for v in (cur, 35.0) if v in speeds), len(speeds) // 2))
        c.blockSignals(False)

    @staticmethod
    def _conv_text(m):
        if m["mode"] == "transient":
            return "průměr v čase"
        if not m["converged"] and m.get("flow_conv") and m.get("thermal") is not None:
            return "průtok ano, teplo NE"
        return "ano" if m["converged"] else "NE"

    def _plot_bars(self, plot, data, key, title, fmt="%.2f"):
        fig = plot.fig
        fig.clear()
        ax = fig.add_subplot(111)
        style_axes(ax, title)
        speeds = sorted({m["v"] for _, ms in data for m in ms})
        n = max(1, len(speeds))
        w = 0.8 / n
        for j, v in enumerate(speeds):
            xs, ys, conv = [], [], []
            for i, (_lab, ms) in enumerate(data):
                m = next((m for m in ms if m["v"] == v), None)
                val = None if m is None else m.get(key, (m.get("thermal") or {}).get(key))
                if val is not None and np.isfinite(val):
                    xs.append(i - 0.4 + w * (j + 0.5))
                    ys.append(val)
                    conv.append(m["converged"])
            bars = ax.bar(xs, ys, w * 0.92, color=SPEED_COLORS.get(v, SERIES[j % len(SERIES)]), label="%g m/s" % v)
            for bar, ok, y in zip(bars, conv, ys):
                if not ok:
                    bar.set_hatch("///")
                    bar.set_edgecolor(K["red"])
                ax.annotate(fmt % y, (bar.get_x() + bar.get_width() / 2, y), xytext=(0, 2),
                            textcoords="offset points", ha="center", va="bottom", fontsize=7, color=K["muted"])
        ax.set_xlim(-0.9, max(len(data), 1) - 0.1)
        ax.margins(y=0.12)
        ax.set_xticks(range(len(data)))
        rot = len(data) > 6
        ax.set_xticklabels([lab.replace(chr(10), " · ") if rot else lab for lab, _ in data],
                           rotation=40 if rot else 0, ha="right" if rot else "center", fontsize=7.5,
                           rotation_mode="anchor", linespacing=0.95)
        if speeds:
            ax.legend(fontsize=7, facecolor=K["panel2"], edgecolor=K["line"], labelcolor=K["muted"])
        plot.draw()

    # ------------------------------------------------------------ řezy
    def _slice_panels(self, d, case, field):
        """Data tří řezů: [{"X", "Y", "F", "U", "V" (složky rychlosti v rovině), "title", "xl", "yl", "mark",
        "proj" (počátek a osy panelu pro síť řezu; u řezů dopočtených z objemu chybí)} nebo None], poznámka pod grafy. U otočeného heatboxu v jeho osách (souřadnice od středu dutiny)."""
        info = d["info"] or {}
        hc = None if heatbox_kind(d) == "hotend" else info.get("hb_center")    # s hotendem je střed v bloku
        fr = hb_frame(d)
        rot = fr is not None and fr["rotated"]
        views = ("zepředu", "z boku", "shora")
        panels, notes = [], []
        for k, p in enumerate("xyz"):
            ia, ib = [i for i in range(3) if i != k]
            path = os.path.join(d["dir"], "slice_%s_%s.csv" % (p, case))
            dat = None
            if os.path.isfile(path):
                try:
                    dat = read_fluent_ascii(path)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            try:
                f = field_of(dat, field) + FIELD_SHIFT.get(field, 0.0) if dat is not None else None
                P = _xyz(dat) if dat is not None else None
            except (KeyError, ValueError):
                f = P = None
            try:
                Vw = np.column_stack([field_of(dat, n) for n in VEL]) if dat is not None else None
            except KeyError:
                Vw = None
            pn = None
            if rot:
                c, A, half = fr["c"], fr["A"], fr["half"]
                mark = None if hc is None else tuple(((np.asarray(hc, float) - c) @ A)[[ia, ib]])
                loc = dict(title="Rovina %s′ heatboxu (%s)" % (p, views[k]), xl="%s′ [mm]" % "xyz"[ia],
                           yl="%s′ [mm]" % "xyz"[ib], mark=mark)
                L = None if P is None else (P - c) @ A
                if L is not None and f is not None and np.ptp(L[:, k]) < 0.05:     # rovina os heatboxu
                    sel = (np.abs(L[:, ia]) <= half[ia] + 1.0) & (np.abs(L[:, ib]) <= half[ib] + 1.0)
                    if sel.sum() >= 10:
                        pn = dict(loc, X=L[sel, ia], Y=L[sel, ib], F=f[sel],
                                  U=None if Vw is None else Vw[sel] @ A[:, ia],
                                  V=None if Vw is None else Vw[sel] @ A[:, ib],
                                  plane=(c + float(np.mean(L[sel, k])) * A[:, k], A[:, k], A[:, ia], A[:, ib], c),
                                  proj=(c, A[:, ia], A[:, ib]))
                elif field == "velocity-magnitude" and volume_file(d, case):
                    try:
                        r = volume_plane(d, case, fr, k)
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
                        r = None
                    if r is not None and len(r[0]) >= 10:
                        u, v, vel = r
                        pn = dict(loc, X=u, Y=v, F=np.linalg.norm(vel, axis=1), U=vel @ A[:, ia], V=vel @ A[:, ib],
                                  plane=(c, A[:, k], A[:, ia], A[:, ib], c))
                        if "obj" not in notes:
                            notes.append("obj")
                if pn is None and L is not None and f is not None:          # starší řez rovinou os auta
                    sel = np.all(np.abs(L) <= half + 1.0, axis=1)
                    if sel.sum() >= 10:
                        pn = dict(X=P[sel, ia], Y=P[sel, ib], F=f[sel],
                                  U=None if Vw is None else Vw[sel, ia], V=None if Vw is None else Vw[sel, ib],
                                  title="Rovina %s auta (%s)" % (p, views[k]), xl="%s [mm]" % "xyz"[ia],
                                  yl="%s [mm]" % "xyz"[ib], mark=None if hc is None else (hc[ia], hc[ib]),
                                  plane=_axis_plane(P[sel], k), proj=(np.zeros(3), np.eye(3)[ia], np.eye(3)[ib]))
                        if "auto" not in notes:
                            notes.append("auto")
            elif P is not None and f is not None:
                inner = info.get("hb_inner")
                sel = np.ones(len(P), bool)
                if inner:
                    lo, hi = np.asarray(inner[0]) - 1.0, np.asarray(inner[1]) + 1.0
                    sel = (P[:, ia] >= lo[ia]) & (P[:, ia] <= hi[ia]) & (P[:, ib] >= lo[ib]) & (P[:, ib] <= hi[ib])
                if sel.sum() >= 10:
                    pn = dict(X=P[sel, ia], Y=P[sel, ib], F=f[sel],
                              U=None if Vw is None else Vw[sel, ia], V=None if Vw is None else Vw[sel, ib],
                              title="Rovina %s (%s)" % (p, views[k]), xl="%s [mm]" % "xyz"[ia],
                              yl="%s [mm]" % "xyz"[ib], mark=None if hc is None else (hc[ia], hc[ib]),
                              plane=_axis_plane(P[sel], k), proj=(np.zeros(3), np.eye(3)[ia], np.eye(3)[ib]))
            panels.append(pn)
        note = ""
        if rot:
            ang = fr.get("rot")
            note = ("Heatbox je otočený%s – řezy v jeho osách x′ y′ z′, souřadnice od středu dutiny%s." % (
                (" (x %g°, y %g°, z %g°)" % tuple(ang)) if ang else "",
                "" if fr["exact"] else " (osy odhadnuté ze stěn heatboxu)"))
            if "obj" in notes:
                note += " Řezy, které výpočet nevedl v osách heatboxu, jsou dopočtené z objemových dat (vyhlazené)."
            if "auto" in notes:
                note += (" Řezy označené „auta“ jsou v osách auta – pro řezy v osách heatboxu stáhni objemová data "
                         "nebo dávku spočítej znovu.")
        return panels, note

    def update_slices(self, *_):
        # Jen ve viditelném tabu Řezy heatboxem: se standardní sítí (dávka 20. 12. 2026) trvá načtení CSV řezů a
        # šipek jednoho návrhu ~5 s a dřív se kreslilo hned při otevření okna (i dvakrát). Jinak se jen poznamená.
        if self.sub.tabText(self.sub.currentIndex()) != "Řezy heatboxem":
            self._slices_dirty = True
            return
        self._slices_dirty = False
        fig = self.plot_sl.fig
        fig.clear()
        d = self.items.get(self.sl_item.currentData())
        case = self.sl_case.currentData()
        field = self.sl_field.currentData()
        if not d or not d["summary"] or not case:
            ax = fig.add_subplot(111)
            style_axes(ax)
            ax.text(0.5, 0.5, "Stáhni výsledky dávky.", color=K["muted"], ha="center", va="center",
                    transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.plot_sl.draw()
            return
        why = fields_invalid(d, case)
        if why:
            ax = fig.add_subplot(111)
            style_axes(ax)
            ax.text(0.5, 0.5, "Řezy neplatí – %s.%s" % (why, "" if why == FIELDS_WHY["invalid"] else
                                                       "\nQ a průtok ve srovnání jsou z ustáleného výpočtu."),
                    color=K["muted"], ha="center", va="center", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.plot_sl.draw()
            return
        panels, note = self._slice_panels(d, case, field)
        vals = [pn["F"] for pn in panels if pn is not None]
        if not vals:
            ax = fig.add_subplot(111)
            style_axes(ax)
            ax.text(0.5, 0.5, "Řezy pro tento případ nejsou ve výsledcích.", color=K["muted"], ha="center",
                    va="center", transform=ax.transAxes)
            self.plot_sl.draw()
            return
        allv = np.concatenate(vals)
        vmin, vmax = np.nanpercentile(allv, 1), np.nanpercentile(allv, 99)
        if field == "velocity-magnitude":
            vmin = 0.0
        if not vmax > vmin:
            vmax = vmin + 1e-6
        import matplotlib.tri as mtri
        cmap = {"velocity-magnitude": "viridis", "temperature": "inferno"}.get(field, "coolwarm")
        solids = solid_triangles(d)
        last = None
        no_mesh = []                    # osy řezů, u kterých se síť nekreslí (chybí soubor / řez z objemu)
        for k, pn in enumerate(panels):
            ax = fig.add_subplot(1, 3, k + 1)
            style_axes(ax, pn["title"] if pn else ("Rovina %s" % "xyz"[k]))
            ax.grid(False)
            if pn is None:
                continue
            X, Y, F = pn["X"], pn["Y"], pn["F"]
            tri = mtri.Triangulation(X, Y)
            box = (X.min() - 1.0, X.max() + 1.0, Y.min() - 1.0, Y.max() + 1.0)
            mesh = slice_mesh(d, "xyz"[k]) if pn.get("proj") is not None else None
            mtr = None
            if mesh is not None:
                try:
                    mtr = mesh_triangles(mesh, pn["proj"], box)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            # černě: pevné díly (obrysy z geometrie výpočtu) a mezery bez dat
            mask = _gap_triangles(tri, X, Y, max(2.5, 1.2 * mtr[2]) if mtr is not None else 2.5)
            if pn.get("plane") is not None and solids is not None and len(solids):
                t = tri.triangles
                cen = np.column_stack([X[t].mean(axis=1), Y[t].mean(axis=1)])
                mask |= inside_solids(section_paths(solids, *pn["plane"]), cen)
            drawn = False
            if mtr is not None:                 # pole na buňkách sítě výpočtu: černé jsou jen díly a stěny
                try:
                    Qm, tm, _l = mtr
                    Fm = mesh_values(X, Y, F, Qm)
                    tm = tm[np.isfinite(Fm)[tm].all(axis=1)]
                    if len(tm) >= 10:
                        last = ax.tricontourf(mtri.Triangulation(Qm[:, 0], Qm[:, 1], tm),
                                              np.clip(np.nan_to_num(Fm), vmin, vmax),
                                              levels=np.linspace(vmin, vmax, 31), cmap=cmap, extend="both")
                        drawn = True
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            tri.set_mask(mask)
            if not drawn:
                last = ax.tricontourf(tri, np.clip(F, vmin, vmax), levels=np.linspace(vmin, vmax, 31), cmap=cmap,
                                      extend="both")
            if self.sl_mesh.isChecked():        # obrysy buněk v rovině řezu (slicemesh_<osa>.npz)
                if mesh is None:
                    no_mesh.append("xyz"[k])
                else:
                    try:
                        from matplotlib.patches import PathPatch
                        mp, ncell = mesh_path(mesh, pn["proj"], box)
                        # add_artist, ne add_patch: ten počítá meze os přes každý segment cesty (5 s na 3 řezy)
                        ax.add_artist(PathPatch(mp, facecolor="none", edgecolor=(1, 1, 1, 0.45), linewidth=0.3))
                        ax.set_title("%s · síť %s buněk" % (pn["title"], "{:,}".format(ncell).replace(",", " ")),
                                     color=K["text"], fontsize=9.5, loc="left", pad=8)
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
                        no_mesh.append("xyz"[k])
            if self.sl_vec.isChecked() and pn.get("U") is not None:
                try:
                    gx = np.linspace(X.min(), X.max(), 22)
                    gy = np.linspace(Y.min(), Y.max(), 22)
                    GX, GY = np.meshgrid(gx, gy)
                    U = mtri.LinearTriInterpolator(tri, pn["U"])(GX, GY)
                    V = mtri.LinearTriInterpolator(tri, pn["V"])(GX, GY)
                    ax.quiver(GX, GY, U, V, color="white", alpha=0.75, scale_units="xy",
                              scale=max(1e-6, np.nanmax(np.hypot(U, V)) / (gx[1] - gx[0]) / 1.1), width=0.003)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            if pn.get("mark") is not None:              # bod, ve kterém se měří rychlost středu heatboxu
                mx, my = pn["mark"]
                ax.plot([mx], [my], marker="o", ms=9, mfc="none", mec="white", mew=1.4)
                ax.plot([mx], [my], marker="+", ms=9, color="white", mew=1.2)
            ax.set_aspect("equal")
            ax.set_xlabel(pn["xl"])
            ax.set_ylabel(pn["yl"])
        if no_mesh:
            gone = [a for a in no_mesh if slice_mesh(d, a) is None]
            note = (note + " " if note else "") + (
                "Síť v řezech %s ve výsledcích není – ukládá se jen u výpočtů od 20. 12. 2026." % "/".join(gone)
                if gone else "Síť se nekreslí u řezů dopočtených z objemových dat.")
        if note:
            fig.text(0.05, 0.015, note, color=K["muted"], fontsize=7.5, ha="left", va="bottom")
        try:
            fig.subplots_adjust(left=0.05, right=0.88, top=0.9, bottom=0.12, wspace=0.28)
        except Exception:  # noqa: BLE001
            pass
        if last is not None:                    # stupnice ve vlastní ose vpravo, nepřekrývá třetí řez
            cb_ = fig.colorbar(last, cax=fig.add_axes([0.91, 0.17, 0.011, 0.66]))
            lab, unit = FIELDS[field]
            cb_.set_label("%s [%s]" % (lab, unit), color=K["muted"], fontsize=8)
            cb_.ax.tick_params(colors=K["muted"], labelsize=7)
        self.plot_sl.canvas.draw_idle()
        self.plot_sl.reset_nav()

    # ------------------------------------------------------------ hotend
    def update_hotend(self, *_):
        if self.ht_view is None:            # 3D pohled vzniká až při otevření záložky
            return
        p = self.ht_view
        d = self.items.get(self.ht_item.currentData())
        case = self.ht_case.currentData()
        field = self.ht_field.currentData()
        key = (self.ht_item.currentData(), case, field)
        if key == self._ht_shown:
            return
        p.clear_actors()                    # odstraní i stupnici
        res = None
        why = fields_invalid(d, case) if d and case else None
        if why:
            self.ht_info.setText("Mapa hotendu neplatí – %s.%s" % (why, "" if why == FIELDS_WHY["invalid"] else
                                                                  " Q ve srovnání je z ustáleného výpočtu."))
            self._ht_shown = None
            p.render()
            return
        if d and case:
            try:
                res = hotend_map(d, case)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.ht_info.setText("Mapu hotendu nejde načíst: %s" % e)
        if res is None:
            if d and case and heatbox_kind(d) != "hotend":
                self.ht_info.setText("Tento výpočet je starší výpočet průtoku se starým heatboxem – bez hotendu.")
            elif d and case:
                self.ht_info.setText("Mapa povrchu hotendu pro tento případ není ve výsledcích.")
            else:
                self.ht_info.setText("Stáhni výsledky dávky s přenosem tepla.")
            self._ht_shown = None
            p.render()
            return
        surf, others = res
        if field not in surf.point_data:
            self.ht_info.setText("Veličina %s není v exportu hotendu." % HOT_FIELDS[field][0])
            self._ht_shown = None
            p.render()
            return
        vals = np.asarray(surf[field], float)
        lab, unit = HOT_FIELDS[field]
        hi = float(np.nanpercentile(vals, 99)) if np.isfinite(vals).any() else 1.0
        p.add_mesh(surf, scalars=field, cmap="inferno" if field == "heat-flux" else "viridis",
                   clim=(0.0, max(hi, 1e-6)), smooth_shading=True, show_edges=False,
                   scalar_bar_args={"title": "q [W/m²]" if field == "heat-flux" else "y+", "color": K["muted"],
                                    "vertical": True, "position_x": 0.87, "position_y": 0.2, "height": 0.6,
                                    "width": 0.04})
        for name, poly in others.items():
            if name == "heatbox":
                p.add_mesh(poly, color=K["heat"], opacity=0.07)
            else:
                p.add_mesh(poly, color="#4F78B0" if name == "hb_wires" else "#A3ABA6", smooth_shading=True)
        first = self._ht_shown is None or self._ht_shown[0] != key[0]
        self._ht_shown = key
        if first:
            p.camera_position = "iso"
            p.reset_camera()
            p.camera.zoom(1.3)
        p.render()
        summ = next((c for c in (d["summary"] or {}).get("cases", []) if c["name"] == case), {})
        th = summ.get("thermal") or {}
        A = float(surf.area) * 1e-6
        mt = next((m_ for m_ in metrics(d) if m_["name"] == case), {}).get("thermal") or {}
        txt = "Q = %s W" % ("–" if mt.get("Q") is None else "%.3f" % mt["Q"])
        if mt.get("Q_bolt") is not None:
            txt += " (hotend %.3f + šroub %.3f)" % (mt["Q_hotend"], mt["Q_bolt"])
        txt += " · plocha hotendu %.0f mm²" % (A * 1e6)
        if field == "heat-flux":
            txt += " · střední tok %.0f W/m², max %.0f W/m² (99 %%: %.0f)" % (
                np.nanmean(vals), np.nanmax(vals), hi)
        else:
            txt += " · y+ střední %.2f, 95 %% bodů pod %.2f, max %.2f" % (
                np.nanmean(vals), np.nanpercentile(vals, 95), np.nanmax(vals))
        if summ.get("mode") == "transient":
            txt += " · mapa je okamžitá hodnota na konci dopočtu v čase, Q je časový průměr"
        self.ht_info.setText(txt)

    # ------------------------------------------------------------ proudnice
    def compute_streamlines(self):
        s, case = self.st_item.currentData(), self.st_case.currentData()
        d = self.items.get(s)
        if not d or not case:
            return
        why = fields_invalid(d, case)
        if why:
            QMessageBox.information(self, "Proudnice", "Objemová data tohoto případu neplatí – %s." % why)
            return
        path = next((os.path.join(d["dir"], f) for f in ("volume_%s.npz" % case, "volume_%s.csv.gz" % case,
                                                         "volume_%s.csv" % case)
                     if os.path.isfile(os.path.join(d["dir"], f))), None)
        if path is None:
            QMessageBox.information(self, "Proudnice", "Objemová data tohoto případu nejsou stažená – zvol "
                                    "„Objemová data“ a stáhni výsledky znovu.")
            return
        gap = volume_incomplete(d, case)
        if gap:
            QMessageBox.information(self, "Proudnice", "Objemová data tohoto případu jsou neúplná (%s) – export "
                                    "zachytil jen část sítě (chyba exportu u sítí s mezní vrstvou do 20. 12. 2026). "
                                    "Proudnice z nich nejdou; návrh je potřeba spočítat znovu." % gap)
            return
        if self.st_view is None:
            self._sub_changed(self.sub.currentIndex())
        n_lines = self.st_n.currentData()
        stl = os.path.join(cb.item_dir(d["batch"], d["slug"]), "geometry", "system.stl")
        self.st_btn.setEnabled(False)
        self.st_info.setText("Počítám…")

        def work(progress):
            return streamlines(path, stl, n_lines, progress)

        def done(res, err):
            self.st_btn.setEnabled(True)
            if err is not None:
                self.st_info.setText("Proudnice selhaly: %s" % err)
                return
            self._st_last = res
            self.show_streamlines(*res)
        j = Job(work, self)
        self.jobs.append(j)
        j.progress.connect(self.st_info.setText)
        j.done.connect(lambda r, e: (self.jobs.remove(j) if j in self.jobs else None,
                                     None if self._closing else done(r, e)))
        j.start()

    def show_streamlines(self, lines, solids, vmax):
        p = self.st_view
        p.clear_actors()
        for name, poly in solids.items():
            if name.startswith("inlet"):
                p.add_mesh(poly, color=K["acc"])
            elif name.startswith("outlet"):
                p.add_mesh(poly, color=K["amber"])
            elif name == "heatbox":
                p.add_mesh(poly, color=K["heat"], opacity=0.18)
            elif name == "hotend":
                p.add_mesh(poly, color="#E0532F", smooth_shading=True)
            elif name in ("hb_wires", "hb_bolt", "hb_bolt_top", "hb_bolt_bot"):
                p.add_mesh(poly, color="#4F78B0" if name == "hb_wires" else "#A3ABA6", smooth_shading=True)
            else:
                p.add_mesh(poly, color=K["chan"], opacity=0.15)
        if lines is not None and lines.n_points:
            want = self.st_color.currentData()
            if want == "T" and "T" in lines.point_data:
                T = np.asarray(lines["T"], float)
                lo, hi = float(np.nanpercentile(T, 1)), float(np.nanpercentile(T, 99.5))
                p.add_mesh(lines, scalars="T", cmap="inferno", clim=(lo, max(hi, lo + 0.1)), line_width=1.6,
                           scalar_bar_args={"title": "T [°C]", "color": K["muted"], "vertical": True,
                                            "position_x": 0.88, "position_y": 0.2, "height": 0.6, "width": 0.05})
            else:
                if want == "T":
                    self.st_info.setText("Teplota v objemových datech není (výpočet bez přenosu tepla).")
                p.add_mesh(lines, scalars="|u|", cmap="viridis", clim=(0, vmax), line_width=1.6,
                           scalar_bar_args={"title": "|u| [m/s]", "color": K["muted"], "vertical": True,
                                            "position_x": 0.88, "position_y": 0.2, "height": 0.6, "width": 0.05})
        p.camera_position = "iso"
        p.reset_camera()
        p.camera.zoom(1.5)
        p.render()
        if not (self.st_color.currentData() == "T" and (lines is None or "T" not in lines.point_data)):
            self.st_info.setText("%d bodů proudnic" % (0 if lines is None else lines.n_points))

    def shutdown(self):
        self._closing = True
        self._front_timer.stop()
        for v in (self.st_view, self.ht_view):
            if v is not None:
                try:
                    v.close()
                except Exception:  # noqa: BLE001
                    pass


_HOT_CACHE = {}


def hotend_map(item, case):
    """Povrch hotendu z geometrie dávky (geometry/system.stl, blok 'hotend') s hodnotami z exportu
    hotend_<případ>.csv (nejbližší uzel sítě). Tepelný tok otočený tak, aby teplo z bloku bylo kladné.
    Vrací (PolyData, {jméno: PolyData okolních těles}) nebo None. Pamatuje se podle souboru a času změny."""
    import pyvista as pv
    from vtkmodules.vtkCommonDataModel import vtkStaticPointLocator
    path = os.path.join(item["dir"], "hotend_%s.csv" % case)
    stl = os.path.join(cb.item_dir(item["batch"], item["slug"]), "geometry", "system.stl")
    if not (os.path.isfile(path) and os.path.isfile(stl)):
        return None
    key = (path, os.path.getmtime(path))
    if key in _HOT_CACHE:
        return _HOT_CACHE[key]
    solids = read_solids(stl)
    surf = solids.pop("hotend", None)
    if surf is None or not surf.n_points:
        return None
    d = read_fluent_ascii(path)
    P = _xyz(d)
    cloud = pv.PolyData(P)
    loc = vtkStaticPointLocator()
    loc.SetDataSet(cloud)
    loc.BuildLocator()
    idx = np.fromiter((loc.FindClosestPoint(q) for q in np.asarray(surf.points, float)), int, surf.n_points)
    for k in HOT_FIELDS:
        try:
            v = np.asarray(field_of(d, k), float)
        except KeyError:
            continue
        if k == "heat-flux" and np.nansum(v) < 0:
            v = -v
        surf[k] = v[idx]
    others = {n: p for n, p in solids.items() if n in ("hb_wires", "hb_bolt", "hb_bolt_top", "hb_bolt_bot", "heatbox")}
    _HOT_CACHE[key] = (surf, others)
    return _HOT_CACHE[key]


def read_solids(stl_path):
    """Bloky 'solid' z ASCII STL (geometry/system.stl) -> {jméno: PolyData}."""
    import pyvista as pv
    out, name, pts = {}, None, []
    with open(stl_path) as fh:
        for line in fh:
            t = line.strip()
            if t.startswith("solid "):
                name, pts = t[6:].strip(), []
            elif t.startswith("vertex "):
                pts.append([float(v) for v in t.split()[1:4]])
            elif t.startswith("endsolid") and name:
                P = np.asarray(pts, float)
                n = len(P) // 3
                faces = np.column_stack([np.full(n, 3), np.arange(n * 3).reshape(n, 3)]).ravel()
                out[name] = pv.PolyData(P, faces).clean(tolerance=1e-4)
                name = None
    return out


def streamlines(volume_path, stl_path, n_lines=300, progress=None):
    """Proudnice z objemového exportu Fluentu: body sítě s rychlostí -> pravidelná mřížka (gaussovská interpolace,
    mimo tekutinu nulová rychlost) -> stream tracer ze vstupů. Vrací (proudnice, plochy geometrie, max |u|)."""
    import pyvista as pv
    say = progress or (lambda m: None)
    say("Načítám objemová data…")
    d = read_fluent_ascii(volume_path)
    P = _xyz(d)
    U = np.column_stack([field_of(d, n) for n in ("x-velocity", "y-velocity", "z-velocity")])
    ok = np.isfinite(U).all(axis=1)
    P, U = P[ok], U[ok]
    say("Interpoluji pole (%d bodů)…" % len(P))
    cloud = pv.PolyData(P)
    cloud["U"] = U
    cloud["fluid"] = np.ones(len(P))
    try:                                        # výpočty s přenosem tepla mají i teplotu
        T = field_of(d, "temperature")[ok] - 273.15
        cloud["T"] = T
    except KeyError:
        T = None
    lo, hi = P.min(axis=0), P.max(axis=0)
    # rozteč mřížky: ~0.6 mm, max ~3 mil. bodů
    vol = np.prod(np.maximum(hi - lo, 1.0))
    h = max(0.6, (vol / 3.0e6) ** (1.0 / 3.0))
    dims = np.maximum((np.ceil((hi - lo) / h)).astype(int) + 1, 2)
    grid = pv.ImageData(dimensions=dims, spacing=(h, h, h), origin=lo)
    # mimo tekutinu nulová rychlost (proudnice tam skončí); null_value platí pro všechna pole najednou, takže
    # teplota se tam doplní zvlášť (dřív dostala nejnižší teplotu i rychlost -> rovné čáry ven ze soustavy)
    gi = grid.interpolate(cloud, radius=1.2 * h, sharpness=2.0, strategy="null_value", null_value=0.0)
    if T is not None:
        outside = np.asarray(gi["fluid"]) < 0.5
        Tg = np.asarray(gi["T"], float)
        Tg[outside] = float(np.nanmin(T))
        gi["T"] = Tg
    gi.set_active_vectors("U")
    solids = read_solids(stl_path) if os.path.isfile(stl_path) else {}
    seeds = []
    for name, poly in solids.items():
        if name.startswith("inlet"):
            seeds.append(poly)
    if seeds:
        src = seeds[0].merge(seeds[1:]) if len(seeds) > 1 else seeds[0]
        # body rovnoměrně po plochách vstupů
        tri = src.triangulate()
        F = np.asarray(tri.faces).reshape(-1, 4)[:, 1:]
        A = np.asarray(tri.points)
        area = 0.5 * np.linalg.norm(np.cross(A[F[:, 1]] - A[F[:, 0]], A[F[:, 2]] - A[F[:, 0]]), axis=1)
        rng = np.random.default_rng(1)
        pick = rng.choice(len(F), size=n_lines, p=area / area.sum())
        r1, r2 = rng.random(n_lines), rng.random(n_lines)
        s1 = np.sqrt(r1)
        S = (A[F[pick, 0]] * (1 - s1)[:, None] + A[F[pick, 1]] * (s1 * (1 - r2))[:, None]
             + A[F[pick, 2]] * (s1 * r2)[:, None])
        source = pv.PolyData(S)
    else:
        idx = np.random.default_rng(1).choice(len(P), size=min(n_lines, len(P)), replace=False)
        source = pv.PolyData(P[idx])
    say("Trasuji proudnice…")
    lines = gi.streamlines_from_source(source, vectors="U", integration_direction="forward",
                                       max_steps=4000, initial_step_length=0.5, step_unit="cl",
                                       terminal_speed=1e-3, max_length=5000.0)
    if lines.n_points:
        lines["|u|"] = np.linalg.norm(np.asarray(lines["U"]), axis=1)
        # zahodit zbytky kratsi nez 5 mm (semena tesne u steny)
        try:
            conn = lines.connectivity()
            keep = []
            for rid in np.unique(conn["RegionId"]):
                part = conn.extract_points(conn["RegionId"] == rid, adjacent_cells=False)
                b = part.bounds
                if max(b[1] - b[0], b[3] - b[2], b[5] - b[4]) > 5.0:
                    keep.append(part)
            if keep:
                lines = keep[0].merge(keep[1:]) if len(keep) > 1 else keep[0]
        except Exception:  # noqa: BLE001
            pass
    vmax = float(np.nanpercentile(np.linalg.norm(U, axis=1), 99)) if len(U) else 1.0
    return lines, solids, vmax
