"""Dialog importu chladicí soustavy z Inventoru (.iam/.ipt) nebo STEP do nového modelu.

Soustava se převede na editovatelné kanály, heatbox zůstane na místě heatboxu platformy (nebo na navržené
poloze podle pravidel) a kanály se k němu zamknou. Karoserie se nemění – soustavu uživatel napolohuje
posunem heatboxu (Rozmístění) a kanály se do karoserie vyříznou jako ručně navržené.
"""
import copy
import os
import shutil
import tempfile
import time
import traceback

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit,
                               QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .theme import K, MONO


class _Job(QThread):
    log = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn(self.log.emit))
        except Exception as e:  # noqa: BLE001 – chyba se ukáže v dialogu
            traceback.print_exc()
            self.failed.emit(str(e) or e.__class__.__name__)


def load_system(path, plat, log):
    """Soubor (.iam/.ipt/.stp) -> výsledek cooling_import.import_parts."""
    from . import inventor_io, cooling_import
    ext = os.path.splitext(path)[1].lower()
    tmp = None
    try:
        if ext in (".iam", ".ipt"):
            tmp = tempfile.mkdtemp(prefix="aero_inv_")
            step = os.path.join(tmp, "soustava.stp")
            t = time.time()
            inventor_io.export_step(path, step, log)
            log("Inventor hotov za %.0f s." % (time.time() - t))
        else:
            step = path
        log("Načítám geometrii…")
        parts = inventor_io.read_step(step)
        log("Převádím potrubí na kanály…")
        return cooling_import.import_parts(parts, plat, log)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


