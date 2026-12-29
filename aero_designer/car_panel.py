"""Krok CFD (celé auto v tunelu), záložka Nová simulace: vlevo výběr aut z otevřeného projektu a připojení na
Chronos, vpravo nastavení.

CarStep drží společný stav kroku – auta, vybrané auto (ukazuje se ve 3D), uzly, běžící přípravu a stahování – a dělá
práci ve vláknech. Panely CarList, ChronosPanel a CarSetupPanel ho jen zobrazují. Levý sloupec (CarLeft) má nahoře
seznam podle záložky, u Nové simulace pod ním box s testy (car_testbox) a dole společný Chronos. Záložka Vyhodnocení
výsledků je v car_results.

Připojení je společné s oknem CFD chlazení (cfd_send.CONN). Server, jméno a výběr uzlů se ukládají jen v tomto
počítači (local_settings), heslo jen ve správci hesel Windows; do projektu jde jen nastavení výpočtu a zaškrtnutá auta.
"""
import threading
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

from . import car_batch as cbt
from . import car_cfd as cc
from . import car_eval as ce
from . import car_test
from . import cfd_batch as cb
from . import cfd_send
from . import cluster as clmod
from . import local_settings as ls
from .cut import Cancelled
from .theme import K, MONO
from .widgets import (Field, PanelPage, guard_wheel, hline, icon_button, mono_font, sub_header, text_button,
                      ui_font)

LEVEL_COLOR = {"ok": K["acc"], "run": K["chan"], "warn": K["amber"], "fail": K["red"], "none": None}
FIRST_REFRESH_MS = 12000         # po odeslání: tou dobou už si uzly výpočty rozebraly
REFRESH_MS = 60000


def plural(n, one, few, many):
    return "%d %s" % (n, one if n == 1 else few if 2 <= n <= 4 else many)


def cost_text(e):
    """Nároky jednoho auta z cbt.estimate: 4–8 h, 3,2 mil. buněk, 25 GB paměti."""
    many = e["nodes"] > 1
    return "%s%s, %s mil. buněk, %d GB paměti%s" % (
        ce.hours_text((e["hours_min"], e["hours"])), " na %d uzlech" % e["nodes"] if many else "", ce.num(e["cells"]),
        round(e["ram_gb"]), " na každém" if many else "")


def flat(root):
    """Obalové widgety panelu dostanou jeho barvu (styl aplikace jim jinak dá barvu okna a v panelu jsou pruhy)."""
    for w in root.findChildren(QWidget):
        if type(w) is QWidget and not w.objectName():
            w.setObjectName("Panel")


