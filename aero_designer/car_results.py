"""Záložka Vyhodnocení výsledků kroku CFD (celé auto v tunelu).

Results drží společný stav – dávky, auta zaškrtnutá k porovnání, zobrazené auto a rychlost, co se kreslí ve 3D – a dělá
práci s dávkou na clusteru (stav, Spustit / dopočítat, Zastavit, stažení, smazání). Zobrazují ho BatchBox (levý
sloupec), ResultPanel (pravý panel), CarScene ve 3D okně (car_scene) a stránky, které se ukazují místo 3D (Pages: grafy
a tabulky z car_charts a podrobnosti dávky).

Čísla počítá car_eval. Připojení a výběr uzlů má krok CFD (car_panel.CarStep).
"""
import html
import os
import re
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QGridLayout, QHBoxLayout, QLabel, QMenu, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea, QStackedWidget, QTableWidgetItem, QTextBrowser,
                               QVBoxLayout, QWidget)

from . import car_batch as cbt
from . import car_cfd as cc
from . import car_eval as ce
from . import car_flow as cf
from . import car_sep as cs
from . import car_test as ctst
from . import cfd_batch as cb
from . import cfd_results as cr
from .car_charts import (FIELDS, LEVEL, ComparePage, ConvergenceChart, DuctPage, HistoryPage, Page, SlicePage, colored,
                         fit_rows, panel, table)
from .car_panel import ListPage, _combo, _Row, flat
from .cfd_send import STAGE_LABEL, connection
from .theme import K, MONO
from .widgets import Field, PanelPage, hline, icon_button, mono_font, sub_header, text_button, ui_font

VERDICT = {"OK": "ok", "POZOR": "warn", "CHYBA": "fail"}
PAGES = [("3d", "3D", "Výsledky na autě: tlak, řezy a proudnice"),
         ("compare", "Srovnání", "Tabulka a grafy zaškrtnutých aut"),
         ("history", "Průběh", "Síly a teplo po iteracích – jak se výpočet ustálil"),
         ("slice", "Řezy", "Řezy na buňkách sítě výpočtu"),
         ("ducts", "Kanály", "Průtok a tlaky v kanálech a heatboxu"),
         ("batch", "Dávka", "Stav dávky na clusteru, vyhodnocení testů a záznam práce")]
SURFACES = [("cp", "Tlak Cp"), ("sep", "Odtržení proudu"), ("wall-shear", "Smykové napětí"),
            ("y-plus", "y+ první buňky"), ("", "Bez barev")]
SEP_TEXT = ('<span style="color:%s">Zelená</span>: vzduch u povrchu teče dozadu, proud drží. '
            '<span style="color:%s">Žlutá</span>: skoro stojí, brzy se odtrhne. '
            '<span style="color:%s">Červená</span>: teče zpátky k předku, proud je odtržený. '
            'Bílá čára je místo, kde se odtrhává, šipky ukazují směr u povrchu.' % cs.COLORS[::-1])
CUTS = [("y", "Podélný", "Svislý řez podél auta. 0 = střed auta."),
        ("z", "Vodorovný", "Řez rovnoběžný s podlahou. 0 = spodek podvozku."),
        ("x", "Příčný", "Svislý řez napříč autem. 0 = střed podvozku, záporně směrem k předku.")]
LINES = [("", "Žádné"), ("car", "Kolem auta"), ("duct", "Kanály a heatbox")]
LINE_COLORS = [("speed", "Rychlost"), ("cp", "Tlak Cp"), ("temperature", "Teplota")]
SHORT = {"cp": "Tlak Cp", "cp0": "Celkový tlak Cp0"}          # veličiny řezu v úzkém panelu
# co se kreslí ve 3D: povrch a jeho neprůhlednost [%], řezy (osy, veličina nebo "" = jen síť, síť výpočtu, polohy [mm];
# osa, která v pos není, je ve výchozí poloze) a proudnice (kde, barva, počet, kam až podél auta se nakreslí [%])
VIEW = {"surf": "cp", "back": False, "alpha": 100.0, "cuts": (), "field": "velocity-magnitude", "mesh": True, "pos": {},
        "lines": "", "color": "speed", "n": 80.0, "reach": 100.0}
THROUGH = 25.0                              # neprůhlednost [%], při které jsou vidět kanály


# ====================================================================== popisky dávek a aut
def mesh_short(batch, slug=None):
    name = cbt.item_mesh(batch, slug) if slug else batch.get("mesh")
    return cbt.mesh_preset(name)["label"].lower()


def batch_title(b):
    """24.12. 20:00 · standardní síť; u testů jejich jméno: Convergence study · 24.12. 20:00"""
    when = cr.short_batch(b["id"])
    return "%s · %s" % (cbt.KIND_NAME[cbt.kind(b)], when) if cbt.kind(b) else "%s · %s síť" % (when, mesh_short(b))


def count_cars(n):
    return "%d %s" % (n, "auto" if n == 1 else "auta" if 2 <= n <= 4 else "aut")


