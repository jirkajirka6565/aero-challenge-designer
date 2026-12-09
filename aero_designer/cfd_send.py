"""Tab Odeslání: připojení na Chronos, výběr uzlů, příprava a spuštění dávky, sledování běhu.

Postup převzatý z Fluent Configuratoru a HotWing Traineru: přihlašovací uzel přes SSH (paramiko), heslo jen
v OS keyringu, stav uzlů z `chronos status`, výpočet na uzlu `ssh nXX nohup ...` (Chronos nemá plánovač).
"""
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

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
        cs = self.settings.setdefault("cluster", {})
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 10, 18, 12)
        root.setSpacing(8)

        # --- připojení
        root.addWidget(section("Připojení na Chronos"))
        cr = QHBoxLayout()
        cr.setSpacing(8)
        from . import local_settings as ls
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
        self.lic = QLineEdit(ls.get("cluster/ansys_license"))
        self.lic.setPlaceholderText("port@server")
        self.lic.setFixedWidth(260)
        self.lic.setToolTip("Licenční server ANSYS pro Fluent na clusteru (proměnná ANSYSLMD_LICENSE_FILE), např. "
                            "1055@server.\nUkládá se jen v tomto počítači. Prázdné = Fluent použije své nastavení "
                            "na clusteru.")
        self.lic.editingFinished.connect(lambda: ls.put("cluster/ansys_license", self.lic.text().strip()))
        lr.addWidget(QLabel("Licence ANSYS"))
        lr.addWidget(self.lic)
        lr.addWidget(hint("Je potřeba VPN fakulty. Server a licence se ukládají jen v tomto počítači, heslo jen ve "
                          "správci hesel Windows (načte se i z Fluent Configuratoru a HotWing Traineru)."), 1)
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
        sr.addStretch(1)
        col2.addLayout(sr)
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
        self.stop_btn = QPushButton("Zastavit dávku")
        br.addWidget(self.status_btn)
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
        self.status_btn.clicked.connect(self.refresh_status)
        self.stop_btn.clicked.connect(self.stop_batch)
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
        for b in (self.node_btn, self.status_btn, self.stop_btn):
            b.setEnabled(on)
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
        lic = self.lic.text().strip()
        from . import local_settings as ls
        ls.put("cluster/ansys_license", lic)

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
                raise clmod.ClusterError("Žádný ze zvolených uzlů už není volný – dávka je nahraná, spusť ji později.")
            started, errors = cb.start_batch(c, batch, use, npn, license=lic)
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
            self.batch_combo.addItem("%s · %d návrhů · síť %s" % (b["id"], len(b["items"]), b.get("mesh", "")), b["id"])
        i = self.batch_combo.findData(cur) if cur else 0
        self.batch_combo.setCurrentIndex(max(0, i))
        self.batch_combo.blockSignals(False)
        self._batch_selected()

    def batch(self):
        bid = self.batch_combo.currentData()
        return next((b for b in self.batches if b["id"] == bid), None)

    def _batch_selected(self, *_):
        b = self.batch()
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
            t0 = state.get("start") if isinstance(state, dict) else None
            t1 = state.get("end") if isinstance(state, dict) else None
            dur = "" if not t0 else "%d min" % (((t1 or now) - t0) / 60)
            vals = (it["label"], label, s.get("claimed", ""), s.get("phase", ""), s.get("iter", ""), dur)
            for ci, val in enumerate(vals):
                item = QTableWidgetItem(str(val))
                if ci == 1:
                    from PySide6.QtGui import QColor
                    item.setForeground(QColor({"hotovo": K["acc"], "chyba": K["red"], "zastaveno": K["amber"]}
                                              .get(label, K["text"])))
                    if isinstance(state, dict) and state.get("message"):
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

    def shutdown(self):
        self._closing = True
        self.timer.stop()