# ====================================================================== stav kroku
class CarStep(QObject):
    carsChanged = Signal()        # seznam aut, zaškrtnutí nebo stavy výpočtů
    shownChanged = Signal()       # vybrané auto (ukázat ve 3D)
    setupChanged = Signal()       # nastavení výpočtu
    connChanged = Signal()        # připojení, stav a výběr uzlů
    busyChanged = Signal()        # příprava, kontrola nebo odesílání
    batchesChanged = Signal()     # nová dávka nebo nový stav dávek
    fetchChanged = Signal()       # stahování výsledků a jeho průběh
    logged = Signal(str)

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.active = False           # krok CFD je zobrazený
        self.key = None               # klíč vybraného auta
        self.nodes = []               # stav uzlů z clusteru
        self.swap_msg = ""            # místo kterých zaškrtnutých uzlů se při načtení stavu vybraly jiné
        self.nodes_msg = ""
        self.connecting = False
        self.conn_error = ""
        self.busy = None              # {"kind": "check" | "send" | "test" | "study", "text", "cancel": Event | None,
        #                                "id" (dávka, která se nahrává)}
        self.fetching = None          # stahování {"id" dávky, "text", "frac" (−1 = podíl ještě není známý)}
        self.fetch_error = None       # (id dávky, zpráva) posledního nepovedeného stahování
        self._renewed = set()         # testy a studie, u kterých se od spuštění obnovovalo vyhodnocení
        self.sending = []             # sítě studie, která se právě připravuje
        self.checks = {}              # výsledky kontroly geometrie {otisk: {...}}
        self.log = []
        self.closing = False
        self._cars, self._stale, self._design = [], True, None
        self._jobs, self._refreshing = [], False
        self._timer = QTimer(self, singleShot=True, interval=0, timeout=self._announce)
        for sig in (ctrl.modelsChanged, ctrl.historyChanged, ctrl.designChanged, ctrl.platformChanged):
            sig.connect(self._project_changed)
        self._poll = QTimer(self, interval=REFRESH_MS, timeout=self._auto_refresh)
        self._poll.start()

    # ------------------------------------------------------------ vlákna a log
    def say(self, text):
        self.log.append("[%s] %s" % (time.strftime("%H:%M:%S"), text))
        del self.log[:-2000]
        self.logged.emit(self.log[-1])

    def run_job(self, fn, done, progress=None):
        j = cfd_send.Job(fn, self)
        self._jobs.append(j)

        def fin(res, err):
            if j in self._jobs:
                self._jobs.remove(j)
            j.deleteLater()
            if not self.closing:
                done(res, err)
        j.done.connect(fin)
        j.progress.connect(progress or self.say)
        return j.start()

    def _set_busy(self, kind=None, text="", cancel=None, bid=None):
        self.busy = {"kind": kind, "text": text, "cancel": cancel, "id": bid} if kind else None
        self.busyChanged.emit()

    def _busy_text(self, text):
        if self.busy is not None:
            self.busy["text"] = text
            self.busyChanged.emit()

    def cancel(self):
        if self.busy is not None and self.busy["cancel"] is not None:
            self.busy["cancel"].set()
            self._busy_text("Ruším…")

    # ------------------------------------------------------------ auta z projektu
    def set_active(self, on):
        self.active = bool(on)
        if on:
            self.key = None                      # vstup do kroku ukáže auto, na kterém se právě pracuje
            self._project_changed()

    def _project_changed(self):
        self._stale = True
        if self.active:
            self._timer.start()

    def _announce(self):
        self.cars                                # přestaví seznam, když je zastaralý
        self.carsChanged.emit()

    @property
    def cars(self):
        if self._stale and self.active and self.ctrl.platform is not None:
            self._stale = False
            cars = cbt.candidates(self.ctrl)
            for c in cars:
                d = cbt.design_of(self.ctrl, c)
                c["hash"], c["body"], c["extras"] = cc.design_hash(d), d.body_key(), cbt.extras(d)
                root = self.ctrl.models[c["mi"]]["nodes"][c["nid"]]["parent"] is None
                c["sub"] = " · ".join(([] if root else [c["title"]]) + (["rozpracováno"] if c["draft"] else []))
            self._cars = cars
            self._update_states()
            cur = self.car(self.key)
            if cur is None or cur["mi"] != self.ctrl.active:       # jiný model v horní liště, smazaný krok …
                self.key = next((c["key"] for c in cars if self._is_current(c)), cars[0]["key"] if cars else None)
        return self._cars

    def _is_current(self, c):
        return c["mi"] == self.ctrl.active and c["nid"] == str(self.ctrl.model["current"])

    def _update_states(self):
        """Stav posledního výpočtu každého auta: nejnovější výpočet stejného návrhu, jinak upozornění na změnu."""
        index = ce.run_index()
        for c in self._cars:
            runs = index.get(c["key"]) or []
            same = [r for r in runs if r["hash"] == c["hash"]]
            if same:
                text, level = ce.run_text(same[0])
                tip = ["%s, síť %s: %s" % (r["batch"], cbt.mesh_preset(r["mesh"])["label"].lower(),
                                           ce.run_text(r)[0]) for r in same[:4]]
                tip += same[0]["warn"]
            elif runs:
                text, level, tip = "změněno od výpočtu", "none", ["Poslední výpočet: %s" % ce.run_text(runs[0])[0]]
            else:
                text, level, tip = "zatím nepočítáno", "none", []
            c["state"] = (text, level, tip)

    def car(self, key=None):
        key = key if key is not None else self.key
        return next((c for c in self.cars if c["key"] == key), None)

    def design(self):
        """Návrh vybraného auta; u aktuálního kroku modelu přímo stav z projektu vč. rozpracovaných změn."""
        c = self.car()
        if c is None or self._is_current(c):
            return self.ctrl.design()
        sig = (c["key"], c["hash"])
        if self._design is None or self._design[0] != sig:
            self._design = (sig, cbt.design_of(self.ctrl, c))
        return self._design[1]

    def select(self, key):
        c = self.car(key)
        if c is None or key == self.key:
            return
        self.key = key
        if c["mi"] != self.ctrl.active:
            self.ctrl.set_active(c["mi"])        # v horní liště je pak stejný model; historie se nemění
        self.shownChanged.emit()
        self.carsChanged.emit()

    def checked(self):
        keys = set(self.ctrl.car_cfd.get("checked") or [])
        return [c for c in self.cars if c["key"] in keys]

    def set_checked(self, keys):
        """Zaškrtnutá auta (v pořadí seznamu)."""
        keys = set(keys)
        self.ctrl.car_cfd["checked"] = [c["key"] for c in self.cars if c["key"] in keys]
        self.ctrl._set_dirty(True)
        self.carsChanged.emit()

    def toggle(self, key):
        keys = {c["key"] for c in self.checked()}
        self.set_checked(keys ^ {key})

    # ------------------------------------------------------------ nastavení
    def setup(self):
        return cc.merged_setup(self.ctrl.car_cfd)

    def set_value(self, key, val):
        if self.setup().get(key) == val and key in self.ctrl.car_cfd:
            return
        self.ctrl.car_cfd[key] = val
        self.ctrl._set_dirty(True)
        self.setupChanged.emit()

    # ------------------------------------------------------------ připojení a uzly
    def account(self):
        """(server, uživatel, pamatovat heslo), společné s oknem CFD chlazení."""
        return cfd_send.account(self.ctrl)

    def connect_to(self, host, user, pw, remember):
        host, user = host.strip(), user.strip()
        if not host or not user:
            self.conn_error = "Vyplň server a uživatele."
            self.connChanged.emit()
            return
        typed = bool(pw)
        pw = pw or clmod.load_password(host, user)
        if not pw:
            self.conn_error = "Zadej heslo, pro tento účet uložené není."
            self.connChanged.emit()
            return
        cfd_send.keep_account(host, user, remember)
        self.connecting, self.conn_error = True, ""
        self.connChanged.emit()

        def done(c, err):
            self.connecting = False
            if err is not None:
                self.conn_error = str(err)
                self.say("Připojení selhalo: %s" % err)
            else:
                cfd_send.CONN["cluster"] = c
                self.say("Připojeno na Chronos.")
                self.refresh_nodes()
                self.refresh_batches()
            self.connChanged.emit()
        self.run_job(cfd_send.login(host, user, pw, remember and typed), done)

    def disconnect_from(self):
        cfd_send.logout()
        self.nodes = []
        self.say("Odpojeno.")
        self.connChanged.emit()

    def refresh_nodes(self):
        c = cfd_send.connection()
        if c is None:
            return
        self.nodes_msg = "Zjišťuji stav uzlů…"
        self.connChanged.emit()

        def done(res, err):
            self.nodes_msg = self.swap_msg = ""
            if err is not None:
                self.nodes_msg = "Stav uzlů nejde načíst."
                self.say("Stav uzlů nejde načíst: %s" % err)
            else:
                self.nodes = res
                want, swap = cb.swap_checked(res, self.wanted_nodes(), c.user, cbt.SMALL_NODES)
                if swap:
                    ls.put("cluster/nodes_auta", ",".join(sorted(want)))
                    self.swap_msg = cb.swap_text(swap)
                    self.say(self.swap_msg)
            self.connChanged.emit()
        self.run_job(lambda p: cb.node_status(c), done)

    def wanted_nodes(self):
        return [n for n in ls.get("cluster/nodes_auta").split(",") if n]

    def checked_nodes(self):
        """Zaškrtnuté uzly, které jsou podle posledního stavu volné."""
        want = set(self.wanted_nodes())
        return [n["node"] for n in self.nodes if n["node"] in want and n["state"] == "free"]

    def toggle_node(self, node, on):
        want = [n for n in self.wanted_nodes() if n != node] + ([node] if on else [])
        ls.put("cluster/nodes_auta", ",".join(sorted(want)))
        self.swap_msg = ""
        self.connChanged.emit()

    # ------------------------------------------------------------ stav dávek
    def _auto_refresh(self):
        if cfd_send.connection() is not None:
            self.refresh_batches()

    def refresh_batches(self, only=None, quiet=True):
        """Stav běžících dávek (i testů) z clusteru; only = jen tato dávka, i když podle posledního stavu neběží."""
        cl = cfd_send.connection()
        if cl is None or self._refreshing:
            return
        batches = [only] if only else [b for b in cbt.list_batches() + cbt.list_tests() if cbt.running(b)]
        if not batches:
            return
        self._refreshing = True

        def work(progress):
            errs = []
            for b in batches:
                st = cbt.refresh(cl, b)
                if "error" in st:
                    errs.append("%s: %s" % (b["id"], st["error"]))
            return errs

        def done(errs, err):
            self._refreshing = False
            for e in ([str(err)] if err is not None else errs):
                if not quiet or err is not None:
                    self.say("Stav dávky nejde načíst: %s" % e)
            self.results_changed()
        self.run_job(work, done)

    def results_changed(self):
        """Nový stav nebo stažené výsledky: přepsat stavy v seznamu aut a dát vědět záložce s výsledky."""
        if self.active and not self._stale:
            self._update_states()
            self.carsChanged.emit()
        self.batchesChanged.emit()

    def fetch(self, b, done=None):
        """Stáhne výsledky dávky nebo testu, test a studii rovnou vyhodnotí. Najednou běží jen jedno stahování.
        done(výsledek car_test.fetch, chyba) se zavolá, než se obnoví panely."""
        cl = cfd_send.connection()
        if cl is None or self.fetching is not None:
            return
        now = {"id": b["id"], "text": "Stahuji výsledky…", "frac": -1.0}
        self.fetching, self.fetch_error = now, None
        self.fetchChanged.emit()

        def work(progress):
            def say(text, f):
                if f is not None:
                    now["frac"] = f
                progress(text)
            return car_test.fetch(cl, b, say)

        def tell(text):
            now["text"] = text
            self.fetchChanged.emit()

        def fin(res, err):
            self.fetching = None
            if err is not None:
                self.fetch_error = (b["id"], str(err))
            self.say("CHYBA: %s" % err if err is not None else car_test.fetched_text(res))
            if done is not None:
                done(res, err)
            self.fetchChanged.emit()
            self.results_changed()
        self.run_job(work, fin, tell)

    def renew(self, b):
        """Vyhodnocení testu nebo studie, které napsala starší verze aplikace, obnoví ze stažených podkladů (asi 10 s,
        za jedno spuštění jen jednou). Stahovat se zatím nedá, zapisovalo by do stejných souborů."""
        if self.fetching is not None or b["id"] in self._renewed:
            return
        self._renewed.add(b["id"])
        self.fetching = {"id": "", "text": "Obnovuji vyhodnocení…", "frac": -1.0}
        self.fetchChanged.emit()

        def fin(new, err):
            self.fetching = None
            if err is not None or new:
                self.say("%s %s: %s" % (cbt.KIND_NAME[cbt.kind(b)], b["id"],
                                        "vyhodnocení se nepovedlo obnovit (%s)." % err if err is not None else
                                        "vyhodnocení je obnovené podle nové verze aplikace."))
            self.fetchChanged.emit()
            self.results_changed()
        self.run_job(lambda _p: car_test.renew(b), fin)

    # ------------------------------------------------------------ kontrola geometrie
    def check_key(self):
        """Otisk toho, na čem kontrola geometrie závisí: návrh, mezera pod koly a poloha auta v tunelu."""
        c, s = self.car(), self.setup()
        return None if c is None else (c["hash"], s["gap"], s["x_car"])

    def cells(self, c, alone=False):
        """{síť: počet buněk [mil.]} auta c podle poslední kontroly geometrie; {} = zatím neznámý, odhady počítají
        s běžným autem. K tomu jemnější místa u vířičů a clon, které má ono nebo jiné zaškrtnuté auto se stejnou
        karoserií (cbt.same_body; alone = počítá se samo)."""
        if c is None:
            return {}
        s = self.setup()
        own = (self.checks.get((c["hash"], s["gap"], s["x_car"])) or {}).get("cells")
        more = {} if own else dict(c["extras"])
        for q in [] if alone else self.checked():
            if q["body"] == c["body"]:
                more.update({k: v for k, v in q["extras"].items() if k not in c["extras"]})
        usual = {m: p["cells"] for m, p in cbt.MESH_PRESETS.items()}
        return {m: n + sum(more.values()) * usual[m] for m, n in (own or usual).items()} if more else own or {}

    def check_geometry(self):
        c = self.car()
        if c is None or self.busy is not None:
            return
        key, design, plat, setup = self.check_key(), cbt.design_of(self.ctrl, c), self.ctrl.platform, self.setup()
        ev = threading.Event()
        self._set_busy("check", "Kontroluji geometrii: %s" % c["label"], ev)

        def work(progress):
            return cc.build_geometry(design, plat, setup, progress, ev.is_set)

        def done(geo, err):
            self._set_busy()
            if isinstance(err, Cancelled):
                self.say("Kontrola geometrie zrušena.")
                return
            if err is not None:
                self.checks[key] = {"errors": ["Kontrola skončila chybou: %s" % err], "warnings": []}
            else:
                self.checks[key] = {
                    "errors": list(geo["errors"]), "warnings": list(geo["warnings"]), "frontal": geo["frontal_mm2"],
                    "holes": geo["holes"], "mouths": sum(p["kind"] != "hole" for p in geo["probes"]),
                    "cells": {} if geo["errors"] else {m: cbt.mesh_cells(geo, m) for m in cbt.MESH_PRESETS}}
            r = self.checks[key]
            self.say("Geometrie %s: %s" % (c["label"], " ".join(r["errors"]) or "v pořádku"))
            self.setupChanged.emit()
        self.run_job(work, done, lambda t: self._busy_text("%s: %s" % (c["model"], t)))

    # ------------------------------------------------------------ odeslání
    def blocker(self):
        """Proč teď nejde odeslat dávku (text pro uživatele), nebo ""."""
        if not self.checked():
            return "Zaškrtni vlevo auta, která se mají spočítat."
        why = self.blocker_test()
        if why:
            return why
        p, jobs = self.plan()
        label, nodes = cbt.mesh_preset(self.setup()["mesh"])["label"], self.checked_nodes()
        big = [c["model"] for c, j in zip(self.checked(), jobs) if cbt.too_big(j)]
        if big:
            return "%s síť by se při vzniku nevešla do paměti uzlu (%s). Vyber hrubší." % (label, cb.and_list(big))
        if p["groups"]:
            return ""
        j = min(jobs, key=lambda j: j["nodes"])
        if j["nodes"] == 1:
            return "Uzel %s má na %s síť málo paměti, zaškrtni jiný (vlevo dole)." % (
                cb.and_list(nodes), label.lower().replace("á", "ou"))
        weak = cbt.weak_nodes([j], nodes)
        return "%s síť potřebuje na jedno auto %s. Zaškrtni další (%s)." % (
            label, plural(j["nodes"], "uzel", "uzly", "uzlů"),
            "%s na ni má málo paměti" % ", ".join(weak) if weak else "vlevo dole")

    def blocker_test(self):
        """Totéž pro testy – ty se spouštějí s vybraným autem, zaškrtnuté být nemusí."""
        if cfd_send.connection() is None:
            return "Připoj se na Chronos (vlevo dole)."
        if not self.checked_nodes():
            return "Zaškrtni volné uzly (vlevo dole)."
        return ""

    def plan(self):
        """Rozdělení zaškrtnutých uzlů mezi zaškrtnutá auta (cbt.plan) a nároky aut (cbt.job)."""
        s = self.setup()
        jobs = [cbt.job(c["key"], s, cells=self.cells(c).get(s["mesh"])) for c in self.checked()]
        return cbt.plan(jobs, self.checked_nodes(), pair=self.pair_works()), jobs

    def pair_test(self, size=2):
        """Co ví poslední Test simulací o výpočtu jednoho auta na size uzlech: (funguje, None = nezkoušel se; věta do
        dotazu)."""
        last = cbt.last_test("test")
        pair = (car_test.report(last) or {}).get("pair") if last else None
        if pair and not pair["ok"]:
            return False, "Výpočet přes víc uzlů v posledním Testu simulací nefungoval: %s" % pair["text"]
        known = pair.get("nodes") or 2 if pair else 0
        if known >= size:
            return True, ""
        return True if pair else None, "%s ověří ho Test simulací na stejných uzlech (asi %s)." % (
            "Společný výpočet je zatím vyzkoušený jen na %s, na víc" % plural(known, "uzlu", "uzlech", "uzlech")
            if pair else "Výpočet přes víc uzlů zatím není vyzkoušený,", ce.hours_text(self.test_hours()))

    def pair_works(self):
        """Smí víc uzlů počítat i auto, které to nutně nepotřebuje? Ne, když to v posledním testu nefungovalo."""
        return self.pair_test()[0] is not False

    def idle_text(self, p, jobs):
        """Věta o zaškrtnutých uzlech, které při rozdělení p zůstanou volné, nebo ""."""
        nodes = self.checked_nodes()
        idle, weak = [n for n in nodes if n not in sum(p["groups"], [])], cbt.weak_nodes(jobs, nodes)
        if not idle:
            return ""
        many = len(idle) > 1
        return "%s %s %s, %s." % ("Uzly" if many else "Uzel", cb.and_list(idle), "zůstanou volné" if many else
                                  "zůstane volný", "na tuhle síť %s málo paměti" % ("mají" if many else "má")
                                  if set(idle) <= set(weak) else
                                  "víc uzlů už výpočet jednoho auta skoro nezrychlí" if self.pair_works() else
                                  "výpočet přes víc uzlů v posledním Testu simulací nefungoval")

    def send(self, win):
        cars, s = self.checked(), self.setup()
        if self.busy is not None or self.blocker():
            return
        p, jobs = self.plan()
        size, nodes = max(p["on"].values()), self.checked_nodes()
        how = "%s počítá jeden uzel." % ("Každé auto" if len(cars) > 1 else "Auto")
        if size > 1 and len(cars) == 1:
            how = "Auto počítají všechny uzly společně."
        elif max(j["nodes"] for j in jobs) > 1:
            how = "Co se do paměti jednoho uzlu nevejde, počítají společně uzly spojené znaménkem plus."
        elif size > 1:
            how = "Uzlů je víc než aut, proto jedno auto počítají společně uzly spojené znaménkem plus."
        if size >= cbt.SPLIT_FROM and len(s["speeds"]) > 2:
            how += " Nejdřív všechny %g m/s, potom další dvě rychlosti zároveň." % cc.FIRST_SPEED
        took = [j["hours"][min(p["on"][j["slug"]], max(j["hours"]))] for j in jobs if j["slug"] in p["on"]]
        one = ce.hours_text((min(t[0] for t in took), max(t[1] for t in took)))
        text = ("Odeslat na Chronos %s?\n\n%s\n\nRychlosti %s m/s, síť %s, %s.\nUzly: %s.\n\n%s %s "
                "Příprava geometrie tady v počítači trvá 1–2 minuty na auto."
                % (plural(len(cars), "auto", "auta", "aut"), "\n".join("• " + c["label"] for c in cars),
                   ", ".join("%g" % v for v in s["speeds"]), cbt.mesh_preset(s["mesh"])["label"].lower(),
                   cc.TURB_MODELS[s["turb"]], cbt.nodes_text(p["groups"]), how,
                   "Jedno auto potrvá asi %s, celá dávka asi %s." % (one, ce.hours_text(p["hours"])) if len(cars) > 1
                   else "Potrvá to asi %s." % one))
        fewer = jobs[0]["hours"].get(4) if len(jobs) == 1 and size > 4 else None
        text += "" if fewer is None else " Na 4 uzlech by to bylo asi %s." % ce.hours_text(fewer)
        if p["wait"]:
            text += "\n\nNa zaškrtnuté uzly se nevejde %s – zůstane ve frontě, dokud nezaškrtneš další." % cb.and_list(
                [c["model"] for c in cars if c["key"] in p["wait"]])
        idle = self.idle_text(p, jobs)
        text += "\n\n" * bool(idle) + idle
        if [v for v in cc.SPEEDS if v not in s["speeds"]]:
            text += "\n\nBez všech tří rychlostí (25, 35, 45 m/s) nepůjde spočítat součet odporu ani stabilita."
        works, note = self.pair_test(size) if size > 1 else (True, "")
        why = self.test_note("dávka", size > 1)
        text += "\n\n" * bool(why) + why
        if works is False or not why:
            text += "\n\n" * bool(note) + note + " Dávka nejspíš skončí stejně." * (works is False)
        if QMessageBox.question(win, "Odeslat dávku", text) != QMessageBox.Yes:
            return
        designs, ctrl = [cbt.design_of(self.ctrl, c) for c in cars], self.ctrl

        def ready(batch):
            skip = batch.get("skipped") or []
            for k in skip:
                self.say("Nejde spočítat: %s – %s" % (k["label"], k["error"]))
            if skip:
                why = "\n\n".join("• %s\n%s" % (k["label"], k["error"]) for k in skip)
                box = QMessageBox(QMessageBox.Warning, "Odeslat dávku", "Tato auta spočítat nejdou:\n\n%s" % why,
                                  parent=win)
                go = box.addButton("Odeslat zbytek (%d)" % len(batch["items"]), QMessageBox.AcceptRole)
                box.addButton("Neodesílat nic", QMessageBox.RejectRole)
                box.exec()
                if box.clickedButton() is not go:
                    cb.delete_batch(batch, None, cbt.LOCAL_ROOT)
                    self._set_busy()
                    self.say("Dávka se neodeslala.")
                    return
            self._upload(batch, nodes, s["np"], win)
        self._prepare("send", "Odeslání dávky", "Připravuji %s…" % plural(len(cars), "auto", "auta", "aut"),
                      lambda p, stop: cbt.prepare_batch(ctrl, cars, s, p, stop, designs=designs), ready)

    def test_hours(self, nodes=None):
        """Odhad doby Testu simulací [h] na zaškrtnutých uzlech (nebo na nodes uzlech), i se zkouškou opatrného
        opakování na konci."""
        e = cbt.estimate(dict(self.setup(), speeds=list(cc.SPEEDS)), cbt.TEST_MESH, cbt.TEST_ITER,
                         min(max(nodes or len(self.checked_nodes()), 1), cbt.MAX_GROUP),
                         self.cells(self.car(), alone=True).get(cbt.TEST_MESH), cbt.TEST_SPLIT)
        return e["hours"] + e["s_per_iter"] * 40 / 3600.0

    def test_note(self, what, many):
        """Odstavec do dotazu před odesláním (what = "dávka" nebo "studie"): proč nejdřív pustit Test simulací, nebo "".
        many = výpočet poběží i přes víc uzlů."""
        last = cbt.last_test("test")
        rep = car_test.report(last) if last else None
        done = car_test.current(last, rep) if last else False
        old = done and car_test.old_meshes(last)
        if not done or old or rep["verdict"] == "CHYBA":
            return ("Test simulací %s. Pusť radši nejdřív %s: trvá asi %s a chybné nastavení odhalí dřív, než %s "
                    "obsadí uzly.%s" % (
                        "běžel ještě s jinými sítěmi" if old else "skončil chybou" if done else
                        "ještě není hotový a stažený" if last else "ještě neproběhl", "nový" if done else "ten",
                        ce.hours_text(self.test_hours()), what,
                        " Na stejných uzlech ověří i jejich společný výpočet." if many else ""))
        if rep.get("no_study"):
            return "Podle posledního Testu simulací ji zatím nespouštěj: %s." % rep["no_study"]
        return ""

    def send_test(self, win):
        """Test simulací s vybraným autem na zaškrtnutých uzlech, všechny počítají společně jako v dávce."""
        c, nodes, s = self.car(), self.checked_nodes()[:cbt.MAX_GROUP], self.setup()
        if c is None or self.busy is not None or self.blocker_test():
            return
        many = len(nodes) > 1
        text = ("Spustit Test simulací na %s %s?\n\nAuto: %s\nHrubá síť a zkrácený výpočet při 25, 35 a 45 m/s, asi "
                "%s.\n\nPo stažení aplikace porovná zadání s tím, co je opravdu nastavené ve Fluentu, a zkontroluje "
                "síť, síly, teplo, exporty i opatrné opakování, které přijde na řadu po divergenci.\n\n" % (
                    "uzlech" if many else "uzlu", " + ".join(nodes), c["label"], ce.hours_text(self.test_hours())))
        text += ("Všechny uzly počítají společně, nejdřív %g m/s a potom další dvě rychlosti zároveň. Test tak ověří "
                 "i jejich spojení a licence pro %d jader." % (cc.FIRST_SPEED, len(nodes) * s["np"]) if many else
                 "Když zaškrtneš víc uzlů, budou počítat společně a ověří se i jejich spojení. Nejlepší jsou stejné "
                 "uzly, na kterých potom poběží dávka.")
        design, ctrl = cbt.design_of(self.ctrl, c), self.ctrl
        self._send_one("test", win, text, nodes, lambda p, stop: cbt.prepare_test(ctrl, c, s, p, stop, design=design))

    def study(self):
        """Convergence study na zaškrtnutých uzlech: (výpočty – cbt.study_jobs, jejich rozdělení – cbt.plan, poznámka
        do dotazu o výpočtu přes víc uzlů, kolik uzlů by přidalo extra jemnou síť – věta). Když výpočet přes víc uzlů
        v posledním testu nefungoval, zůstanou sítě, které se vejdou na jeden uzel."""
        s, nodes, pair = self.setup(), self.checked_nodes(), self.pair_works()
        cells = self.cells(self.car(), alone=True)
        jobs = cbt.study_jobs(s, nodes, pair, cells)
        p = cbt.plan(jobs, nodes, pair=pair)
        if not pair:
            many = any(j["nodes"] > 1 for j in cbt.study_jobs(s, nodes, cells=cells))
            return jobs, p, (self.pair_test()[1] + " Studie proto použije jen sítě, které se vejdou na jeden uzel."
                             ) * many, ""
        size = max(p["on"].values(), default=1)
        extra = cbt.job("", cbt.study_setup(s), "extra", cbt.STUDY_ITER, cells=cells.get("extra"))
        more = "" if cbt.fits(extra, nodes) or cbt.too_big(extra) else (
            "Se %s by v ní byla i extra jemná síť (asi %s mil. buněk).") % (
            {3: "třemi uzly", 4: "čtyřmi uzly"}.get(extra["nodes"], "%d uzly" % extra["nodes"]),
            ce.num(extra["cells"], 0))
        return jobs, p, self.pair_test(size)[1] if size > 1 else "", more

    def send_study(self, win):
        """Convergence study: vybrané auto na třech nebo čtyřech sítích, každá na vlastním uzlu nebo skupině uzlů (na
        méně uzlech postupně)."""
        c, s = self.car(), self.setup()
        if c is None or self.busy is not None or self.blocker_test():
            return
        jobs, p, note, more = self.study()
        if len(jobs) < 3:
            QMessageBox.information(win, cbt.KIND_NAME["study"], cbt.FEW_MESHES)
            return
        nodes, size = self.checked_nodes(), max(p["on"].values())
        rows = []
        for j in sorted(jobs, key=lambda j: j["cells"]):
            n = p["on"][j["slug"]]
            rows.append("• %s: asi %s mil. buněk, %s%s" % (
                cbt.MESH_PRESETS[j["slug"]]["label"].lower(), ce.num(j["cells"]), ce.hours_text(j["hours"][n]),
                " na %d uzlech najednou" % n if n > 1 else ""))
        text = "Spustit Convergence study na %s %s?\n\nAuto: %s\nStejný výpočet při %g m/s na %s sítích:\n%s\n\n" % (
            "uzlu" if len(sum(p["groups"], [])) == 1 else "uzlech", cbt.nodes_text(p["groups"]), c["label"],
            cc.FIRST_SPEED, "čtyřech" if len(jobs) > 3 else "třech", "\n".join(rows))
        text += "Hotovo asi za %s. Srovnání ukáže, jak moc výsledky závisí na síti a která síť stačí.%s" % (
            ce.hours_text(p["hours"]), " " * bool(more) + more)
        idle = self.idle_text(p, jobs)
        text += "\n\n" * bool(idle) + idle
        why, pair = self.test_note("studie", size > 1) or note, self.pair_works()
        text += "\n\n" * bool(why) + why
        design, ctrl, self.sending = cbt.design_of(self.ctrl, c), self.ctrl, [j["slug"] for j in jobs]
        self._send_one("study", win, text, nodes,
                       lambda p, stop: cbt.prepare_study(ctrl, c, s, nodes, pair, p, stop, design=design))

    def _send_one(self, kind, win, text, nodes, prepare):
        """Dotaz, příprava a odeslání jednoho testu; prepare(průběh, zrušeno) připraví dávku ve vlákně."""
        name, npn, last = cbt.KIND_NAME[kind], self.setup()["np"], cbt.last_test(kind)
        if last and cbt.running(last):
            text += "\n\nPředchozí výpočet ještě běží (%s) a poběží dál." % cbt.used_nodes(last)
        if QMessageBox.question(win, name, text) != QMessageBox.Yes:
            return
        self._prepare(kind, name, "Připravuji %s…" % name, prepare, lambda batch: self._upload(batch, nodes, npn, win))

    def _prepare(self, kind, title, text, work, ready):
        """Připraví dávku ve vlákně (work(průběh, zrušeno)) a předá ji do ready. Po chybě nebo zrušení se nic
        neodešle."""
        ev = threading.Event()
        self._set_busy(kind, text, ev)

        def done(batch, err):
            if err is None and ev.is_set():              # zrušeno, až když byla dávka hotová
                cb.delete_batch(batch, None, cbt.root_of(batch))
                err = Cancelled()
            if err is not None:
                self._fail(title, err)
            else:
                ready(batch)
        self.run_job(lambda p: work(p, ev.is_set), done, self._both)

    def _both(self, text):
        self.say(text)
        self._busy_text(text)

    def _fail(self, title, err):
        self._set_busy()
        if isinstance(err, Cancelled):
            self.say("Příprava zrušena, nic se neodeslalo.")
            return
        self.say("CHYBA: %s" % err)
        QMessageBox.warning(self.parent(), title, str(err))
        self.results_changed()

    def _upload(self, batch, nodes, npn, win):
        cl = cfd_send.connection()
        if cl is None:
            self._fail("Odeslání dávky", RuntimeError(
                "Spojení s Chronosem mezitím spadlo. Dávka %s je připravená v počítači – připoj se a spusť ji "
                "v záložce Vyhodnocení výsledků tlačítkem Spustit / dopočítat." % batch["id"]))
            return
        self._set_busy(cbt.kind(batch) or "send", "Nahrávám na Chronos…", bid=batch["id"])

        def done(res, err):
            if err is not None:
                self._fail("Odeslání dávky", err)
                return
            started, errors = res
            for e in errors:
                self.say("Uzel nespuštěn: %s" % e)
            self._set_busy()
            self.say("%s %s běží na uzlech: %s" % (cbt.KIND_NAME[cbt.kind(batch)], batch["id"],
                                                  cbt.nodes_text(started) or "žádný"))
            if errors and not started:
                QMessageBox.warning(win, "Odeslání dávky", "Výpočet se nespustil na žádném uzlu:\n" + "\n".join(errors))
            self.refresh_nodes()
            self.results_changed()
            self.refresh_batches(only=batch)
            QTimer.singleShot(FIRST_REFRESH_MS, self._auto_refresh)
        pair = self.pair_works()
        self.run_job(lambda p: cbt.send(cl, batch, nodes, npn, p, pair=pair), done, self._both)