def dur_text(st):
    if not st["start"]:
        return ""
    m = max(0, int(((st["end"] or time.time()) - st["start"]) / 60))
    return "%d h %02d min" % (m // 60, m % 60) if m >= 60 else "%d min" % m


def date_text(t):
    """2026-12-24 12:00:00 -> 24.12. 12:00"""
    return "%s.%s. %s" % (t[8:10], t[5:7], t[11:16])


def stage_text(st):
    """(text, úroveň) stavu auta v dávce."""
    s = st["stage"]
    if s in ce.RUNNING and st["dead"]:
        return "uzel přestal běžet", "fail"
    if s == "done" and st["bad"]:
        return "diverguje", "warn"
    if s is None:
        return ("spouští se", "run") if st["claimed"] else ("čeká na uzel", "none")
    if st["wait"]:
        return st["wait"], "run"
    return STAGE_LABEL.get(s, s), {"done": "ok", "failed": "fail", "stopped": "warn"}.get(s, "run")


def fetched(b, slug):
    """Výsledky auta jsou stažené celé (ne jen kopie z rozběhnutého výpočtu)."""
    br = ce.brief(b, slug)
    return br is not None and br["status"] != "running"


def waiting(b):
    """Auta dávky, která na clusteru skončila a jejich výsledky ještě nejsou stažené."""
    if cbt.kind(b):
        return ctst.waiting(b)
    return [i["slug"] for i in b["items"]
            if ce.item_state(b, i["slug"])["stage"] == "done" and not fetched(b, i["slug"])]


def batch_text(b):
    """(text, úroveň) stavu dávky do seznamu."""
    rep = ctst.report(b)
    if ctst.current(b, rep) and rep["verdict"] in VERDICT:
        return "%s: %s" % ("studie vyhodnocena" if b.get("study") else "test vyhodnocen", rep["verdict"]), VERDICT[
            rep["verdict"]]
    if not b.get("nodes"):
        return "neodesláno", "none"
    if not b.get("last_status"):
        return "stav zatím nenačten", "run"
    n, st = len(b["items"]), [ce.item_state(b, i["slug"]) for i in b["items"]]
    done = [i["slug"] for i, s in zip(b["items"], st) if s["stage"] == "done"]
    if cbt.running(b):
        return "počítá se" + (", hotovo %d z %d" % (len(done), n) if n > 1 else ""), "run"
    if n == 1 and not done:
        return stage_text(st[0])
    parts, have = [], sum(fetched(b, s) for s in done)
    if done:
        parts.append("staženo" if have == len(done) else "staženo %d z %d" % (have, len(done)) if have
                     else "hotovo, čeká na stažení")
    if len(done) < n:
        parts.append("nedopočítáno %d z %d" % (n - len(done), n))
    bad = sum(s["bad"] for s in st if s["stage"] == "done")
    if bad:
        parts.append("%s diverguje" % count_cars(bad) if n > 1 else "diverguje")
    return ", ".join(parts), "warn" if bad or len(done) < n else "ok"


def item_names(b):
    """Krátká jména aut dávky: model, a když se opakuje, i krok návrhu. Ve studii jména sítí."""
    if b.get("study"):
        return ["%s síť" % cbt.mesh_preset(i["mesh"])["label"] for i in b["items"]]
    models = [i["model"] for i in b["items"]]
    return [i["model"] if models.count(i["model"]) == 1 else "%s · %s" % (i["model"], i["title"]) for i in b["items"]]


def short_labels(ents):
    """Krátké popisky aut: model (ve studii i síť), a když by se opakoval, i to, čím se výpočty liší (krok, síť,
    turbulence, mezera, dávka)."""
    def setup(e):
        return cc.merged_setup((e["item"]["info"] or {}).get("setup") or e["batch"].get("setup"))
    facts = [lambda e: e["entry"].get("title") or "", lambda e: mesh_short(e["batch"], e["key"][1]) + " síť",
             lambda e: cc.TURB_MODELS.get(setup(e)["turb"], "").split(" (")[0],
             lambda e: "mezera %s mm" % ce.num(setup(e)["gap"], 0),
             lambda e: {"test": "test", "study": "studie"}.get(cbt.kind(e["batch"]), "dávka"),
             lambda e: cr.short_batch(e["batch"]["id"])]
    lab = [(e["entry"].get("model") or e["entry"]["label"]) + (
        " · %s síť" % mesh_short(e["batch"], e["key"][1]) if e["batch"].get("study") else "") for e in ents]
    for f in facts:
        for name in {x for x in lab if lab.count(x) > 1}:
            same = [i for i, x in enumerate(lab) if x == name]
            if len({f(ents[i]) for i in same}) > 1:
                for i in same:
                    t = f(ents[i])
                    lab[i] = "%s · %s" % (name, t if len(t) <= 26 else t[:25] + "…")
    return lab


def tab_state():
    """(úroveň, text) tečky na záložce: něco se počítá, nebo hotové výsledky čekají na stažení."""
    batches = [b for b in cbt.list_batches() + cbt.list_tests() if b.get("nodes")]
    run = [b for b in batches if cbt.running(b)]
    if run:
        return "run", "Počítá se: %s." % ", ".join(batch_title(b) for b in run[:3])
    wait = [b for b in batches if waiting(b)]
    if wait:
        return "ok", "Hotové výsledky čekají na stažení: %s." % ", ".join(batch_title(b) for b in wait[:3])
    return "none", ""


def slice_range(info, axis):
    """(od, do, výchozí poloha) řezu kolmého na osu axis [mm]; výchozí = rovina, kterou uložil výpočet."""
    lo, hi, box = info["bounds"][0], info["bounds"][1], info["box"]
    home = next((p["value"] * 1000.0 for p in info["planes"] if p["field"][0] == axis and p.get("export", True)), 0.0)
    rng = {"x": (lo[0] - 200.0, hi[0] + 460.0), "y": (-250.0, 250.0), "z": (box["z0"] + 1.0, hi[2] + 170.0)}[axis]
    return rng[0], rng[1], float(home)


def cut_place(item, view, axis):
    """(poloha řezu kolmého na osu axis [mm], polohy, ve kterých může být). Se sítí jen roviny, kde ji výpočet uložil,
    bere se nejbližší; bez sítě může být kdekoli (None)."""
    lo, hi, home = slice_range(item["info"], axis)
    pos = view["pos"].get(axis)
    pos = home if pos is None else min(max(pos, lo), hi)
    at = [p for p, _src in cf.cuts(item)[axis]] if view["mesh"] or not view["field"] else []
    return (min(at, key=lambda p: abs(p - pos)), at) if at else (pos, None)


# ====================================================================== společný stav
class Results(QObject):
    listChanged = Signal()        # dávky, jejich stav, vybraná dávka nebo zaškrtnutí
    carsChanged = Signal()        # porovnávaná auta nebo jejich čísla
    shownChanged = Signal()       # zobrazené auto, jeho výsledky nebo rychlost
    viewChanged = Signal()        # co se kreslí ve 3D
    workChanged = Signal()        # práce s clusterem, její průběh a připojení
    pageRequested = Signal(str)   # ukázat stránku (klíč z PAGES)

    def __init__(self, step, parent=None):
        super().__init__(parent)
        self.step = step
        self.active = False           # záložka je zobrazená
        self.groups = []              # dávky od nejnovější: {id, batch, title, state, cars}
        self.on = []                  # auta zaškrtnutá k porovnání; klíč auta = (id dávky, slug)
        self.sel = None               # id dávky, které se týkají tlačítka pod seznamem
        self.cur = None               # klíč zobrazeného auta
        self.case = cbt.case_name(ce.REF_SPEED)      # zvolená rychlost
        self.ents = []                # výsledky zaškrtnutých aut (entry)
        self.view = dict(VIEW, pos={})
        self._alpha = None                   # neprůhlednost před zapnutím proudnic v kanálech
        self.folded = set()
        self._work = ""                              # práce, která právě běží (spuštění, smazání …)
        self.status = ("", None, None)               # (zpráva po práci, barva, id dávky; None = u všech)
        self._cache, self._loaded, self._rev = {}, False, None
        step.batchesChanged.connect(lambda: self.reload() if self.active else None)
        step.connChanged.connect(self.workChanged)
        step.fetchChanged.connect(self.workChanged)

    @property
    def work(self):
        """Co se právě dělá na clusteru – i stahování, které může začít v boxu s testy; "" = nic."""
        return self._work or (self.step.fetching or {}).get("text", "")

    @property
    def frac(self):
        """Podíl hotového stahování, −1 = není známý."""
        return -1.0 if self._work or not self.step.fetching else self.step.fetching["frac"]

    # ------------------------------------------------------------ dávky a auta
    def set_active(self, on):
        """Záložka se ukázala nebo schovala; při ukázání se načte aktuální stav dávek."""
        self.active = bool(on)
        if on:
            self.reload()
            if connection() is not None:
                self.step.refresh_batches()

    @staticmethod
    def _group(b):
        cars = []
        for it, name in zip(b["items"], item_names(b)):
            run = ce.item_run(b, it["slug"])
            text, level = ce.run_text(run, 2 if b.get("study") else 1) if b.get("nodes") or run["status"] else (
                "neodesláno", "none")
            cars.append({"key": (b["id"], it["slug"]), "name": name, "text": text, "level": level,
                         "ready": run["D"] is not None or run["Q"] is not None,
                         "tip": "\n".join([it["label"], text] + run["warn"])})
        return {"id": b["id"], "batch": b, "title": batch_title(b),
                "state": batch_text(b), "cars": cars}

    def reload(self):
        """Znovu načte dávky z disku; zaškrtnutí, vybraná dávka i zobrazené auto zůstanou."""
        found = sorted(cbt.list_batches() + cbt.list_tests(), key=lambda b: b["id"], reverse=True)
        self.groups = [self._group(b) for b in found]
        cars = {c["key"]: c for g in self.groups for c in g["cars"]}
        self._cache = {k: e for k, e in self._cache.items() if k in cars}
        if not self._loaded:                          # napoprvé nejnovější dávka s výsledky
            self._loaded = True
            g = next((g for g in self.groups
                      if not cbt.kind(g["batch"]) and any(c["ready"] for c in g["cars"])), None)
            self.on = [c["key"] for c in g["cars"]] if g else []
        self.on = [k for k in dict.fromkeys(self.on) if k in cars and cars[k]["ready"]]
        if self.cur not in cars:
            ready = self.on + [k for k, c in cars.items() if c["ready"]]
            self.cur = ready[0] if ready else next(iter(cars), None)
        if self.batch() is None:
            self.sel = self.cur[0] if self.cur else None
        self._update()
        self.listChanged.emit()
        self.workChanged.emit()

    def group(self, bid):
        return next((g for g in self.groups if g["id"] == bid), None)

    def batch(self):
        """Dávka, které se týkají tlačítka pod seznamem."""
        g = self.group(self.sel)
        return g["batch"] if g else None

    def entry(self, key):
        """Výsledky auta {key, batch, title, entry, item, m, label, points, rev}; znovu se čtou, jen když se soubory
        změnily."""
        g, slug = self.group(key[0]), key[1]
        b = g["batch"]
        d = cbt.results_dir(b, slug)
        sig = tuple(os.path.getmtime(p) if os.path.isfile(p) else 0 for p in (
            os.path.join(d, "summary.json"), os.path.join(d, "state.json"),
            os.path.join(cbt.item_dir(b, slug, cbt.root_of(b)), "case.json")))
        hit = self._cache.get(key)
        if hit is None or hit["rev"] != sig:
            item = ce.load_item(b, slug)
            hit = {"key": key, "batch": b, "title": g["title"], "item": item, "m": ce.car_metrics(item), "rev": sig,
                   "entry": next(i for i in b["items"] if i["slug"] == slug), "points": None}
            hit["label"] = short_labels([hit])[0]
            self._cache[key] = hit
        return hit

    def ent(self):
        """Zobrazené auto, nebo None."""
        return self.entry(self.cur) if self.cur is not None and self.group(self.cur[0]) else None

    def _update(self, shown=False):
        """Přepočítá popisky a body zaškrtnutých aut a dá vědět, co se změnilo."""
        before = [(e["key"], e["rev"]) for e in self.ents]
        self.ents = [self.entry(k) for k in self.on]
        for e in self._cache.values():
            if e["key"] not in self.on:
                e["label"], e["points"] = short_labels([e])[0], None
        for e, lab, p in zip(self.ents, short_labels(self.ents), ce.scores([e["m"] for e in self.ents])):
            e["label"], e["points"] = lab, p
        changed = [(e["key"], e["rev"]) for e in self.ents] != before
        if changed:
            self.carsChanged.emit()
        e = self.ent()
        rev = e and (e["key"], e["rev"])
        if shown or changed or rev != self._rev:
            self._rev = rev
            self.shownChanged.emit()

    def empty_text(self):
        return ("Zaškrtni vlevo auta, která chceš porovnat." if any(c["ready"] for g in self.groups for c in g["cars"])
                else "Zatím nejsou stažené žádné výsledky.")

    # ------------------------------------------------------------ výběr
    def show(self, key):
        if key != self.cur:
            self.cur = key
            self._update(shown=True)
        if key is not None and self.sel != key[0]:
            self.sel = key[0]
            self.workChanged.emit()
        self.listChanged.emit()

    def show_batch(self, bid, slug=""):
        """Vybere dávku a ukáže její auto slug, jinak první auto s výsledky (když žádné není, první)."""
        g = self.group(bid)
        if g is not None:
            self.folded.discard(bid)
            car = next((c for c in g["cars"] if c["key"][1] == slug), None)
            self.show((car or next((c for c in g["cars"] if c["ready"]), g["cars"][0]))["key"])

    def select_batch(self, bid):
        self.sel = bid
        self.listChanged.emit()
        self.workChanged.emit()

    def set_on(self, keys):
        ready = {c["key"] for g in self.groups for c in g["cars"] if c["ready"]}
        self.on = [k for k in dict.fromkeys(keys) if k in ready]
        self._update()
        self.listChanged.emit()

    def toggle(self, key):
        self.set_on([k for k in self.on if k != key] if key in self.on else self.on + [key])

    def fold(self, bid):
        self.folded ^= {bid}
        self.listChanged.emit()

    def set_case(self, name):
        if name != self.case:
            self.case = name
            self.shownChanged.emit()

    def set_view(self, **kw):
        old, new = self.view["lines"], kw.get("lines", self.view["lines"])
        if new == "duct" != old and self.view["alpha"] > THROUGH:      # kanály jsou vidět jen skrz karoserii
            self._alpha, kw["alpha"] = self.view["alpha"], THROUGH
        elif old == "duct" != new and self._alpha and self.view["alpha"] == THROUGH:
            self._alpha, kw["alpha"] = None, self._alpha
        self.view.update(kw)
        self.viewChanged.emit()

    def pick(self, rows):
        """(řádek výsledků pro zvolenou rychlost, poznámka). Některé exporty jsou jen pro první rychlost, pak ta."""
        row = next((r for r in rows if r["name"] == self.case), None)
        if row is not None or not rows:
            return row, ""
        row = min(rows, key=lambda r: abs(r["v"] - ce.REF_SPEED))
        return row, "Uložené jen pro %g m/s." % row["v"]

    def row(self):
        """Výsledky zobrazeného auta při zvolené rychlosti, nebo None."""
        e = self.ent()
        return self.pick(e["m"]["good"])[0] if e else None

    # ------------------------------------------------------------ práce s clusterem
    def _run(self, text, work, done, everywhere=False):
        """Práce na pozadí; done(výsledek) až po úspěchu, chyba se ukáže pod seznamem a v záznamu. everywhere = zprávu
        nechat, i když se vybere jiná dávka."""
        if self.work:
            return
        bid = None if everywhere else self.sel
        self._work, self.status = text, ("", None, None)
        self.workChanged.emit()

        def tell(t):
            self._work = t
            self.workChanged.emit()

        def fin(res, err):
            self._work = ""
            if err is not None:
                self.step.say("CHYBA: %s" % err)
                self.status = (str(err), K["red"], bid)
            else:
                msg = done(res)
                if msg:
                    self.step.say(msg)
                    self.status = (msg, K["muted"], bid)
            self.step.results_changed()                       # přes batchesChanged obnoví i tuhle záložku
            self.workChanged.emit()
        self.step.run_job(work, fin, tell)

    def refresh(self):
        cl, b = connection(), self.batch()
        if cl is None or b is None:
            return

        def work(_p):
            st = cbt.refresh(cl, b)
            if "error" in st:
                raise RuntimeError("Stav dávky nejde načíst: %s" % st["error"])
        self._run("Načítám stav dávky…", work, lambda _r: "")

    def stop(self, win):
        cl, b = connection(), self.batch()
        if cl is None or b is None:
            return
        text = ("Zastavit výpočet %s?\n\nRozpočítaná auta se ukončí a další se nespustí. Hotové sítě a výsledky "
                "na clusteru zůstanou." % batch_title(b))
        if QMessageBox.question(win, "Zastavit dávku", text) != QMessageBox.Yes:
            return

        def work(_p):
            cb.stop_batch(cl, b)
            cbt.refresh(cl, b)
        self._run("Zastavuji dávku…", work, lambda _r: "Zastavení dávky %s je vyžádané, uzly se uvolní do minuty."
                  % b["id"])

    def resume(self, win):
        cl, b = connection(), self.batch()
        if cl is None or b is None:
            return
        nodes, npn = self.step.checked_nodes(), self.step.setup()["np"]
        if not nodes:
            QMessageBox.information(win, "Spustit dávku", "Nejdřív zaškrtni vlevo dole volné uzly.")
            return
        # rozdělení podle posledního známého stavu; těsně před spuštěním se určí znovu
        jobs, names = cbt.todo(b, b.get("last_status")), dict(zip([i["slug"] for i in b["items"]], item_names(b)))
        pair = self.step.pair_works()
        p = cbt.share(b, jobs, nodes, pair=pair)
        wait = ", ".join("%s (%d)" % (names[j["slug"]], j["nodes"]) for j in jobs if j["slug"] in p["wait"])
        if wait and not p["groups"]:
            QMessageBox.information(win, "Spustit dávku", "Na tolika uzlech není co spustit, výpočty se do jejich "
                                    "paměti nevejdou. Víc uzlů najednou potřebují: %s." % wait)
            return
        use = p["groups"] or [[n] for n in nodes]
        text = "Spustit %s na %s %s (%d jader na uzel)?\n\n" % (
            batch_title(b), "uzlu" if sum(map(len, use)) == 1 else "uzlech", cbt.nodes_text(use), npn)
        if wait:
            text += "Zatím nepoběží, protože potřebují víc uzlů najednou: %s.\n\n" % wait
        elif p["groups"] and not b.get("test"):
            idle = self.step.idle_text(p, jobs)
            text += idle + "\n\n" * bool(idle)
        text += ("Hotová auta zůstanou. Auta, která skončila chybou nebo zastavením, divergovala nebo jejichž uzel "
                 "přestal běžet, se spočítají znovu s aktuálními skripty (hotová síť se použije).")
        if QMessageBox.question(win, "Spustit dávku", text) != QMessageBox.Yes:
            return

        def done(res):
            started, errors, retry = res
            for e in errors:
                self.step.say("Uzel nespuštěn: %s" % e)
            self.step.refresh_nodes()
            self.step.refresh_batches(only=b)
            if not started:
                return "Výpočet se nespustil na žádném uzlu: %s" % "; ".join(errors)
            return "Dávka %s běží na uzlech %s%s." % (b["id"], cbt.nodes_text(started), (
                ", znovu se počítá %s" % ", ".join(retry)) if retry else "")
        self._run("Spouštím dávku…", lambda p: cbt.resume(cl, b, nodes, npn, p, pair=pair), done)

    def download(self):
        b = self.batch()
        if b is None or self.work:
            return
        had = {c["key"] for g in self.groups for c in g["cars"] if c["ready"]}
        self.status = ("", None, None)

        def done(res, err):
            if err is not None:
                self.status = (str(err), K["red"], b["id"])
                return
            new = [(b["id"], i["slug"]) for i in b["items"]
                   if (b["id"], i["slug"]) not in had and ce.brief(b, i["slug"])]
            if new:                                          # poprvé stažené auto rovnou ukázat a zařadit k porovnání
                self.on = self.on + ([] if b.get("study") else new)
                self.cur, self.sel = new[0], b["id"]
            self.status = (ctst.fetched_text(res), K["muted"], b["id"])
        self.step.fetch(b, done)

    def delete(self, win):
        b, cl = self.batch(), connection()
        if b is None or self.work:
            return
        box = QMessageBox(win)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Smazat dávku")
        box.setText("Smazat %s%s (%s)?" % ("" if cbt.kind(b) else "dávku ", batch_title(b),
                                           ", ".join(i["model"] for i in b["items"])))
        box.setInformativeText("Smaže se geometrie i stažené výsledky v tomto počítači. Nejde to vrátit.")
        remote = QCheckBox("Smazat i na clusteru (sítě, řešení a výsledky)")
        remote.setChecked(False)
        remote.setEnabled(cl is not None and bool(b.get("nodes")))
        box.setCheckBox(remote)
        yes = box.addButton("Smazat", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton("Zrušit", QMessageBox.RejectRole))
        box.exec()
        if box.clickedButton() is not yes:
            return
        use = cl if remote.isEnabled() and remote.isChecked() else None
        if use is None and cbt.running(b):
            QMessageBox.information(win, "Smazat dávku", "Dávka podle posledního stavu ještě počítá. Nejdřív ji "
                                    "zastav, jinak by poběžela dál bez možnosti stáhnout výsledky.")
            return

        def work(progress):
            if use is not None:
                st = cb.batch_status(use, b)
                if "error" not in st and any(cb.alive_workers(use, b, st).values()):
                    raise RuntimeError("Dávka na clusteru ještě běží – nejdřív ji zastav.")
                progress("Mažu dávku na clusteru…")
            cb.delete_batch(b, use, cbt.root_of(b))
        self._run("Mažu dávku…", work, lambda _r: "Dávka %s smazána%s." % (
            b["id"], " i na clusteru" if use is not None else ""), everywhere=True)

    def open_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        b = self.batch()
        if b:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.join(cbt.root_of(b), b["id"])))


