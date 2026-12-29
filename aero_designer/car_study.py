"""Convergence study celého auta (bez GUI): stejné auto na třech nebo čtyřech sítích a odhad, jak moc výsledek závisí
na síti.

Postup podle ASME (Celik a kol. 2008): velikost buňky h ~ (počet buněk)^(−1/3), z rozdílů mezi třemi nejjemnějšími
sítěmi řád konvergence p, z něj hodnota pro nekonečně jemnou síť (Richardsonova extrapolace) a nejistota nejjemnější
sítě (GCI s koeficientem 1,25). Platí to, jen když se výsledek se zjemněním posouvá pořád stejným směrem a čím dál
méně. Jinak se extrapolovat nesmí a nejistota se odhadne opatrně (converge). Rozdíl menší než kolísání výpočtu se
nehodnotí vůbec.
Sítě studie jsou stejné jako v dávkách aut (car_batch.MESH_PRESETS), takže závěr platí přímo pro ně. Kanály a hotend se
od jemné sítě dál nezjemňují (car_batch.SAME). Chyba sítě platí pro absolutní čísla; mezi auty na stejné síti se z velké
části odečte.
"""
import os

import numpy as np

from . import car_batch as cbt
from . import car_cfd as cc
from . import car_eval as ce
from . import car_test as ctst
from . import cfd_test as ct

# (klíč, název, jednotka, desetinná místa, vztahuje se k): vztlak se měří podílem odporu, protože bývá blízko nuly
QUANT = [("D", "Odpor", "N", 2, "D"), ("Lf", "Vztlak přední", "N", 2, "D"), ("Lr", "Vztlak zadní", "N", 2, "D"),
         ("Q", "Chladicí výkon", "W", 1, "Q")]
TOL = {"D": 0.02, "Lf": 0.03, "Lr": 0.03, "Q": 0.03}        # chyba sítě přijatelná pro porovnávání aut
P_RANGE = (0.5, 2.0)             # pod dolní mezí se rozdíly skoro nezmenšují, nad horní (řád schémat) je odhad příznivý
SAFETY = 1.25                    # koeficient GCI pro tři sítě
PLACE = {"karoserie": "na karoserii", "podvozek": "na podvozku", "kola": "na kolech",
         "chlazení": "v kanálech a heatboxu"}


# ------------------------------------------------------------------ data
def load(batch, root=None):
    """Sítě studie od hrubé po jemnou: [{mesh, label, slug, base, item, stage, cells, minfo, peak, row, vals, noise}];
    row, vals a noise jsou None, dokud síť nemá použitelný výsledek."""
    out = []
    for mesh in batch["study"]["meshes"]:
        it = next((i for i in batch["items"] if i["mesh"] == mesh), None)
        if it is None:
            continue
        base = cbt.results_dir(batch, it["slug"], root)
        lines = []
        have = os.path.isdir(base)
        state, stage, cells, minfo = ct.eval_run(base, lambda a, b, to=lines: to.append((a, b))) if have else (
            None, None, None, {})
        item = ce.load_item(batch, it["slug"], root)
        row = next((r for r in ce.speed_rows(item) if not r["bad"]), None) if item["summary"] else None
        m = {"mesh": mesh, "label": cbt.mesh_preset(mesh)["label"], "slug": it["slug"], "base": base, "item": item,
             "state": state or {}, "stage": stage or ce.item_state(batch, it["slug"])["stage"], "cells": cells,
             "minfo": minfo, "lines": lines, "peak": ctst.peak_memory(base) if have else {}, "row": row, "vals": None,
             "noise": None, "flow": None}
        if row is not None:
            m["vals"], m["noise"] = values(item, row)
            m["flow"] = (ce.flow_summary(item, row["name"]) or {}).get("mdot")
        out.append(m)
    return out


def values(item, row):
    """(hodnoty {D, Lf, Lr, Q}, jejich nejistota z kolísání výpočtu – car_eval.mean_error)."""
    h, u = row["heat"], ce.mean_error(item, row)
    v = {"D": row["D"], "Lf": row["Lf"], "Lr": row["Lr"], "Q": h["Q"] if h else None}
    # bez průběhu po iteracích aspoň posun průměru
    return v, {k: None if x is None else u.get(k, float(row["drift"].get(k) or 0.0) * abs(x if k == "Q" else v["D"]))
               for k, x in v.items()}


