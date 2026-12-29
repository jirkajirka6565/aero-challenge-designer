"""Vyhodnocení CFD celého auta v tunelu (bez GUI): síly a jejich rozdělení na nápravy, stabilita, chladicí výkon,
průtok kanály a pole na povrchu auta. Testy vyhodnocují car_test a car_study.

Vstup: case.json (popis výpočtu), results/summary.json (síly po dílech pro každou rychlost – remote/car_solve.py),
forces.csv (průběh po iteracích), probes_*.npz (roviny v kanálech), surface_*.npz a slice_*.npz (pole).
"""
import csv
import json
import os
import re
import time

import numpy as np

from . import car_batch as cbt
from . import car_cfd as cc
from . import cfd_batch as cb
from . import cfd_test as ct

REF_SPEED = 35.0                 # rychlost, při které se porovnává chlazení (pravidla ji neuvádějí)
GROUP_LABEL = dict(cc.GROUPS)
RUNNING = ("meshing", "solving", "nodes", "packing")          # nodes = zkouška více uzlů na konci Testu simulací


# ------------------------------------------------------------------ načtení
def load_item(batch, slug_, root=None):
    """Výsledek jednoho auta: {batch, slug, label, info, summary, dir, state, status}. status: "ok" (hotovo),
    "running" (staženo během výpočtu), "crashed" (výpočet spadl, část rychlostí je), "failed" (nic nevyšlo),
    "missing" (nestaženo)."""
    d = cbt.results_dir(batch, slug_, root)
    info = cbt.load_case(batch, slug_, root)
    summ = ct._json(os.path.join(d, "summary.json"))
    state = ct._json(os.path.join(d, "state.json")) or ct._json(os.path.join(os.path.dirname(d), "state.json")) or {}
    entry = next((i for i in batch["items"] if i["slug"] == slug_), {})
    stage = state.get("stage")
    if summ is None:
        status = "failed" if stage in ("failed", "stopped") else "running" if stage in RUNNING else "missing"
    elif summ.get("ok"):
        status = "ok"
    elif stage in RUNNING:
        status = "running"
    else:
        status = "crashed" if any(c.get("forces") for c in summ.get("cases") or []) else "failed"
    return {"batch": batch, "slug": slug_, "label": entry.get("label", slug_), "info": info, "summary": summ, "dir": d,
            "state": state, "status": status}


# ------------------------------------------------------------------ stav výpočtů návrhů z projektu
_CASE = {}                       # {cesta summary.json / case.json: (čas změny, obsah)} – soubory se čtou opakovaně


def _cached(path, read):
    try:
        t = os.stat(path)
    except OSError:
        return None
    sig = (t.st_mtime_ns, t.st_size)
    hit = _CASE.get(path)
    if hit is None or hit[0] != sig:
        hit = _CASE[path] = (sig, read())
    return hit[1]


MESSAGES = (("objemova sit selhala", "objemová síť selhala"), ("viz vypis vyse", "viz výpis výše"),
            ("opakuji s mezni vrstvou stupne", "opakuji s mezní vrstvou stupně"),
            ("tabulka oblasti nejde precist", "tabulka oblastí nejde přečíst"), ("vypln zustala", "výplň zůstala"),
            ("dily bez ploch po obaleni", "díly bez ploch po obalení"), ("dily bez zony v siti (cele schovane v "
             "karoserii?)", "díly bez zóny v síti (celé schované v karoserii?)"),
            (" misto ", " místo "), ("vypln", "výplň"), ("stupen", "stupeň"), (">> OPAKOVAT: ", ""),
            ("vypocet potrebuje vic uzlu s volnou pameti", "výpočet potřebuje víc uzlů s volnou pamětí"),
            ("vypocet se do pameti nevejde: na", "výpočet se do paměti nevejde: na"), (" uzlu potrebuje asi", " uzlech "
             "potřebuje asi"), ("na 1 uzlech", "na 1 uzlu"), ("GB, volnych je", "GB, volných je"),
            ("pocet uzlu, na ktere se vejde", "počet uzlů, na které se vejde"),
            ("neodpovida", "neodpovídá"), ("je obsazeny", "je obsazený"), ("ceka na", "čeká na"),
            ("ma malo volne pameti", "má málo volné paměti"),
            ("chybi volne licence ANSYS", "chybí volné licence ANSYS"), ("spojeni uzlu", "spojení uzlů"),
            ("s bez vypisu", "s bez výpisu"),
            ("sit se nevytvorila", "síť se nevytvořila"), ("vypocet nedobehl", "výpočet nedoběhl"),
            ("vypocet divergoval", "výpočet divergoval"), ("vypocet skoncil chybou", "výpočet skončil chybou"),
            ("iteracich - opakuji opatrneji", "iteracích – opakuji opatrněji"), ("i opatrne - ", "i opatrně – "),
            ("bez prvni rychlosti nejde pokracovat", "bez první rychlosti nejde pokračovat"),
            ("tato rychlost nema platny vysledek", "tato rychlost nemá platný výsledek"),
            ("numerika pro spatne bunky se nezapnula", "numerika pro špatné buňky se nezapnula"),
            ("prvni potiz", "první potíž"), ("bez vysledku zustaly rychlosti", "bez výsledku zůstaly rychlosti"),
            ("casovy limit", "časový limit"), ("zastaveno uzivatelem", "zastaveno uživatelem"),
            ("geometrie nejde rozbalit (plny disk?)", "geometrie nejde rozbalit (plný disk?)"),
            ("preruseno", "přerušeno"), (">> CHYBA: ", ""), (">> POZOR: ", ""))