# ====================================================================== seznam aut
class CarList(QWidget):
    """Řádky aut: zaškrtávátko (do dávky), jméno modelu a kroku, stav posledního výpočtu. Klik ukáže auto ve 3D."""
    RH, BOX = 46, 36

    def __init__(self, step, parent=None):
        super().__init__(parent)
        self.step = step
        self._hover = -1
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAccessibleName("Modely pro CFD")
        step.carsChanged.connect(self.refresh)

    def refresh(self):
        self.setMinimumHeight(self.RH * len(self.step.cars) + 4)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(K["panel"]))
        on = {c["key"] for c in self.step.checked()}
        for i, c in enumerate(self.step.cars):
            y, sel = self.RH * i, c["key"] == self.step.key
            r = QRectF(6, y + 1, self.width() - 12, self.RH - 2)
            if sel or i == self._hover:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(K["sel"] if sel else K["panel2"]))
                p.drawRoundedRect(r, 4, 4)
            # zaškrtávátko (vzhled jako QCheckBox v aplikaci)
            b = QRectF(15.5, y + self.RH / 2 - 6.5, 13, 13)
            checked = c["key"] in on
            p.setPen(QPen(QColor(K["acc"] if checked else "#4A564B"), 1))
            p.setBrush(QColor(K["acc"] if checked else K["bg"]))
            p.drawRoundedRect(b, 3, 3)
            if checked:
                p.setPen(QPen(QColor("#06120A"), 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                m = b.center()
                p.drawPolyline(QPolygonF([m + QPointF(-3.2, 0.2), m + QPointF(-0.9, 2.6), m + QPointF(3.4, -2.6)]))
            x, right = self.BOX + 4, self.width() - 14
            # 1. řádek: model a krok
            p.setFont(ui_font(9.2, QFont.DemiBold if sel else QFont.Medium))
            fm = p.fontMetrics()
            name = fm.elidedText(c["model"], Qt.ElideRight, int(right - x))
            p.setPen(QColor(K["text"]))
            p.drawText(QRectF(x, y + 6, right - x, 17), Qt.AlignVCenter, name)
            x2 = x + fm.horizontalAdvance(name) + 8
            if c["sub"] and right - x2 > 30:
                p.setFont(ui_font(8.4))
                p.setPen(QColor(K["dim"]))
                p.drawText(QRectF(x2, y + 6, right - x2, 17), Qt.AlignVCenter,
                           p.fontMetrics().elidedText(c["sub"], Qt.ElideRight, int(right - x2)))
            # 2. řádek: stav posledního výpočtu
            text, level, _tip = c["state"]
            col, xs = LEVEL_COLOR[level], x
            if col:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(col))
                p.drawEllipse(QPointF(x + 3, y + 32), 3, 3)
                xs = x + 11
            p.setFont(mono_font(7.8))
            p.setPen(QColor(K["muted"] if col else K["dim"]))
            if not c["n_channels"]:
                text = "bez chlazení · " + text
            p.drawText(QRectF(xs, y + 24, right - xs, 16), Qt.AlignVCenter,
                       p.fontMetrics().elidedText(text, Qt.ElideRight, int(right - xs)))

    def _row(self, pos):
        i = int(pos.y() // self.RH)
        return i if 0 <= i < len(self.step.cars) else -1

    def mouseMoveEvent(self, e):
        i = self._row(e.position())
        if i != self._hover:
            self._hover = i
            if i >= 0:
                c = self.step.cars[i]
                self.setToolTip("\n".join([c["label"]] + c["state"][2]))
            else:
                self.setToolTip("")
            self.update()
        self.setCursor(Qt.PointingHandCursor if i >= 0 else Qt.ArrowCursor)

    def leaveEvent(self, e):
        self._hover = -1
        self.update()

    def mousePressEvent(self, e):
        i = self._row(e.position())
        if i < 0:
            return
        key = self.step.cars[i]["key"]
        if e.button() == Qt.LeftButton:
            if e.position().x() < self.BOX:
                self.step.toggle(key)
            else:
                self.step.select(key)
        elif e.button() == Qt.RightButton:
            m = QMenu(self)
            m.addAction("Zaškrtnout jen toto auto", lambda: self.step.set_checked([key]))
            m.addAction("Zaškrtnout všechna", lambda: self.step.set_checked([c["key"] for c in self.step.cars]))
            m.addAction("Zrušit zaškrtnutí", lambda: self.step.set_checked([]))
            m.exec(e.globalPosition().toPoint())

    def keyPressEvent(self, e):
        keys = [c["key"] for c in self.step.cars]
        i = keys.index(self.step.key) if self.step.key in keys else -1
        if e.key() in (Qt.Key_Down, Qt.Key_Up) and keys:
            self.step.select(keys[min(max(i + (1 if e.key() == Qt.Key_Down else -1), 0), len(keys) - 1)])
        elif e.key() == Qt.Key_Space and i >= 0:
            self.step.toggle(keys[i])
        else:
            super().keyPressEvent(e)


# ====================================================================== Chronos
class ChronosPanel(QWidget):
    """Přihlášení na cluster; po připojení uzly k zaškrtnutí."""
    COLS = 5

    def __init__(self, step, parent=None):
        super().__init__(parent)
        self.step = step
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 0, 14, 14)
        v.setSpacing(8)
        head = QWidget()
        head.setFixedHeight(40)
        h = QHBoxLayout(head)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        lab = QLabel("Chronos")
        lab.setStyleSheet("color: %s; font-weight: 600;" % K["muted"])
        h.addWidget(lab)
        h.addStretch(1)
        self.ref_btn = icon_button("reset", "Obnovit stav uzlů", 28)
        self.off_btn = text_button("Odpojit")
        h.addWidget(self.ref_btn)
        h.addWidget(self.off_btn)
        v.addWidget(head)

        # --- přihlášení
        self.form = QWidget()
        f = QVBoxLayout(self.form)
        f.setContentsMargins(0, 0, 0, 0)
        f.setSpacing(8)
        host, user, remember = step.account()
        self.host = QLineEdit(host)
        self.host.setPlaceholderText("adresa serveru")
        self.user = QLineEdit(user)
        self.user.setPlaceholderText("uživatel")
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.Password)
        self.pw.setPlaceholderText("heslo")
        self.pw.setToolTip("Prázdné = použije se heslo uložené ve správci hesel Windows.")
        f.addWidget(self.host)
        r = QHBoxLayout()
        r.setSpacing(8)
        r.addWidget(self.user, 1)
        r.addWidget(self.pw, 1)
        f.addLayout(r)
        r = QHBoxLayout()
        self.remember = QCheckBox("Uložit heslo")
        self.remember.setToolTip("Heslo se uloží jen do správce hesel Windows, server a jméno jen v tomto počítači.")
        self.remember.setChecked(remember)
        self.on_btn = text_button("Připojit", primary=True)
        r.addWidget(self.remember)
        r.addStretch(1)
        r.addWidget(self.on_btn)
        f.addLayout(r)
        v.addWidget(self.form)

        # --- uzly
        self.box = QWidget()
        b = QVBoxLayout(self.box)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(8)
        self.who = QLabel()
        self.who.setStyleSheet("color: %s; font-family: %s; font-size: 11px;" % (K["dim"], MONO))
        b.addWidget(self.who)
        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(4)
        b.addLayout(self.grid)
        v.addWidget(self.box)
        self.note = QLabel()
        self.note.setWordWrap(True)
        v.addWidget(self.note)
        self.chips = {}

        self.on_btn.clicked.connect(self._connect)
        for w in (self.host, self.user, self.pw):
            w.returnPressed.connect(self._connect)
        self.off_btn.clicked.connect(step.disconnect_from)
        self.ref_btn.clicked.connect(step.refresh_nodes)
        step.connChanged.connect(self.refresh)
        step.carsChanged.connect(self._prefill)
        self.refresh()

    def _prefill(self):
        """Prázdná pole doplní podle otevřeného projektu – panel vzniká dřív, než se projekt načte."""
        for w, val in zip((self.host, self.user), self.step.account()):
            if val and not w.text().strip() and not w.hasFocus():
                w.setText(val)

    def _connect(self):
        if not self.step.connecting:
            self.step.connect_to(self.host.text(), self.user.text(), self.pw.text(), self.remember.isChecked())

    def _note(self, text, color):
        self.note.setText(text)
        self.note.setStyleSheet("color: %s; font-size: 11px;" % color)
        self.note.setVisible(bool(text))

    def refresh(self):
        st = self.step
        cl = cfd_send.connection()
        on = cl is not None
        self.form.setVisible(not on)
        self.box.setVisible(on)
        self.off_btn.setVisible(on)
        self.ref_btn.setVisible(on)
        for w in (self.host, self.user, self.pw, self.remember, self.on_btn):
            w.setEnabled(not st.connecting)
        self.on_btn.setText("Připojuji…" if st.connecting else "Připojit")
        if not on:
            self._note(st.conn_error or ("" if st.connecting else "Je potřeba VPN fakulty."),
                       K["red"] if st.conn_error else K["dim"])
            return
        self.pw.clear()
        fm = QFontMetrics(mono_font(8.2))
        self.who.setText(fm.elidedText("%s@%s" % (cl.user, cl.host), Qt.ElideMiddle, 240))
        self._fill_nodes()
        free = sum(n["state"] == "free" for n in st.nodes)
        text = st.nodes_msg or ("%s · volných %d z %d" % (
            plural(len(st.checked_nodes()), "uzel vybraný", "uzly vybrané", "uzlů vybraných"), free, len(st.nodes))
            if st.nodes else "")
        self._note("\n".join(t for t in (text, "" if st.nodes_msg else st.swap_msg) if t), K["dim"])

    def _fill_nodes(self):
        st = self.step
        names = [n["node"] for n in st.nodes]
        if names != list(self.chips):
            for c in self.chips.values():
                self.grid.removeWidget(c)
                c.deleteLater()
            self.chips = {}
            for i, n in enumerate(names):
                c = QPushButton(n)
                c.setCheckable(True)
                c.setFont(mono_font(8.2))
                c.clicked.connect(lambda on, k=n: st.toggle_node(k, on))
                self.grid.addWidget(c, i // self.COLS, i % self.COLS)
                self.chips[n] = c
        want = set(st.wanted_nodes())
        lab = {"free": "volný", "busy": "obsazený", "dead": "mimo provoz", "fem": "jen pro FEM"}
        for n in st.nodes:
            c, free = self.chips[n["node"]], n["state"] == "free"
            c.setEnabled(free)
            c.setChecked(free and n["node"] in want)
            c.setCursor(Qt.PointingHandCursor if free else Qt.ArrowCursor)
            dis = {"busy": K["amber"], "dead": K["red"]}.get(n["state"], K["disabled"])
            c.setStyleSheet(
                "QPushButton { padding: 0; min-height: 22px; font-family: %s; font-size: 11px; color: %s; }"
                "QPushButton:checked { color: %s; } QPushButton:disabled { color: %s; background: transparent; }"
                % (MONO, K["muted"], K["text"], dis))
            c.setToolTip(" · ".join(t for t in (
                "%s: %s" % (n["node"], lab.get(n["state"], n["state"])),
                "" if n.get("load") is None else "zátěž %s" % ce.num(n["load"], 2), n.get("who") or "",
                "Chronos ho hlásí jako volný" if n.get("seen") == "free" else "") if t))


class ListPage(QWidget):
    """Hlavička (název, počet, odkaz Vše / Nic) a pod ní seznam v posuvné oblasti."""

    def __init__(self, title, rows, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        self.v = v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        head = QWidget()
        head.setFixedHeight(40)
        h = QHBoxLayout(head)
        h.setContentsMargins(14, 0, 10, 0)
        h.setSpacing(8)
        lab = QLabel(title)
        lab.setStyleSheet("color: %s; font-weight: 600;" % K["muted"])
        self.count = QLabel()
        self.count.setStyleSheet("color: %s; font-family: %s; font-size: 11px;" % (K["dim"], MONO))
        self.all_btn = QPushButton("Vše")
        self.all_btn.setProperty("flat", True)
        self.all_btn.setCursor(Qt.PointingHandCursor)
        self.all_btn.setStyleSheet(
            "QPushButton { border: none; color: %s; padding: 0 4px; min-height: 24px; }"
            "QPushButton:hover { color: %s; background: transparent; }" % (K["muted"], K["text"]))
        h.addWidget(lab)
        h.addStretch(1)
        h.addWidget(self.count)
        h.addWidget(self.all_btn)
        v.addWidget(head)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(rows)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        v.addWidget(self.scroll, 1)


class CarLeft(QWidget):
    """Levý sloupec kroku CFD: nahoře podle záložky auta z projektu a testy, nebo dávky, dole Chronos."""

    def __init__(self, step, parent=None):
        from .car_testbox import TestBox
        super().__init__(parent)
        self.step = step
        self.setObjectName("Panel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.list = CarList(step)
        page = ListPage("Modely pro CFD", self.list)
        self.count, self.all_btn = page.count, page.all_btn
        self.all_btn.clicked.connect(self._all)
        self.tests = TestBox(step)
        page.v.addWidget(hline())
        page.v.addWidget(self.tests)
        self.pages = QStackedWidget()
        self.pages.addWidget(page)
        v.addWidget(self.pages, 1)
        v.addWidget(hline())
        self.chronos = ChronosPanel(step)
        v.addWidget(self.chronos)
        flat(self)
        step.carsChanged.connect(self._head)
        self._head()

    def _head(self):
        n, k = len(self.step.cars), len(self.step.checked())
        self.count.setText("%d/%d" % (k, n))
        self.all_btn.setText("Nic" if n and k == n else "Vše")
        self.all_btn.setToolTip("Zrušit zaškrtnutí" if n and k == n else "Zaškrtnout všechna auta")

    def _all(self):
        cars = self.step.cars
        self.step.set_checked([] if len(self.step.checked()) == len(cars) else [c["key"] for c in cars])


# ====================================================================== nastavení
class _Row(QWidget):
    """Řádek panelu: popisek vlevo, prvek vpravo (rozměry jako Field)."""

    def __init__(self, label, widget, tip=""):
        super().__init__()
        self.setFixedHeight(38)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 0, 14, 0)
        h.setSpacing(8)
        lab = QLabel(label)
        lab.setStyleSheet("color: %s;" % K["muted"])
        h.addWidget(lab)
        h.addStretch(1)
        h.addWidget(widget)
        if tip:
            self.setToolTip(tip)


def _combo(items, width=186):
    c = QComboBox()
    guard_wheel(c)
    c.setFixedWidth(width)
    for key, text in items:
        c.addItem(text, key)
    return c


def _info(size=11):
    lab = QLabel()
    lab.setWordWrap(True)
    lab.setStyleSheet("color: %s; font-size: %dpx; padding: 4px 14px 6px 14px;" % (K["dim"], size))
    return lab


class CarSetupPanel(PanelPage):
    """Pravý panel záložky Nová simulace: nastavení výpočtu a dole pevně odhad a odeslání dávky."""
    rulesRequested = Signal()

    def __init__(self, step, parent=None):
        super().__init__("Nastavení výpočtu", scroll=True)
        self.step = step
        self._load = False
        self._rules = None
        v = self.v

        v.addWidget(sub_header("Výpočet"))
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
            b.clicked.connect(self._speeds)
            self.speed[float(sp)] = b
            h.addWidget(b)
        u = QLabel("m/s")
        u.setStyleSheet("color: %s; font-size: 11px;" % K["dim"])
        u.setFixedWidth(24)
        h.addSpacing(4)
        h.addWidget(u)
        v.addWidget(_Row("Rychlosti", w, "Pravidla: odpor se sčítá přes 25, 35 a 45 m/s, stabilita je rozptyl poměru "
                                         "vztlaku náprav přes stejné rychlosti."))
        self.mesh = _combo([(k, "%s – %s" % (p["label"], p["use"])) for k, p in cbt.MESH_PRESETS.items()])
        v.addWidget(_Row("Síť", self.mesh))
        self.turb = _combo(cc.TURB_MODELS.items())
        v.addWidget(_Row("Turbulence", self.turb, "k-ω SST = celé proudění turbulentní. Transition SST počítá "
                                                  "i přechod z laminárního proudění – jen pro kontrolu, trvá déle."))
        self.fields = {}
        self._field("np", "Jader na uzel", "", 1, 0)

        v.addWidget(sub_header("Tunel"))
        self._field("gap", "Mezera pod koly", "mm", 0.5, 1,
                    "Mezera mezi koly a podlahou tunelu. Z fotek loňského finále vychází 10,5–14 mm.")
        self._field("x_car", "Střed auta od začátku", "mm", 10, 0,
                    "Vzdálenost středu auta od začátku měřicí části (700 × 500 × 2000 mm).")

        v.addWidget(sub_header("Vzduch a chlazení"))
        self._field("air_T", "Teplota vzduchu", "°C", 1, 1)
        self._field("p_atm", "Tlak vzduchu", "hPa", 1, 0)
        self._field("tu", "Turbulence na vstupu", "%", 0.1, 2,
                    "Intenzita turbulence proudu v tunelu. Změřená není, 0,5 % je odhad.")
        self._field("hot_T", "Teplota bloku", "°C", 1, 1, "Pravidla: blok se drží na 60 °C.")
        self.bolt = _combo(cc.BOLTS.items(), 130)
        v.addWidget(_Row("Šroub", self.bolt, "Šroub M5 v bloku odvádí teplo jako žebro."))
        self.air = _info()
        v.addWidget(self.air)

        self.car_head = sub_header("Vybrané auto")
        v.addWidget(self.car_head)
        self.rules = QLabel()
        self.rules.setWordWrap(True)
        self.rules.setTextFormat(Qt.RichText)
        self.rules.setStyleSheet("color: %s; font-size: 11px; padding: 4px 14px 2px 14px;" % K["muted"])
        self.rules.linkActivated.connect(lambda _: self.rulesRequested.emit())
        v.addWidget(self.rules)
        self.geo = QLabel()
        self.geo.setWordWrap(True)
        self.geo.setTextFormat(Qt.RichText)
        self.geo.setStyleSheet("color: %s; font-size: 11px; padding: 2px 14px 4px 14px;" % K["muted"])
        v.addWidget(self.geo)
        self.check_btn = text_button("Zkontrolovat geometrii")
        self.check_btn.setToolTip("Vyřízne kanály, uzavře karoserii a zkontroluje, jestli auto jde spočítat "
                                  "(asi minutu). Při odeslání se to udělá samo.")
        self.buttons(self.check_btn)
        v.addStretch(1)

        # --- pevná spodní část
        foot = QWidget()
        foot.setObjectName("Panel")
        foot.setAttribute(Qt.WA_StyledBackground, True)
        f = QVBoxLayout(foot)
        f.setContentsMargins(14, 10, 14, 14)
        f.setSpacing(8)
        self.head = QLabel()
        self.head.setWordWrap(True)
        self.sub = QLabel()
        self.sub.setWordWrap(True)
        self.sub.setStyleSheet("color: %s; font-size: 11px;" % K["dim"])
        t = QVBoxLayout()
        t.setSpacing(2)
        t.addWidget(self.head)
        t.addWidget(self.sub)
        f.addLayout(t)
        self.send_btn = text_button("Odeslat", primary=True)
        self.stop_btn = text_button("Zrušit")
        f.addWidget(self.send_btn)
        f.addWidget(self.stop_btn)
        self.layout().addWidget(hline())
        self.layout().addWidget(foot)
        flat(v.parentWidget())
        flat(foot)

        self.mesh.currentIndexChanged.connect(lambda _: self._set("mesh", self.mesh.currentData()))
        self.turb.currentIndexChanged.connect(lambda _: self._set("turb", self.turb.currentData()))
        self.bolt.currentIndexChanged.connect(lambda _: self._set("bolt", self.bolt.currentData()))
        self.check_btn.clicked.connect(step.check_geometry)
        self.send_btn.clicked.connect(lambda: step.send(self.window()))
        self.stop_btn.clicked.connect(step.cancel)
        for sig in (step.carsChanged, step.setupChanged, step.connChanged, step.busyChanged):
            sig.connect(self.refresh)
        self.refresh()

    def _field(self, key, label, unit, inc, dec, tip=""):
        lo, hi = cc.LIMITS[key]
        f = Field(label, unit, lo, hi, inc, dec)
        if tip:
            f.setToolTip(tip)
        f.edited.connect(lambda val, k=key: self._set(k, int(val) if k == "np" else float(val)))
        self.fields[key] = f
        self.v.addWidget(f)

    def _set(self, key, val):
        if not self._load:
            self.step.set_value(key, val)

    def _speeds(self):
        on = [v for v, b in self.speed.items() if b.isChecked()]
        if not on:                                   # aspoň jedna rychlost
            on = [cc.FIRST_SPEED]
        self.step.set_value("speeds", on)
        self.refresh()

    def set_rules(self, results):
        """Výsledek kontroly pravidel zobrazeného auta (počítá ho hlavní okno)."""
        self._rules = results
        self._show_rules()

    def _show_rules(self):
        from . import rules
        res = self._rules
        if not res:
            self.rules.setText("Pravidla soutěže: kontroluji…")
            return
        _st, nf, nw = rules.summary(res)
        if not nf and not nw:
            self.rules.setText("Pravidla soutěže: splněná.")
            return
        parts = ([plural(nf, "porušené", "porušená", "porušených")] if nf else []) + (
            [plural(nw, "varování", "varování", "varování")] if nw else [])
        self.rules.setText('Pravidla soutěže: <a href="r" style="color:%s;">%s</a>' % (
            K["red"] if nf else K["amber"], ", ".join(parts)))

    def refresh(self):
        st, s = self.step, self.step.setup()
        self._load = True
        for v, b in self.speed.items():
            b.setChecked(v in s["speeds"])
        for w, key in ((self.mesh, "mesh"), (self.turb, "turb"), (self.bolt, "bolt")):
            i = w.findData(s[key])
            if i >= 0 and i != w.currentIndex():
                w.setCurrentIndex(i)
        for key, f in self.fields.items():
            if not f.spin.hasFocus() or abs(f.spin.value() - s[key]) > 1e-9:
                f.set_value(s[key])
        self._load = False
        a = cc.air(s)
        self.air.setText("Hustota %s kg/m³, dynamický tlak při 35 m/s %d Pa." % (
            ce.num(a["density"], 3), round(0.5 * a["density"] * 35.0 ** 2)))
        self._show_car()
        self._show_foot(s)

    def _show_car(self):
        st = self.step
        c = st.car() if st.active else None
        self.car_head.setText("Vybrané auto" if c is None else "Vybrané auto: %s" % c["model"])
        self._show_rules()
        r = st.checks.get(st.check_key()) if c is not None else None
        busy = st.busy is not None and st.busy["kind"] == "check"
        if busy:
            self.geo.setText("Geometrie: %s" % st.busy["text"])
        elif r is None:
            self.geo.setText("Geometrie: zatím nezkontrolovaná.")
        else:
            lines = ['<span style="color:%s">%s</span>' % (K["red"], t) for t in r["errors"]]
            if not lines:
                lines.append("Geometrie: karoserie je uzavřená, auto jde spočítat.")
                lines.append("Čelní plocha %s cm², zakryje %s %% průřezu tunelu." % (
                    ce.num(r["frontal"] / 100.0, 0), ce.num(100.0 * r["frontal"] / (cc.TUNNEL_W * cc.TUNNEL_H), 1)))
            lines += ['<span style="color:%s">%s</span>' % (K["amber"], t) for t in r["warnings"]]
            self.geo.setText("<br>".join(lines))
        self.check_btn.setEnabled(c is not None and st.busy is None)
        self.check_btn.setText("Kontroluji…" if busy else "Zkontrolovat znovu" if r else "Zkontrolovat geometrii")

    def _show_foot(self, s):
        st = self.step
        if not st.active:                            # panel není vidět, auta z projektu se ještě nečetla
            return
        why, busy, n = st.blocker(), st.busy, len(st.checked())
        usual = cbt.mesh_preset(s["mesh"])["cells"]
        cells = max(st.cells(c).get(s["mesh"]) or usual for c in st.checked() or [st.car()])     # největší auto
        e = cbt.estimate(s, cells=cells)
        self.send_btn.setText("Odeslat %s" % plural(n, "auto", "auta", "aut") if n else "Odeslat")
        if busy is not None:
            self.head.setText({"check": "Kontroluji geometrii", "send": "Odesílám dávku"}.get(busy["kind"])
                              or cbt.KIND_NAME[busy["kind"]])
            self.sub.setText(busy["text"])
        elif why:
            self.head.setText(why)
            self.sub.setText("Jedno auto: %s." % cost_text(e))
        else:
            p = st.plan()[0]
            e = cbt.estimate(s, nodes=min(p["on"].values()), cells=cells)
            self.head.setText("%s na %s, asi %s" % (
                plural(n, "auto", "auta", "aut"), plural(sum(map(len, p["groups"])), "uzlu", "uzlech", "uzlech"),
                ce.hours_text(p["hours"])))
            self.sub.setText("Jedno auto: %s." % cost_text(e))
        self.head.setStyleSheet("color: %s;" % (K["text"] if not why or busy else K["muted"]))
        can = busy is not None and busy["cancel"] is not None and not busy["cancel"].is_set()
        self.stop_btn.setVisible(can or (busy is not None and busy["kind"] != "check"))
        self.stop_btn.setEnabled(can)
        self.send_btn.setVisible(busy is None)
        self.send_btn.setEnabled(not why)
        self.send_btn.setToolTip(why)