# ------------------------------------------------------------------ konvergence jedné veličiny
def order(e21, e32, r21, r32):
    """Řád konvergence z rozdílů sousedních sítí (e21 = střední − jemná, e32 = hrubá − střední, stejné znaménko)."""
    p = 1.0
    for _ in range(100):
        new = abs(np.log(e32 / e21) + np.log((r21 ** p - 1.0) / (r32 ** p - 1.0))) / np.log(r21)
        new = min(max(float(new), 1e-3), 20.0)
        if abs(new - p) < 1e-9:
            break
        p = new
    return p


def converge(h, v, u):
    """Vyhodnotí jednu veličinu na sítích od jemné po hrubou (h velikost buňky, v hodnoty, u jejich kolísání); řád
    určují tři nejjemnější. Vrací {"kind", "p", "best" (nejlepší odhad skutečné hodnoty), "unc" (nejistota nejjemnější
    sítě), "err" (chyby sítí proti best)}. kind: "noise" mezi dvěma nejjemnějšími sítěmi je rozdíl jen v kolísání
    výpočtu, "good" blíží se ustálené hodnotě, "wave" střídá směr, "grow" rozdíly se nezmenšují (unc jako pro 1. řád),
    "two" jen dvě sítě."""
    h, v, u = [np.asarray(x, float) for x in (h, v, u)]
    e = np.diff(v)                                                        # střední − jemná, hrubá − střední
    lim = np.hypot(u[1:], u[:-1])
    r = h[1:] / h[:-1]
    out = {"p": None, "best": float(v[0])}
    if abs(e[0]) <= lim[0]:
        out.update(kind="noise", unc=float(lim[0]))
    elif len(v) < 3:
        out.update(kind="two", unc=float(3.0 * abs(e[0]) / (r[0] ** 2 - 1.0)))          # GCI pro dvě sítě a řád 2
    elif e[0] * e[1] <= 0.0:
        out.update(kind="wave", unc=float(0.5 * np.ptp(v[:3])))
    else:
        p = order(e[0], e[1], r[0], r[1]) if abs(e[1]) > abs(e[0]) else 0.0
        if p < P_RANGE[0]:
            out.update(kind="grow", unc=float(SAFETY * abs(e[0]) / (r[0] - 1.0)))
        else:
            p = min(p, P_RANGE[1])
            d = e[0] / (r[0] ** p - 1.0)                                  # o tolik je jemná síť ještě vedle
            out.update(kind="good", p=p, best=float(v[0] - d), unc=float(SAFETY * abs(d)))
    out["err"] = [float(x - out["best"]) for x in v]
    return out


# ------------------------------------------------------------------ vyhodnocení
def study(meshes):
    """Konvergence veličin ze sítí s výsledkem: {"used" (od jemné po hrubou), "h", "q" {klíč: converge}, "ref"
    (vztažné hodnoty), "rows" [(název, chyby {klíč: podíl}, vyhovuje, čas auta – car_time)] od nejhrubší sítě}, nebo
    None, když jsou hotové méně než dvě sítě."""
    used = [m for m in meshes[::-1] if m["vals"] and m["cells"]]
    if len(used) < 2:
        return None
    h = np.array([(used[0]["cells"] / m["cells"]) ** (1.0 / 3.0) for m in used])
    if np.any(np.diff(h) < 0.02):
        return None                                                      # sítě vyšly stejně velké, není co srovnávat
    q = {k: converge(h, [m["vals"][k] for m in used], [m["noise"][k] for m in used]) for k, *_x in QUANT
         if all(m["vals"][k] is not None for m in used)}
    ref = {k: abs(q[base]["best"]) or 1.0 for k, _n, _u, _d, base in QUANT if k in q}
    sure = all(c["kind"] == "good" or c["unc"] <= TOL[k] * ref[k] for k, c in q.items())
    rows = []
    for i, m in reversed(list(enumerate(used))):
        err = {k: c["err"][i] / ref[k] for k, c in q.items()}
        rows.append((m["label"], err, sure and all(abs(e) <= TOL[k] for k, e in err.items()), car_time(m)))
    return {"used": used, "h": h, "q": q, "ref": ref, "rows": rows}


