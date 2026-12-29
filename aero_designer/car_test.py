"""Test simulací celého auta a společná část vyhodnocení testů (bez GUI): stažení z Chronosu, srovnání nastavení se
zadáním a kontrola sítě, sil, tepla a dat pro 3D. Convergence study vyhodnocuje car_study.

Výstup: cfd_auta_testy/<id>/report.txt k přečtení a report.json pro aplikaci – {"verdict", "short" (jedna věta do
okna), "lines" [[úroveň, text]], "tables" [{"title", "head", "rows", "levels"}], "runs" {výpočet: run_id}, "time"};
test navíc "no_study" (proč zatím nespouštět Convergence study, "" = může se) a "pair" (check_pair – jestli funguje
výpočet přes víc uzlů).
"""
import ast
import json
import os
import re
import time

import numpy as np

from . import car_batch as cbt
from . import car_cfd as cc
from . import car_eval as ce
from . import cfd_test as ct

MARK = {"OK": "vyhovuje", "CHYBA": "nesedí", "INFO": "nejde ověřit"}           # poznámka k řádku tabulky


# ------------------------------------------------------------------ stažení
def fetch(cl, batch, say, root=None):
    """Stáhne nové výsledky dávky, testu nebo studie; test a studii rovnou vyhodnotí. say(text, podíl | None) hlásí
    průběh. Vrací (počet souborů, bajty, [auta zatím bez výsledků])."""
    say("Zjišťuji, co je na clusteru…", None)
    st = cbt.refresh(cl, batch, root)
    if "error" in st:
        raise RuntimeError("Stav dávky nejde načíst: %s" % st["error"])
    plan, empty = [], []
    if batch.get("test"):
        plan = ct.download_plan(cl, batch, cbt.root_of(batch, root))
    else:
        for it in batch["items"]:
            try:
                plan += cbt.results_plan(cl, batch, it["slug"], root)
            except FileNotFoundError:
                empty.append(cbt.mesh_preset(it["mesh"])["label"] if batch.get("study") else it["model"])
    total, got = float(sum(p[2] for p in plan)) or 1.0, 0.0
    for n, (rem, dst, size) in enumerate(plan):
        text = "Stahuji %d/%d: %s (%s MB)" % (n + 1, len(plan), os.path.basename(dst), ce.num(size / 1e6))
        last = [-1]

        def tick(d, _t=None, base=got):
            f = (base + d) / total
            if int(200 * f) != last[0]:
                last[0] = int(200 * f)
                say(text, f)
        tick(0)
        try:
            cl.download(rem, dst, progress=tick)
        except FileNotFoundError:                    # zmizel (běžící výpočet složku results přepsal)
            continue
        got += size
    if cbt.kind(batch):
        say("Vyhodnocuji…", None)
        evaluate(batch, root)
    return len(plan), got, empty


def fetched_text(res):
    """Zpráva po stažení (výsledek fetch)."""
    n, size, empty = res
    return ("Staženo %d souborů (%s MB)." % (n, ce.num(size / 1e6, 0)) if n else "Nic nového ke stažení není.") + (
        " Zatím bez výsledků: %s." % ", ".join(empty) if empty else "")


# ------------------------------------------------------------------ zápis
EVAL = 4        # verze vyhodnocení testů a studií; po její změně si krok CFD starší vyhodnocení sám obnoví (renew)
# skupiny stěn a řezy, jak je pojmenovaly skripty
NAMES = {"virice": "vířiče", "kanaly": "kanály",
         "rez_auto": "středem auta", "rez_shora": "shora", "rez_uplav": "úplav za autem",
         "rez_x": "heatbox napříč", "rez_y": "heatbox podél", "rez_z": "heatbox shora"}


def czech(text):
    """Text do vyhodnocení: zprávy z clusteru s diakritikou, desetinné čárky (kromě verzí a jmen zón) a minus."""
    text = re.sub(r"(?<![\w.:])(?<!\w-)(\d+)\.(\d+)(?!\d|\.\d|:)", r"\1,\2", ce.message_text(text))
    return re.sub(r"(?<=[ (])-(?=\d)", "−", text)


def evaluate(batch, root=None):
    """Vyhodnotí stažené podklady Testu simulací nebo Convergence study. Vrací obsah report.json."""
    if batch.get("study"):
        from . import car_study
        return car_study.evaluate(batch, root)
    return evaluate_test(batch, root)


def report(batch, root=None):
    """Poslední vyhodnocení testu nebo studie (report.json), nebo None. Co ve starším souboru chybí, je prázdné."""
    rep = ct._json(os.path.join(cbt.root_of(batch, root), batch["id"], "report.json")) if cbt.kind(batch) else None
    return dict({"verdict": "", "short": "", "lines": [], "tables": []}, **rep) if rep else None


def old_report(rep):
    """Vyhodnocení napsala starší verze aplikace."""
    return bool(rep) and rep.get("eval") != EVAL


def renew(batch, root=None):
    """Udělá vyhodnocení znovu ze stažených podkladů. Když už to nejsou ty, ze kterých vzniklo (smazané nebo z jiného
    běhu), nechá původní. Vrací, jestli je nové."""
    old, files = report(batch, root), {}
    for name in ("report.txt", "report.json"):
        p = os.path.join(cbt.root_of(batch, root), batch["id"], name)
        if os.path.isfile(p):
            with open(p, "rb") as fh:
                files[p] = fh.read()
    runs, had = evaluate(batch, root)["runs"], (old or {}).get("runs")
    if runs == had or not had and any(start for _stage, start in runs.values()):
        return True
    for p, data in files.items():
        with open(p, "wb") as fh:
            fh.write(data)
    return False


def run_id(state):
    """Který běh výpočtu je stažený (podle state.json): [stav, začátek]."""
    return [(state or {}).get("stage"), (state or {}).get("start")]


def _finished(batch):
    """{výpočet: run_id} podle posledního stavu z clusteru, jen výpočty, které skončily."""
    st = {i["slug"]: ce.item_state(batch, i["slug"]) for i in batch["items"]}
    return {k: run_id(s) for k, s in st.items() if s["stage"] in ct.DONE_STAGES}


def evaluated(batch, rep):
    """Skončené výpočty, které jsou stažené a vyhodnocené v rep. Výpočet spuštěný znovu mezi ně nepatří."""
    runs = (rep or {}).get("runs") or {}
    return [k for k, run in _finished(batch).items() if runs.get(k) == run]


def waiting(batch, rep=None):
    """Výpočty testu nebo studie, které na clusteru skončily a jejich výsledky ještě nejsou stažené."""
    have = evaluated(batch, rep or report(batch))
    return [k for k in _finished(batch) if k not in have]


