"""Tab Odeslání: připojení na Chronos, výběr uzlů, příprava a spuštění dávky, sledování běhu.

Postup převzatý z Fluent Configuratoru a HotWing Traineru: přihlašovací uzel přes SSH (paramiko), heslo jen
v OS keyringu, stav uzlů z `chronos status`, výpočet na uzlu `ssh nXX nohup ...` (Chronos nemá plánovač).
"""
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from . import cfd_batch as cb
from . import cluster as clmod
from .theme import K
from .widgets import mono_font, ui_font

CONN = {"cluster": None}      # spojení sdílené taby (a dalším otevřením okna)

STAGE_LABEL = {None: "čeká", "meshing": "síť", "solving": "výpočet", "packing": "balí výsledky", "done": "hotovo",
               "failed": "chyba", "stopped": "zastaveno"}


def connection():
    c = CONN["cluster"]
    return c if (c is not None and c.connected) else None


class Job(QObject):
    """Funkce ve vlákně, výsledek signálem do hlavního vlákna."""
    done = Signal(object, object)       # výsledek, chyba
    progress = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn

    def start(self):
        def work():
            try:
                res = self.fn(self.progress.emit)
                self.done.emit(res, None)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.done.emit(None, e)
        threading.Thread(target=work, daemon=True).start()
        return self


def section(text):
    lab = QLabel(text.upper())
    lab.setFont(ui_font(7.5, QFont.DemiBold))
    lab.setStyleSheet("color: %s; letter-spacing: 1px; padding-top: 6px;" % K["dim"])
    return lab


def table(headers, stretch=0):
    from .cooling_dialog import TABLE_CSS
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setFont(mono_font(8.5))
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.Stretch)
    t.verticalHeader().setDefaultSectionSize(24)
    t.setStyleSheet(TABLE_CSS)
    return t


def hint(text):
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setStyleSheet("color: %s;" % K["dim"])
    return lab