def car_time(m):
    """Jak dlouho by na téhle síti a stejném počtu uzlů trvalo jedno auto se třemi rychlostmi, podle časů ze studie:
    "3–6 h"."""
    spi, n = m["row"]["case"].get("s_per_iter"), len((m["state"].get("nodes") or "").split()) or 1
    if not spi:
        return "–"
    s, mil = dict((m["item"]["info"] or {}).get("setup") or {}, speeds=list(cc.SPEEDS)), m["cells"] / 1e6
    e = cbt.estimate(s, m["mesh"], None, n, mil, pace=cbt.pace_of(
        s, spi, mil, n, m["row"]["case"].get("eval_s_per_iter")))
    more = float(m["minfo"].get("seconds") or 0.0) / 3600.0 - e["mesh_h"]
    return ce.hours_text((e["hours_min"] + more, e["hours"] + more)) + (" na %d uzlech" % n if n > 1 else "")


def _pct(x):
    return ("+" if x >= 0.0005 else "") + ce.num(100.0 * x) + " %"


def _conclusion(st):
    """(úroveň, věta do okna) – která síť stačí."""
    pick, last = next((r for r in st["rows"] if r[2]), None), st["rows"][-1]        # řádky jsou od nejhrubší sítě
    if pick:
        return "OK", "Stačí %s%s síť (odpor %s%s)." % (
            "až " if pick is last else "", pick[0].lower(), _pct(pick[1]["D"]),
            ", teplo %s" % _pct(pick[1]["Q"]) if "Q" in pick[1] else "")
    vague = [n for k, n, *_x in QUANT if k in st["q"] and st["q"][k]["kind"] != "good"
             and st["q"][k]["unc"] > TOL[k] * st["ref"][k]]
    if vague:
        return "POZOR", "Se sítí se ještě mění %s." % ", ".join(n.lower() for n in vague)
    k, e = max(last[1].items(), key=lambda kv: abs(kv[1]) / TOL[kv[0]])
    return "POZOR", "Nestačí ani %s síť (%s %s)." % (last[0].lower(), next(
        n for q, n, *_x in QUANT if q == k).lower(), _pct(e))


def _describe(st, add):
    """Slovní popis konvergence veličin a kam zjemňovat."""
    text = {"noise": "rozdíl mezi nejjemnějšími sítěmi je menší než kolísání výpočtu",
            "wave": "mezi sítěmi střídá směr, konečnou hodnotu nejde odhadnout", "two": "jen dvě sítě, odhad je hrubý",
            "grow": "se zjemněním se nepřestává měnit, všechny sítě jsou na to hrubé"}
    for k, name, unit, dec, _b in QUANT:
        c = st["q"].get(k)
        if c is None:
            continue
        vals = " → ".join(ce.num(m["vals"][k], dec) for m in st["used"][::-1])
        what = text.get(c["kind"]) or "blíží se k %s %s (řád konvergence %s)" % (ce.num(c["best"], dec), unit,
                                                                              ce.num(c["p"]))
        rel = c["unc"] / st["ref"][k]
        add("POZOR" if rel > TOL[k] else "OK", "%s [%s]: %s – %s; nejistota %s sítě ±%s %%%s." % (
            name, unit, vals, what, st["used"][0]["label"].lower().replace("á", "é"), ce.num(100.0 * rel),
            " odporu" if k in ("Lf", "Lr") else ""))
    groups = [(lab, [m["row"]["groups"].get(g, {"D": 0.0})["D"] for m in st["used"][::-1]]) for g, lab in cc.GROUPS
              if any(g in m["row"]["groups"] for m in st["used"])]
    add("INFO", "Odpor po dílech od hrubé sítě k jemné [N]: %s." % "; ".join(
        "%s %s" % (lab.lower(), " → ".join(ce.num(x, 2) for x in v)) for lab, v in groups))
    hint, last = [], st["rows"][-1][1]
    loose = {k for k, c in st["q"].items() if max(abs(last[k]), c["unc"] / st["ref"][k]) > TOL[k]}
    if "Q" in loose:
        hint.append("chladicí výkon závisí na síti v kanálech, heatboxu a na hotendu")
    if loose - {"Q"}:
        lab = max(groups, key=lambda g: abs(g[1][-1] - g[1][-2]))[0]
        hint.append("síly se nejvíc mění %s" % PLACE.get(lab.lower(), "tady: " + lab.lower()))
    if hint:
        add("INFO", "Kde zjemnit: %s." % " a ".join(hint))
        add("INFO", "Pro srovnání aut musí být všechna na stejné síti: chyba sítě je u nich podobná a z velké části se "
                    "odečte. Dvě nejlepší auta ověř ještě na jemnější síti, jestli zůstane rozdíl mezi nimi.")


