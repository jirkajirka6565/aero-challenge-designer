"""Testovací dávka: jeden návrh na jednom uzlu Chronosu – krátký výpočet, který projde všechny části skriptů
na clusteru, a vyhodnocení stažených podkladů.

Co se ověří: nahrání a spuštění (worker.sh, run_item.sh, prostředí uzlu env.txt), síť Fluent Meshingu s mezní
vrstvou (hrubá síť), načtení sítě a měřítko, ustálený výpočet s přenosem tepla (zkrácený), nestacionární dopočet
(spřažení po přepnutí do času, Coupled, explicitní relaxace, pokles rezidua v kroku, prodloužení okna průměru),
obnova ustáleného řešení po divergenci (umělá divergence ve 3. kroku průměru → zápis a čtení dat) a opatrné
opakování, exporty řezů, hotendu a objemu, y+ a balení výsledků. solve.py navíc zapíše results/probe.json – co
Fluent na clusteru umí a jak je v jednotlivých fázích nastaven.

Lokálně: cfd_tests/<id>/ – batch.json, models/<návrh>/ (připravené soubory), cluster/ (stažené soubory:
logy, summary.json, probe.json, env.txt, exporty; cluster/_batch/ logy workeru), report.txt (vyhodnocení).
Na clusteru: ~/SKODA/_test/<id>/ (řízení dávky) a ~/SKODA/_test/<id>/navrh/ (výpočet). Testy nejsou ve Výsledcích
(nejsou pro srovnání návrhů – hrubá síť a zkrácený výpočet).
"""
import copy
import json
import os
import re
import time

from . import cfd_batch as cb
from . import cooling_cfd as cc

TEST_ROOT = os.path.join(cb.APP_DIR, "cfd_tests")
REMOTE_TEST = cb.REMOTE_ROOT + "/_test"
MESH = "coarse"
# zkrácený ustálený výpočet (s dopočtem stačí – co se neustálí, dopočítá se v čase)
ITER = dict(cb.ITER, max=300, min=100, check=25)
# krátký dopočet: krok τ/20 (opatrně τ/40), náběh 0,25 τ, okno 0,5 τ; avg_tol 0 = okno se vždy prodlouží (zkouška
# prodloužení) až do 1,5 τ; v 3. kroku průměru umělá divergence -> obnova ustáleného řešení a opatrné opakování
TRANSIENT = dict(cb.TRANSIENT, mode="always", window=0.5, steps_per_tau=20, spinup=0.25, window_max=1.5,
                 avg_tol=0.0, max_steps=200, budget_s=3 * 3600,
                 retry=dict(cb.TRANSIENT["retry"], spinup=0.25, window=0.5))
TEST = {"drill_step": 3, "min_window": 0.2, "probe": True}
ENV = {"MESH_TIMEOUT": 2 * 3600, "SOLVE_TIMEOUT": 4 * 3600}     # zaseknutý test nezabere uzel na celý den
MAX_FILE = 80e6                  # větší soubory se nestahují (sítě a .cas/.dat se nestahují nikdy)
DONE_STAGES = ("done", "failed", "stopped")
PHASE = {"prumer": "průměru", "nabeh": "náběhu"}


# ------------------------------------------------------------------ příprava a spuštění
def list_tests(root=None):
    return cb.list_batches(root or TEST_ROOT)


def latest(root=None):
    tests = list_tests(root)
    return tests[0] if tests else None