def outdated(batch, rep):
    """Vyhodnocení je celé z minulého spuštění: žádný jeho výpočet nezačal ve stejnou dobu jako ten současný."""
    runs = (rep or {}).get("runs") or {}
    return bool(batch.get("nodes")) and all(
        (runs.get(i["slug"]) or [None, None])[1] != ce.item_state(batch, i["slug"])["start"] for i in batch["items"])


def old_meshes(batch):
    """Test nebo studie běžely ještě s jinými sítěmi, než jsou dnešní."""
    return cbt.recipe_of(batch) != cbt.recipe()


def current(batch, rep):
    """Vyhodnocení je konečné: všechny výpočty skončily a jsou v něm."""
    return bool(rep) and len(evaluated(batch, rep)) == len(batch["items"])


def verdict_of(lines, stages):
    """Celkový výsledek: chyba má přednost, potom rozběhnutý výpočet a upozornění."""
    levels = [lv for lv, _t in lines]
    return ("CHYBA" if "CHYBA" in levels else "běží" if any(s not in ct.DONE_STAGES for s in stages)
            else "POZOR" if "POZOR" in levels else "OK")


def write_report(batch, root, title, verdict, lines, tables=(), short="", **more):
    """Zapíše report.txt a report.json do složky testu a vrátí obsah report.json."""
    tdir = os.path.join(cbt.root_of(batch, root), batch["id"])
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    txt = [title, "Vyhodnoceno %s, výsledek: %s" % (now, verdict), "Podklady: %s" % tdir, ""]
    if short:
        txt += [short, ""]
    for t in tables:
        rows = [t["head"]] + t["rows"]
        wide = [max(len(str(r[i])) for r in rows) for i in range(len(t["head"]))]
        marks = [""] + ["  <- %s" % MARK[lv] if lv else "" for lv in t["levels"]]
        txt += [t["title"]] + ["  " + "  ".join(str(c).ljust(w) for c, w in zip(r, wide)).rstrip() + m
                               for r, m in zip(rows, marks)] + [""]
    txt += ["[%s] %s" % (lv, t) for lv, t in lines]
    rep = dict({"verdict": verdict, "short": short, "lines": lines, "tables": list(tables), "time": now,
                "eval": EVAL}, **more)
    with open(os.path.join(tdir, "report.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(txt) + "\n")
    with open(os.path.join(tdir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    return rep


# ------------------------------------------------------------------ Test simulací
def evaluate_test(batch, root=None):
    base = os.path.join(cbt.root_of(batch, root), batch["id"], "cluster")
    res_dir = os.path.join(base, "results")
    lines, tables, short = [], [], ""

    def add(level, text):
        lines.append((level, czech(text)))
    slug_, no_study, pair = batch["items"][0]["slug"], "", None
    info = cbt.load_case(batch, slug_, root) or {}
    state, stage, cells, minfo = ct.eval_run(base, add)
    log_mesh = ct._text(os.path.join(base, "log.mesh")) or ""
    log_solve = ct._text(os.path.join(base, "log.solve")) or ct._text(os.path.join(res_dir, "log.solve")) or ""
    check_mesh(minfo, log_mesh, base, add)
    summ = ct._json(os.path.join(res_dir, "summary.json"))
    if summ is None:
        no_summary(log_solve, stage, add)
    else:
        if same_turbulence(log_solve):
            summ["warnings"] = [w for w in summ.get("warnings") or [] if "jiny model turbulence" not in str(w)]
        item = ce.load_item(batch, slug_, root)
        rows = settings_rows(info, summ, log_solve, ct._json(os.path.join(res_dir, "probe.json")) or {})
        bad = [r for r in rows if r[3] is False]
        blind = [r[0] for r in rows if r[3] is None]
        tables.append({"title": "Nastavení", "head": ["", "Zadáno", "Ve Fluentu"], "rows": [r[:3] for r in rows],
                       "levels": ["CHYBA" if r[3] is False else "INFO" if r[3] is None else "" for r in rows]})
        for r in bad:
            add("CHYBA", "Nastavení nesedí – %s: zadáno %s, ve Fluentu %s." % tuple(r[:3]))
        if blind:
            add("INFO", "Nastavení, které nejde ověřit: %s." % ", ".join(blind))
        if not bad:
            add("OK", "Nastavení sedí se zadáním (%d z %d položek ověřeno)." % (len(rows) - len(blind), len(rows)))
        short = "Nesedí %s." % ", ".join(r[0].lower() for r in bad) if bad else "Nastavení sedí (%d z %d)." % (
            len(rows) - len(blind), len(rows))
        check_solve(item, info, summ, cells, add)
        if lost_parts(info, summ)[2]:                                  # hlásí to i síťovač; stačí jednou, s vysvětlením
            lines[:] = [r for r in lines if not r[1].startswith("Síť: díly bez ploch")]
        good = [r for r in ce.speed_rows(item) if not r["bad"]]
        if "pair" in (batch["test"].get("test") or {}):          # do 28. 12. 2026 se víc uzlů zkoušelo zvlášť
            pair = (report(batch, root) or {}).get("pair")
        else:
            pair = check_pair(item, base, good, add)
        held = batch["test"].get("held")
        if held:
            add("POZOR" if held["free"] else "OK", "Uzel %s, který při síťování jen čekal, hlásil Chronos jako %s." % (
                held["node"], "volný – mohl si ho vzít někdo jiný" if held["free"] else "obsazený"))
        no_study = _estimates(batch, info, cells, log_mesh, base, minfo, good, add)
        if old_meshes(batch):
            no_study = "sítě se od něj změnily, pusť nový test"
        elif plain_hexcore(minfo, log_mesh):
            no_study = "síť nemá výplň poly-hexcore"
        elif mesh_stage(minfo) > 1:
            no_study = "síť se povedla až s náhradní výplní"
    errors = [text for level, text in lines if level == "CHYBA"]
    if errors:
        no_study = "test skončil chybou"
        if not short.startswith("Nesedí"):
            short = errors[0] if len(errors[0]) <= 120 else errors[0][:117].rstrip(" ,.–") + "…"
    elif summ is not None and stage == "done":
        short += " Dávku aut zatím nespouštěj: %s." % no_study if no_study else " Dávka aut se může spustit."
    t = batch.get("test") or {}
    title = "Test simulací %s – %s, síť %s, uzly %s" % (
        batch["id"], t.get("label", "?"), cbt.mesh_preset(cbt.item_mesh(batch, slug_))["label"].lower(),
        cbt.used_nodes(batch) or t.get("node") or "?")
    return write_report(batch, root, title, verdict_of(lines, [stage]), lines, tables, short,
                        runs={slug_: run_id(state)}, no_study=no_study, pair=pair)


def same_turbulence(log_solve):
    """Mají všechny části výpočtu stejný model turbulence (řádky Model v logu)? Skripty do 28. 12. 2026 porovnávaly celý
    vypsaný stav a hlásily rozdíl i u stejného nastavení, protože po načtení případu v něm Fluent uvádí víc položek."""
    keys = [r"'%s': ['\"]*([^'\",}]*)" % k for k in ("model", "k_omega_model", "transition_module")]
    said = {tuple(m and m.group(1) for m in (re.search(rx, line) for rx in keys + [
        r"'curvature_correction': \{'enabled': (\w+)"])) for line in re.findall(r"^>> Model: (.*)$", log_solve, re.M)}
    return len(said) == 1


def no_summary(log_solve, stage, add):
    """Výpočet nezapsal summary.json: proč."""
    if log_solve.strip():
        err = re.findall(r"^>> CHYBA.*$", log_solve, re.M)
        add("CHYBA" if stage in ct.DONE_STAGES else "INFO", "Výpočet zatím nezapsal summary.json%s" % (
            (": " + err[-1][3:200]) if err else "."))
    elif stage in ct.DONE_STAGES:
        add("INFO", "Výpočet se nespustil (síť nevznikla).")


def solve_runs(base):
    """Výpočet podle env.txt: {část ("" = od první rychlosti, "cast_1" … = další rychlosti zároveň): {"nodes": [uzly],
    "peak": největší obsazená paměť některého z nich [GB]}}."""
    out = {}
    for part, name, v in re.findall(r"^(?:(cast_\d) )?(uzly|spicka pameti (?!sit)\S+): (.*)$",
                                    ct._text(os.path.join(base, "env.txt")) or "", re.M):
        r = out.setdefault(part, {"nodes": [], "peak": 0.0})
        if name == "uzly":
            r["nodes"] = v.split()
        else:
            r["peak"] = max(r["peak"], int(v.split()[0]) / 1024.0)
    return out


def peak_memory(base):
    """Špička paměti uzlu [GB] {"sit", "vypocet"} z env.txt; síť může mít víc pokusů a výpočet víc uzlů, platí
    největší."""
    mesh = re.findall(r"^spicka pameti sit: (\d+) MB", ct._text(os.path.join(base, "env.txt")) or "", re.M)
    out = {"sit": max((int(v) / 1024.0 for v in mesh), default=0.0),
           "vypocet": max((r["peak"] for r in solve_runs(base).values()), default=0.0)}
    return {k: v for k, v in out.items() if v}


# co Fluent zrovna dělal, podle poslední zprávy skriptu v logu
DOING = ((r"Volume Mesh|objemova sit|Objemova sit", "objemová síť"), ("Surface Mesh", "povrchová síť"),
         (r"iterace|Pripad .*v = ", "při iteracích"), (r"Pripad|y\+ steny|Proud pro 3D", "při exportu"),
         (r"Nacteni site|Zony|Dily auta", "při načtení sítě"))


def peak_phase(base):
    """Při čem byla paměť největší: {"sit" | "vypocet": co se dělo} podle pamet.log (krok, sekundy, MB, zpráva)."""
    best = {}
    for ln in (ct._text(os.path.join(base, "pamet.log")) or "").splitlines():
        p = ln.split(None, 3)
        step = p[0].replace("./log.", "") if len(p) == 4 and p[2].isdigit() else ""     # do 26. 12. 2026 "./log.solve"
        key = "sit" if step == "mesh" else "vypocet" if step.split("/")[-1] == "solve" else None
        if key and int(p[2]) > best.get(key, (0, ""))[0]:
            best[key] = int(p[2]), next((name for rx, name in DOING if re.search(rx, p[3])), "")
    return {k: phase for k, (_mb, phase) in best.items() if phase}


def node_memory(base):
    """Paměť uzlu [GB], která byla obsazená už před výpočtem (řádek z free -g v env.txt)."""
    m = re.search(r"^Mem:\s+(\d+).*\s(\d+)\s*$", ct._text(os.path.join(base, "env.txt")) or "", re.M)
    return float(int(m.group(1)) - int(m.group(2))) if m else cbt.SYSTEM_GB


def check_pair(item, base, good, add):
    """Výpočet přes víc uzlů: spojily se všechny, běžely další rychlosti zároveň, jak rychle počítaly a kolik zabraly
    paměti? Vrací {"ok", "text" (co nefunguje), "nodes" (na kolika uzlech běžel)}, nebo None, když měl test jen jeden
    uzel."""
    summ, env = item["summary"], ct._text(os.path.join(base, "env.txt")) or ""
    log, runs = ct._text(os.path.join(base, "run.log")) or "", solve_runs(base)
    group = (re.findall(r"^skupina uzlu: ([^(\n]*)", env, re.M) or [""])[0].split()
    if len(group) < 2:
        add("INFO", "Výpočet přes víc uzlů se nezkoušel, test měl jen jeden uzel. Vyzkouší ho test na stejných "
                    "uzlech, jaké potom dostane dávka.")
        return None
    for spare, why in re.findall(r"^nahradni uzel: (\w+) \((.*)\)$", env, re.M):
        add("INFO", "Místo uzlu ze skupiny počítal %s: %s." % (spare, czech(why)))
    n, why = summ.get("nodes") or 1, [czech(t) for t in re.findall(r"^vynechane uzly: (.*)$", env, re.M)]
    if "licence" in log:
        why.append("chybí volné licence ANSYS pro tolik jader")
    elif "se nespojily" in log:
        why.append("uzly se nespojily")
    why = "; ".join(why) or "důvod je v logu výpočtu"
    if n < 2:
        add("POZOR", "Výpočet přes víc uzlů nefunguje: %s. Auta, která se nevejdou na jeden uzel, zatím spočítat "
                     "nepůjdou." % why)
        return {"ok": False, "text": why[0].upper() + why[1:] + ".", "nodes": 1}
    level, first = "OK" if n >= len(group) else "POZOR", next(
        (r for r in good if r["v"] == cc.FIRST_SPEED and (r["case"].get("nodes") or 1) == n), None)
    alone = next((r for r in good if r["case"].get("nodes") == 1), None)
    parts = []
    if first:
        parts.append("%g m/s po %s s na iteraci" % (first["v"], ce.num(first["case"]["s_per_iter"])))
        if alone:
            parts[-1] += ", tedy %s× rychleji než na jednom" % ce.num(
                alone["case"]["s_per_iter"] / first["case"]["s_per_iter"], 2)
    split = [p for p in summ.get("split") or [] if p.get("cases")]
    rows = [[r for r in good if r["name"] in p["cases"]] for p in split]
    if len(split) > 1 and all(rows):
        parts.append("potom %s zároveň, %s" % (ce.phase_text(" ".join("v = %g m/s" % r["v"] for rs in rows
                                                                      for r in rs)).replace(" + ", " a "),
                                               " a ".join("na %d %s po %s s" % (
                                                   p.get("nodes") or 1, "uzlu" if (p.get("nodes") or 1) == 1 else
                                                   "uzlech", ce.num(rs[0]["case"]["s_per_iter"]))
                                                          for p, rs in zip(split, rows))))
    elif "se vypocet nespustil" in log:
        level = "POZOR"
        parts.append("druhá polovina uzlů se nespustila, další rychlosti proto běžely po sobě")
    else:
        parts.append("další rychlosti běžely po sobě")
    card = re.search(r"^spojeni .*?: .*?(\w+) (\d+) Mb/s", env, re.M)
    if card:
        parts.append("spojuje je síťová karta %s (%s Gb/s)" % (card.group(1), ce.num(int(card.group(2)) / 1000.0, 0)))
    if runs:
        parts.append("paměť uzlů je nejvýš %.0f GB" % max(r["peak"] for r in runs.values()))
    if os.path.isfile(os.path.join(base, "log.spojeni1")) and n == len(group):
        parts.append("uzly se spojily až jiným způsobem než obvykle (log.spojeni1)")
    add(level, "Výpočet přes %d %s funguje%s: %s." % (n, "uzly" if n < 5 else "uzlů", "" if n >= len(group) else
                                                     ", test jich ale měl %d (%s)" % (len(group), why),
                                                     "; ".join(parts)))
    for err in dict.fromkeys(p["error"] for p in summ.get("split") or [] if p.get("error")):
        add("POZOR", "Část výpočtu, která měla běžet zároveň s druhou, skončila chybou a počítala se znovu: %s." %
            czech(err).rstrip("."))
    return {"ok": True, "text": "", "nodes": n}


def _estimates(batch, info, cells, log_mesh, base, minfo, good, add):
    """Paměť a čas ostrých sítí pro stejné auto podle toho, co test opravdu potřeboval. Vrací důvod, proč by dávka na
    výchozí síti nešla spočítat, nebo "": výpočet se rozdělí na tolik uzlů, kolik potřebuje, ale síť vzniká vždy na
    jednom."""
    peak, own, phase, out = peak_memory(base), node_memory(base), peak_phase(base), ""
    if peak:
        add("INFO", "Největší obsazená paměť uzlu: %s; z toho %.0f GB zabírá samotný uzel a asi %.0f GB spuštěný "
            "Fluent bez sítě." % (", ".join("%s %.0f GB%s" % (
                {"sit": "síť", "vypocet": "výpočet"}[k], v, " (%s)" % phase[k] if k in phase else "")
                for k, v in peak.items()), own, cbt.FLUENT_GB))
    own += cbt.FLUENT_GB                         # jen zbytek roste se sítí
    if not cells:
        return out
    mil, faces = cells / 1e6, mesh_makeup(log_mesh)[1]
    # paměť na milion buněk ukáže nejlíp část na nejmíň uzlech; pace = kolikrát jsou iterace pomalejší, než je odhad
    part = min(((max(len(r["nodes"]), 1), r["peak"]) for r in solve_runs(base).values() if r["peak"]), default=None)
    solve = max(part[1] - own - cbt.GROUP_GB * (part[0] > 1), 0.0) * part[0] / mil if part else 0.0
    timed = [r["case"] for r in good if r["case"].get("s_per_iter")]
    pace = [cbt.pace_of(info.get("setup"), c["s_per_iter"], mil, c.get("nodes") or 1, c.get("eval_s_per_iter"))
            for c in timed]
    pace = float(np.mean(pace)) if pace else None
    spent = [c["eval_s_per_iter"] for c in timed if c.get("eval_s_per_iter") is not None]
    if spent:
        add("INFO", "Vyhodnocení sil a tepla zabere %s s na iteraci." % ce.num(max(spent)))
    if faces and pace and solve:
        add("INFO", "Počítání iterací trvá %s× tolik co podle odhadu. Na milion buněk je potřeba %s GB paměti "
            "(odhad %s GB), ploch na buňku je %s (odhad %s)." % (ce.num(pace, 2), *(ce.num(v) for v in (
                solve, cbt.GB_PER_MCELL + cbt.GB_PER_MFACE * cbt.FACES_PER_CELL, faces / cells,
                cbt.FACES_PER_CELL))))
    want = info.get("mesh_cells")                # odhad pro tohle auto na všech sítích; starší testy ho nemají
    if not want or old_meshes(batch):
        return out
    ratio = mil / want[info["mesh"]]
    add("OK" if 0.8 <= ratio <= 1.25 else "POZOR", "Síť má %s mil. buněk, odhad pro tohle auto byl %s mil." % (
        ce.num(mil, 2), ce.num(want[info["mesh"]], 2)))
    mesh_slow = float(minfo.get("seconds") or 0.0) / 3600.0 / cbt.estimate(None, cells=mil)["mesh_h"] or 1.0
    for key in ("fine", "finest", "extra"):
        label, n = cbt.MESH_PRESETS[key]["label"], want[key] * ratio
        k = least = cbt.estimate(info.get("setup"), key, cells=want[key])["nodes"]
        txt, level = "%s síť vyjde pro tohle auto asi na %s mil. buněk" % (label, ce.num(n)), "INFO"
        mesher = peak.get("sit", own) + cbt.MESHER[1] * (n - mil)
        if mesher > cbt.NODE_GB:
            main = key == cbt.DEFAULT_MESH
            add("POZOR" if main else "INFO", txt + ". Spočítat ji nepůjde: při vzniku by potřebovala asi %.0f GB "
                                                   "paměti a uzel má %.0f GB." % (mesher, cbt.NODE_GB))
            if main:
                out = "%s síť by se při vzniku nevešla do paměti uzlu" % label.lower()
            continue
        if solve:
            least = cbt.nodes_for(solve * n, own)
            level = "OK" if least <= k else "INFO"
            txt += ", %.0f GB paměti%s" % (cbt.node_ram(solve * n, max(k, least), own), "" if max(k, least) == 1 else
                                           " na každém z %d uzlů" % max(k, least))
            if least > k:
                txt += " (odhad počítal s %d, další volný uzel si výpočet vezme sám)" % k
        if pace:
            took = []
            for i in sorted({max(k, least), max(k, least, 4), cbt.MAX_GROUP}):
                e = cbt.estimate(dict(info.get("setup") or {}, speeds=list(cc.SPEEDS)), key, None, i, n, pace=pace)
                more = (mesh_slow - 1.0) * e["mesh_h"]
                took.append("na %d %s %s" % (i, "uzlu" if i == 1 else "uzlech", ce.hours_text(
                    (e["hours_min"] + more, e["hours"] + more))))
            txt += ". Tři rychlosti potrvají " + ", ".join(took)
        add(level, txt + ".")
    return out


# ------------------------------------------------------------------ nastavení: zadáno × ve Fluentu
def _find(node, names):
    """První hodnota ve stavu Fluentu pod některým z názvů (i vnořená); {"option", "value"} -> value."""
    if isinstance(node, dict):
        for n in names:
            if n in node:
                v = node[n]
                return v.get("value") if isinstance(v, dict) and "value" in v else v
        for v in node.values():
            r = _find(v, names)
            if r is not None:
                return r
    return None


def _number(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _air_value(text, name):
    """Vlastnost vzduchu ze summary["air_state"] (stav materiálu zapsaný jako text, může být uříznutý)."""
    try:
        return _number(_find(ast.literal_eval(text), [name]))
    except (ValueError, SyntaxError):
        m = re.search(r"'%s':.*?'value': ([\d.eE+-]+)" % name, text or "")
        return _number(m.group(1)) if m else None


def _near(got, want, tol):
    return None if got is None or any(g is None for g in np.atleast_1d(got)) else bool(
        np.all(np.abs(np.asarray(got, float) - np.asarray(want, float)) <= tol))


def _join(vals, dec, unit=""):
    if vals is None or any(v is None for v in vals):
        return "?"
    return " / ".join(ce.num(v, dec) for v in vals) + unit


def domain_extents(log_solve):
    """Rozměry sítě z výpisu kontroly sítě [mm]: [[x od, x do], [y …], [z …]], nebo None."""
    m = re.search(r"Domain Extents:(.*?)Volume statistics", log_solve or "", re.S)
    got = re.findall(r"[xyz]-coordinate: min \(m\) = ([\d.eE+-]+), max \(m\) = ([\d.eE+-]+)", m.group(1)) if m else []
    if len(got) != 3:
        return None
    E = np.array(got, float)
    return (E if np.abs(E).max() > 50.0 else E * 1000.0).tolist()              # výpis před převodem sítě na metry


def settings_rows(info, summ, log_solve, probe):
    """[[položka, zadáno, ve Fluentu, sedí]] – sedí: True, False, nebo None, když se hodnota nedá zjistit."""
    out = []

    def row(name, want, got, ok):
        out.append([name, want, got, ok])
    setup, box = cc.merged_setup(info.get("setup")), info.get("box") or {}
    cases = [c for c in summ.get("cases") or [] if not c.get("diverged")]
    plan = [float(c["v"]) for c in info.get("cases") or []]
    air = (summ.get("params") or {}).get("air") or {}
    back = summ.get("readback") or {}
    zones = summ.get("zones") or {}

    def kind_of(name):
        return {str(t).replace("-", "_") for z, t in zones.items() if z.split(".")[0].split(":")[0] == name}

    done = [float(c["v"]) for c in summ.get("cases") or []]
    row("Rychlosti", _join(plan, 0, " m/s"), _join(done, 0, " m/s") if done else "žádná",
        None if summ.get("ok") is None and len(done) < len(plan) else done == plan)
    rho, area = _air_value(summ.get("air_state"), "density"), summ.get("inlet_area_m2")
    flow = [((c.get("boundaries") or {}).get("tun_inlet") or {}).get("mdot") for c in cases]
    if cases:
        v = [m / (rho * area) if m and rho and area else None for m in flow]
        want = [float(c["v"]) for c in cases]
        row("Rychlost na vstupu", _join(want, 0, " m/s"), _join(v, 2, " m/s"), _near(v, want, 0.005 * max(want)))
        c = cases[0]                                 # další rychlosti se ve zkráceném testu nestihnou ustálit
        v = ((c.get("boundaries") or {}).get("predni") or {}).get("vel")
        row("Rychlost 300 mm před autem", "%g m/s" % c["v"], _join([v], 1, " m/s"), _near(v, c["v"], 0.03 * c["v"]))
        out_ = [((c.get("boundaries") or {}).get("tun_outlet") or {}).get("mdot") for c in cases]
        e = [100.0 * abs(a + b) / abs(a) if a and b is not None else None for a, b in zip(flow, out_)]
        row("Průtok vstup − výstup", "0 %", _join(e, 2, " %"), _near(e, 0.0, 0.2))
    inlet = next((s for z, s in back.items() if z.startswith("tun_inlet")), None)
    outlet = next((s for z, s in back.items() if z.startswith("tun_outlet")), None)
    p = _number(_find(outlet, ["gauge_pressure", "pressure"]))
    row("Tlak na výstupu", "0 Pa", "?" if p is None else ce.num(p, 1) + " Pa", _near(p, 0.0, 0.01))
    for name, key, dec, unit, scale in (("Hustota vzduchu", "density", 4, " kg/m³", 1.0),
                                        ("Viskozita vzduchu", "viscosity", 3, "·10⁻⁵ Pa·s", 1e5),
                                        ("Měrné teplo vzduchu", "cp", 1, " J/(kg·K)", 1.0),
                                        ("Vodivost vzduchu", "k", 5, " W/(m·K)", 1.0)):
        want = air.get(key)
        if want is None:
            continue
        got = _air_value(summ.get("air_state"), {"cp": "specific_heat", "k": "thermal_conductivity"}.get(key, key))
        row(name, ce.num(want * scale, dec) + unit, "?" if got is None else ce.num(got * scale, dec) + unit,
            _near(got, want, 1e-3 * want))
    if info.get("cooling"):
        t = _number(_find(inlet, ["temperature", "total_temperature", "t"]))
        row("Teplota vzduchu", ce.num(setup["air_T"]) + " °C", "?" if t is None else ce.num(t - 273.15) + " °C",
            _near(t, setup["air_T"] + 273.15, 0.05))
        hot = [_number(_find(s, ["temperature", "t"])) for z, s in back.items() if not z.startswith("tun_")]
        same = [ce.num(v - 273.15) for v in hot if v is not None]
        row("Teplota bloku a šroubu", ce.num(setup["hot_T"]) + " °C",
            "%s °C (%d %s)" % (" / ".join(dict.fromkeys(same)), len(hot), "plocha" if len(hot) == 1 else "plochy")
            if hot and None not in hot else "?",
            _near(hot, setup["hot_T"] + 273.15, 0.05) if hot else None)
    vis = str(summ.get("viscous") or "").lower()
    trans, sst = "transition-sst" in vis or "transition_sst" in vis, "k-omega" in vis and "'sst'" in vis
    gamma = re.search(r"'transition_module': '(?!none)([^']+)'", vis)
    row("Turbulence", cc.TURB_MODELS[setup["turb"]],
        "Transition SST" if trans else "k-ω SST s přechodem (%s)" % gamma.group(1) if sst and gamma else "k-ω SST"
        if sst else vis[:60] or "?", None if not vis else (trans or bool(gamma)) if setup["turb"] != "sst"
        else sst and not gamma)
    if "curvature" in info:
        on = re.search(r"'curvature_correction': \{'enabled': (true|false)", vis)
        row("Oprava na zakřivení proudnic", "zapnutá" if info["curvature"] else "vypnutá",
            "?" if not on else "zapnutá" if on.group(1) == "true" else "vypnutá",
            None if not on else (on.group(1) == "true") == bool(info["curvature"]))
    tu, ratio = _number(_find(inlet, ["turbulent_intensity"])), _number(_find(inlet, ["turbulent_viscosity_ratio"]))
    row("Turbulence na vstupu", "%s %%, poměr viskozit %g" % (ce.num(setup["tu"], 2), cbt.VISC_RATIO),
        "?" if tu is None or ratio is None else "%s %%, poměr viskozit %g" % (ce.num(100 * tu, 2), ratio),
        _near(None if tu is None or ratio is None else [100 * tu, ratio], [setup["tu"], cbt.VISC_RATIO], 1e-3))
    meth = str(summ.get("methods") or "")
    time_ = (probe.get("po_nastaveni") or {}).get("setup/general/solver/time") or {}
    time_ = time_.get("state") if isinstance(time_, dict) else None
    first = re.findall(r"'([a-z_-]+)': 'first-order[^']*'", meth)
    row("Řešič", "ustálený, Coupled, 2. řád", ", ".join((
        {"steady": "ustálený", None: "?"}.get(time_, str(time_)),
        "Coupled" if re.search(r"'flow_scheme': 'Coupled'", meth) else "ne Coupled" if meth else "?",
        "1. řád: " + ", ".join(first) if first else "2. řád" if "second-order" in meth else "?")),
        None if not meth else "'flow_scheme': 'Coupled'" in meth and "second-order" in meth and not first
        and time_ in ("steady", None))
    if zones:
        slip, solid = kind_of("tun_slip"), kind_of("tun_floor") | kind_of("tun_walls")
        row("Nástavec před měřicí částí", "klouzavé stěny",
            "klouzavé stěny" if slip == {"symmetry"} else ", ".join(sorted(slip)) or "chybí", slip == {"symmetry"})
        row("Podlaha a stěny tunelu", "pevné", "pevné" if solid == {"wall"} else ", ".join(sorted(solid)) or "chybí",
            solid == {"wall"})
    ext = domain_extents(log_solve)
    if box:
        want = [box["x_out"] - box["x_in"], 2.0 * box["y"], box["z1"] - box["z0"]]
        got = [b - a for a, b in ext] if ext else None
        row("Oblast (délka × šířka × výška)", " × ".join("%.0f" % v for v in want) + " mm",
            " × ".join("%.0f" % v for v in got) + " mm" if got else "?", _near(got, want, 0.5))
        ground = float((info.get("bounds") or [[0, 0, 0]])[0][2])
        gap = ground - ext[2][0] if ext else None
        row("Mezera kolo–podlaha", ce.num(ground - box["z0"]) + " mm", "?" if gap is None else ce.num(gap) + " mm",
            _near(gap, ground - box["z0"], 0.05))
        x0 = float(np.mean(info.get("sensors") or [0.0]))
        row("Vstup před středem auta", "%.0f mm" % (x0 - box["x_in"]), "%.0f mm" % (x0 - ext[0][0]) if ext else "?",
            _near(ext[0][0] if ext else None, box["x_in"], 0.5))
    return out


# ------------------------------------------------------------------ síť
CELLS = {"tetrahedral": "čtyřstěny", "hexahedral": "krychle", "pyramid": "jehlany", "wedge": "klíny",
         "polyhedral": "mnohostěny"}
# stupeň sítě (car_mesh.py), když se nepovedla napoprvé
STAGES = ("", ", bez vylepšení nejhorších buněk", ", s náhradní výplní hexcore",
          ", s náhradní výplní hexcore a tenčí mezní vrstvou")


def mesh_stage(minfo):
    """Stupeň sítě podle STAGES. Do 25. 12. 2026 se nejhorší buňky nevylepšovaly a stupeň 1 už byl s výplní hexcore."""
    n = int(minfo.get("stage") or 0)
    return n + 1 if n and "quality_limit" not in minfo else n


def mesh_quality(log_mesh):
    """Ortogonální kvalita buněk podle výpisu v log.mesh: (počet pod 0,1, nejhorší, počet všech), nebo None."""
    rows = re.findall(r"^ *Overall Summary +(\d+) (?:.* )?([\d.]+(?:e-?\d+)?) +(\d+) *$", log_mesh or "", re.M)
    return (int(rows[-1][0]), float(rows[-1][1]), int(rows[-1][2])) if rows else None


def mesh_makeup(log_mesh):
    """Složení sítě podle výpisu v log.mesh: ({druh buňky: počet}, počet ploch); prázdné a None, když výpis chybí.
    Výpis počítá i trojúhelníky zadané geometrie, které řešič při načtení sítě zahodí – do počtu ploch nepatří."""
    text = log_mesh or ""
    rows, faces = re.findall(r"cells =>(.*)", text), re.findall(r"^Total faces : (\d+)", text, re.M)
    given = re.search(r"^faces: (\d+)", text, re.M)
    kinds = {k: int(n) for n, k in re.findall(r"(\d+) ([a-z]+)", rows[-1])} if rows else {}
    drop = int(given.group(1)) if given else 0
    return {k: n for k, n in kinds.items() if n}, int(faces[-1]) - drop if faces else None


def plain_hexcore(minfo, log_mesh):
    """Síť měla mít výplň poly-hexcore, ale jsou v ní čtyřstěny – Fluent ji nepoužil."""
    kinds = mesh_makeup(log_mesh)[0]
    return minfo.get("fill_want", "poly-hexcore") == "poly-hexcore" and (
        kinds.get("tetrahedral", 0) > 0.05 * sum(kinds.values()))


def check_mesh(minfo, log_mesh, base, add):
    if not minfo and not log_mesh:
        return
    ratio = minfo.get("area_ratio")
    if ratio is not None:
        add("OK" if 0.8 <= ratio <= 1.1 else "POZOR", "Plocha auta po obalení je %.2f× plocha v geometrii "
            "(kolem 0,9–1,0 je v pořádku, blízko 2 by znamenalo, že vzduch natekl do karoserie)." % ratio)
    ref = minfo.get("refine") or {}
    want = ref.get("want") or ("ref_far", "ref_wake", "ref_car")
    if minfo.get("ok"):
        miss = [r for r in want if r not in (ref.get("done") or [])]
        add("POZOR" if miss else "OK", "Boxy zjemnění kolem auta, kol a v úplavu: %s." % (
            "nepoužily se %s" % ", ".join(miss) if miss else "všechny (%d)" % len(want)))
        steps = re.findall(r"Prism stair-step has occured in (\d+) location", log_mesh)
        add("OK" if minfo.get("bl_last_key") else "POZOR", "Mezní vrstva: %s%s%s." % (
            "%d vrstev, " % minfo["layers"] if minfo.get("layers") else "",
            "poslední podle velikosti buňky" if minfo.get("bl_last_key") else "poměr poslední vrstvy se nenastavil",
            ", míst s odstupňovanými vrstvami: %s" % steps[-1] if steps else ""))
    kinds = mesh_makeup(log_mesh)[0]
    if kinds:
        n, bad = float(sum(kinds.values())), plain_hexcore(minfo, log_mesh)
        add("POZOR" if bad else "OK", "Složení sítě: %s%s." % (", ".join(
            "%s %.0f %%" % (CELLS.get(k, k), 100.0 * v / n) for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])
            if v >= 0.005 * n), " – výplň měla být poly-hexcore, Fluent použil hexcore se čtyřstěny a ten má skoro "
                                "dvakrát víc buněk" if bad else ""))
    q = mesh_quality(log_mesh) if minfo.get("ok") else None
    if q:
        add("OK" if q[1] >= 0.02 else "POZOR", "Kvalita buněk: nejhorší %s, pod 0,1 jich je %d z %s mil." % (
            ce.num(q[1], 3), q[0], ce.num(q[2] / 1e6, 2)))
    tries = [f for f in ("log.mesh.pokus%d" % i for i in range(1, 9)) if os.path.isfile(os.path.join(base, f))]
    if tries:
        logs = "(předchozí logy: %s)" % ", ".join(tries)
        add("POZOR", "Síť se povedla až na %d. pokus%s %s." % (
            len(tries) + 1, STAGES[min(mesh_stage(minfo), len(STAGES) - 1)], logs)
            if minfo.get("ok") else "Pokusů o síť bylo zatím %d %s." % (len(tries) + 1, logs))


# ------------------------------------------------------------------ výpočet
def lost_parts(info, summ):
    """Díly auta, které v síti chybí: (jména, viditelná plocha [mm²], je zanedbatelná?). Z podvozku může koukat jen pár
    úzkých pásků a ty síťovač připojí k sousednímu dílu."""
    parts, want = summ.get("parts") or {}, {p["zone"]: p.get("area_mm2") or 0.0 for p in info.get("parts") or []}
    miss = [z for z in want if z not in parts]
    lost = sum(want[z] for z in miss)
    return miss, lost, bool(miss) and 0.0 < lost < 0.01 * sum(want.values()) and cc.VG_ZONE not in miss


def check_solve(item, info, summ, cells, add):
    num = ct._num
    if summ.get("error"):
        add("CHYBA", "Výpočet skončil chybou: %s" % str(summ["error"])[:300])
    if summ.get("inlet_area_m2"):
        add("OK", "Síť se načetla, měřítko sedí (vstup tunelu %.4g m²)." % summ["inlet_area_m2"])
    parts, (miss, lost, tiny) = summ.get("parts") or {}, lost_parts(info, summ)
    if parts:
        add("OK" if not miss else "INFO" if tiny else "POZOR", "Díly auta v síti: %d z %d%s%s." % (
            len(parts), len(parts) + len(miss), " – chybí " + ", ".join(miss) if miss else "", "; je z toho vidět jen "
            "%.0f mm² a síť to připojila k sousednímu dílu, celkové síly to nemění" % lost if tiny else ""))
    fine, bad = summ.get("fine_parts") or {}, ce.fine_text(summ, info)
    if fine:
        text = "; ".join(bad) if bad else ", ".join(
            "%s mají v síti %.0f %% plochy" % (ce.fine_name(z, info), 100 * share) for z, share in fine.items())
        add("POZOR" if bad else "OK", text[0].upper() + text[1:] + ".")
    ex = summ.get("volume_extra")
    if ex is not None:
        add("OK" if abs(ex) <= 0.1 else "POZOR", "Objem vzduchu proti geometrii: %+.1f %% objemu auta "
            "(únik do karoserie by dal zhruba +100 %%)." % (100 * ex))
    pmn = summ.get("poor_cells") or {}
    if pmn.get("limit"):
        add("OK" if pmn.get("way") else "POZOR", "Numerika pro špatné buňky (kvalita do %s) %s." % (
            ce.num(pmn["limit"]), "je zapnutá" if pmn.get("way") else "nejde zapnout, výpočet může snáz divergovat"))
    careful = summ.get("careful")
    if careful:
        lost = [t for t in ("" if careful.get("improved") else "vylepšení sítě", "" if careful.get("pmn") else
                            "numerika pro špatné buňky") if t] + [str(p)[:160] for p in careful.get("problems") or []]
        add("OK" if careful.get("ok") and not lost else "POZOR", "Opatrné opakování po divergenci %s%s." % (
            "funguje" if careful.get("ok") else "nefunguje", " – potíže: " + "; ".join(lost) if lost else ""))
    warns = [w for w in summ.get("warnings") or [] if not (tiny and str(w).startswith("dily bez zony v siti"))]
    for w in warns[:15]:
        add("POZOR", "solve.py: %s" % str(w)[:260])
    if len(warns) > 15:
        add("POZOR", "… a dalších %d upozornění (log.solve)." % (len(warns) - 15))
    if not (summ.get("cases") or []):
        add("CHYBA" if summ.get("error") else "INFO", "Zatím není spočítaná žádná rychlost.")
        return
    rows = ce.speed_rows(item)
    for r in rows:
        if r["bad"]:
            add("CHYBA", "%g m/s: výpočet divergoval." % r["v"])
            continue
        h, err = r["heat"], ce.mean_error(item, r).get("D")
        add("OK" if r["converged"] else "INFO",
            "%g m/s: D = %s N (Cd %s), vztlak přední %s N, zadní %s N, poměr %s %%%s; %s D ±%s N, %s iterací, "
            "%s s/iteraci." % (r["v"], num(r["D"], "%.3f"), num(r["cd"], "%.3f"), num(r["Lf"], "%.3f"),
                               num(r["Lr"], "%.3f"), num(r["ratio"], "%.0f"),
                               (", Q = %.2f W" % h["Q"]) if h else "", "kolísání" if err is None else
                               "nejistota průměru", num(r["std"].get("D") if err is None else err, "%.3f"),
                               r["iterations"], num(r["case"].get("s_per_iter"), "%.1f")))
    good = [r for r in rows if not r["bad"]]
    if good:
        mode = good[0]["case"].get("force_mode")
        add("OK" if mode == "compute" else "POZOR", "Síly z reportů Fluentu: %s." % (
            "přímý dotaz" if mode == "compute" else "přes soubor s reporty (přímý dotaz nejde)"))
        r = min(good, key=lambda r_: abs(r_["v"] - ce.REF_SPEED))
        add("INFO", "Odpor při %g m/s po dílech: %s." % (r["v"], ", ".join(
            "%s %.3f N" % (ce.GROUP_LABEL[g].lower(), r["groups"][g]["D"]) for g, _l in cc.GROUPS if g in r["groups"])))
        if len(good) > 1:
            cds = [r_["cd"] for r_ in good if r_["cd"]]
            if cds:
                spread = (max(cds) - min(cds)) / np.mean(cds)
                add("OK" if spread < 0.12 else "POZOR", "Součinitel odporu mezi rychlostmi: %s (rozdíl %.0f %%%s)." % (
                    " / ".join("%.3f" % x for x in cds), 100 * spread,
                    "" if spread < 0.12 else "; ve zkráceném testu se další rychlosti nemusí stihnout ustálit"))
        check_forces(item, r, add)
        check_flow(item, r, add)
        yp = r["case"].get("yplus") or {}
        if yp:
            add("INFO", "y+ při %g m/s: %s." % (r["v"], ", ".join(
                "%s průměr %s, max %s" % (NAMES.get(g, g), num(d.get("avg"), "%.2f"), num(d.get("max"), "%.0f"))
                for g, d in yp.items() if isinstance(d, dict))))
        spi = r["case"].get("s_per_iter")
        if spi and cells:
            add("INFO", "Čas na iteraci: %s µs na buňku." % num(spi / cells * 1e6, "%.2f"))
    sm = summ.get("slice_mesh") or {}
    have = set(os.listdir(item["dir"])) if os.path.isdir(item["dir"]) else set()
    planes = [p["name"] for p in info.get("planes") or [] if p.get("export", True)]
    lost = [f for f in ("slicemesh_%s.npz" % p for p in planes) if f not in have]
    add("POZOR" if lost else "OK", "Síť v řezech autem: %s." % (
        ("chybí " + ", ".join(lost) + (" – " + "; ".join(str(e)[:120] for e in (sm.get("errors") or [])[:3])))
        if lost else ", ".join("%s %s buněk" % (NAMES.get(k, k), "{:,}".format(v).replace(",", " "))
                               for k, v in sorted((sm.get("polygons") or {}).items()))))
    mc = summ.get("mesh_cuts")
    if mc:
        why = "; ".join(str(e)[:120] for e in mc["errors"][:3])
        if mc["n"] and "meshcuts.npz" not in have:
            why = "soubor se nestáhl"
        size = ", %s buněk, %s MB, %.0f s" % ("{:,}".format(mc["polygons"]).replace(",", " "), num(mc["mb"]),
                                              mc["seconds"]) if mc["n"] else ""
        add("OK" if mc["n"] == mc["want"] and not why else "POZOR", "Síť v rovinách kolem auta pro 3D: %d z %d%s%s." % (
            mc["n"], mc["want"], size, " – " + why if why else ""))
    files = [f for r in good for f in (r["case"].get("files") or [])]
    lost = [f for f in files if f not in have]
    add("POZOR" if lost or not files else "OK", "Exporty polí: %d souborů%s." % (
        len(files), (", nestažené nebo chybějící: " + ", ".join(lost[:6])) if lost else ""))
    for r in good:
        check_stored_flow(item, r, add)
    if summ.get("ok"):
        add("OK", "solve.py doběhl celý (%.0f min)." % (float(summ.get("seconds") or 0) / 60.0))


def check_stored_flow(item, r, add):
    """Proud uložený na mřížkách pro 3D proti řezu středem auta na síti výpočtu."""
    from . import car_flow
    head = "Proud pro 3D, %g m/s: " % r["v"]
    try:
        c = car_flow.compare_slice(item, r)
    except Exception as e:  # noqa: BLE001
        add("POZOR", head + "nejde přečíst (%s)." % str(e)[:160])
        return
    if c is None:
        add("POZOR", head + "chybí – proudnice a řezy v libovolné poloze nepůjdou zobrazit.")
        return
    good = c["median"] < 0.03 and c["p95"] < 0.15 and c["cover"] > 0.9
    add("OK" if good else "POZOR", head + "odchylka rychlosti od řezu středem auta (mimo těsné okolí stěn) je u "
        "poloviny míst do %.1f %%, u 95 %% do %.0f %% v∞; proud je v %.0f %% bodů řezu." % (
            100 * c["median"], 100 * c["p95"], 100 * c["cover"]))


def check_forces(item, r, add):
    """Reporty Fluentu proti síle z tlaku a tření na karoserii: chyba ve znaménku nebo středu momentu by změnila
    rozdělení vztlaku na nápravy a nebyla by jinak poznat. Odchylka momentu se měří tím, jakou část síly by přesunula
    mezi nápravami."""
    try:
        far = max(3.0, 0.9 * cbt.mesh_preset(cbt.item_mesh(item["batch"], item["slug"]))["body"][1])
        f = ce.body_surface_force(item, r["name"], far=far)
    except Exception as e:  # noqa: BLE001
        add("POZOR", "Kontrola sil z tlaků na karoserii se nepovedla (%s)." % str(e)[:160])
        return
    rep = ((r["case"].get("forces") or {}).get("car_body")) or {}
    if f is None or not rep:
        add("POZOR", "Kontrola sil z tlaků na karoserii: chybí data na povrchu.")
        return
    force = max(abs(rep["fz"]), abs(rep["fx"]), 1e-6)
    ef, em = abs(f[1] - rep["fz"]) / force, abs(f[2] - rep["my"]) / (force * 2e-3 * cc.SENSOR_X)
    add("OK" if ef < 0.15 and em < 0.05 else "POZOR" if ef < 0.4 and em < 0.15 else "CHYBA",
        "Kontrola reportů: tlak a tření na karoserii dávají vztlak %.3f N a moment %.4f N·m, reporty Fluentu %.3f N "
        "a %.4f N·m." % (f[1], f[2], rep["fz"], rep["my"]))


def check_flow(item, r, add):
    fs = ce.flow_summary(item, r["name"])
    if fs is None:
        if (item["info"] or {}).get("probes"):
            add("POZOR", "Průtok kanály: chybí data z rovin sond.")
        return
    if fs["mdot"] is None:
        return
    bal, h = fs["balance"], r["heat"]
    add("OK" if bal is not None and abs(bal) < 0.05 else "POZOR", "Průtok heatboxem při %g m/s: %.2f g/s, přítok a "
        "odtok se liší o %.1f %%." % (r["v"], 1000 * fs["mdot"], 100 * abs(bal or 0.0)))
    low = [p["label"] for p in fs["probes"].values() if not 0.85 < p["cover"] < 1.1]
    if low:
        add("POZOR", "Roviny sond nepokrývají celý průřez: %s." % ", ".join(low))
    if h and fs["Q_air"]:
        e = (fs["Q_air"] - h["Q_cfd"]) / h["Q_cfd"]
        add("OK" if abs(e) < 0.1 else "POZOR", "Teplo: hotend a šroub předají %.2f W, vzduch heatboxem odnese %.2f W "
            "(%+.0f %%)." % (h["Q_cfd"], fs["Q_air"], 100 * e))