WAITS = ("čeká na licence", "čeká na uzly")                 # začátky zpráv, když výpočet stojí a čeká


def message_text(msg, speeds=0):
    """Zpráva z clusteru (skripty píší bez diakritiky) česky; speeds = počet rychlostí dávky. U hotového auta se píše,
    jen když se některá rychlost neustálila."""
    m = re.fullmatch(r"(\d+) ustalenych pripadu", msg or "")
    if m:
        return "" if int(m.group(1)) >= speeds else "ustálené rychlosti: %s z %d" % (m.group(1), speeds)
    for a, b in MESSAGES:
        msg = (msg or "").replace(a, b)
    return re.sub(r"\bv\d+(?:p\d+)?(?: v\d+(?:p\d+)?)*\b(?=:|$)", lambda m: "%s m/s" % cb.and_list(
        [v[1:].replace("p", ",") for v in m.group(0).split()]), msg)


def phase_text(phase):
    """Fáze výpočtu z logu ("Pripad v35 (v = 35 m/s, …)") česky: "35 m/s", dvě rychlosti zároveň "45 + 25 m/s"."""
    v = re.findall(r"v = ([\d.]+) m/s", phase or "")
    return "%s m/s" % " + ".join(v).replace(".", ",") if v else ""


def item_state(batch, slug_):
    """Stav auta z posledního známého stavu dávky: {stage, node, nodes (všechny uzly výpočtu), on (jméno uzlu, u víc
    uzlů jejich počet), iter, phase, parts (další rychlosti běží zároveň, iter má ta pomalejší), message, wait (na co
    výpočet čeká), start, end, bad, dead}. dead = uzel, který auto počítal, už neběží."""
    ls = batch.get("last_status") or {}
    s = (ls.get("items") or {}).get(slug_) or {}
    st = s.get("state") if isinstance(s.get("state"), dict) else {}
    if s.get("claimed") == "":                    # vrácené do fronty (dopočítat): stav minulého pokusu už neplatí
        st = {}
    node = s.get("claimed") or st.get("node") or ""
    speeds = (batch.get("test") or batch.get("setup") or {}).get("speeds") or cc.SPEEDS
    nodes, msg = (st.get("nodes") or "").split() or [node] * bool(node), message_text(st.get("message"), len(speeds))
    wait = next((w for w in WAITS if st.get("stage") in RUNNING and msg.startswith(w)), "")
    many = "%d %s" % (len(nodes), "uzly" if len(nodes) < 5 else "uzlů")
    return {"stage": st.get("stage"), "node": node, "nodes": nodes, "on": many if len(nodes) > 1 else node,
            "iter": s.get("iter") or "", "phase": phase_text(s.get("phase")), "message": msg, "wait": wait,
            "parts": (s.get("phase") or "").startswith("cast"),
            "start": st.get("start"), "end": st.get("end"), "bad": cb.diverged_item(s),
            "claimed": bool(s.get("claimed")),
            "dead": bool(node) and (ls.get("alive") or {}).get(node) is False}


def left_over(batch):
    """Proč část dávky zůstala nespočítaná, i když uzly už skončily: málo paměti nebo malá skupina uzlů. "" = nic."""
    status = batch.get("last_status") or {}
    workers = {n: w for n, w in (status.get("workers") or {}).items() if isinstance(w, dict)}
    left = [i for i in batch["items"] if not ((status.get("items") or {}).get(i["slug"]) or {}).get("claimed")]
    if not left:
        return ""
    if not cbt.running(batch) and any(w.get("few") for w in workers.values()):
        it = max(left, key=lambda i: i.get("n_nodes") or 1)
        return "%s síť potřebuje %d uzly. Zaškrtni je a dopočítej ji." % (
            cbt.mesh_preset(cbt.item_mesh(batch, it["slug"]))["label"], it.get("n_nodes") or 1)
    small = sorted(n for n, w in workers.items() if w.get("small"))
    return "Uzel %s má málo paměti, dopočítej to na jiném." % ", ".join(small) if small else ""