def test_speed(setup):
    """Rychlost testu: 35 m/s, když je v nastavení, jinak prostřední z nastavených."""
    sp = sorted(float(v) for v in (cc.merged_setup(setup)["speeds"] or [35.0]))
    return 35.0 if any(abs(v - 35.0) < 1e-6 for v in sp) else sp[len(sp) // 2]


def prepare_test(ctrl, cand, setup, progress=None, root=None):
    """Připraví lokálně testovací dávku s jedním návrhem. Vrací batch (uložen jako cfd_tests/<id>/batch.json)."""
    root = root or TEST_ROOT
    v = test_speed(setup)
    st = copy.deepcopy(setup) if isinstance(setup, dict) else {}
    st["speeds"] = [v]
    st["transient"] = dict(st.get("transient") or {}, mode="always")
    bid = cb.new_batch_id()
    folder = os.path.join(root, bid, "models", cand["slug"])
    if progress:
        progress("Test: připravuji %s (%g m/s, síť %s)…" % (cand["label"], v, cb.MESH_PRESETS[MESH]["label"]))
    design = cb.design_of(ctrl, cand)
    info = cb.prepare_item(design, ctrl.platform, st, cand, folder, MESH,
                           solve_extra={"ITER": ITER, "TRANSIENT": TRANSIENT, "TEST": TEST})
    remote = "%s/%s" % (REMOTE_TEST, bid)
    item = {k: info[k] for k in ("slug", "key", "label", "model", "title")}
    item["remote_dir"] = remote + "/navrh"
    batch = {"id": bid, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "mesh": MESH,
             "setup": {k: val for k, val in cc.merged_setup(st).items() if k != "outlets"},
             "remote_dir": remote, "items": [item],
             "test": {"label": cand["label"], "speed": v, "iter": ITER, "transient": TRANSIENT, "test": TEST,
                      "env": ENV}}
    cb.save_batch(batch, root)
    return batch


def start_test(cl, batch, node, np_per_node, progress=None, root=None):
    """Nahraje testovací dávku a spustí ji na uzlu `node`. Vrací uzel."""
    root = root or TEST_ROOT
    cb.upload_batch(cl, batch, progress=progress, root=root)
    if progress:
        progress("Test nahrán do %s" % batch["remote_dir"])
    started, errors = cb.start_batch(cl, batch, [node], np_per_node, env=ENV)
    batch["test"]["node"] = node
    cb.save_batch(batch, root)
    if not started:
        from .cluster import ClusterError
        raise ClusterError("Test se na uzlu %s nespustil: %s" % (node, "; ".join(errors) or "neznámá chyba"))
    return node


def refresh(cl, batch, root=None):
    """Stav testu na clusteru (uloží se do batch.json jako last_status). Vrací stav, nebo {"error": ...}."""
    st = cb.batch_status(cl, batch)
    if "error" not in st:
        st["alive"] = cb.alive_workers(cl, batch, st)
        batch["last_status"] = st
        batch["last_status_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
        cb.save_batch(batch, root or TEST_ROOT)
    return st


def item_status(batch):
    """(stage, stav položky) z posledního známého stavu."""
    st = batch.get("last_status") or {}
    s = (st.get("items") or {}).get(batch["items"][0]["slug"]) or {}
    state = s.get("state") if isinstance(s.get("state"), dict) else {}
    return state.get("stage"), s


def running(batch):
    """Test podle posledního stavu ještě běží (nebo čeká na spuštění)."""
    stage, s = item_status(batch)
    if stage in DONE_STAGES:
        return False
    alive = (batch.get("last_status") or {}).get("alive") or {}
    return not alive or any(a is not False for a in alive.values())


def status_text(batch):
    """Jeden řádek o stavu testu pro tab Odeslání."""
    stage, s = item_status(batch)
    t = batch.get("test") or {}
    speeds = "/".join("%g" % v for v in t.get("speeds") or [t.get("speed", 0)])        # test auta má víc rychlostí
    head = "Test %s (%s, %s m/s, uzel %s)" % (batch["id"], t.get("label", "?"), speeds, t.get("node", "?"))
    state = s.get("state") if isinstance(s.get("state"), dict) else {}
    t0, t1 = state.get("start"), state.get("end")
    dur = ("%d min" % (((t1 or time.time()) - t0) / 60)) if t0 else ""
    if not batch.get("last_status"):
        return head + ": stav zatím nenačten."
    if stage == "done":
        return "%s: doběhl za %s – stáhni výsledek testu." % (head, dur)
    if stage in ("failed", "stopped"):
        return "%s: %s po %s – %s" % (head, "chyba" if stage == "failed" else "zastaveno", dur,
                                      (state.get("message") or "")[:160])
    alive = (batch.get("last_status") or {}).get("alive") or {}
    if alive and not any(alive.values()):
        return head + ": worker na uzlu neběží (test nedoběhl) – stáhni výsledek testu a podívej se do logů."
    lab = {"meshing": "síť", "solving": "výpočet", "packing": "balí výsledky"}.get(stage, "čeká na spuštění")
    return "%s: %s%s%s%s" % (head, lab, (", " + s["phase"]) if s.get("phase") else "",
                             (", iterace " + s["iter"]) if s.get("iter") else "", (", " + dur) if dur else "")


# ------------------------------------------------------------------ stažení
def _wanted(name, size, sub):
    if name.endswith((".h5", ".part", ".tmp")) or name.startswith("cleanup-fluent") or size > MAX_FILE:
        return False
    if sub == "_batch":
        return name.startswith("worker_") and name.endswith(".log")
    return True


def download_plan(cl, batch, root=None):
    """[(vzdálená cesta, lokální cesta, velikost)] – vše malé ze složky výpočtu, results/ a logy workeru."""
    root = root or TEST_ROOT
    it = batch["items"][0]
    base = os.path.join(root, batch["id"], "cluster")
    plan = []
    top = set()
    for rd, sub in ((it["remote_dir"], ""), (it["remote_dir"] + "/results", "results"),
                    (batch["remote_dir"], "_batch"), (batch["remote_dir"] + "/workers", "_batch/workers")):
        for name, size, mtime in cl.listdir(rd):
            if not _wanted(name, size, sub):
                continue
            if sub == "":
                top.add(name)
            elif sub == "results" and name in top and (name in cb.ITEM_LOGS or name == "case.json"):
                continue                     # kopie logů z konce běhu – stačí ze složky výpočtu
            dst = os.path.join(base, *sub.split("/"), name) if sub else os.path.join(base, name)
            if cb.up_to_date(dst, size, mtime):
                continue
            plan.append((rd + "/" + name, dst, int(size)))
    return plan


def download(cl, batch, progress=None, root=None):
    """Stáhne podklady testu do cfd_tests/<id>/cluster/. Vrací (složka, počet stažených souborů)."""
    root = root or TEST_ROOT
    base = os.path.join(root, batch["id"], "cluster")
    os.makedirs(base, exist_ok=True)
    plan = download_plan(cl, batch, root)
    for rem, dst, size in plan:
        if progress:
            progress("Test: stahuji %s (%.1f MB)" % (os.path.relpath(dst, base), size / 1e6))
        cl.download(rem, dst)
    return base, len(plan)


# ------------------------------------------------------------------ vyhodnocení
def _json(p):
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


def _text(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _pct(a, b):
    try:
        return abs(float(a) - float(b)) / abs(float(b)) if b else None
    except (TypeError, ValueError):
        return None


def _num(v, fmt="%.4g"):
    return fmt % v if isinstance(v, (int, float)) and v == v else "?"


def eval_run(base, add):
    """Společná část vyhodnocení testu (chlazení i celé auto): běh na uzlu, prostředí a síť – ze stažených souborů ve
    složce base. add(úroveň, text) přidá řádek. Vrací (state.json, stage, počet buněk, mesh_info.json)."""
    res_dir = os.path.join(base, "results")
    # --- běh
    state = _json(os.path.join(base, "state.json")) or _json(os.path.join(res_dir, "state.json"))
    stage = (state or {}).get("stage")
    if state is None:
        add("POZOR", "Na clusteru zatím není state.json – výpočet se nespustil, nebo ještě čeká.")
        for f in sorted(os.listdir(os.path.join(base, "_batch"))) if os.path.isdir(os.path.join(base, "_batch")) else []:
            txt = (_text(os.path.join(base, "_batch", f)) or "").strip().splitlines()
            if txt and f.endswith(".log"):
                add("INFO", "%s: %s" % (f, " | ".join(txt[-3:])[:300]))
    else:
        dur = ((state.get("end") or time.time()) - state.get("start", time.time())) / 60.0
        if stage == "done":
            add("OK", "Běh doběhl za %.0f min (uzel %s, %s jader)." % (dur, state.get("node"), state.get("np")))
        elif stage in ("failed", "stopped"):
            add("CHYBA", "Běh skončil %s po %.0f min: %s" % ("chybou" if stage == "failed" else "zastavením", dur,
                                                            state.get("message", "")))
        else:
            add("INFO", "Test ještě běží (%s, %.0f min) – staženy dosavadní soubory."
                % ({"meshing": "síť", "solving": "výpočet", "nodes": "zkouší víc uzlů",
                    "packing": "balí výsledky"}.get(stage, stage), dur))
    # --- prostředí uzlu
    env = _text(os.path.join(base, "env.txt"))
    if env:
        kv = dict(re.findall(r"^([a-z0-9 ]+): (.*)$", env, re.M))
        add("INFO", "Uzel %s: %s; Fluent %s; python3 %s" % (kv.get("uzel", "?"), kv.get("jader", "?"),
                                                          kv.get("fluent", "?"), kv.get("python3", "?").strip()))
        # licenci bere Fluent z nastavení clusteru (adresa se nevypisuje, jen jestli se připojil)
        conn = re.search(r"^Connected License Server List:", _text(os.path.join(base, "log.solve")) or
                         _text(os.path.join(base, "log.mesh")) or "", re.M)
        add("OK" if conn else "POZOR", "Licence ANSYS (nastavení clusteru): Fluent se %s k licenčnímu serveru."
            % ("připojil" if conn else "zatím nepřipojil (nebo log chybí)"))
    elif state is not None:
        add("POZOR", "env.txt chybí (starší run_item.sh?).")
    # --- síť
    log_mesh = _text(os.path.join(base, "log.mesh"))
    minfo = _json(os.path.join(base, "mesh_info.json")) or {}
    cells = None
    if log_mesh:
        m = re.findall(r"Overall Summary\s+(\d+)\s+(\d+)\s+([\d.eE+-]+)\s+(\d+)", log_mesh)
        if m:
            q01, q004, qmin, cells = int(m[-1][0]), int(m[-1][1]), float(m[-1][2]), int(m[-1][3])
        else:
            q01 = q004 = qmin = None
        if re.search(r"^>> HOTOVO", log_mesh, re.M):
            add("OK", "Síť hotová za %s s: %s buněk, min. ortogonální kvalita %s (%s buněk < 0,1)%s."
                % (_num(minfo.get("seconds"), "%.0f"), "{:,}".format(cells).replace(",", " ") if cells else "?",
                   _num(qmin, "%.3f"), q01 if q01 is not None else "?",
                   (", mezní vrstva napodruhé: %s" % minfo["bl_retry"]) if minfo.get("bl_retry") else ""))
        else:
            err = re.findall(r"^>> CHYBA.*$", log_mesh, re.M)
            add("CHYBA" if stage in DONE_STAGES else "INFO",
                "Síť není hotová%s" % ((": " + err[-1][3:200]) if err else " (log.mesh bez HOTOVO)."))
        for w in (minfo.get("warnings") or [])[:6]:
            add("POZOR", "Síť: %s" % str(w)[:220])
    elif state is not None:
        add("INFO" if stage == "meshing" else "POZOR", "log.mesh zatím není.")
    return state, stage, cells, minfo


def evaluate(batch, root=None):
    """Vyhodnotí stažené podklady testu. Vrací (verdikt, [(úroveň, text)]) – úroveň OK / POZOR / CHYBA / INFO;
    verdikt "běží", "OK", "POZOR" nebo "CHYBA". Zapíše report.txt a report.json do cfd_tests/<id>/."""
    root = root or TEST_ROOT
    tdir = os.path.join(root, batch["id"])
    base = os.path.join(tdir, "cluster")
    res_dir = os.path.join(base, "results")
    out = []

    def add(level, text):
        out.append((level, text))

    t = batch.get("test") or {}
    state, stage, cells, _minfo = eval_run(base, add)
    # --- výpočet
    summ = _json(os.path.join(res_dir, "summary.json"))
    log_solve = _text(os.path.join(base, "log.solve")) or _text(os.path.join(res_dir, "log.solve")) or ""
    if summ is None:
        if stage in ("solving", "meshing", None) and stage not in DONE_STAGES:
            add("INFO", "summary.json zatím není (výpočet nezačal nebo běží).")
        elif not log_solve.strip():
            add("INFO", "Výpočet se nespustil (síť nevznikla).")
        else:
            err = re.findall(r"^>> CHYBA.*$", log_solve, re.M)
            add("CHYBA", "Výpočet nezapsal summary.json%s" % ((": " + err[-1][3:200]) if err else "."))
    else:
        if summ.get("error"):
            add("CHYBA", "Výpočet skončil chybou: %s" % summ["error"][:300])
        if summ.get("inlet_area_m2"):
            add("OK", "Síť se načetla, měřítko sedí (plocha vstupu %.4g m²)." % summ["inlet_area_m2"])
        if summ.get("hot_zones"):
            add("OK", "Hotend: zóny %s, překážky %s." % (", ".join(summ["hot_zones"]),
                                                        ", ".join(summ.get("obstacle_zones") or []) or "–"))
        if summ.get("deleted_cell_zones"):
            add("POZOR", "Síť má smazané špatné buňky (stěny jako symetrie): %s"
                % ", ".join(summ["deleted_cell_zones"]))
        warns = [w for w in summ.get("warnings") or [] if not str(w).startswith("sit ma smazane spatne bunky")]
        for w in warns[:15]:
            add("POZOR", "solve.py: %s" % str(w)[:260])
        if len(warns) > 15:
            add("POZOR", "… a dalších %d upozornění (log.solve)." % (len(warns) - 15))
        sm = summ.get("slice_mesh")
        if sm is not None:                  # síť v rovinách řezu (od 20. 12. 2026) pro kontrolu ve Výsledcích
            got = [f for f in sm.get("files") or [] if os.path.isfile(os.path.join(res_dir, f))]
            if got:
                add("OK", "Síť v řezech (%s, %.0f s): %s buněk; soubory %s." % (
                    sm.get("api"), float(sm.get("seconds") or 0), ", ".join(
                        "%s %s" % (k.replace("rez_", ""), "{:,}".format(v).replace(",", " "))
                        for k, v in sorted((sm.get("polygons") or {}).items())), ", ".join(got)))
            else:
                plt = sorted(f for f in (os.listdir(res_dir) if os.path.isdir(res_dir) else []) if f.startswith("tecplot_"))
                add("POZOR", "Síť v řezech chybí%s%s" % (
                    (": " + "; ".join(str(e)[:160] for e in (sm.get("errors") or [])[:4])) if sm.get("errors") else ".",
                    (" (ukázka Tecplot exportu %s k rozboru)" % ", ".join(plt)) if plt else ""))
        runs = cb.step_residuals(log_solve)
        for c in summ.get("cases") or []:
            _eval_case(c, t, res_dir, cells, add, [r for r in runs if r["case"] == c.get("name")])
        if summ.get("ok"):
            add("OK", "solve.py doběhl celý (%.0f min)." % (float(summ.get("seconds") or 0) / 60.0))
    # --- probe
    probe = _json(os.path.join(res_dir, "probe.json"))
    if probe:
        add("OK", "Stav Fluentu zapsán v probe.json (fáze: %s)." % ", ".join(probe))
        ses = next((p.get("session") for p in probe.values() if isinstance(p, dict) and p.get("session")), None)
        if ses and ses.get("get_fluent_version") not in (None, "None"):
            add("INFO", "%s, Python %s v journalu." % (ses["get_fluent_version"], ses.get("python", "?")))
    elif summ is not None:
        add("POZOR", "probe.json chybí.")
    levels = [lv for lv, _x in out]
    verdict = ("CHYBA" if "CHYBA" in levels else "běží" if stage not in DONE_STAGES
               else "POZOR" if "POZOR" in levels else "OK")
    mesh = cb.MESH_PRESETS.get(batch.get("mesh", MESH), {}).get("label", batch.get("mesh", MESH))
    head = ["Testovací dávka %s – %s, %g m/s, síť %s, uzel %s" % (batch["id"], t.get("label", "?"), t.get("speed", 0),
                                                                    mesh, t.get("node", "?")),
            "Vyhodnoceno %s, výsledek: %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), verdict),
            "Podklady: %s" % base, ""]
    with open(os.path.join(tdir, "report.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(head + ["[%s] %s" % lt for lt in out]) + "\n")
    with open(os.path.join(tdir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump({"verdict": verdict, "lines": out, "time": time.strftime("%Y-%m-%d %H:%M:%S")}, fh,
                  ensure_ascii=False, indent=1)
    return verdict, out


def _eval_case(c, t, res_dir, cells, add, runs=()):
    """Kontroly jednoho případu summary.json (ustálená fáze, dopočet, obnova po divergenci, exporty). runs: pokles
    reziduí v krocích dopočtů tohoto případu z log.solve (cfd_batch.step_residuals)."""
    name = c.get("name", "?")
    th = c.get("thermal") or {}
    st = c.get("steady") or {}
    q_st = (st.get("thermal") or {}).get("q_hot") if st else th.get("q_hot")
    if c.get("transient_running"):
        add("CHYBA", "%s: výpočet spadl během nestacionárního dopočtu – v summary.json zůstal jen ustálený výsledek "
                     "zapsaný před dopočtem (příčina na konci log.solve)." % name)
    add("OK" if c.get("iterations") else "POZOR",
        "%s ustáleně: %s iterací (%s), %s s/iteraci, průtok %s kg/s, Q = %s W." % (
            name, c.get("iterations") if not st else st.get("iterations"),
            "ustáleno" if (st.get("converged") if st else c.get("converged")) else "neustáleno",
            _num(c.get("s_per_iter"), "%.2f"), _num(st.get("mdot_avg") if st else c.get("mdot_avg"), "%.5g"),
            _num(q_st, "%.3f")))
    fails = c.get("transient_failed") or []
    drill = [f for f in fails if f.get("drill")]
    real = [f for f in fails if not f.get("drill")]
    want_drill = bool((t.get("test") or {}).get("drill_step"))
    if drill:
        f = drill[0]
        add("OK", "Umělá divergence v %s. kroku %s (spřažení po přepnutí do času %s, pak %s; %s iterací na krok, "
                  "%s s/iteraci)." % (f.get("step"), PHASE.get(f.get("phase"), f.get("phase")), f.get("pv_after_switch"),
                                      f.get("pv_scheme"), f.get("inner"), _num(f.get("s_per_iter"), "%.2f")))
    elif want_drill and (c.get("mode") == "transient" or fails):
        add("CHYBA", "Umělá divergence se neprovedla – obnova ustáleného řešení se neověřila.")
    for f in real:
        if f.get("error"):
            add("CHYBA", "Dopočet %s skončil chybou skriptu nebo Fluentu: %s (podrobnosti v log.solve u „CHYBA v "
                         "nestacionárním dopočtu“)." % ("opatrný" if f.get("robust") else "běžný", f["error"]))
            continue
        add("POZOR", "Dopočet %s divergoval doopravdy (%s. krok %s, průtok %s)."
            % ("opatrný" if f.get("robust") else "běžný", f.get("step"), PHASE.get(f.get("phase"), f.get("phase")),
               f.get("mdot")))
    hist = c.get("history") or []          # ustálená historie: poslední řádek = stav při zálohování dat
    for r in c.get("restore") or []:
        ms = r.get("mdot_saved", hist[-1][1] if hist else None)
        qs = r.get("q_saved", hist[-1][3] if hist and len(hist[-1]) > 3 else None)
        dm, dq = _pct(r.get("mdot"), ms), _pct(r.get("q_hot"), qs)
        exact = dm is not None and dm < 1e-4 and (dq is None or dq < 1e-4)
        add("OK" if exact else "POZOR" if dm is not None and dm < 0.01 and (dq is None or dq < 0.02) else "CHYBA",
            "Obnova ustáleného řešení ze zálohy %s: průtok %s kg/s (při zálohování %s), Q %s W (při zálohování %s), "
            "režim %s, spřažení %s." % (
                "přesná" if exact else "se liší o %s / %s" % (("%.3g %%" % (100 * dm)) if dm is not None else "?",
                                                             ("%.3g %%" % (100 * dq)) if dq is not None else "?"),
                _num(r.get("mdot"), "%.6g"), _num(ms, "%.6g"), _num(r.get("q_hot"), "%.4f"), _num(qs, "%.4f"),
                r.get("time"), r.get("pv_scheme")))
    if fails and not c.get("restore") and not c.get("diverged"):
        add("CHYBA", "Po divergenci chybí záznam o obnově ustáleného řešení (restore).")
    tr = c.get("transient")
    if tr:
        win0 = (t.get("transient") or {}).get("window", 0.5)
        pv = str(tr.get("pv_scheme"))
        add("INFO", "Spřažení hned po přepnutí do času (%s dopočet): %s." % (
            "opatrný" if tr.get("robust") else "běžný", tr.get("pv_after_switch")))
        add("OK" if pv.lower() == "coupled" else "CHYBA",
            "Dopočet%s běžel se spřažením %s, %s iterací na krok, krok %s s (τ/%.0f), %s s/iteraci." % (
                " (opatrný)" if tr.get("robust") else "", pv, tr.get("inner"), _num(tr.get("dt"), "%.3g"),
                (tr.get("tau") or 0) / tr["dt"] if tr.get("dt") else 0, _num(tr.get("s_per_iter"), "%.2f")))
        add("OK" if tr.get("relax") is not None else "POZOR",
            "Explicitní relaxace: %s." % (tr.get("relax") if tr.get("relax") is not None else "nenastavena"))
        wt = tr.get("window_tau")
        add("OK" if wt is not None and wt > win0 + 0.2 else "POZOR",
            "Okno průměru %s τ (začátek %s τ%s), %s kroků, časový režim %s." % (
                _num(wt, "%.2f"), win0, ", prodloužení funguje" if wt and wt > win0 + 0.2 else ", neprodloužilo se",
                tr.get("steps"), tr.get("scheme")))
        h = tr.get("heat") or {}
        if not runs:
            add("POZOR", "Pokles reziduí v krocích se z log.solve nepodařilo přečíst.")
        for r in runs:
            cont = (r.get("drop") or {}).get("continuity")
            add("OK" if cont and cont >= 2.0 else "POZOR",
                "Pokles reziduí v kroku (%s dopočet, %d kroků po %d iteracích): %s%s." % (
                    "opatrný" if r["robust"] else "běžný", r["steps"], r["inner"], cb.residual_text(r),
                    "" if cont and cont >= 2.0 else " – kroky jsou málo dopočítané"))
        add("INFO", "Průměr v čase: průtok %s kg/s (pásmo %s %%), Q = %s W (kolísání %s %%, ustáleně %s W)." % (
            _num(tr.get("mdot_avg"), "%.5g"), _num(100 * tr["osc"] if tr.get("osc") is not None else None, "%.1f"),
            _num(h.get("q_hot"), "%.3f"), _num(100 * h["q_osc"] if h.get("q_osc") is not None else None, "%.1f"),
            _num(q_st, "%.3f")))
        qa, qh = h.get("q_air"), h.get("q_hot")
        if qa is not None and qh:
            bal = 100.0 * (qa - qh) / qh
            # vzduch odnáší teplo se zpožděním ~τ – v krátkém okně testu (1,5 τ) bilance nemusí sedět
            add("OK" if abs(bal) <= 2.0 else "INFO" if abs(bal) <= 5.0 else "POZOR",
                "Bilance energie v průměru: vzduch odnese %.3f W, hotend dodá %.3f W (%+.1f %%)%s." % (
                    qa, qh, bal, "" if abs(bal) <= 2.0 else " – okno %.1f τ je na vyrovnání krátké"
                    % (tr.get("window_tau") or 0)))
        spi = tr.get("s_per_iter")
        if spi and cells:
            est = spi * 4.0e6 / cells
            add("INFO", "Hrubý odhad pro standardní síť (~4 mil. buněk, stejný počet jader): %.1f s/iteraci v čase, "
                        "dopočet τ/80 s 1 + 3 τ ≈ %.1f h." % (est, est * 10 * 80 * 4 / 3600.0))
    elif want_drill:
        add("CHYBA", "Opatrný dopočet po umělé divergenci nedoběhl – výsledek je z ustáleného výpočtu.")
    if c.get("diverged"):
        add("CHYBA", "%s: výsledek označen jako divergovaný (neplatí)." % name)
    files = set(c.get("files") or [])
    have = set(os.listdir(res_dir)) if os.path.isdir(res_dir) else set()
    slices = sorted(f for f in files if f.startswith("slice_"))
    add("OK" if len(slices) == 3 else "POZOR", "Řezy heatboxem: %d ze 3 (%s pole)." % (len(slices), c.get("fields")))
    add("OK" if any(f.startswith("hotend_") for f in files) else "POZOR",
        "Mapa tepelného toku hotendu: %s." % ("ano" if any(f.startswith("hotend_") for f in files) else "chybí"))
    vol = sorted(f for f in have if f.startswith("volume_"))
    npz = next((f for f in vol if f.endswith(".npz")), None)
    if npz:
        gap = None
        try:
            import numpy as np
            from .cfd_results import volume_gap
            z = np.load(os.path.join(res_dir, npz))
            P = np.column_stack([z[k] for k in ("x-coordinate", "y-coordinate", "z-coordinate")]) * 1000.0
            info = _json(os.path.join(os.path.dirname(res_dir), "case.json")) or {}
            gap = volume_gap(P, info.get("bounds"))
            n = len(P)
        except Exception as e:  # noqa: BLE001
            gap, n = "nejde přečíst (%s)" % e, 0
        share = ", %.0f %% počtu buněk" % (100.0 * n / cells) if cells and n else ""
        add("CHYBA" if gap else "OK", "Objemová data %s: %s uzlů%s%s." % (
            npz, "{:,}".format(n).replace(",", " "), share, (" – NEÚPLNÁ: " + gap) if gap else ", pokrývají soustavu"))
    else:
        add("POZOR", "Objemová data: %s." % (", ".join(vol) or "nestažena / chybí"))
    yp = c.get("yplus") or {}
    if yp:
        add("INFO", "y+: %s." % ", ".join("%s průměr %s, max %s" % (g, _num(d.get("avg"), "%.2f"),
                                                                     _num(d.get("max"), "%.1f"))
                                          for g, d in sorted(yp.items()) if isinstance(d, dict)))