def evaluate(batch, root=None):
    """Vyhodnotí staženou studii a zapíše report.txt a report.json (car_test.write_report)."""
    lines = []

    def add(level, text):
        lines.append((level, ctst.czech(text)))
    meshes = load(batch, root)
    for m in meshes:
        _check(m, add)
    fills = {m["label"].lower(): m["minfo"].get("fill") or m["minfo"].get("fill_want") for m in meshes if m["vals"]}
    if len(set(fills.values())) > 1:
        add("POZOR", "Sítě nemají stejnou výplň (%s), srovnání je jen orientační." % ", ".join(
            "%s %s" % kv for kv in fills.items()))
    if ctst.old_meshes(batch):
        add("INFO", "Od téhle studie se sítě změnily (jemnější kola, jejich úplav, záď a příď), závěr o tom, která "
                    "síť stačí, platí pro dnešní jen přibližně.")
    st, short, tables, chart = study(meshes), "", [], []
    ready = sum(m["vals"] is not None for m in meshes)
    if st:
        _describe(st, add)
        level, short = _conclusion(st)
        if len(st["used"]) < len(batch["study"]["meshes"]):
            short = "%s Zatím jen %d ze %d sítí." % (short, len(st["used"]), len(batch["study"]["meshes"]))
        add(level, short)
        tables, chart = _tables(meshes, st), _chart(st)
    elif ready:
        add("INFO", "Na srovnání sítí je potřeba výsledek aspoň dvou sítí s různým počtem buněk (hotové: %s)." % (
            ", ".join(m["label"].lower() for m in meshes if m["vals"]) or "žádná"))
    if not short:
        short = next((text for level, text in lines if level == "CHYBA"), "")
    s = batch["study"]
    title = "Convergence study %s – %s, %s m/s" % (batch["id"], s.get("label", "?"),
                                                   ", ".join("%g" % v for v in s["speeds"]))
    return ctst.write_report(batch, root, title, ctst.verdict_of(lines, [m["stage"] for m in meshes]), lines, tables,
                             short, chart=chart, runs={m["slug"]: ctst.run_id(m["state"]) for m in meshes})