def status_time(batch):
    """Kdy se naposledy načetl stav dávky z clusteru [s od epochy], nebo None."""
    try:
        return time.mktime(time.strptime(batch.get("last_status_time") or "", "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def progress(batch, slug_):
    """Jak daleko je výpočet podle posledního známého stavu: {"part" (podíl hotových iterací, None = řešič zatím
    neběží), "left" (odhad zbývajících hodin, None = neběží), "hours" (odhad celé doby)}. Jak je uzel rychlý, ukáže
    doba, po kterou výpočet běží; z cbt.estimate se bere jen poměr mezi sítí a řešičem."""
    spec = batch.get("test") or batch.get("study") or {}
    speeds = cc.speed_order(spec.get("speeds") or cc.merged_setup(batch.get("setup"))["speeds"])
    iters, st, now = spec.get("iter") or cbt.ITER, item_state(batch, slug_), time.time()
    nodes = st["nodes"]
    if not nodes or st["stage"] == "meshing":                # síť dělá jeden uzel, výpočet dostane celou jeho skupinu
        big = next((i.get("n_nodes") or 1 for i in batch["items"] if i["slug"] == slug_), 1) > 1
        if big or batch.get("every"):
            groups = batch.get("groups") or []
            nodes = next((g for g in groups if g[0] == st["node"]), nodes or max(groups, key=len, default=[]))
    cells = next((i.get("cells") for i in batch["items"] if i["slug"] == slug_), None)
    e = cbt.estimate(dict(batch.get("setup") or {}, speeds=speeds), cbt.item_mesh(batch, slug_), iters,
                     max(len(nodes), 1), cells, cbt.split_from(batch))
    out = {"part": None, "left": None, "hours": e["hours"]}
    if st["stage"] not in ("meshing", "solving") or not st["start"]:
        return out
    seen = status_time(batch) or now
    spent = max(seen - st["start"], 0.0) / 3600.0
    if st["stage"] == "meshing":
        left = max(e["mesh_h"] - spent, 0.1 * e["mesh_h"]) + e["solve_h"]
    else:
        first, nxt, later = iters["first"]["max"], iters["next"]["max"], len(speeds) - 1
        k = 1 if st["parts"] else next(
            (i for i, v in enumerate(speeds) if phase_text("v = %g m/s" % v) == st["phase"]), 0)
        it = int(st["iter"] or 0)
        if it > (nxt if k else first):                      # poslední vypsaná iterace je ještě z předchozí rychlosti
            it = 0
        if k:                                               # zároveň: každá polovina uzlů má jen část rychlostí
            it = e["first_h"] + (e["solve_h"] - e["first_h"]) * min(
                (nxt * (k - 1) + it) / float(nxt * (max(later - 1, 1) if st["parts"] else later)), 1.0)
        else:
            it = e["first_h"] * it / first
        out["part"] = it / e["solve_h"]
        done = (e["mesh_h"] + out["part"] * e["solve_h"]) / e["hours"]
        left = spent * (1.0 - done) / done
    out["left"] = max(left - max(now - seen, 0.0) / 3600.0, 0.0)
    return out


def run_index(root=None):
    """Výpočty aut na tomto počítači: {klíč návrhu: [běh, …]} od nejnovější dávky. Běh: {batch, slug, hash, mesh, turb,
    state (item_state), status (load_item, None = nestaženo), D, Q, warn}."""
    out = {}
    for b in cbt.list_batches(root):
        for it in b["items"]:
            info = _cached(os.path.join(cbt.item_dir(b, it["slug"], root), "case.json"),
                           lambda i=it: cbt.load_case(b, i["slug"], root)) or {}
            s = info.get("setup") or b.get("setup") or {}
            run = {"batch": b["id"], "created": b.get("created", ""), "slug": it["slug"],
                   "hash": info.get("design_hash"), "mesh": cbt.item_mesh(b, it["slug"]), "turb": s.get("turb"),
                   "state": item_state(b, it["slug"]), "status": None, "D": None, "Q": None, "warn": []}
            res = brief(b, it["slug"], root)
            if res:
                run.update(res)
            out.setdefault(it["key"], []).append(run)
    return out


def brief(batch, slug_, root=None):
    """Stručný výsledek auta {status, D, D_ref (odpor při REF_SPEED), Q, warn}, nebo None (nestaženo). Pamatuje se,
    dokud se soubor nezmění."""
    def read():
        item = load_item(batch, slug_, root)
        m = car_metrics(item)
        return {"status": item["status"], "D": m["D_sum"], "Q": m["Q"], "warn": m["warn"],
                "D_ref": next((r["D"] for r in m["good"] if r["v"] == REF_SPEED), None)}
    return _cached(os.path.join(cbt.results_dir(batch, slug_, root), "summary.json"), read)


def item_run(batch, slug_, root=None):
    """Stav a stručný výsledek jednoho výpočtu dávky: {state (item_state), status (None = nestaženo), D, Q, warn}. Ve
    studii je D odpor při její jediné rychlosti."""
    run = dict({"state": item_state(batch, slug_), "status": None, "D": None, "Q": None, "warn": []},
               **(brief(batch, slug_, root) or {}))
    if batch.get("study"):
        run["D"] = run.get("D_ref")
    return run


def num(v, dec=1):
    return ("%.*f" % (dec, v)).replace(".", ",").replace("-", "−")


def hours_text(h):
    """Doba výpočtu h [h] nebo rozmezí (nejméně, nejvýš): 50 min, 1,4 h, 15 h, 3–6 h."""
    lo, hi = h if isinstance(h, tuple) else (h, h)
    if hi < 0.95:
        return "%d min" % max(5 * round(12.0 * hi), 5)
    a, b = [num(x) if hi < 3.0 else "%d" % round(x) for x in (lo, hi)]
    return "%s h" % b if a == b else "%s–%s h" % (a, b)


def run_text(run, dec=1):
    """(text, úroveň) stavu běhu pro seznam aut; úroveň: "ok", "run", "warn", "fail", "none"; dec = desetinná místa
    odporu."""
    st = run["state"]
    stage = st["stage"]
    if run["status"] in ("ok", "crashed", "running") and (run["D"] is not None or run["Q"] is not None):
        parts = ([num(run["D"], dec) + " N"] if run["D"] is not None else []) + (
            [num(run["Q"]) + " W"] if run["Q"] is not None else [])
        if run["status"] == "ok":
            return " · ".join(parts), "warn" if run["warn"] else "ok"
        if stage not in RUNNING:
            return " · ".join(parts + ["nedoběhlo"]), "warn"
    if stage in RUNNING and st["dead"]:
        return "uzel %s přestal běžet" % st["node"], "fail"
    if st["wait"]:
        return "%s · %s" % (st["wait"], st["on"]), "run"
    if stage == "meshing":
        return "síť · %s" % st["on"], "run"
    if stage == "solving":
        it = ("iterace %s" if len(st["nodes"]) < 2 else "it. %s") % st["iter"] if st["iter"] else ""
        return " · ".join(t for t in (st["phase"], it, st["on"]) if t), "run"
    if stage == "packing":
        return "balí výsledky", "run"
    if stage == "done":
        return ("diverguje", "warn") if st["bad"] else ("hotovo, čeká na stažení", "ok")
    if stage == "failed" or run["status"] == "failed":
        return "chyba", "fail"
    if stage == "stopped":
        return "zastaveno", "warn"
    return ("spouští se" if st["claimed"] else "čeká na uzel"), "run"


# ------------------------------------------------------------------ síly a teplo
def heat(info, c):
    """Teplo odvedené z bloku při jedné rychlosti: {Q, Q_hotend, Q_bolt, eta, h, dT} nebo None. Šroub je v CFD na
    teplotě bloku, vedení ocelí se započítá jako žebro (cfd_results.fin_heat)."""
    from .cfd_results import fin_heat
    th = c.get("thermal") or {}
    qz, az = th.get("q_zones") or {}, th.get("area_zones") or {}
    if not qz.get("hotend"):
        return None
    ti = info.get("thermal") or {}
    dT = float(th["t_hot"]) - float(th["t_inf"])
    q_hotend, q_bolt, etas = float(qz["hotend"]), 0.0, []
    for fin in ti.get("fins") or []:
        qi = qz.get(fin["zone"])
        if qi:
            qf, eta, _h = fin_heat(fin, float(qi), az.get(fin["zone"]), float(ti.get("bolt_k") or 0.0), dT)
            q_bolt += qf
            if eta is not None:
                etas.append(eta)
    A = float(az.get("hotend") or 0.0) or float(ti.get("hot_area_mm2") or 0.0) * 1e-6
    return {"Q": q_hotend + q_bolt, "Q_hotend": q_hotend, "Q_bolt": q_bolt, "eta": etas, "dT": dT,
            "h": q_hotend / (A * dT) if A > 0 and dT else None, "Q_cfd": float(sum(qz.values()))}


def speed_rows(item):
    """Výsledky po rychlostech (vzestupně): [{name, v, q, bad, D, L, M, Lf, Lr, ratio, cd, std, groups, heat, …}].
    Síly v N na celé auto v tunelu, groups = podíl skupin dílů (karoserie, podvozek, kola, chlazení)."""
    info, summ = item["info"] or {}, item["summary"] or {}
    xf, xr = info.get("sensors") or (-cc.SENSOR_X, cc.SENSOR_X)
    front = float(info.get("frontal_mm2") or 0.0) * 1e-6
    out = []
    for c in summ.get("cases") or []:
        f = c.get("forces") or {}
        row = {"name": c["name"], "v": float(c["v"]), "q": float(c["q"]), "bad": bool(c.get("diverged")) or not f,
               "iterations": c.get("iterations"), "converged": bool(c.get("converged")), "case": c}
        if not row["bad"]:
            groups = {}
            for zone, v in f.items():
                g = groups.setdefault(cc.group_of(zone) or "body", {"D": 0.0, "L": 0.0, "M": 0.0})
                g["D"] += float(v["fx"])
                g["L"] += float(v["fz"])
                g["M"] += float(v["my"])
            for g in groups.values():
                g["Lf"], g["Lr"] = cc.split_lift(g["L"], g["M"], xf, xr)
            tot = {k: sum(g[k] for g in groups.values()) for k in ("D", "L", "M")}
            lf, lr = cc.split_lift(tot["L"], tot["M"], xf, xr)
            row.update(tot, Lf=lf, Lr=lr, ratio=cc.lift_ratio(lf, lr), groups=groups, heat=heat(info, c),
                       cd=tot["D"] / (row["q"] * front) if front > 0 and row["q"] else None,
                       std=c.get("std") or {}, band=c.get("band") or {}, drift=c.get("drift") or {},
                       sem=c.get("sem") or {})
        out.append(row)
    return sorted(out, key=lambda r: r["v"])


def mean_error(item, row):
    """Nejistota průměrů rychlosti (řádek speed_rows) z kolísání výpočtu, dvě směrodatné chyby: {D, Lf, Lr [N], Q [W]}.
    Výpočty do 25. 12. 2026 ji nezapisovaly, dopočítá se z průběhu (forces.csv) stejně jako v car_solve.quality."""
    size = {"D": abs(row["D"]), "Lf": abs(row["D"]), "Lr": abs(row["D"])}
    if row["heat"]:
        size["Q"] = abs(row["heat"]["Q"])
    if row["sem"]:
        return {k: 2.0 * float(row["sem"][k]) * s for k, s in size.items() if k in row["sem"]}
    h, n, out = history(item).get(row["name"]) or {}, int(row["case"].get("avg_samples") or 0), {}
    for k, s in size.items():
        x = h.get(k)
        if x is not None and n >= 10 and len(x) >= n:
            m = np.array([p.mean() for p in np.array_split(x[-n:], 5)])
            whole = s if k != "Q" else abs(float(x[-n:].mean()))         # v průběhu je teplo bez účinnosti šroubu
            out[k] = 2.0 * float(m.std(ddof=1)) / 5.0 ** 0.5 * s / (whole or 1.0)
    return out


def with_error(value, err, dec):
    """Číslo s nejistotou průměru: "6,69 ± 0,05"; když není známá nebo je zanedbatelná, jen číslo."""
    return num(value, dec) + (" ± " + num(err, dec) if err is not None and round(err, dec) else "")


ERROR_NAME = {"D": "odpor", "Lf": "vztlak přední", "Lr": "vztlak zadní", "Q": "teplo"}


def unsettled_text(row):
    """Co se u neustálené rychlosti ještě mění: "odpor ±1,4 %" (nejistota průměru, vztlak v procentech odporu);
    u výpočtů do 25. 12. 2026 posun průměru."""
    if row["sem"]:
        k, e = max(row["sem"].items(), key=lambda kv: kv[1] / (0.02 if kv[0] == "Q" else 0.01))
        return "%s ±%s %%" % (ERROR_NAME.get(k, k), num(200.0 * e))
    return "posun %s %%" % num(100.0 * max(row["drift"].values())) if row["drift"] else ""


FINE = {cc.VG_ZONE: "vířiče", cc.CURTAIN_ZONE: "vzduchové clony"}


def fine_name(zone, info):
    """Jméno drobné části auta do věty: vířiče, vzduchové clony, stěny kanálu K1."""
    names = {"wall_" + cb.slug(c["name"]): c["name"] for c in (info or {}).get("channels") or []}
    return FINE.get(zone) or "stěny kanálu %s" % names.get(zone, zone[5:])


def fine_text(summ, info=None):
    """Vířiče, clony a úzké kanály, které se při síťování ztratily nebo zmenšily: věty pro uživatele."""
    out = []
    for zone, share in (summ.get("fine_parts") or {}).items():
        name = fine_name(zone, info)
        if share < 0.5:
            out.append("%s se v síti %s ztratily, výsledek platí pro auto bez nich"
                       % (name, "z větší části" if share > 0.1 else "úplně"))
        elif share < 0.85:
            out.append("%s mají v síti jen %.0f %% své plochy" % (name, 100 * share))
    return out


def car_metrics(item):
    """Souhrn auta: rows (speed_rows; dobré mají i "err" – mean_error), D_sum (součet odporu při 25, 35 a 45 m/s, jinak
    None) a jeho nejistota D_err, Q (při REF_SPEED nebo nejbližší rychlosti), v_q, stab (cc.stability), warn [texty],
    complete."""
    info, summ = item["info"] or {}, item["summary"] or {}
    rows = speed_rows(item)
    good = [r for r in rows if not r["bad"]]
    for r in good:
        r["err"] = mean_error(item, r)
    by_v = {r["v"]: r for r in good}
    want = [float(v) for v in (info.get("setup") or {}).get("speeds") or cc.SPEEDS]
    full = all(v in by_v for v in cc.SPEEDS)
    warm = [r for r in good if r["heat"]]
    rq = min(warm, key=lambda r: abs(r["v"] - REF_SPEED)) if warm else None
    warn = []
    if item["status"] == "running":
        warn.append("staženo během výpočtu – po dokončení stáhni znovu")
    elif item["status"] == "crashed":
        why = message_text(item["state"].get("message") or summ.get("error")) or "viz log"
        warn.append(why[:180] if why.startswith("výpočet") else "výpočet nedoběhl: %s" % why[:160])
    for r in rows:
        if r["bad"]:
            warn.append("%g m/s: výpočet divergoval" % r["v"])
        elif not r["converged"]:
            why = unsettled_text(r)
            warn.append("%g m/s: průměr se úplně neustálil%s" % (r["v"], " (%s)" % why if why else ""))
    miss = [v for v in want if v not in {r["v"] for r in rows}]
    if miss and item["status"] in ("ok", "crashed"):
        warn.append("chybí %s m/s (došel čas nebo výpočet skončil dřív)" % ", ".join("%g" % v for v in miss))
    ex = summ.get("volume_extra")
    if ex is not None and abs(ex) > 0.15:
        warn.append("objem vzduchu v síti nesedí s geometrií (%+.0f %% objemu auta)" % (100 * ex))
    if summ.get("deleted_cell_zones"):
        warn.append("síť má smazané špatné buňky")
    warn += fine_text(summ, info)
    for r in good:
        yp = ((r["case"].get("yplus") or {}).get("hotend") or {}).get("avg")
        if yp is not None and yp > 2.0 and r["heat"]:
            warn.append("%g m/s: y+ na hotendu v průměru %s – chladicí výkon může být podhodnocený" % (r["v"], num(yp)))
    stab = cc.stability([(r["v"], r["Lf"], r["Lr"]) for r in good if r["v"] in cc.SPEEDS])
    if stab and stab["weak"]:
        warn.append("vztlak jedné nápravy je blízko nuly – poměr a jeho rozptyl jsou velmi nejisté")
    errs = [by_v[v]["err"].get("D") for v in cc.SPEEDS] if full else [None]
    return {"rows": rows, "good": good, "D_sum": sum(by_v[v]["D"] for v in cc.SPEEDS) if full else None,
            "D_err": None if None in errs else sum(e * e for e in errs) ** 0.5,
            "Q": rq["heat"]["Q"] if rq else None, "v_q": rq["v"] if rq else None, "stab": stab, "warn": warn,
            "complete": full}


def scores(metrics):
    """Body podle pravidel vůči nejlepšímu z vybraných aut: [{D, Q, N, sum}] (None, když hodnota chybí). sum je jen
    odpor + chlazení: rozptyl poměru vztlaků (N) je z CFD příliš nejistý a pořadí aut by rozhodoval šum."""
    d = cc.points([m["D_sum"] for m in metrics], "min")
    q = cc.points([m["Q"] for m in metrics], "max")
    n = cc.points([m["stab"]["variance"] if m["stab"] and m["complete"] else None for m in metrics], "min")
    return [{"D": a, "Q": b, "N": c, "sum": None if a is None or b is None else a + b}
            for a, b, c in zip(d, q, n)]


def mixed(ents):
    """Proč čísla aut nejdou přímo srovnat (věta): mají různé sítě nebo nastavení. "" = mají všechno stejné.
    ents = [{"batch", "item" (load_item), "key": (id dávky, auto)}]."""
    def setup(e, *keys):
        s = cc.merged_setup((e["item"]["info"] or {}).get("setup") or e["batch"].get("setup"))
        return tuple(s[k] for k in keys)
    order = [m["label"] for m in cbt.MESH_PRESETS.values()]
    mesh, why = {cbt.mesh_preset(cbt.item_mesh(e["batch"], e["key"][1]))["label"] for e in ents}, []
    if len(mesh) > 1:
        why.append("na různých sítích (%s)" % ", ".join(sorted(mesh, key=order.index)).lower())
    elif len({cbt.recipe_of(e["batch"]) for e in ents}) > 1:
        why.append("na různě velkých sítích (některé před jejich změnou)")
    if len({setup(e, "turb", "tu") + (bool((e["item"]["info"] or {}).get("curvature")),) for e in ents}) > 1:
        why.append("s jiným modelem turbulence")
    zoom = {}                                    # stejná karoserie: jemnější místa sítě u vířičů a clon
    for i in (e["item"]["info"] or {} for e in ents):
        zoom.setdefault(i.get("body"), set()).add(json.dumps(i.get("zoom")))
    if any(len(z) > 1 for body, z in zoom.items() if body):
        why.append("s jinak jemnou sítí u vířičů, clony nebo ústí kanálů (stejnou mají, když se odešlou v jedné dávce)")
    if len({setup(e, "gap", "x_car", "air_T", "p_atm", "hot_T", "bolt") for e in ents}) > 1:
        why.append("s jinou polohou auta, vzduchem nebo teplotou bloku")
    return "Auta se počítala %s, rozdíly mezi nimi nejsou jen v návrhu." % " a ".join(why) if why else ""


# ------------------------------------------------------------------ průběh po iteracích
def history(item, name="forces.csv"):
    """Průběh z results/forces.csv: {případ: {"it", "D", "L", "Lf", "Lr", "Q", "groups"}} (pole)."""
    p = os.path.join(item["dir"], name)
    if not os.path.isfile(p):
        return {}
    xf, xr = (item["info"] or {}).get("sensors") or (-cc.SENSOR_X, cc.SENSOR_X)
    with open(p, newline="") as fh:
        rd = csv.reader(fh)
        head = next(rd, [])
        rows = [r for r in rd if len(r) == len(head)]
    out = {}
    for name in dict.fromkeys(r[0] for r in rows):
        A = np.array([[float(x) for x in r[1:]] for r in rows if r[0] == name], float)
        # po divergenci se případ opakuje – platí poslední pokus (iterace začínají znovu)
        back = np.nonzero(np.diff(A[:, 0]) <= 0)[0]
        if len(back):
            A = A[back[-1] + 1:]
        cols = {h: A[:, i] for i, h in enumerate(head[1:])}
        d = {"it": cols["iter"]}
        for k, key in (("D", "fx"), ("L", "fz"), ("M", "my")):
            d[k] = sum((v for h, v in cols.items() if h.endswith(":" + key)), np.zeros(len(A)))
        d["Lf"], d["Lr"] = cc.split_lift(d["L"], d["M"], xf, xr)
        qs = [v for h, v in cols.items() if h.startswith("q:")]
        d["Q"] = sum(qs) if qs else None
        out[name] = d
    return out


# ------------------------------------------------------------------ průtok kanály
def _plane_integrals(u, v, poly, values):
    """Plocha obrysu poly pokrytá body [m²] a integrály hodnot přes ni. u, v [mm], values: seznam polí v bodech."""
    from matplotlib.path import Path
    from matplotlib.tri import Triangulation
    path = Path(np.vstack([poly, poly[:1]]))
    ins = path.contains_points(np.column_stack([u, v]), radius=1e-6)
    if ins.sum() < 6:
        return 0.0, [0.0] * len(values)
    u, v = u[ins], v[ins]
    tri = Triangulation(u, v).triangles
    cu, cv = u[tri].mean(axis=1), v[tri].mean(axis=1)
    tri = tri[path.contains_points(np.column_stack([cu, cv]))]
    a = 0.5 * np.abs((u[tri[:, 1]] - u[tri[:, 0]]) * (v[tri[:, 2]] - v[tri[:, 0]])
                     - (u[tri[:, 2]] - u[tri[:, 0]]) * (v[tri[:, 1]] - v[tri[:, 0]])) * 1e-6
    return float(a.sum()), [float((a * np.asarray(w)[ins][tri].mean(axis=1)).sum()) for w in values]


def probe_flows(item, case):
    """Průtok a střední hodnoty v rovinách sond: {jméno: {label, kind, mdot [kg/s] (kladně ve směru normály), u
    střední rychlost, p, p0 [Pa], T [°C], cover (pokrytá část plochy)}}. {} když data chybí. Kladný průtok: u otvoru
    ven z heatboxu, u vstupu dovnitř kanálu, u výstupu ven z auta."""
    p = os.path.join(item["dir"], "probes_%s.npz" % case)
    info = item["info"] or {}
    if not os.path.isfile(p):
        return {}
    with np.load(p) as z:
        d = {k: np.asarray(z[k], float) for k in z.files}
    P = np.column_stack([d[k + "-coordinate"] for k in "xyz"]) * 1000.0
    V = np.column_stack([d[k + "-velocity"] for k in "xyz"])
    rho = float(info.get("rho") or 1.15)
    out = {}
    for i, s in enumerate(info.get("probes") or []):
        m = d["probe"].astype(int) == i
        if m.sum() < 6:
            continue
        c, n = np.asarray(s["point"], float), np.asarray(s["normal"], float)
        eu, ev = np.asarray(s["u"], float), np.asarray(s["v"], float)
        Q = P[m] - c
        un = V[m] @ n
        T = d.get("temperature")
        T = T[m] if T is not None else np.zeros(m.sum())
        A, (qv, ip, ip0, iqp0, iqT) = _plane_integrals(
            Q @ eu, Q @ ev, np.asarray(s["poly"], float),
            [un, d["pressure"][m], d["total-pressure"][m], un * d["total-pressure"][m], un * T])
        if A <= 0:
            continue
        # výtok přes otvor s malým čistým průtokem: průměr vážený průtokem nemá smysl -> plošný
        flow = abs(qv) > 0.05 * A * float(np.abs(un).mean() + 1e-9)
        out[s["name"]] = {"label": s["label"], "kind": s["kind"], "mdot": rho * qv, "u": qv / A, "p": ip / A,
                          "p0": iqp0 / qv if flow else ip0 / A,
                          "T": (iqT / qv - 273.15) if flow and "temperature" in d else None,
                          "area": A, "cover": A / (float(s["area_mm2"]) * 1e-6), "mT": rho * iqT, "mdot_raw": rho * qv}
    return out


def flow_summary(item, case):
    """Průtok heatboxem při jedné rychlosti: {mdot (do heatboxu), balance (nesoulad přítoku a odtoku), Q_air (teplo
    odnesené vzduchem podle teplot v otvorech), probes} nebo None."""
    pr = probe_flows(item, case)
    holes = [v for v in pr.values() if v["kind"] == "hole"]
    if not holes:
        return {"mdot": None, "balance": None, "Q_air": None, "probes": pr} if pr else None
    into = -sum(min(v["mdot"], 0.0) for v in holes)
    outof = sum(max(v["mdot"], 0.0) for v in holes)
    m = 0.5 * (into + outof)
    info = item["info"] or {}
    cp = float((info.get("thermal") or {}).get("cp") or 1006.43)
    t0 = float((info.get("thermal") or {}).get("t_inf_C") or 25.0) + 273.15
    q = cp * sum(v["mT"] - t0 * v["mdot_raw"] for v in holes)
    return {"mdot": m, "balance": (outof - into) / m if m > 0 else None, "Q_air": q, "probes": pr}


# ------------------------------------------------------------------ povrch auta
_SURF = {}


def car_surface(item):
    """Povrch auta po zónách (geometry/auto.npz): (body [mm], trojúhelníky, číslo zóny, jména) nebo None."""
    p = os.path.join(cbt.item_dir(item["batch"], item["slug"], _root_of(item)), "geometry", "auto.npz")
    if not os.path.isfile(p):
        return None
    key = (p, os.path.getmtime(p))
    if key not in _SURF:
        with np.load(p) as z:
            _SURF[key] = (z["points"].astype(float), z["tris"].astype(np.int64), z["zone"].astype(int),
                          [str(n) for n in z["names"]])
        while len(_SURF) > 3:
            _SURF.pop(next(iter(_SURF)))
    return _SURF[key]


def _root_of(item):
    """Kořen dávek podle složky výsledků (testy mají výsledky v cluster/results)."""
    d = item["dir"]
    up = 3 if item["batch"].get("test") else 4
    for _ in range(up):
        d = os.path.dirname(d)
    return d


def nearest_points(P, src):
    """(číslo nejbližšího bodu ze src, vzdálenost) pro body P. Přes VTK; půl sekundy na půl milionu bodů."""
    import pyvista as pv
    import vtk
    cloud = pv.PolyData(np.asarray(src, float))
    cloud["i"] = np.arange(len(src), dtype=np.int64)
    f = vtk.vtkPointInterpolator()
    f.SetInputData(pv.PolyData(np.asarray(P, float)))
    f.SetSourceData(cloud)
    f.SetKernel(vtk.vtkVoronoiKernel())
    f.SetNullPointsStrategyToClosestPoint()
    f.Update()
    k = np.asarray(pv.wrap(f.GetOutput())["i"]).astype(np.int64)
    return k, np.linalg.norm(np.asarray(src, float)[k] - P, axis=1)


def surface_field(item, case, name="pressure"):
    """(body [mm], hodnoty) pole na stěnách auta z exportu surface_<případ>.npz, nebo None."""
    p = os.path.join(item["dir"], "surface_%s.npz" % case)
    if not os.path.isfile(p):
        return None
    with np.load(p) as z:
        if name not in z.files:
            return None
        return np.column_stack([z[k + "-coordinate"] for k in "xyz"]).astype(float) * 1000.0, z[name].astype(float)


def reference_pressure(row):
    """Statický tlak před autem [Pa] (rovina 300 mm před ním) – vztažný tlak pro součinitel tlaku."""
    b = (row["case"].get("boundaries") or {}).get("predni") or {}
    return float(b.get("ps") or 0.0)


def wall_shear(item, case):
    """Smykové napětí na povrchu se směrem: (body [mm], vektory [Pa], kladně po proudu), nebo None, když ho výpočet
    neuložil (do 28. 12. 2026)."""
    c = [surface_field(item, case, k + "-wall-shear") for k in "xyz"]
    if any(v is None for v in c):
        return None
    v = np.column_stack([d for _p, d in c])
    return c[0][0], -v if v[:, 0].sum() < 0 else v          # tření táhne auto vždycky po proudu


def body_surface_force(item, case, zone="car_body", far=3.0):
    """Síla od proudu na díl (fx, fz, my) z exportovaného tlaku a smykového napětí na povrchu – kontrola reportů
    Fluentu (znaménko a střed momentu). Výsledky do 28. 12. 2026 mají jen velikost smykového napětí, směr se u nich
    bere podélně po povrchu.
    Schované trojúhelníky vzduch neobtéká: nejbližší uzel sítě je dál než far mm, nebo leží na jiném dílu (spodek
    karoserie může být zapuštěný v desce podvozku, její obtékaná spodní plocha je pak jen kousek pod ním)."""
    import pyvista as pv
    surf, fld = car_surface(item), surface_field(item, case)
    if surf is None or fld is None:
        return None
    P, F, Z, names = surf
    if zone not in names:
        return None
    i = names.index(zone)
    T = P[F[Z == i]]
    C = T.mean(axis=1)
    N = 0.5 * np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]) * 1e-6          # ven z karoserie, velikost = plocha [m²]
    k, d = nearest_points(C, fld[0])
    used, back = np.unique(k, return_inverse=True)
    cell = pv.PolyData(P, np.column_stack([np.full(len(F), 3), F]).ravel()).find_closest_cell(fld[0][used])
    ok = (d <= far) & (Z[cell] == i)[back]
    f = -(fld[1][k[ok], None] * N[ok])
    tau, vec = surface_field(item, case, "wall-shear"), wall_shear(item, case)
    if vec is not None:
        f += vec[1][k[ok]] * np.linalg.norm(N[ok], axis=1)[:, None]
    elif tau is not None:
        area = np.linalg.norm(N[ok], axis=1)
        n = N[ok] / np.maximum(area, 1e-30)[:, None]
        t = np.array([1.0, 0.0, 0.0]) - n[:, :1] * n                         # směr proudu promítnutý do povrchu
        t /= np.maximum(np.linalg.norm(t, axis=1), 1e-3)[:, None]
        f += (np.abs(tau[1][k[ok]]) * area)[:, None] * t
    x, z = C[ok, 0] * 1e-3, C[ok, 2] * 1e-3
    return float(f[:, 0].sum()), float(f[:, 2].sum()), float((z * f[:, 0] - x * f[:, 2]).sum())