class CoolingImportDialog(QDialog):
    """Průběh importu, přehled převedených kanálů a vytvoření nového modelu."""

    def __init__(self, ctrl, path, parent=None, target="model"):
        super().__init__(parent)
        self.ctrl, self.path, self.target = ctrl, path, target
        self.created_key = None
        self.res = None
        self.job = None
        self.created = False
        self.place_msg = None
        self.setWindowTitle("Import chladicí soustavy")
        self.resize(820, 600)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)
        title = QLabel(os.path.basename(path))
        title.setStyleSheet("font-size: 15px; font-weight: 600;")
        v.addWidget(title)
        if target == "cfd":
            sub = QLabel("Soustava se přidá jen do seznamu CFD chladicích soustav ke srovnání (do žádného modelu). "
                         "Bez auta: vstupy a výstupy se uzavřou přesně koncovými plochami potrubí.")
        else:
            sub = QLabel("Soustava se převede na editovatelné kanály zamčené k heatboxu. Karoserie se nemění – "
                         "soustavu napolohujete posunem heatboxu (Rozmístění) a kanály se do karoserie vyříznou.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: %s;" % K["muted"])
        v.addWidget(sub)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        v.addWidget(self.bar)
        self.logw = QPlainTextEdit()
        self.logw.setReadOnly(True)
        self.logw.setStyleSheet("font-family: %s; font-size: 11px;" % MONO)
        v.addWidget(self.logw, 2)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Kanál", "Díl z Inventoru", "Role", "Body trasy", "Průřezy",
                                              "Odchylka stěny"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.hide()
        v.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel("Název soustavy" if target == "cfd" else "Název modelu"))
        self.name = QLineEdit(os.path.splitext(os.path.basename(path))[0])
        row.addWidget(self.name, 1)
        v.addLayout(row)
        self.place = QCheckBox("Navrhnout polohu heatboxu podle pravidel (jinak zůstane na výchozím místě platformy)")
        v.addWidget(self.place)
        self.place.setVisible(target != "cfd")
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.create_btn = QPushButton("Přidat ke srovnání" if target == "cfd" else "Vytvořit model")
        self.create_btn.setEnabled(False)
        self.create_btn.clicked.connect(self.create)
        close = QPushButton("Zavřít")
        close.clicked.connect(self.reject)
        btns.addWidget(self.create_btn)
        btns.addWidget(close)
        v.addLayout(btns)
        self._run(lambda log: load_system(self.path, self.ctrl.platform, log), self._loaded)

    # ------------------------------------------------------------ běh na pozadí
    def _run(self, fn, on_done):
        self.bar.setRange(0, 0)
        self.create_btn.setEnabled(False)
        self.job = _Job(fn)
        self.job.log.connect(self.say)
        self.job.done.connect(on_done)
        self.job.failed.connect(self._failed)
        self.job.start()

    def say(self, msg):
        self.logw.appendPlainText(msg)

    def _failed(self, msg):
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.say("CHYBA: " + msg)
        self.create_btn.setEnabled(self.res is not None)

    def _loaded(self, res):
        self.res = res
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        for w in res.get("warnings", []):
            self.say("Upozornění: " + w)
        self.say("Hotovo: %d kanálů. Kanály kopírují dutinu potrubí, karoserie se nemění." % len(res["items"]))
        st = res["stats"]
        self.table.setRowCount(len(st))
        for i, s in enumerate(st):
            vals = [s["name"], s["source"], "vstup" if s["role"] == "inlet" else "výstup", str(s["knots"]),
                    str(s["secs"]), "%.2f mm" % max(s["wall_err"], s["path_dev"])]
            for j, val in enumerate(vals):
                self.table.setItem(i, j, QTableWidgetItem(val))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.show()
        self.create_btn.setEnabled(True)

    # ------------------------------------------------------------ nový model
    def create(self):
        if self.res is None:
            return
        if self.target == "cfd":
            self._add_to_cfd()
            return
        if self.place.isChecked():
            from .cooling_import import auto_place
            self.say("Hledám polohu heatboxu podle pravidel…")
            lay = self.ctrl.default_layout() or {"interier": [0.0, 0.0, 0.0]}
            self._run(lambda log: auto_place(self.ctrl.platform, self.res, log, interior_off=lay["interier"]),
                      self._create_with)
        else:
            self._create_with(None)

    def _create_with(self, placed):
        from .channels import shift_free
        from .geometry import fresh_defaults
        from .model import new_model
        lay = self.ctrl.default_layout() or {"interier": [0.0, 0.0, 0.0], "heatbox": [0.0, 0.0, 0.0]}
        off = list(lay["heatbox"]) if placed is None else [float(v) for v in placed["offset"]]
        col = self.ctrl.collider()
        if col is not None and self.ctrl.platform.parts_of("heatbox"):
            # heatbox se nesmí protnout s podvozkem ani interiérem – odsunout nejmenším posunem (soustava s ním)
            from . import collision
            from .pose import Pose
            poses = {"interier": Pose(lay["interier"]), "heatbox": Pose(off, (0, 0, 0), col.pivot)}
            new, _ = collision.resolve(col, poses, "heatbox")
            if new is not None:
                off = [float(v) for v in new]
        self.place_msg = None if placed is None else placed["msg"]
        items = copy.deepcopy(self.res["items"])
        shift_free(items, off)
        name = self.name.text().strip() or "Import"
        m = new_model(name)
        if self.ctrl.platform is not None:             # výchozí karoserie stejná jako u nového modelu
            m["nodes"]["1"]["data"] = fresh_defaults(self.ctrl.platform, lay["interier"][2])
        m["nodes"]["2"] = {"id": 2, "parent": 1, "type": "step",
                           "title": "Import soustavy (%s)" % os.path.basename(self.path),
                           "data": {"channels": {"items": items},
                                    "layout": {"interier": list(lay["interier"]), "heatbox": off,
                                               "hb_lock": True}},
                           "created": time.time(), "changed": False}
        m["next_id"] = 3
        m["current"] = 2
        self.ctrl.add_model(name, model=m)
        self.created = True
        self.accept()

    def _add_to_cfd(self):
        """Soustava jen do seznamu CFD chladicích soustav (uloží se v projektu, ne v modelu)."""
        import uuid
        name = self.name.text().strip() or "Import"
        imp = self.ctrl.cooling_cfd.setdefault("imported", [])
        names = {i["name"] for i in imp}
        base, k = name, 2
        while name in names:
            name = "%s (%d)" % (base, k)
            k += 1
        iid = uuid.uuid4().hex[:8]
        imp.append({"id": iid, "name": name, "file": os.path.basename(self.path),
                    "items": copy.deepcopy(self.res["items"]), "created": time.time()})
        self.created_key = "import|%s" % iid
        self.created = True
        self.accept()

    def reject(self):
        if self.job is not None and self.job.isRunning():
            self.say("Čekám na dokončení běžící úlohy…")
            self.job.wait(120000)
        super().reject()