def _check(m, add):
    """Kontrola jedné sítě: do zprávy jen potíže a jeden řádek s tím, co síť stála."""
    head = "%s síť: " % m["label"]

    def tell(level, text):
        if level in ("CHYBA", "POZOR"):
            add(level, head + text)
    item, info, summ = m["item"], m["item"]["info"] or {}, m["item"]["summary"]
    if not os.path.isdir(m["base"]) or not (m["state"] or summ):
        add("INFO", head + ("ještě se nepočítala." if m["stage"] is None else "výsledky nejsou stažené."))
        return
    for level, text in m["lines"]:
        tell(level, text)
    ctst.check_mesh(m["minfo"], ct._text(os.path.join(m["base"], "log.mesh")) or "", m["base"], tell)
    if summ is None:
        ctst.no_summary(ct._text(os.path.join(m["base"], "log.solve")) or "", m["stage"], tell)
        if m["stage"] not in ct.DONE_STAGES:
            add("INFO", head + "ještě se počítá.")
        return
    ctst.check_solve(item, info, summ, m["cells"], tell)
    r = m["row"]
    if r is None:
        return
    if not r["converged"]:
        add("POZOR", head + "průměr se úplně neustálil (%s)." % ce.unsettled_text(r))
    yp = (r["case"].get("yplus") or {}).get("hotend") or {}
    spi, peak, nodes = r["case"].get("s_per_iter"), max(m["peak"].values(), default=None), (
        m["state"].get("nodes") or "").split()
    add("INFO", head + ", ".join(t for t in (
        "%s mil. buněk" % ce.num(m["cells"] / 1e6, 2) if m["cells"] else "",
        "síť %.0f min" % (float(m["minfo"]["seconds"]) / 60.0) if m["minfo"].get("seconds") else "",
        "výpočet na %d uzlech (%s)" % (len(nodes), " + ".join(nodes)) if len(nodes) > 1 else "",
        "%s iterací po %s s" % (r["iterations"], ce.num(spi)) if spi else "",
        "paměť %.0f GB" % peak if peak else "",
        "y+ hotendu %s" % ce.num(yp["avg"], 2) if yp.get("avg") is not None else "") if t) + ".")
    if peak and peak > cbt.SAFE_GB:
        add("POZOR", head + "paměť uzlu (%.0f GB) je skoro plná." % cbt.NODE_GB)


def _tables(meshes, st):
    q = st["q"]
    keys = [x for x in QUANT if x[0] in q]
    rows = []
    for m in meshes:
        v = m["vals"]
        rows.append([m["label"], ce.num(m["cells"] / 1e6, 2) if m["cells"] else "–"] + [
            ce.num(v[k], dec) if v else "–" for k, _n, _u, dec, _b in keys] + [
            ce.num(1000.0 * m["flow"], 2) if m["flow"] else "–"])
    if any(c["kind"] == "good" for c in q.values()):
        rows.append(["Odhad bez chyby sítě", ""] + [
            ce.num(q[k]["best"], dec) if q[k]["kind"] == "good" else "–" for k, _n, _u, dec, _b in keys] + [""])
    out = [{"title": "Výsledky při %g m/s" % st["used"][0]["row"]["v"], "rows": rows, "levels": [""] * len(rows),
            "head": ["Síť", "Buněk [mil.]"] + ["%s [%s]" % (n, u) for _k, n, u, _d, _b in keys] + ["Průtok [g/s]"]}]
    rows = [[name] + [_pct(err[k]) for k, *_x in keys] + [time_] for name, err, _good, time_ in st["rows"]]
    levels = ["OK" if r[2] else "" for r in st["rows"]]
    rows.append(["Nejistota nejjemnější"] + ["±%s %%" % ce.num(100.0 * q[k]["unc"] / st["ref"][k])
                                             for k, *_x in keys] + [""])
    rows.append(["Přijatelná chyba"] + ["%s %%" % ce.num(100.0 * TOL[k], 0) for k, *_x in keys] + [""])
    out.append({"title": "Chyba způsobená sítí (vztlak v procentech odporu)", "rows": rows, "levels": levels + ["", ""],
                "head": ["Síť"] + [n for _k, n, *_x in keys] + ["Auto, 3 rychlosti"]})
    return out


def _chart(st):
    """Data grafu: hodnoty proti velikosti buněk (jemná síť = 1, odhad bez chyby sítě = 0); std = pořadí sítě, na které
    se počítají dávky aut, nebo None."""
    out, meshes = [], [m["mesh"] for m in st["used"]]
    std = meshes.index(cbt.DEFAULT_MESH) if cbt.DEFAULT_MESH in meshes else None
    for k, name, unit, dec, _b in QUANT:
        c = st["q"].get(k)
        if c is None:
            continue
        out.append({"name": name, "unit": unit, "dec": dec, "kind": c["kind"], "p": c["p"], "best": c["best"],
                    "h": [round(float(x), 4) for x in st["h"]], "v": [m["vals"][k] for m in st["used"]],
                    "u": [m["noise"][k] for m in st["used"]], "label": [m["label"] for m in st["used"]],
                    "cells": [m["cells"] for m in st["used"]], "tol": TOL[k] * st["ref"][k], "ref": st["ref"][k],
                    "std": std})
    return out