# ====================================================================== levý sloupec
class BatchList(QWidget):
    """Dávky a pod nimi jejich auta. Zaškrtávátko = porovnat, klik na auto = ukázat; klik na dávku ji vybere pro
    tlačítka pod seznamem, šipka ji sbalí."""
    HB, HC, BOX = 42, 28, 46

    def __init__(self, res, parent=None):
        super().__init__(parent)
        self.res = res
        self._rows, self._hover = [], -1              # [(y, výška, dávka, auto | None)]
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAccessibleName("Dávky a auta")
        res.listChanged.connect(self.refresh)

    def refresh(self):
        y, self._rows = 0, []
        for g in self.res.groups:
            self._rows.append((y, self.HB, g, None))
            y += self.HB
            if g["id"] not in self.res.folded:
                for c in g["cars"]:
                    self._rows.append((y, self.HC, g, c))
                    y += self.HC
                y += 6
        self.setMinimumHeight(y + 4)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(K["panel"]))
        if not self._rows:
            p.setFont(ui_font(9))
            p.setPen(QColor(K["dim"]))
            p.drawText(QRectF(14, 6, self.width() - 28, 60), Qt.AlignLeft | Qt.TextWordWrap, "Zatím žádná dávka.")
            return
        for i, (y, h, g, c) in enumerate(self._rows):
            if c is None:
                self._paint_batch(p, y, g, i == self._hover)
            else:
                self._paint_car(p, y, h, c, i == self._hover)

    def _back(self, p, y, h, color):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(6, y + 1, self.width() - 12, h - 2), 4, 4)

    def _paint_batch(self, p, y, g, hover):
        sel, right = g["id"] == self.res.sel, self.width() - 14
        if sel or hover:
            self._back(p, y, self.HB, K["panel2"])
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(K["muted"]), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))      # šipka sbalení
        m = QPointF(17, y + 14)
        p.drawPolyline(QPolygonF([m + QPointF(-1.8, -3.6), m + QPointF(1.8, 0), m + QPointF(-1.8, 3.6)]
                                 if g["id"] in self.res.folded else
                                 [m + QPointF(-3.6, -1.8), m + QPointF(0, 1.8), m + QPointF(3.6, -1.8)]))
        x = 28
        p.setFont(ui_font(9.2, QFont.DemiBold))
        p.setPen(QColor(K["text"]))
        p.drawText(QRectF(x, y + 5, right - x, 17), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(g["title"], Qt.ElideRight, int(right - x)))
        text, level = g["state"]
        if LEVEL[level]:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(LEVEL[level]))
            p.drawEllipse(QPointF(x + 3, y + 30), 3, 3)
            x += 11
        p.setFont(mono_font(7.8))
        p.setPen(QColor(K["muted"] if LEVEL[level] else K["dim"]))
        p.drawText(QRectF(x, y + 22, right - x, 16), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(text, Qt.ElideRight, int(right - x)))

    def _paint_car(self, p, y, h, c, hover):
        cur, right = c["key"] == self.res.cur, self.width() - 14
        if cur or hover:
            self._back(p, y, h, K["sel"] if cur else K["panel2"])
        if c["ready"]:                                  # zaškrtávátko (vzhled jako QCheckBox v aplikaci)
            on = c["key"] in self.res.on
            b = QRectF(27.5, y + h / 2 - 6.5, 13, 13)
            p.setPen(QPen(QColor(K["acc"] if on else "#4A564B"), 1))
            p.setBrush(QColor(K["acc"] if on else K["bg"]))
            p.drawRoundedRect(b, 3, 3)
            if on:
                p.setPen(QPen(QColor("#06120A"), 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                m = b.center()
                p.drawPolyline(QPolygonF([m + QPointF(-3.2, 0.2), m + QPointF(-0.9, 2.6), m + QPointF(3.4, -2.6)]))
        x = self.BOX + 2
        # vlevo jméno, vpravo čísla nebo stav; dlouhý stav se zkrátí dřív než jméno
        name_font = ui_font(9.2, QFont.DemiBold if cur else QFont.Medium)
        p.setFont(name_font)
        name_w = min(p.fontMetrics().horizontalAdvance(c["name"]) + 10, 120)
        p.setFont(mono_font(7.8))
        fm, dot = p.fontMetrics(), LEVEL[c["level"]] if c["level"] != "ok" else None
        text = fm.elidedText(c["text"], Qt.ElideRight, int(max(right - x - name_w - (11 if dot else 0), 40)))
        w = fm.horizontalAdvance(text)
        p.setPen(QColor(K["muted"] if c["ready"] or dot else K["dim"]))
        p.drawText(QRectF(right - w - 1, y, w + 2, h), Qt.AlignVCenter, text)
        if dot:
            w += 11
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(dot))
            p.drawEllipse(QPointF(right - w + 3, y + h / 2), 3, 3)
        p.setFont(name_font)
        p.setPen(QColor(K["text"] if c["ready"] else K["muted"]))
        room = right - w - 8 - x
        name = p.fontMetrics().elidedText(c["name"], Qt.ElideRight, int(room))
        p.drawText(QRectF(x, y, room, h), Qt.AlignVCenter, name)

    def _at(self, pos):
        return next((i for i, (y, h, _g, _c) in enumerate(self._rows) if y <= pos.y() < y + h), -1)

    def mouseMoveEvent(self, e):
        i = self._at(e.position())
        if i != self._hover:
            self._hover = i
            if i >= 0:
                _y, _h, g, c = self._rows[i]
                self.setToolTip(c["tip"] if c else "%s\n%s" % (g["id"], count_cars(len(g["cars"]))))
            else:
                self.setToolTip("")
            self.update()
        self.setCursor(Qt.PointingHandCursor if i >= 0 else Qt.ArrowCursor)

    def leaveEvent(self, e):
        self._hover = -1
        self.update()

    def mousePressEvent(self, e):
        i = self._at(e.position())
        if i < 0:
            return
        _y, _h, g, c = self._rows[i]
        if e.button() == Qt.LeftButton:
            if c is None:
                if e.position().x() < 26:
                    self.res.fold(g["id"])
                else:
                    self.res.select_batch(g["id"])
            elif e.position().x() < self.BOX and c["ready"]:
                self.res.toggle(c["key"])
            else:
                self.res.show(c["key"])
        elif e.button() == Qt.RightButton:
            self._menu(g, c, e.globalPosition().toPoint())

    def mouseDoubleClickEvent(self, e):
        i = self._at(e.position())
        if i >= 0 and self._rows[i][3] is None and e.position().x() >= 26:
            self.res.pageRequested.emit("batch")
        else:
            self.mousePressEvent(e)

    def _menu(self, g, c, pos):
        res, m = self.res, QMenu(self)
        ready = [x["key"] for x in g["cars"] if x["ready"]]
        if c is not None and c["ready"]:
            m.addAction("Porovnávat jen toto auto", lambda: res.set_on([c["key"]]))
        if ready:
            m.addAction("Přidat k porovnání celou dávku", lambda: res.set_on(res.on + ready))
            m.addAction("Porovnávat jen tuto dávku", lambda: res.set_on(ready))
        if res.on:
            m.addAction("Zrušit zaškrtnutí", lambda: res.set_on([]))
        m.addSeparator()
        m.addAction("Podrobnosti dávky", lambda: (res.select_batch(g["id"]), res.pageRequested.emit("batch")))
        m.addAction("Otevřít složku", lambda: (res.select_batch(g["id"]), res.open_folder()))
        m.exec(pos)

    def keyPressEvent(self, e):
        keys = [c["key"] for _y, _h, _g, c in self._rows if c is not None]
        i = keys.index(self.res.cur) if self.res.cur in keys else -1
        if e.key() in (Qt.Key_Down, Qt.Key_Up) and keys:
            self.res.show(keys[min(max(i + (1 if e.key() == Qt.Key_Down else -1), 0), len(keys) - 1)])
        elif e.key() == Qt.Key_Space and i >= 0:
            self.res.toggle(keys[i])
        else:
            super().keyPressEvent(e)


class BatchBox(ListPage):
    """Horní část levého sloupce v záložce Vyhodnocení výsledků: dávky s auty a tlačítka vybrané dávky."""

    def __init__(self, res, parent=None):
        rows = BatchList(res)
        super().__init__("Dávky a auta", rows, parent)
        self.res, self.list = res, rows
        self.count.setToolTip("Auta zaškrtnutá k porovnání")
        self.all_btn.clicked.connect(self._all)
        self.foot = QWidget()
        f = QVBoxLayout(self.foot)
        f.setContentsMargins(14, 8, 14, 12)
        f.setSpacing(8)
        h = QHBoxLayout()
        h.setSpacing(6)
        self.head = QLabel()
        self.head.setStyleSheet("color: %s; font-size: 11px;" % K["muted"])
        self.ref_btn = icon_button("reset", "Načíst stav dávky z Chronosu", 28)
        self.del_btn = icon_button("trash", "Smazat dávku", 28)
        h.addWidget(self.head, 1)
        h.addWidget(self.ref_btn)
        h.addWidget(self.del_btn)
        f.addLayout(h)
        self.dl_btn = text_button("Stáhnout výsledky", primary=True)
        f.addWidget(self.dl_btn)
        h = QHBoxLayout()
        h.setSpacing(6)
        self.run_btn = text_button("Spustit / dopočítat")
        self.run_btn.setToolTip("Spočítat auta, která ještě nejsou hotová, na zaškrtnutých uzlech")
        self.stop_btn = text_button("Zastavit")
        for b in (self.run_btn, self.stop_btn):
            b.setStyleSheet("padding: 0 4px;")
        h.addWidget(self.run_btn, 3)
        h.addWidget(self.stop_btn, 2)
        f.addLayout(h)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setStyleSheet("QProgressBar { background: %s; border: none; border-radius: 2px; }"
                               "QProgressBar::chunk { background: %s; border-radius: 2px; }" % (K["line"], K["acc"]))
        f.addWidget(self.status)
        f.addWidget(self.bar)
        self.sep = hline()
        self.v.addWidget(self.sep)
        self.v.addWidget(self.foot)
        flat(self)
        self.ref_btn.clicked.connect(res.refresh)
        self.del_btn.clicked.connect(lambda: res.delete(self.window()))
        self.dl_btn.clicked.connect(res.download)
        self.run_btn.clicked.connect(lambda: res.resume(self.window()))
        self.stop_btn.clicked.connect(lambda: res.stop(self.window()))
        res.listChanged.connect(self._counts)
        res.workChanged.connect(self.refresh)
        self._counts()
        self.refresh()

    def _counts(self):
        n = sum(c["ready"] for g in self.res.groups for c in g["cars"])
        self.count.setText("%d/%d" % (len(self.res.on), n) if n else "")
        self.all_btn.setVisible(n > 0)
        self.all_btn.setText("Nic" if self.res.on else "Vše")
        self.all_btn.setToolTip("Zrušit zaškrtnutí" if self.res.on else "Porovnat všechna auta s výsledky")

    def _all(self):
        self.res.set_on([] if self.res.on else [c["key"] for g in self.res.groups for c in g["cars"]])

    def refresh(self):
        """Tlačítka, zpráva a ukazatel průběhu podle vybrané dávky, připojení a běžící práce."""
        r = self.res
        b, on, idle = r.batch(), connection() is not None, not r.work
        text, color, bid = r.status
        if r.work:
            text, color = r.work, K["muted"]
        elif bid not in (None, r.sel):
            text = ""
        if not text and b is not None and not on:
            text, color = "Stažení a spuštění potřebují připojení na Chronos.", K["dim"]
        for w in (self.sep, self.foot):
            w.setVisible(b is not None or bool(text))
        for w in (self.head, self.ref_btn, self.del_btn, self.dl_btn, self.run_btn, self.stop_btn):
            w.setVisible(b is not None)
        if b is not None:
            self.head.setText(batch_title(b) if cbt.kind(b) else "Dávka %s" % cr.short_batch(b["id"]))
            for w, ok in ((self.ref_btn, bool(b.get("nodes"))), (self.stop_btn, cbt.running(b)), (self.run_btn, True),
                          (self.dl_btn, bool(b.get("nodes")))):
                w.setEnabled(on and idle and ok)
            self.del_btn.setEnabled(idle)
            self.dl_btn.setText("Stáhnout výsledek testu" if b.get("test") else "Stáhnout výsledky")
        self.status.setText(text)
        self.status.setStyleSheet("color: %s; font-size: 11px;" % (color or K["muted"]))
        self.status.setVisible(bool(text))
        self.bar.setVisible(bool(r.work) and r.frac >= 0)
        self.bar.setValue(int(1000 * max(r.frac, 0.0)))


# ====================================================================== stránka Dávka
class ReportText(QTextBrowser):
    """Vyhodnocení v plné výšce: posouvá se celá stránka, ne text v rámečku."""

    def __init__(self):
        super().__init__()
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("QTextBrowser { background: %s; border: 1px solid %s; padding: 6px 8px; }"
                           % (K["bg"], K["line"]))

    def show_html(self, text):
        self.setHtml(text)
        self._fit()

    def _fit(self):
        """Výška podle textu zalomeného na současnou šířku; široká tabulka má v úzkém okně dole posuvník."""
        bar = self.horizontalScrollBar()
        extra = bar.sizeHint().height() if bar.maximum() else 0
        self.setFixedHeight(int(self.document().size().height()) + 16 + extra)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def wheelEvent(self, e):
        e.ignore()


class BatchPage(Page):
    """Podrobnosti vybrané dávky: nastavení, stav aut na uzlech, vyhodnocení testu nebo studie a záznam práce
    s clusterem."""
    HEAD = ["Auto", "Stav", "Uzel", "Průběh", "Doba", "Výsledek", "Zpráva"]

    def __init__(self, res):
        super().__init__(res)
        self.shown, self.html = None, ""              # zobrazená dávka a text jejího vyhodnocení
        body = panel()
        v = QVBoxLayout(body)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(body)
        self.v.addWidget(self.scroll)
        self.title = QLabel()
        self.title.setFont(ui_font(11, QFont.DemiBold))
        v.addWidget(self.title)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.info.setStyleSheet("color: %s;" % K["muted"])
        v.addWidget(self.info)
        self.table = table(self.HEAD, stretch=6)
        v.addWidget(self.table)

        self.rep = panel()
        r = QVBoxLayout(self.rep)
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(8)
        self.chart = None                             # graf konvergence; vytvoří se u první studie
        h = QHBoxLayout()
        self.rep_head = QLabel()
        self.rep_head.setFont(ui_font(9.5, QFont.DemiBold))
        self.rep_head.setWordWrap(True)
        self.rep_open = text_button("Otevřít složku")
        self.rep_open.setToolTip("Logy, summary.json, probe.json a exporty testu – podklady pro podrobný rozbor.")
        h.addWidget(self.rep_head, 1)
        h.addWidget(self.rep_open)
        r.addLayout(h)
        self.rep_text = ReportText()
        r.addWidget(self.rep_text)
        v.addWidget(self.rep)

        self.log_head = QLabel("Záznam práce")
        self.log_head.setFont(ui_font(9.5, QFont.DemiBold))
        v.addWidget(self.log_head)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFont(mono_font(8))
        self.log.setStyleSheet("QPlainTextEdit { background: %s; border: 1px solid %s; color: %s; }"
                               % (K["bg"], K["line"], K["muted"]))
        self.log.setPlainText("\n".join(res.step.log))
        self.log.moveCursor(QTextCursor.End)
        v.addWidget(self.log)
        v.addStretch(1)
        self._logged()
        self.table.cellDoubleClicked.connect(self._open_row)
        self.rep_open.clicked.connect(res.open_folder)
        res.step.logged.connect(self.log.appendPlainText)
        res.step.logged.connect(self._logged)
        res.listChanged.connect(self.invalidate)

    def _logged(self, _text=""):
        """Záznam je vysoký podle počtu řádků, nejvýš 14; prázdný není vidět."""
        self.log.setFixedHeight(min(self.log.blockCount() + 1, 14) * self.log.fontMetrics().lineSpacing() + 12)
        for x in (self.log_head, self.log):
            x.setVisible(bool(self.res.step.log))

    def draw(self):
        b = self.res.batch()
        rep = ctst.report(b) if b else None
        if ctst.old_report(rep):
            self.res.step.renew(b)
        self.table.setVisible(b is not None)
        self.rep.setVisible(bool(rep))
        if self.shown != (b and b["id"]):
            self.shown = b and b["id"]
            self.scroll.verticalScrollBar().setValue(0)
        if b is None:
            self.title.setText("Zatím žádná dávka")
            self.info.setText("Dávku odešleš v záložce Nová simulace: zaškrtni auta a uzly a stiskni Odeslat.")
            return
        self.title.setText("%s · %s" % (batch_title(b), b["items"][0]["model"]) if cbt.kind(b) else
                           "Dávka %s · %s" % (cr.short_batch(b["id"]), count_cars(len(b["items"]))))
        self.info.setText(self._info_text(b))
        self._fill(b)
        fit_rows(self.table)
        if rep:
            self.rep_head.setText('Výsledek %s%s: <span style="color:%s">%s</span>%s' % (
                "studie" if b.get("study") else "testu", " z minulého běhu" if ctst.outdated(b, rep) else "",
                LEVEL.get(VERDICT.get(rep["verdict"])) or K["text"], rep["verdict"],
                html.escape(" – " + rep["short"]) if rep["short"] else ""))
            text = self._report_html(rep)
            if text != self.html:                     # jinak by obnovení stavu zrušilo označený text
                self.html = text
                self.rep_text.show_html(text)
        data = (rep or {}).get("chart")
        if data and self.chart is None:
            self.rep.layout().insertWidget(1, self.new_plot())
            self.chart = ConvergenceChart(self.plot)
        if self.chart is not None:
            self.plot.setVisible(bool(data))
            if data:
                self.chart.draw(data)

    @staticmethod
    def _info_text(b):
        s = cc.merged_setup(b.get("setup"))
        line = "%s m/s · %s · %s · mezera pod koly %s mm · vzduch %s °C, %s hPa" % (
            ", ".join("%g" % v for v in s["speeds"]), cc.TURB_MODELS.get(s["turb"], s["turb"]),
            "%s sítě" % ("čtyři" if len(b["items"]) > 3 else "tři") if b.get("study") else "%s síť" % mesh_short(b),
            ce.num(s["gap"], 0), ce.num(s["air_T"], 0), ce.num(s["p_atm"], 0))
        if b.get("nodes"):
            line += " · uzly %s" % cbt.used_nodes(b)
        out = [line]
        if b.get("last_status_time"):
            st = b.get("last_status") or {}
            alive = [n for n, a in (st.get("alive") or {}).items() if a]
            out.append("Stav načtený %s" % date_text(b["last_status_time"]) + (
                " · běží na %s" % ", ".join(alive) if alive else "") + (
                " · dávka je zastavená" if st.get("stop") else ""))
            out += [t for t in [ce.left_over(b)] if t]
        for k in b.get("skipped") or []:
            out.append("Vynecháno: %s – %s" % (k["label"], k["error"]))
        return "\n".join(out)

    def _fill(self, b):
        t = self.table
        t.horizontalHeaderItem(0).setText("Síť" if b.get("study") else "Auto")
        t.setRowCount(len(b["items"]))
        for r, (it, name) in enumerate(zip(b["items"], item_names(b))):
            run = ce.item_run(b, it["slug"])
            st = run["state"]
            label, level = stage_text(st) if b.get("nodes") else ("neodesláno", "none")
            prog = ""
            if st["stage"] == "solving":
                prog = " · ".join(x for x in (st["phase"], "iterace %s" % st["iter"] if st["iter"] else "") if x)
            res = "nestaženo"
            if run["status"]:
                vals = [ce.num(run["D"], 2 if b.get("study") else 1) + " N"] if run["D"] is not None else []
                vals += [ce.num(run["Q"]) + " W"] if run["Q"] is not None else []
                res = " · ".join(vals) or "bez výsledku"
            cells = [QTableWidgetItem(x) for x in (name, label, " + ".join(st["nodes"]), prog, dur_text(st), res,
                                                   st["message"])]
            cells[0].setToolTip(it["label"])
            cells[6].setToolTip(st["message"])
            colored(cells[1], level)
            if run["warn"]:
                colored(cells[5], "warn").setToolTip("\n".join(run["warn"]))
            for c, cell in enumerate(cells):
                t.setItem(r, c, cell)

    @staticmethod
    def _report_html(rep):
        """Vyhodnocení: nejdřív potíže, potom tabulky, nakonec zbytek. Závěr je už v nadpisu nad ním."""
        color = {"OK": K["acc"], "POZOR": K["amber"], "CHYBA": K["red"]}
        cell = '<td align="%s" style="color:%s; padding:2px 14px 2px 0;">%s</td>'

        def block(rows):
            return '<table cellspacing="0">%s</table>' % "".join("<tr>%s</tr>" % r for r in rows) if rows else ""

        def lines(bad):
            return block([cell % ("left", color.get(lv, K["dim"]), lv) + cell % ("left", K["text"], html.escape(t))
                          for lv, t in rep["lines"] if (lv in ("CHYBA", "POZOR")) is bad and t != rep["short"]])

        def grid(t):
            side = ["right" if i and all(re.fullmatch(r"[±+−]?[\d,]+( %| h)?|–?", r[i]) for r in t["rows"]) else "left"
                    for i in range(len(t["head"]))]
            rows = ["".join(cell % (s, K["dim"], html.escape(x)) for s, x in zip(side, t["head"]))]
            for r, lv in zip(t["rows"], t["levels"]):
                rows.append("".join(cell % (s, K["text"], html.escape(x)) for s, x in zip(side, r)) + cell % (
                    "left", color.get(lv, K["dim"]), ctst.MARK.get(lv, "")))
            return '<p style="color:%s; margin:0 0 4px 0;"><b>%s</b></p>%s' % (
                K["muted"], html.escape(t["title"]), block(rows))
        return "<br>".join(x for x in [lines(True)] + [grid(t) for t in rep["tables"]] + [lines(False)] if x)

    def _open_row(self, r, _c):
        b = self.res.batch()
        if b and r < len(b["items"]):
            self.res.show((b["id"], b["items"][r]["slug"]))
            self.res.pageRequested.emit("3d")


class Pages(QStackedWidget):
    """Stránky, které se v záložce Vyhodnocení výsledků ukazují místo 3D okna; vytvoří se při prvním otevření."""
    MAKE = {"compare": ComparePage, "history": HistoryPage, "slice": SlicePage, "ducts": DuctPage, "batch": BatchPage}

    def __init__(self, res, parent=None):
        super().__init__(parent)
        self.res, self.pages = res, {}

    def show_page(self, key):
        if key not in self.pages:
            self.pages[key] = self.MAKE[key](self.res)
            self.addWidget(self.pages[key])
        self.setCurrentWidget(self.pages[key])


# ====================================================================== pravý panel
class CutRow(Field):
    """Řez jednou rovinou: zaškrtnutím se ukáže, pole a posuvník ho posunou."""

    def __init__(self, label, tip):
        super().__init__("", "mm", -500, 700, 5, 0, slider=True)
        self.on = QCheckBox(label)
        self.on.setToolTip(tip)
        self.row = self.lab.parentWidget()
        self.row.layout().replaceWidget(self.lab, self.on)
        self.lab.hide()

    def set_on(self, on):
        self.on.setChecked(on)
        self.row.setFixedHeight(38 if on else 28)
        for w in (self.spin, self.unit, self.slider):
            w.setVisible(on)

    def place(self, lo, hi, pos, at):
        """Rozsah a poloha [mm]; at = jediné možné polohy, nebo None."""
        step = 5.0
        if at:
            lo, hi = at[0], at[-1]
            step = (hi - lo) / max(len(at) - 1, 1)
        self.spin.setRange(lo, hi)
        self.spin.setSingleStep(step)
        self.slider.setRange(int(lo * 100), int(hi * 100))
        self.slider.setSingleStep(int(step * 100))
        self.slider.setPageStep(int(step * 100))
        self.set_active(hi > lo)
        if abs(self.spin.value() - pos) > 0.6:           # rozepsané číslo nepřepsat
            self.set_value(pos)


class ResultPanel(PanelPage):
    """Pravý panel: čísla zobrazeného auta při zvolené rychlosti a pod nimi, co se kreslí ve 3D."""

    def __init__(self, res):
        super().__init__("Výsledky", scroll=True)
        self.res, self._load, self._flow, self._page = res, False, {}, "3d"
        v = self.v
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        self.speed = {}
        for sp in cc.SPEEDS:
            b = QPushButton("%g" % sp)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedWidth(44)
            b.setStyleSheet("QPushButton { padding: 0; min-height: 24px; font-family: %s; }" % MONO)
            b.clicked.connect(lambda _=False, s=sp: self._speed(s))
            self.speed[cbt.case_name(sp)] = b
            h.addWidget(b)
        u = QLabel("m/s")
        u.setStyleSheet("color: %s; font-size: 11px;" % K["dim"])
        u.setFixedWidth(24)
        h.addSpacing(4)
        h.addWidget(u)
        self.speed_row = _Row("Rychlost", w, "Platí pro 3D i pro řezy a kanály.")
        v.addWidget(self.speed_row)

        self.nums = QWidget()
        self.grid = QGridLayout(self.nums)
        self.grid.setContentsMargins(14, 2, 14, 6)
        self.grid.setVerticalSpacing(6)
        self.grid.setColumnStretch(0, 1)
        self.cells = {}
        for key, label, tip in (
                ("D", "Odpor", "± je nejistota průměru z kolísání výpočtu, chyba sítě v ní není."),
                ("cd", "Součinitel odporu", "Vztažený k čelní ploše auta"),
                ("Q", "Chladicí výkon", "Výkon topení, který udrží blok na zadané teplotě, i se šroubem jako žebrem."),
                ("mdot", "Průtok heatboxem", ""),
                ("Lf", "Vztlak přední nápravy", "Kladný zvedá, záporný je přítlak."),
                ("Lr", "Vztlak zadní nápravy", "Kladný zvedá, záporný je přítlak."),
                ("ratio", "Poměr přední / zadní", ""), (None, "", ""),
                ("sum", "Odpor při 25 + 35 + 45", "Tak měří odpor pravidla."),
                ("var", "Rozptyl poměru vztlaků", "Stabilita podle pravidel; z CFD jen orientační."),
                ("pts", "Body za odpor a chlazení", "Vůči nejlepšímu ze zaškrtnutých aut, nejvýš 100.")):
            r = self.grid.rowCount()
            if key is None:
                self.grid.addWidget(hline(), r, 0, 1, 2)
                continue
            a, b = QLabel(label), QLabel()
            a.setStyleSheet("color: %s;" % K["muted"])
            b.setStyleSheet("color: %s; font-family: %s;" % (K["text"], MONO))
            b.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            for x in (a, b):
                x.setToolTip(tip)
            self.grid.addWidget(a, r, 0)
            self.grid.addWidget(b, r, 1)
            self.cells[key] = (a, b)
        v.addWidget(self.nums)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.RichText)
        self.note.setStyleSheet("color: %s; font-size: 11px; padding: 4px 14px 8px 14px;" % K["muted"])
        self.note.setIndent(0)
        v.addWidget(self.note)

        # --- co je vidět ve 3D
        self.box = QWidget()
        b = QVBoxLayout(self.box)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(0)
        b.addWidget(hline())
        b.addWidget(sub_header("Povrch auta"))
        self.surf = _combo(SURFACES)
        b.addWidget(_Row("Barva", self.surf))
        self.sep_box = QWidget()                         # odtržení proudu: vysvětlení barev a kde se trhá
        c = QVBoxLayout(self.sep_box)
        c.setContentsMargins(14, 2, 14, 6)
        c.setSpacing(6)
        t = QLabel(SEP_TEXT)
        t.setWordWrap(True)
        t.setStyleSheet("color: %s; font-size: 11px;" % K["muted"])
        c.addWidget(t)
        self.sep_table = QLabel()
        self.sep_table.setTextFormat(Qt.RichText)
        self.sep_table.setToolTip("Začátek největší odtržené plochy (nejmíň 1 cm²) při každé rychlosti. Pro stabilitu "
                                  "je nejlepší, když se s rychlostí neposouvá.")
        c.addWidget(self.sep_table)
        self.back = QCheckBox("Zpětný proud v prostoru")
        self.back.setToolTip("Vzduch kolem auta, který teče zpátky k předku: za odtržením, za koly a v úplavu.")
        c.addWidget(self.back)
        b.addWidget(self.sep_box)
        self.alpha = Field("Neprůhlednost", "%", 5, 100, 5, 0, slider=True)
        b.addWidget(self.alpha)
        b.addWidget(sub_header("Řezy"))
        self.cuts = {}
        for a, label, tip in CUTS:
            r = self.cuts[a] = CutRow(label, tip)
            r.on.toggled.connect(lambda on, x=a: self._cut(x, on))
            r.edited.connect(lambda val, x=a: self._pos(dict(self.res.view["pos"], **{x: val})))
            b.addWidget(r)
        self.cut_box = QWidget()
        c = QVBoxLayout(self.cut_box)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(0)
        self.field = _combo([(f, SHORT.get(f, n)) for f, n, _u in FIELDS] + [("", "Jen síť")])
        c.addWidget(_Row("Zobrazit", self.field))
        self.mesh = QCheckBox("Síť výpočtu")
        self.mesh.setToolTip("Buňky sítě v rovině řezu. Výpočet je ukládá po %g mm, mezi těmito polohami řez "
                             "přeskakuje. Bez sítě jde řez posunout kamkoli." % cbt.CUT_STEP)
        m = QWidget()
        mh = QHBoxLayout(m)
        mh.setContentsMargins(14, 4, 14, 6)
        mh.addWidget(self.mesh)
        mh.addStretch(1)
        self.home = text_button("Výchozí polohy")
        mh.addWidget(self.home)
        c.addWidget(m)
        b.addWidget(self.cut_box)
        b.addWidget(sub_header("Proudnice"))
        self.lines = _combo(LINES)
        b.addWidget(_Row("Kde", self.lines))
        self.line_box = QWidget()
        c = QVBoxLayout(self.line_box)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(0)
        self.color = _combo(LINE_COLORS)
        c.addWidget(_Row("Barva", self.color))
        self.num = Field("Počet", "", 10, 300, 10, 0, slider=True)
        c.addWidget(self.num)
        self.reach = Field("Kreslit do", "%", 1, 100, 5, 0, slider=True)
        self.reach.setToolTip("Kam až se proudnice nakreslí: 0 % = začátek před autem, 100 % = konec za autem.")
        c.addWidget(self.reach)
        b.addWidget(self.line_box)
        self.scene_note = QLabel()
        self.scene_note.setWordWrap(True)
        self.scene_note.setStyleSheet("color: %s; font-size: 11px; padding: 6px 14px 10px 14px;" % K["dim"])
        self.scene_note.setIndent(0)
        b.addWidget(self.scene_note)
        v.addWidget(self.box)
        v.addStretch(1)
        flat(v.parentWidget())

        for w, key in ((self.surf, "surf"), (self.field, "field"), (self.lines, "lines"), (self.color, "color")):
            w.currentIndexChanged.connect(lambda _i, x=w, k=key: self._set(k, x.currentData()))
        for w, key in ((self.alpha, "alpha"), (self.num, "n"), (self.reach, "reach")):
            w.edited.connect(lambda val, k=key: self._set(k, float(val)))
        self.home.clicked.connect(lambda: self._pos({}))
        self.mesh.toggled.connect(lambda on: self._set("mesh", bool(on)))
        self.back.toggled.connect(lambda on: self._set("back", bool(on)))
        res.shownChanged.connect(self.refresh)
        res.listChanged.connect(self.refresh)
        res.viewChanged.connect(self._show_view)
        self.refresh()

    def set_page(self, key):
        """Volby 3D zobrazení jsou vidět jen u 3D a jen když je co kreslit."""
        self._page = key
        self.box.setVisible(key == "3d" and self.res.row() is not None)

    # ------------------------------------------------------------ ovládání
    def _speed(self, sp):
        self.res.set_case(cbt.case_name(sp))
        self.refresh()

    def _set(self, key, val):
        if not self._load:
            self.res.set_view(**{key: val})

    def _pos(self, pos):
        self._set("pos", pos)

    def _cut(self, axis, on):
        self._set("cuts", tuple(a for a, r in self.cuts.items() if (on if a == axis else r.on.isChecked())))

    # ------------------------------------------------------------ zobrazení
    def _mdot(self, e, row):
        """Průtok heatboxem [kg/s]; integrace přes otvory chvíli trvá, proto se pamatuje."""
        key = (e["key"], e["rev"], row["name"])
        if key not in self._flow:
            self._flow[key] = (ce.flow_summary(e["item"], row["name"]) or {}).get("mdot")
        return self._flow[key]

    def refresh(self):
        res = self.res
        e, row = res.ent(), res.row()
        self.title.setText(short_labels([e])[0] if e else "Výsledky")
        self.right.setText(cr.short_batch(e["batch"]["id"]) if e else "")
        names = {r["name"] for r in e["m"]["good"]} if e else set()
        for name, b in self.speed.items():
            b.setEnabled(name in names)
            b.setChecked(row is not None and row["name"] == name)
        self.speed_row.setVisible(bool(names))
        self.nums.setVisible(row is not None)
        text = []
        if e is None:
            text.append("Zatím není co vyhodnotit. Simulaci pošleš na Chronos v záložce Nová simulace. Až se spočítá, "
                        "stáhneš ji tady vlevo a výsledky se ukážou přímo na autě.")
        elif row is None:
            c = next((c for g in res.groups for c in g["cars"] if c["key"] == e["key"]), None)
            text.append("Výsledky auta zatím nejsou stažené (%s)." % c["text"] if c else "Výsledky auta zatím nejsou.")
        else:
            self._fill(e, row)
        if e:
            text += ['<span style="color:%s">%s.</span>' % (K["amber"], html.escape(t[0].upper() + t[1:]))
                     for t in e["m"]["warn"]]
        self.note.setText("<br>".join(text))
        self.note.setVisible(bool(text))
        self.set_page(self._page)
        self._show_view()

    def _fill(self, e, row):
        m, h = e["m"], row["heat"]
        mdot = self._mdot(e, row) if h else None
        pts = (e["points"] or {}).get("sum") if len(self.res.ents) > 1 else None
        err = row["err"].get
        for key, val in (
                ("D", "%s N" % ce.with_error(row["D"], err("D"), 2)), ("cd", row["cd"] and ce.num(row["cd"], 3)),
                ("Q", h and "%s W" % ce.with_error(h["Q"], err("Q"), 1)),
                ("mdot", mdot and "%s g/s" % ce.num(1000 * mdot, 1)),
                ("Lf", "%s N" % ce.with_error(row["Lf"], err("Lf"), 2)),
                ("Lr", "%s N" % ce.with_error(row["Lr"], err("Lr"), 2)),
                ("ratio", None if row["ratio"] is None else "%s %%" % ce.num(row["ratio"], 0)),
                ("sum", None if m["D_sum"] is None else "%s N" % ce.with_error(m["D_sum"], m["D_err"], 2)),
                ("var", "%s %%²" % ce.num(m["stab"]["variance"], 1) if m["stab"] and m["complete"] else None),
                ("pts", None if pts is None else ce.num(pts, 1))):
            for x in self.cells[key]:
                x.setVisible(bool(val))
            self.cells[key][1].setText(val or "")

    def _show_view(self):
        """Prvky podle res.view; rozsah posuvníků polohy podle oblasti s uloženým proudem nebo sítí."""
        e, w = self.res.ent(), self.res.view
        self._load = True
        for c, key in ((self.surf, "surf"), (self.field, "field"), (self.lines, "lines"), (self.color, "color")):
            i = c.findData(w[key])
            if i >= 0 and i != c.currentIndex():
                c.setCurrentIndex(i)
        self.alpha.set_value(w["alpha"])
        self.num.set_value(w["n"])
        self.reach.set_value(w["reach"])
        self.mesh.setChecked(w["mesh"] or not w["field"])
        self.mesh.setEnabled(bool(w["field"]))
        self.back.setChecked(w["back"])
        self.sep_box.setVisible(w["surf"] == "sep")
        self.cut_box.setVisible(bool(w["cuts"]))
        self.line_box.setVisible(bool(w["lines"]))
        moved = False
        for a, r in self.cuts.items():
            r.set_on(a in w["cuts"])
            if a in w["cuts"] and e and e["item"]["info"]:
                lo, hi, home = slice_range(e["item"]["info"], a)
                pos, at = cut_place(e["item"], w, a)
                r.place(lo, hi, pos, at)
                moved = moved or abs(pos - home) > 0.05
        self.home.setEnabled(moved)
        self._load = False

    def set_separation(self, where):
        """Kde se proud odtrhává při jednotlivých rychlostech ({m/s: car_sep "where"}, None = zatím se neví)."""
        self.sep_table.setVisible(bool(where))
        if not where:
            return
        cases, now = sorted(where), (self.res.row() or {}).get("v")

        def cell(text, color, right=True):
            return '<td style="color:%s; padding: 1px 0 1px %dpx" align="%s">%s</td>' % (
                color, 14 if right else 0, "right" if right else "left", text)
        rows = [cell("Trhá se před koncem auta", K["dim"], False) + "".join(
            cell("%g" % c, K["text"] if c == now else K["dim"]) for c in cases)
            + cell("m/s", K["dim"])]
        for key, label in cs.PLACES:
            got = [where[c][key] for c in cases]
            if key == "hood" and not any(got):               # na kapotě se proud trhá zřídka
                continue
            rows.append(cell(label, K["muted"], False) + "".join(
                cell("drží", cs.COLORS[2]) if g is None else cell("%.0f" % g[0], cs.COLORS[0]) for g in got)
                + cell("mm" if any(got) else "", K["dim"]))
        self.sep_table.setText('<table style="font-size:11px" cellspacing="0">%s</table>' % "".join(
            "<tr>%s</tr>" % r for r in rows))

    def set_scene_note(self, text):
        self.scene_note.setText(text)
        self.scene_note.setVisible(bool(text))