class SendTab(QWidget):
    changed = Signal()
    batchStarted = Signal(str)

    def __init__(self, ctrl, setup_tab, parent=None):
        super().__init__(parent)
        self.ctrl, self.setup_tab = ctrl, setup_tab
        self.settings = ctrl.cooling_cfd
        self.jobs = []
        self.nodes = []
        self.batches = []
        self._closing = False
        self._test_busy = False
        cs = self.settings.setdefault("cluster", {})
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 10, 18, 12)
        root.setSpacing(8)

        # --- připojení
        root.addWidget(section("Připojení na Chronos"))
        cr = QHBoxLayout()
        cr.setSpacing(8)
        from . import local_settings as ls
        ls.remove("cluster/ansys_license")       # licenci už aplikace neposílá (bere ji Fluent z nastavení clusteru)
        self.host = QLineEdit(cs.get("host") or ls.get("cluster/host") or clmod.DEFAULT_HOST)
        self.host.setPlaceholderText("adresa přihlašovacího uzlu")
        self.host.setMinimumWidth(220)
        self.user = QLineEdit(cs.get("user") or "")
        self.user.setPlaceholderText("uživatel")
        self.user.setFixedWidth(130)
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.Password)
        self.pw.setFixedWidth(160)
        self.remember = QCheckBox("Uložit heslo do systému")
        self.remember.setToolTip("Heslo se uloží jen do správce hesel Windows (keyring), nikdy do souboru projektu.")
        self.remember.setChecked(bool(cs.get("remember", True)))
        self.conn_btn = QPushButton("Připojit")
        self.conn_btn.setProperty("primary", True)
        self.disc_btn = QPushButton("Odpojit")
        self.conn_state = QLabel()
        for w in (QLabel("Server"), self.host, QLabel("Uživatel"), self.user, QLabel("Heslo"), self.pw, self.remember,
                  self.conn_btn, self.disc_btn):
            cr.addWidget(w)
        cr.addWidget(self.conn_state, 1)
        root.addLayout(cr)
        lr = QHBoxLayout()
        lr.setSpacing(8)
        lr.addWidget(hint("Je potřeba VPN fakulty. Server se ukládá jen v tomto počítači, heslo jen ve správci hesel "
                          "Windows (načte se i z Fluent Configuratoru a HotWing Traineru). Licenci ANSYS bere Fluent "
                          "z nastavení clusteru."), 1)
        root.addLayout(lr)

        grid = QGridLayout()
        grid.setHorizontalSpacing(22)
        root.addLayout(grid, 1)

        # --- uzly
        col1 = QVBoxLayout()
        col1.addWidget(section("Uzly"))
        self.node_table = table(["", "Uzel", "Stav", "Zátěž", "Kdo / co"], stretch=4)
        self.node_table.setMinimumWidth(360)
        col1.addWidget(self.node_table, 1)
        nr = QHBoxLayout()
        self.node_btn = QPushButton("Obnovit stav uzlů")
        nr.addWidget(self.node_btn)
        nr.addStretch(1)
        col1.addLayout(nr)
        col1.addWidget(hint("Zaškrtnutí nic nerezervuje – těsně před spuštěním se stav ověří znovu a obsazené uzly "
                            "se vynechají. Každý uzel počítá jeden návrh na všech jádrech, další návrhy si bere "
                            "postupně."))
        grid.addLayout(col1, 0, 0)

        # --- dávka
        col2 = QVBoxLayout()
        col2.addWidget(section("Nová dávka"))
        self.sel_label = QLabel()
        self.sel_label.setWordWrap(True)
        col2.addWidget(self.sel_label)
        mr = QHBoxLayout()
        mr.addWidget(QLabel("Síť"))
        self.mesh = QComboBox()
        for k, p in cb.MESH_PRESETS.items():
            self.mesh.addItem(p["label"], k)
        self.mesh.setCurrentIndex(max(0, self.mesh.findData(self.settings.get("mesh", "standard"))))
        mr.addWidget(self.mesh, 1)
        mr.addSpacing(12)
        mr.addWidget(QLabel("Jader na uzel"))
        self.np = QSpinBox()
        self.np.setRange(1, 64)
        self.np.setValue(int(self.settings.get("np", 12)))
        self.np.setFixedWidth(70)
        mr.addWidget(self.np)
        col2.addLayout(mr)
        self.mesh_info = hint("")
        col2.addWidget(self.mesh_info)
        self.estimate = QLabel()
        self.estimate.setStyleSheet("color: %s;" % K["muted"])
        self.estimate.setWordWrap(True)
        col2.addWidget(self.estimate)
        sr = QHBoxLayout()
        self.send_btn = QPushButton("Připravit a odeslat dávku")
        self.send_btn.setProperty("primary", True)
        sr.addWidget(self.send_btn)
        self.test_btn = QPushButton("Testovací dávka")
        self.test_btn.setToolTip(
            "Ověří na clusteru, že všechno funguje: první zaškrtnutý návrh na prvním zaškrtnutém volném uzlu, "
            "hrubá síť, jedna rychlost,\nzkrácený ustálený výpočet a krátký nestacionární dopočet se zkouškou "
            "obnovy po divergenci a opatrného opakování (asi 1 h).\nVýsledek se stáhne do vlastní složky "
            "cfd_tests/ a nezapočítává se do srovnání návrhů.")
        self.test_dl_btn = QPushButton("Stáhnout výsledek testu")
        self.test_dl_btn.setToolTip(
            "Stáhne podklady poslední testovací dávky (logy, summary.json, probe.json, env.txt, exporty) do "
            "cfd_tests/<id>/cluster/ a vyhodnotí je.\nKdyž test ještě běží, stáhne dosavadní logy.")
        sr.addWidget(self.test_btn)
        sr.addWidget(self.test_dl_btn)
        sr.addStretch(1)
        col2.addLayout(sr)
        self.test_info = hint("")
        col2.addWidget(self.test_info)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(mono_font(8))
        self.log.setStyleSheet("background: %s; border: 1px solid %s;" % (K["bg"], K["line"]))
        col2.addWidget(self.log, 1)
        grid.addLayout(col2, 0, 1)

        # --- běžící dávky
        col3 = QVBoxLayout()
        col3.addWidget(section("Dávky na clusteru"))
        br = QHBoxLayout()
        self.batch_combo = QComboBox()
        br.addWidget(self.batch_combo, 1)
        self.status_btn = QPushButton("Obnovit stav")
        self.resume_btn = QPushButton("Spustit / dopočítat")
        self.resume_btn.setToolTip("Spustí vybranou dávku na zaškrtnutých volných uzlech (vlevo): vezme si návrhy, "
                                   "které ještě nikdo nepočítal, a znovu spočítá ty, které skončily chybou nebo "
                                   "zastavením, nebo jejichž uzel přestal běžet. Běžící návrhy se nezdvojí. Hodí se, "
                                   "když byly při odeslání všechny uzly obsazené nebo se uvolnil další uzel.")
        self.recalc_btn = QPushButton("Přepočítat")
        self.stop_btn = QPushButton("Zastavit dávku")
        br.addWidget(self.status_btn)
        br.addWidget(self.resume_btn)
        br.addWidget(self.recalc_btn)
        br.addWidget(self.stop_btn)
        col3.addLayout(br)
        self.batch_info = QLabel()
        self.batch_info.setStyleSheet("color: %s;" % K["muted"])
        self.batch_info.setWordWrap(True)
        col3.addWidget(self.batch_info)
        self.item_table = table(["Návrh", "Stav", "Uzel", "Fáze", "Iterace", "Čas"], stretch=0)
        col3.addWidget(self.item_table, 1)
        self.auto = QCheckBox("Obnovovat každou minutu")
        col3.addWidget(self.auto)
        grid.addLayout(col3, 0, 2)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 4)
        grid.setColumnStretch(2, 5)

        self.conn_btn.clicked.connect(self.connect)
        self.disc_btn.clicked.connect(self.disconnect)
        self.node_btn.clicked.connect(self.refresh_nodes)
        self.send_btn.clicked.connect(self.send)
        self.test_btn.clicked.connect(self.run_test)
        self.test_dl_btn.clicked.connect(self.download_test)
        self.status_btn.clicked.connect(self.refresh_status)
        self.stop_btn.clicked.connect(self.stop_batch)
        self.resume_btn.clicked.connect(self.resume_batch)
        self.recalc_btn.clicked.connect(self.recompute_batch)
        self.batch_combo.currentIndexChanged.connect(self._batch_selected)
        self.mesh.currentIndexChanged.connect(self._opts_changed)
        self.np.valueChanged.connect(self._opts_changed)
        self.timer = QTimer(self, interval=60000, timeout=self._auto_refresh)
        self.auto.toggled.connect(lambda on: self.timer.start() if on else self.timer.stop())
        self.setup_tab.changed.connect(self._update_summary)
        self._update_conn()
        self.reload_batches()
        self._update_summary()

    # ------------------------------------------------------------ pomocné
    def say(self, text):
        self.log.appendPlainText("[%s] %s" % (time.strftime("%H:%M:%S"), text))

    def run_job(self, fn, done, progress=None):
        j = Job(fn, self)
        self.jobs.append(j)

        def fin(res, err):
            if j in self.jobs:
                self.jobs.remove(j)
            if not self._closing:
                done(res, err)
        j.done.connect(fin)
        j.progress.connect(progress or self.say)
        return j.start()

    def activated(self):
        self._update_summary()

    def _opts_changed(self, *_):
        self.settings["mesh"] = self.mesh.currentData()
        self.settings["np"] = self.np.value()
        self.changed.emit()
        self._update_summary()

    def _update_summary(self):
        sel = self.setup_tab.checked()
        speeds = cb.cc.merged_setup(self.settings)["speeds"]
        self.sel_label.setText("Do dávky jde %d návrhů (zaškrtnuté v Nastavení), %d rychlosti: %s"
                               % (len(sel), len(speeds), ", ".join(c["label"] for c in sel[:6])
                                  + (" …" if len(sel) > 6 else "")))
        p = cb.MESH_PRESETS[self.mesh.currentData()]
        sz, bl = p["size"], p["bl"]
        self.mesh_info.setText("Povrch %g–%g mm, zakřivení %g°, %d buňky v mezeře; mezní vrstva %d vrstev, první "
                               "%g mm, růst %g; výplň poly-hexcore." % (sz["min"], sz["max"], sz["angle"], sz["gap"],
                                                                         bl["layers"], bl["first"], bl["rate"]))
        per = {"coarse": 12, "standard": 45, "fine": 110}[self.mesh.currentData()] * max(1, len(speeds)) / 3.0
        per *= 12.0 / max(1, self.np.value())
        nodes = max(1, len(self.checked_nodes()) or 1)
        total = per * len(sel) / nodes
        self.estimate.setText("Odhad: ~%.0f min na návrh, celá dávka ~%.1f h na %d uzlech (hrubý odhad, zpřesní se "
                              "po prvních výsledcích)." % (per, total / 60.0, nodes))
        self.send_btn.setEnabled(bool(sel) and connection() is not None)
        self.test_btn.setEnabled(bool(sel) and connection() is not None and self.ctrl.platform is not None
                                 and not self._test_busy)

    # ------------------------------------------------------------ připojení
    def _update_conn(self):
        c = connection()
        if c is not None:
            self.conn_state.setText("  online  ")
            self.conn_state.setStyleSheet("background: %s; color: #06120A; font-weight: 600; border-radius: 3px;"
                                          % K["acc"])
            self.conn_state.setSizePolicy(self.conn_state.sizePolicy())
        else:
            self.conn_state.setText("nepřipojeno")
            self.conn_state.setStyleSheet("color: %s;" % K["dim"])
        on = c is not None
        self.conn_btn.setEnabled(not on)
        self.disc_btn.setEnabled(on)
        for b in (self.node_btn, self.status_btn, self.stop_btn, self.resume_btn):
            b.setEnabled(on)
        self._update_recalc()
        self._update_test()
        self._update_summary()

    def connect(self):
        host, user = self.host.text().strip(), self.user.text().strip()
        if not host or not user:
            QMessageBox.information(self, "Chronos", "Vyplň server a uživatele.")
            return
        pw = self.pw.text() or clmod.load_password(host, user)
        if not pw:
            QMessageBox.information(self, "Chronos", "Zadej heslo (uložené heslo pro tento účet není).")
            return
        remember = self.remember.isChecked() and bool(self.pw.text())
        self.settings["cluster"] = {"host": host, "user": user, "remember": self.remember.isChecked()}
        from . import local_settings as ls
        ls.put("cluster/host", host)
        self.changed.emit()
        self.conn_btn.setEnabled(False)
        self.say("Připojuji %s@%s…" % (user, host))

        def work(progress):
            c = clmod.Cluster(host, user, pw)
            c.connect()
            if remember:
                clmod.save_password(host, user, pw)
            return c

        def done(c, err):
            self.pw.clear()
            if err is not None:
                self.say("Připojení selhalo: %s" % err)
                QMessageBox.warning(self, "Chronos", str(err))
            else:
                CONN["cluster"] = c
                self.say("Připojeno.")
                self.refresh_nodes()
                self.refresh_status()
                self.refresh_test()
            self._update_conn()
        self.run_job(work, done)

    def disconnect(self):
        c = CONN["cluster"]
        CONN["cluster"] = None
        if c is not None:
            threading.Thread(target=c.logout, daemon=True).start()
        self.say("Odpojeno.")
        self._update_conn()

    # ------------------------------------------------------------ uzly
    def checked_nodes(self):
        out = []
        for r in range(self.node_table.rowCount()):
            w = self.node_table.cellWidget(r, 0)
            if w is not None and w.findChild(QCheckBox).isChecked():
                out.append(self.node_table.item(r, 1).text())
        return out

    def refresh_nodes(self):
        c = connection()
        if c is None:
            return
        self.node_btn.setEnabled(False)

        def done(res, err):
            self.node_btn.setEnabled(True)
            if err is not None:
                self.say("Stav uzlů nejde načíst: %s" % err)
                return
            nodes, text, used = res
            self.nodes = nodes
            self._fill_nodes()
            self.say("Stav uzlů (%s): %d volných z %d" % (used, sum(n["state"] == "free" for n in nodes), len(nodes)))
        self.run_job(lambda p: c.node_status(), done)

    def _fill_nodes(self):
        want = set(self.settings.get("nodes") or [])
        t = self.node_table
        t.setRowCount(len(self.nodes))
        col = {"free": K["acc"], "busy": K["amber"], "dead": K["red"], "fem": K["dim"]}
        lab = {"free": "volný", "busy": "obsazený", "dead": "mimo provoz", "fem": "jen FEM", "?": "?"}
        for r, n in enumerate(self.nodes):
            box = QCheckBox()
            box.setChecked(n["node"] in want and n["state"] == "free")
            box.setEnabled(n["state"] == "free")
            box.toggled.connect(self._nodes_changed)
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(6, 0, 0, 0)
            h.addWidget(box)
            t.setCellWidget(r, 0, w)
            for ci, val in enumerate((n["node"], lab.get(n["state"], n["state"]),
                                      "" if n.get("load") is None else "%.2f" % n["load"], n.get("who", "")), 1):
                it = QTableWidgetItem(val)
                if ci == 2:
                    it.setForeground(Qt.GlobalColor.white)
                    from PySide6.QtGui import QColor
                    it.setForeground(QColor(col.get(n["state"], K["muted"])))
                t.setItem(r, ci, it)
        self._update_summary()

    def _nodes_changed(self, *_):
        self.settings["nodes"] = self.checked_nodes()
        self.changed.emit()
        self._update_summary()

    # ------------------------------------------------------------ odeslání
    def send(self):
        c = connection()
        sel = self.setup_tab.checked()
        nodes = self.checked_nodes()
        if c is None or not sel:
            return
        if not nodes:
            QMessageBox.information(self, "Chronos", "Zaškrtni aspoň jeden volný uzel.")
            return
        mesh = self.mesh.currentData()
        npn = self.np.value()
        if QMessageBox.question(self, "Odeslat dávku",
                                "Odeslat %d návrhů na Chronos a spustit síť a výpočet na uzlech %s (%d jader na uzel)?"
                                % (len(sel), ", ".join(nodes), npn)) != QMessageBox.Yes:
            return
        self.send_btn.setEnabled(False)
        ctrl, setup = self.ctrl, self.settings

        def work(progress):
            progress("Připravuji soubory (%d návrhů, síť %s)…" % (len(sel), cb.MESH_PRESETS[mesh]["label"]))
            batch = cb.prepare_batch(ctrl, sel, setup, mesh, progress=progress)
            progress("Dávka %s připravena lokálně: %s" % (batch["id"], cb.os.path.join(cb.LOCAL_ROOT, batch["id"])))
            cb.upload_batch(c, batch, progress=progress)
            progress("Nahráno do %s a %s/<model>/%s" % (batch["remote_dir"], cb.REMOTE_ROOT, batch["id"]))
            # čerstvý stav uzlů těsně před spuštěním
            fresh, _, _ = c.node_status()
            free = {n["node"] for n in fresh if n["state"] == "free"}
            use = [n for n in nodes if n in free]
            skipped = [n for n in nodes if n not in free]
            if skipped:
                progress("Mezitím obsazené uzly vynechány: %s" % ", ".join(skipped))
            if not use:
                raise clmod.ClusterError("Žádný ze zvolených uzlů už není volný – dávka je nahraná. Spusť ji později "
                                         "tlačítkem Spustit / dopočítat (vpravo), až se uzel uvolní.")
            started, errors = cb.start_batch(c, batch, use, npn)
            for e in errors:
                progress("Uzel nespuštěn: %s" % e)
            cb.save_batch(batch)
            return batch, started

        def done(res, err):
            self.send_btn.setEnabled(True)
            if err is not None:
                self.say("CHYBA: %s" % err)
                QMessageBox.warning(self, "Odeslání dávky", str(err))
                self.reload_batches()
                return
            batch, started = res
            self.say("Dávka %s běží na uzlech: %s" % (batch["id"], ", ".join(started) or "žádný"))
            self.reload_batches(select=batch["id"])
            self.batchStarted.emit(batch["id"])
            self.refresh_status()
        self.run_job(work, done)

    # ------------------------------------------------------------ stav dávek
    def reload_batches(self, select=None):
        self.batches = cb.list_batches()
        cur = select or (self.batch_combo.currentData() if self.batch_combo.count() else None)
        self.batch_combo.blockSignals(True)
        self.batch_combo.clear()
        for b in self.batches:
            kind = (b.get("source") or {}).get("kind")
            self.batch_combo.addItem("%s · %d návrhů · síť %s%s" % (
                b["id"], len(b["items"]), b.get("mesh", ""),
                {"novy_heatbox": " · nový heatbox do starých",
                 "prepocet": " · přepočet %s" % ", ".join((b.get("source") or {}).get("from", []))}.get(kind, "")),
                b["id"])
        i = self.batch_combo.findData(cur) if cur else 0
        self.batch_combo.setCurrentIndex(max(0, i))
        self.batch_combo.blockSignals(False)
        self._batch_selected()

    def batch(self):
        bid = self.batch_combo.currentData()
        return next((b for b in self.batches if b["id"] == bid), None)

    def _update_recalc(self):
        """Přepočítat jde jen dávku s novým heatboxem (hotend); starší má Přepočítat s novým heatboxem."""
        from . import cfd_rerun
        b = self.batch()
        ok = b is not None and cfd_rerun.batch_compatible(b)
        self.recalc_btn.setEnabled(ok and connection() is not None and self.ctrl.platform is not None)
        if b is not None and not ok:
            tip = ("Dávka je počítaná se starým heatboxem (prázdná dutina) – pro ni je v Nastavení tlačítko "
                   "Přepočítat s novým heatboxem.")
        else:
            tip = ("Spočítá vybranou dávku znovu jako novou dávku se stejnými návrhy, rychlostmi, nastavením a sítí, "
                   "ale s aktuálními skripty a heatboxem z této verze aplikace (nová síť i výpočet). Spustí se na "
                   "zaškrtnutých uzlech vlevo, původní výsledky zůstanou.")
        self.recalc_btn.setToolTip(tip)

    def _batch_selected(self, *_):
        b = self.batch()
        self._update_recalc()
        if b is None:
            self.batch_info.setText("Zatím žádná dávka.")
            self.item_table.setRowCount(0)
            return
        self.batch_info.setText("Vytvořeno %s · uzly %s · %s" % (b.get("created", ""), ", ".join(b.get("nodes") or [])
                                                                 or "nespuštěno", b["remote_dir"]))
        self._fill_items(b, b.get("last_status") or {})

    def _fill_items(self, b, st):
        items = st.get("items") or {}
        t = self.item_table
        t.setRowCount(len(b["items"]))
        now = time.time()
        for r, it in enumerate(b["items"]):
            s = items.get(it["slug"]) or {}
            state = s.get("state") or {}
            stage = state.get("stage") if isinstance(state, dict) else None
            label = STAGE_LABEL.get(stage, stage or "čeká")
            if stage is None and s.get("claimed"):
                label = "spouští se"
            if stage == "done" and cb.diverged_item(s):
                label = "diverguje"
            t0 = state.get("start") if isinstance(state, dict) else None
            t1 = state.get("end") if isinstance(state, dict) else None
            dur = "" if not t0 else "%d min" % (((t1 or now) - t0) / 60)
            vals = (it["label"], label, s.get("claimed", ""), s.get("phase", ""), s.get("iter", ""), dur)
            for ci, val in enumerate(vals):
                item = QTableWidgetItem(str(val))
                if ci == 1:
                    from PySide6.QtGui import QColor
                    item.setForeground(QColor({"hotovo": K["acc"], "chyba": K["red"], "zastaveno": K["amber"],
                                               "diverguje": K["amber"]}.get(label, K["text"])))
                    if label == "diverguje":
                        item.setToolTip("Výpočet doběhl, ale nestacionární dopočet divergoval (průtok není číslo). "
                                        "Spustit / dopočítat ho spočítá znovu na hotové síti.")
                    elif isinstance(state, dict) and state.get("message"):
                        item.setToolTip(state["message"])
                t.setItem(r, ci, item)

    def refresh_status(self):
        c, b = connection(), self.batch()
        if c is None or b is None:
            return
        self.status_btn.setEnabled(False)

        def work(progress):
            st = cb.batch_status(c, b)
            if "error" not in st:
                st["alive"] = cb.alive_workers(c, b, st)
            return st

        def done(st, err):
            self.status_btn.setEnabled(connection() is not None)
            if err is not None or st is None:
                self.say("Stav dávky nejde načíst: %s" % err)
                return
            if "error" in st:
                self.say("Stav dávky: %s" % st["error"])
                return
            b["last_status"] = st
            b["last_status_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
            cb.save_batch(b)
            self._fill_items(b, st)
            alive = st.get("alive") or {}
            run = [n for n, a in alive.items() if a]
            items = st.get("items") or {}
            ndone = sum(1 for s in items.values() if isinstance(s.get("state"), dict)
                        and s["state"].get("stage") == "done")
            self.batch_info.setText("Stav %s · hotovo %d/%d · běží na uzlech: %s%s" % (
                b["last_status_time"], ndone, len(b["items"]), ", ".join(run) or "nikde",
                " · ZASTAVENO" if st.get("stop") else ""))
        self.run_job(work, done)

    def _auto_refresh(self):
        if connection() is not None and self.isVisible():
            self.refresh_status()
            self.refresh_test()

    def resume_batch(self):
        c, b = connection(), self.batch()
        if c is None or b is None:
            return
        nodes = self.checked_nodes()
        if not nodes:
            QMessageBox.information(self, "Chronos", "Zaškrtni vlevo aspoň jeden volný uzel.")
            return
        npn = self.np.value()
        if QMessageBox.question(
                self, "Spustit dávku",
                "Spustit dávku %s na uzlech %s (%d jader na uzel)?\n\nNávrhy, které skončily chybou nebo zastavením, "
                "jejichž výpočet divergoval nebo jejichž uzel přestal běžet, se spočítají znovu s aktuálními skripty "
                "(hotová síť se použije)."
                % (b["id"], ", ".join(nodes), npn)) != QMessageBox.Yes:
            return
        self.resume_btn.setEnabled(False)

        def work(progress):
            progress("Zjišťuji stav dávky %s…" % b["id"])
            st = cb.batch_status(c, b)
            retry = []
            if "error" not in st:
                st["alive"] = cb.alive_workers(c, b, st)
                retry = cb.retry_items(st)
            fresh, _, _ = c.node_status()
            free = {n["node"] for n in fresh if n["state"] == "free"}
            use = [n for n in nodes if n in free]
            if not use:
                raise clmod.ClusterError("Žádný ze zvolených uzlů není volný.")
            started, errors = cb.resume_batch(c, b, use, npn, retry=retry)
            for e in errors:
                progress("Uzel nespuštěn: %s" % e)
            cb.save_batch(b)
            return started, retry

        def done(res, err):
            self.resume_btn.setEnabled(connection() is not None)
            if err is not None:
                self.say("CHYBA: %s" % err)
                QMessageBox.warning(self, "Spuštění dávky", str(err))
                return
            started, retry = res
            self.say("Dávka %s běží na uzlech: %s%s" % (b["id"], ", ".join(started) or "žádný",
                                                        (" · znovu se počítá: %s" % ", ".join(retry)) if retry else ""))
            self._batch_selected()
            self.refresh_status()
        self.run_job(work, done)

    def stop_batch(self):
        c, b = connection(), self.batch()
        if c is None or b is None:
            return
        if QMessageBox.question(self, "Zastavit dávku",
                                "Zastavit dávku %s? Rozpočítané návrhy se ukončí, další se už nespustí." % b["id"]) \
                != QMessageBox.Yes:
            return

        def done(res, err):
            self.say("Dávka %s: %s" % (b["id"], "zastavení vyžádáno" if err is None else "chyba %s" % err))
            self.refresh_status()
        self.run_job(lambda p: cb.stop_batch(c, b), done)

    # ------------------------------------------------------------ testovací dávka
    def _update_test(self):
        from . import cfd_test
        tb = cfd_test.latest()
        self.test_dl_btn.setEnabled(tb is not None and connection() is not None and not self._test_busy)
        self.test_info.setText(cfd_test.status_text(tb) if tb is not None else
                               "Testovací dávka ověří síť, výpočet i dopočet na jednom uzlu (asi 1 h) – podklady se "
                               "stáhnou do cfd_tests/.")
        self._update_summary()

    def run_test(self):
        """Testovací dávka: první zaškrtnutý návrh na prvním zaškrtnutém uzlu, který je těsně před spuštěním volný."""
        from . import cfd_test
        c, sel = connection(), self.setup_tab.checked()
        if c is None or not sel or self.ctrl.platform is None:
            return
        nodes = self.checked_nodes()
        if not nodes:
            QMessageBox.information(self, "Testovací dávka", "Zaškrtni vlevo aspoň jeden volný uzel.")
            return
        cand, npn = sel[0], self.np.value()
        v = cfd_test.test_speed(self.settings)
        if QMessageBox.question(
                self, "Testovací dávka",
                "Spustit testovací dávku na uzlu %s (%d jader)?\n\nNávrh: %s%s\nRychlost %g m/s, síť %s, zkrácený "
                "ustálený výpočet (nejvýš %d iterací) a krátký nestacionární dopočet: Coupled, prodloužení okna, "
                "umělá divergence se zkouškou obnovy ustáleného řešení a opatrné opakování. Skripty jsou z této "
                "verze aplikace.\n\nTrvá zhruba 1 h. Výsledek stáhneš tlačítkem Stáhnout výsledek testu (složka "
                "cfd_tests/), do srovnání návrhů se nezapočítává."
                % (nodes[0] if len(nodes) == 1 else "%s (nebo další zaškrtnutý, když bude obsazený)" % nodes[0], npn,
                   cand["label"], " (z %d zaškrtnutých se testuje první)" % len(sel) if len(sel) > 1 else "",
                   v, cb.MESH_PRESETS[cfd_test.MESH]["label"], cfd_test.ITER["max"])) != QMessageBox.Yes:
            return
        self._test_busy = True
        self._update_test()
        ctrl, setup = self.ctrl, self.settings

        def work(progress):
            fresh, _, _ = c.node_status()
            free = {n["node"] for n in fresh if n["state"] == "free"}
            node = next((n for n in nodes if n in free), None)
            if node is None:
                raise clmod.ClusterError("Žádný ze zaškrtnutých uzlů (%s) není volný." % ", ".join(nodes))
            batch = cfd_test.prepare_test(ctrl, cand, setup, progress=progress)
            cfd_test.start_test(c, batch, node, npn, progress=progress)
            return batch, node

        def done(res, err):
            self._test_busy = False
            if err is not None:
                self.say("CHYBA testu: %s" % err)
                QMessageBox.warning(self, "Testovací dávka", str(err))
            else:
                batch, node = res
                self.say("Testovací dávka %s běží na uzlu %s (%s)." % (batch["id"], node, batch["items"][0]["label"]))
            self._update_test()
            self.refresh_test()
        self.run_job(work, done)

    def refresh_test(self):
        """Stav poslední testovací dávky (jen když ještě běží)."""
        from . import cfd_test
        c, tb = connection(), cfd_test.latest()
        if c is None or tb is None or self._test_busy or not cfd_test.running(tb):
            return

        def done(res, err):
            if err is None:
                self._update_test()
        self.run_job(lambda p: cfd_test.refresh(c, tb), done)

    def download_test(self):
        from . import cfd_test
        c, tb = connection(), cfd_test.latest()
        if c is None or tb is None:
            return
        self._test_busy = True
        self._update_test()

        def work(progress):
            progress("Test %s: zjišťuji stav…" % tb["id"])
            st = cfd_test.refresh(c, tb)
            if "error" in st:
                progress("Stav testu nejde načíst: %s" % st["error"])
            folder, n = cfd_test.download(c, tb, progress=progress)
            progress("Test %s: staženo %d souborů do %s" % (tb["id"], n, folder))
            return cfd_test.evaluate(tb)

        def done(res, err):
            self._test_busy = False
            self._update_test()
            if err is not None:
                self.say("CHYBA stažení testu: %s" % err)
                QMessageBox.warning(self, "Výsledek testu", str(err))
                return
            verdict, lines = res
            self.say("Test %s: %s (%d kontrol, report.txt)" % (tb["id"], verdict, len(lines)))
            TestReportDialog(tb, self).exec()
        self.run_job(work, done)

    def _upload_start(self, c, batch, nodes, npn, progress):
        """Nahraje připravenou dávku a spustí ji na zvolených uzlech, které jsou těsně před spuštěním volné."""
        cb.upload_batch(c, batch, progress=progress)
        progress("Nahráno do %s a %s/<model>/%s" % (batch["remote_dir"], cb.REMOTE_ROOT, batch["id"]))
        fresh, _, _ = c.node_status()
        free = {n["node"] for n in fresh if n["state"] == "free"}
        use = [n for n in nodes if n in free]
        if [n for n in nodes if n not in free]:
            progress("Mezitím obsazené uzly vynechány: %s" % ", ".join(n for n in nodes if n not in free))
        if not use:
            cb.save_batch(batch)
            raise clmod.ClusterError("Žádný ze zvolených uzlů už není volný – dávka %s je nahraná. Spusť ji "
                                     "později tlačítkem Spustit / dopočítat, až se uzel uvolní." % batch["id"])
        started, errors = cb.start_batch(c, batch, use, npn)
        for e in errors:
            progress("Uzel nespuštěn: %s" % e)
        cb.save_batch(batch)
        return started

    def recompute_batch(self):
        """Vybraná dávka (s novým heatboxem) znovu s aktuálními skripty jako nová dávka."""
        from . import cfd_rerun
        c, b = connection(), self.batch()
        if c is None or b is None or self.ctrl.platform is None:
            return
        if not cfd_rerun.batch_compatible(b):
            QMessageBox.information(self, "Přepočítat", "Dávka %s je počítaná se starým heatboxem – použij v Nastavení "
                                    "Přepočítat s novým heatboxem." % b["id"])
            return
        nodes = self.checked_nodes()
        if not nodes:
            QMessageBox.information(self, "Chronos", "Zaškrtni vlevo aspoň jeden volný uzel.")
            return
        npn = self.np.value()
        st = b.get("setup") or {}
        if QMessageBox.question(
                self, "Přepočítat dávku",
                "Spočítat dávku %s (%d návrhů, %s m/s, síť %s) znovu s aktuálními skripty a heatboxem?\n\n"
                "Vznikne nová dávka – nová síť i výpočet – a spustí se na uzlech %s (%d jader na uzel). Původní "
                "výsledky zůstanou." % (b["id"], len(b["items"]), ", ".join("%g" % v for v in st.get("speeds") or []),
                                        cb.MESH_PRESETS.get(b.get("mesh"), {}).get("label", b.get("mesh")),
                                        ", ".join(nodes), npn)) != QMessageBox.Yes:
            return
        self.recalc_btn.setEnabled(False)
        ctrl = self.ctrl
        self.say("Přepočet dávky %s s aktuálními skripty…" % b["id"])

        def work(progress):
            batch, skipped = cfd_rerun.recompute(b, ctrl.platform, progress=progress)
            for lab, why in skipped:
                progress("Vynecháno: %s – %s" % (lab, why))
            progress("Dávka %s připravena lokálně (%d návrhů)" % (batch["id"], len(batch["items"])))
            return batch, self._upload_start(c, batch, nodes, npn, progress), skipped

        def done(res, err):
            self.reload_batches()
            self._update_recalc()
            if err is not None:
                self.say("CHYBA: %s" % err)
                QMessageBox.warning(self, "Přepočítat dávku", str(err))
                return
            batch, started, skipped = res
            self.say("Dávka %s (přepočet %s) běží na uzlech: %s" % (batch["id"], b["id"], ", ".join(started) or "žádný"))
            if skipped:
                QMessageBox.warning(self, "Přepočítat dávku", "Některé návrhy nešly připravit a v dávce nejsou:\n\n"
                                    + "\n".join("• %s – %s" % x for x in skipped))
            self.reload_batches(select=batch["id"])
            self.batchStarted.emit(batch["id"])
            self.refresh_status()
        self.run_job(work, done)

    # ------------------------------------------------------------ přepočet starých výsledků s novým heatboxem
    def rerun_old(self):
        """Dialog: stažené výsledky -> nová tepelná dávka se stejnou geometrií kanálů a novým heatboxem."""
        from . import cfd_rerun
        if self.ctrl.platform is None:
            return
        srcs = cfd_rerun.sources()
        if not srcs:
            QMessageBox.information(self, "Přepočet s novým heatboxem",
                                    "Žádná dávka zatím nemá stažené výsledky (stáhni je v záložce Výsledky).")
            return
        if connection() is None:
            QMessageBox.information(self, "Přepočet s novým heatboxem",
                                    "Nejdřív se připoj na Chronos (nahoře v této záložce) – nová dávka se hned "
                                    "nahraje a spustí.")
            return
        dlg = RerunDialog(self, srcs, self.window())
        if dlg.exec() != QDialog.Accepted:
            return
        sel, speeds, mesh, nodes, npn = dlg.values()
        c, ctrl, setup = connection(), self.ctrl, self.settings
        if c is None:
            return
        self.say("Přepočet s novým heatboxem: %d návrhů, rychlosti %s, síť %s, uzly %s"
                 % (len(sel), ", ".join("%g" % v for v in speeds), cb.MESH_PRESETS[mesh]["label"], ", ".join(nodes)))

        def work(progress):
            from . import cfd_rerun
            batch, skipped = cfd_rerun.prepare(sel, ctrl.platform, setup, speeds, mesh, progress=progress)
            for lab, why in skipped:
                progress("Vynecháno: %s – %s" % (lab, why))
            progress("Dávka %s připravena lokálně (%d návrhů)" % (batch["id"], len(batch["items"])))
            return batch, self._upload_start(c, batch, nodes, npn, progress), skipped

        def done(res, err):
            self.reload_batches()
            if err is not None:
                self.say("CHYBA: %s" % err)
                QMessageBox.warning(self, "Přepočet s novým heatboxem", str(err))
                return
            batch, started, skipped = res
            self.say("Dávka %s (nový heatbox) běží na uzlech: %s" % (batch["id"], ", ".join(started) or "žádný"))
            if skipped:
                QMessageBox.warning(self, "Přepočet s novým heatboxem",
                                    "Některé návrhy nešly připravit a v dávce nejsou:\n\n"
                                    + "\n".join("• %s – %s" % x for x in skipped))
            self.reload_batches(select=batch["id"])
            self.batchStarted.emit(batch["id"])
            self.refresh_status()
        self.run_job(work, done)

    def shutdown(self):
        self._closing = True
        self.timer.stop()


class RerunDialog(QDialog):
    """Přepočet stažených výsledků s novým heatboxem: které geometrie a jen nejnutnější nastavení (rychlosti, síť,
    uzly). Ostatní podmínky (vzduch, blok, šroub, vstup, dopočet) jsou z Nastavení, výstupy jako v původním výpočtu."""

    def __init__(self, send_tab, srcs, parent=None):
        super().__init__(parent)
        from .cfd_results import short_batch
        from .cooling_dialog import LIST_CSS
        self.tab, self.srcs = send_tab, srcs
        self.setWindowTitle("Přepočítat stažené výsledky s novým heatboxem")
        self.resize(800, 760)
        v = QVBoxLayout(self)
        v.setSpacing(6)
        v.addWidget(hint("Z vybraných výsledků se vezme uložená geometrie kanálů (vstupy, výstupy a stěny přesně jako "
                         "tehdy, bez ohledu na pozdější změny návrhu), starý heatbox se nahradí současným (hotend 60 °C, "
                         "dráty, šroub) na stejném místě a spustí se tepelný výpočet jako nová dávka. Původní výsledky "
                         "zůstanou."))
        v.addWidget(section("Geometrie ze stažených výsledků"))
        self.list = QListWidget()
        self.list.setStyleSheet(LIST_CSS)
        self.items = []
        seen = set()
        last = None
        for i, src in enumerate(srcs):
            if src["batch"] != last:
                last = src["batch"]
                head = QListWidgetItem("Dávka %s" % short_batch(src["batch"]))
                head.setFlags(Qt.NoItemFlags)
                head.setFont(ui_font(8.5, QFont.DemiBold))
                self.list.addItem(head)
            old = src["kind"] != "hotend"
            it = QListWidgetItem("    %s   ·  %s  ·  %s" % (src["label"], ", ".join("%g" % x for x in src["speeds"])
                                                         + " m/s", "starý heatbox" if old else "nový heatbox"))
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            # výchozí výběr: starý heatbox, každý návrh jen jednou (z nejnovější dávky)
            on = old and src["key"] not in seen
            seen.add(src["key"])
            it.setCheckState(Qt.Checked if on else Qt.Unchecked)
            it.setToolTip("%s\ndávka %s" % (src["id"], src["batch"]))
            it.setData(Qt.UserRole, i)
            self.list.addItem(it)
            self.items.append(it)
        v.addWidget(self.list, 1)
        qb = QHBoxLayout()
        for lab, fn in (("Vše", lambda: self._check(lambda s: True)), ("Nic", lambda: self._check(lambda s: False)),
                        ("Starý heatbox, každý návrh jednou", self._check_default)):
            b = QPushButton(lab)
            b.clicked.connect(fn)
            qb.addWidget(b)
        qb.addStretch(1)
        self.count = QLabel()
        qb.addWidget(self.count)
        v.addLayout(qb)
        self.list.itemChanged.connect(self._update)

        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.addWidget(QLabel("Rychlosti"), 0, 0)
        rv = QHBoxLayout()
        s = cb.cc.merged_setup(send_tab.settings)
        self.speeds = []
        for sv in cb.cc.SPEEDS:
            b = QCheckBox("%g m/s" % sv)
            b.setChecked(any(abs(float(x) - sv) < 1e-6 for x in s["speeds"]))
            b.toggled.connect(self._update)
            rv.addWidget(b)
            self.speeds.append((sv, b))
        rv.addStretch(1)
        g.addLayout(rv, 0, 1)
        g.addWidget(QLabel("Síť"), 1, 0)
        self.mesh = QComboBox()
        for k, p in cb.MESH_PRESETS.items():
            self.mesh.addItem(p["label"], k)
        self.mesh.setCurrentIndex(max(0, self.mesh.findData(send_tab.mesh.currentData())))
        g.addWidget(self.mesh, 1, 1)
        g.addWidget(QLabel("Uzly"), 2, 0, Qt.AlignTop)
        nv = QVBoxLayout()
        self.node_box = QWidget()
        self.node_grid = QGridLayout(self.node_box)
        self.node_grid.setContentsMargins(0, 0, 0, 0)
        self.node_grid.setHorizontalSpacing(14)
        self.node_grid.setColumnStretch(8, 1)          # uzly zarovnané vlevo
        self.node_checks = []
        nv.addWidget(self.node_box)
        nr = QHBoxLayout()
        self.node_btn = QPushButton("Obnovit stav uzlů")
        self.node_btn.clicked.connect(self._refresh_nodes)
        nr.addWidget(self.node_btn)
        nr.addSpacing(12)
        nr.addWidget(QLabel("Jader na uzel"))
        self.np = QSpinBox()
        self.np.setRange(1, 64)
        self.np.setValue(send_tab.np.value())
        nr.addWidget(self.np)
        nr.addStretch(1)
        nv.addLayout(nr)
        g.addLayout(nv, 2, 1)
        g.setColumnStretch(1, 1)
        v.addLayout(g)
        bolt = {"ocel": "ocelový šroub", "nerez": "nerezový šroub", "adiabaticky": "šroub nevede teplo"}
        v.addWidget(hint(("Ostatní podle Nastavení: vzduch %.1f °C, blok %.1f °C, %s, vstup Cp0 %.2f, nestacionární "
                          "dopočet %s. Výstupy mají stejný tlak jako v původním výpočtu."
                          % (s["air_T"], s["hot_T"], bolt.get(s.get("bolt"), s.get("bolt")), s["inlet"]["cp0"],
                             cb.cc.TRANSIENT_MODES.get(s["transient"]["mode"], s["transient"]["mode"])))
                         .replace(".0 °C", ",0 °C").replace("Cp0 1.", "Cp0 1,").replace("Cp0 0.", "Cp0 0,")))
        br = QHBoxLayout()
        br.addStretch(1)
        self.ok = QPushButton("Připravit, nahrát a spustit")
        self.ok.setProperty("primary", True)
        self.ok.clicked.connect(self.accept)
        cancel = QPushButton("Zrušit")
        cancel.clicked.connect(self.reject)
        br.addWidget(self.ok)
        br.addWidget(cancel)
        v.addLayout(br)
        self._fill_nodes(send_tab.nodes)
        if not send_tab.nodes:
            self._refresh_nodes()
        self._update()

    def _check(self, pred):
        self.list.blockSignals(True)
        for it in self.items:
            it.setCheckState(Qt.Checked if pred(self.srcs[it.data(Qt.UserRole)]) else Qt.Unchecked)
        self.list.blockSignals(False)
        self._update()

    def _check_default(self):
        seen = set()

        def pred(src):
            on = src["kind"] != "hotend" and src["key"] not in seen
            seen.add(src["key"])
            return on
        self._check(pred)

    def _fill_nodes(self, nodes):
        want = set(self.tab.checked_nodes() or self.tab.settings.get("nodes") or [])
        while self.node_grid.count():
            w = self.node_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.node_checks = []
        free = [n for n in nodes if n["state"] == "free"]
        for i, n in enumerate(free):
            b = QCheckBox(n["node"])
            b.setChecked(n["node"] in want)
            b.setToolTip("zátěž %s" % ("?" if n.get("load") is None else "%.2f" % n["load"]))
            b.toggled.connect(self._update)
            self.node_grid.addWidget(b, i // 8, i % 8)
            self.node_checks.append(b)
        if not free:
            lab = QLabel("žádný volný uzel" if nodes else "načítám…")
            lab.setStyleSheet("color: %s;" % K["dim"])
            self.node_grid.addWidget(lab, 0, 0)
        self._update()

    def _refresh_nodes(self):
        c = connection()
        if c is None:
            return
        self.node_btn.setEnabled(False)

        def done(res, err):
            if err is not None:
                self.tab.say("Stav uzlů nejde načíst: %s" % err)
            else:
                self.tab.nodes = res[0]
                self.tab._fill_nodes()
            try:                                   # dialog mezitím mohl být zavřený
                self.node_btn.setEnabled(True)
                if err is None:
                    self._fill_nodes(res[0])
            except RuntimeError:
                pass
        self.tab.run_job(lambda p: c.node_status(), done)

    def values(self):
        sel = [self.srcs[it.data(Qt.UserRole)] for it in self.items if it.checkState() == Qt.Checked]
        speeds = [sv for sv, b in self.speeds if b.isChecked()]
        nodes = [b.text() for b in self.node_checks if b.isChecked()]
        return sel, speeds, self.mesh.currentData(), nodes, self.np.value()

    def _update(self, *_):
        sel, speeds, _m, nodes, _np = self.values()
        self.count.setText("vybráno %d" % len(sel))
        self.ok.setEnabled(bool(sel and speeds and nodes) and connection() is not None)


class TestReportDialog(QDialog):
    """Vyhodnocení testovací dávky (report.txt) a odkaz na složku se staženými podklady."""

    def __init__(self, batch, parent=None):
        super().__init__(parent)
        import os
        from . import cfd_test
        self.folder = os.path.join(cfd_test.TEST_ROOT, batch["id"])
        self.setWindowTitle("Výsledek testu %s" % batch["id"])
        self.resize(980, 640)
        lay = QVBoxLayout(self)
        rep = os.path.join(self.folder, "report.txt")
        try:
            with open(rep, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as e:
            text = "report.txt nejde načíst: %s" % e
        lines = text.splitlines()
        verdict = next((ln.split("výsledek:")[-1].strip() for ln in lines if "výsledek:" in ln), "?")
        col = {"OK": K["acc"], "POZOR": K["amber"], "CHYBA": K["red"]}.get(verdict, K["text"])
        head = QLabel("Výsledek testu: %s" % verdict)
        head.setFont(ui_font(11, QFont.DemiBold))
        head.setStyleSheet("color: %s;" % col)
        lay.addWidget(head)
        lay.addWidget(hint("Podklady (logy, summary.json, probe.json, env.txt, exporty) jsou ve složce %s – "
                           "podle nich jde test podrobně rozebrat." % os.path.join(self.folder, "cluster")))
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setFont(mono_font(8.5))
        view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        lay.addWidget(view, 1)
        br = QHBoxLayout()
        op = QPushButton("Otevřít složku")
        op.clicked.connect(self._open)
        close = QPushButton("Zavřít")
        close.setProperty("primary", True)
        close.clicked.connect(self.accept)
        br.addWidget(op)
        br.addStretch(1)
        br.addWidget(close)
        lay.addLayout(br)

    def _open(self):
        import os
        try:
            os.startfile(self.folder)          # noqa: S606 (Windows)
        except (AttributeError, OSError):
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder))
