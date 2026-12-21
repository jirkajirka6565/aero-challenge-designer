"""Dialog CFD chladicích soustav: nastavení dávky (návrhy s kanály, podmínky), odeslání na Chronos, výsledky."""
import os
import traceback

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
                               QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
                               QListWidget, QListWidgetItem, QTabWidget, QTableWidget, QTableWidgetItem, QToolButton,
                               QVBoxLayout, QWidget)

import numpy as np

from . import cfd_batch as cb
from . import cooling_cfd as cc
from .theme import K, icon
from .widgets import mono_font, ui_font

SEL_COLOR = "#FF6B5E"

TABLE_CSS = """
QTableWidget {{ background: {bg}; border: 1px solid {line}; gridline-color: {line}; color: {text};
    selection-background-color: {sel}; }}
QHeaderView::section {{ background: {panel2}; color: {muted}; border: none; border-right: 1px solid {line};
    border-bottom: 1px solid {line}; padding: 3px 6px; }}
QTableCornerButton::section {{ background: {panel2}; border: none; }}
""".format(**K)


def _section(text):
    lab = QLabel(text.upper())
    lab.setFont(ui_font(7.5, QFont.DemiBold))
    lab.setStyleSheet("color: %s; letter-spacing: 1px; padding-top: 6px;" % K["dim"])
    return lab


def _table(headers, stretch=0):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.NoSelection)
    t.setFocusPolicy(Qt.NoFocus)
    t.setFont(mono_font(8.5))
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.Stretch)
    t.verticalHeader().setDefaultSectionSize(24)
    t.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    t.setStyleSheet(TABLE_CSS)
    return t


def _fill(t, rows, align_from=1, max_rows=12):
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            it = QTableWidgetItem(str(val))
            if c >= align_from:
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            t.setItem(r, c, it)
    n = max(1, min(len(rows), max_rows))
    t.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if len(rows) > max_rows else Qt.ScrollBarAlwaysOff)
    t.setFixedHeight(t.horizontalHeader().sizeHint().height() + 24 * n + 2 * t.frameWidth() + 2)



class OutletRow(QFrame):
    """Řádek výstupu: jméno, typ tlaku, hodnota a přepočet na Pa pro zvolené rychlosti."""
    changed = Signal()
    clicked = Signal(str)

    def __init__(self, zone, label, o, parent=None):
        super().__init__(parent)
        self.zone = zone
        self.setObjectName("OutletRow")
        self.setCursor(Qt.PointingHandCursor)
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 3, 6, 3)
        h.setSpacing(6)
        self.name = QLabel(label)
        self.name.setMinimumWidth(70)
        self.kind = QComboBox()
        for k, lab in cc.OUTLET_TYPES.items():
            self.kind.addItem(lab, k)
        self.kind.setCurrentIndex(max(0, self.kind.findData(o["type"])))
        self.kind.setFixedWidth(86)
        self.val = QDoubleSpinBox()
        self.val.setDecimals(2)
        self.val.setRange(-5000.0, 5000.0)
        self.val.setFixedWidth(86)
        self.val.setValue(o["value"])
        self.pa = QLabel()
        self.pa.setFont(mono_font(8))
        self.pa.setStyleSheet("color: %s; background: transparent;" % K["dim"])
        h.addWidget(self.name)
        h.addWidget(self.kind)
        h.addWidget(self.val)
        h.addWidget(self.pa, 1)
        self.kind.currentIndexChanged.connect(self._kind)
        self.val.valueChanged.connect(self.changed)
        self._kind(emit=False)
        self.set_selected(False)

    def _kind(self, *_, emit=True):
        if self.kind.currentData() == "p":
            self.val.setSingleStep(25.0)
        else:
            self.val.setSingleStep(0.05)
        if emit:
            self.changed.emit()

    def set_selected(self, on):
        self.setStyleSheet("#OutletRow { background: %s; border: 1px solid %s; border-radius: 4px; }"
                           "#OutletRow QLabel { background: transparent; }"
                           % ((K["sel"], K["amber"]) if on else ("transparent", "transparent")))

    def mousePressEvent(self, e):
        self.clicked.emit(self.zone)
        super().mousePressEvent(e)

    def data(self):
        return {"type": self.kind.currentData(), "value": round(self.val.value(), 3)}


class CoolingPreview(QWidget):
    """3D náhled toho, co jde do CFD: stěny kanálů, vstupy, výstupy a heatbox. Klik na výstup ho vybere."""
    outletPicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        from pyvistaqt import QtInteractor
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.plotter = QtInteractor(self, auto_update=False)
        self.plotter.set_background(K["vp"])
        for fn in (lambda: self.plotter.enable_depth_peeling(number_of_peels=6),
                   lambda: self.plotter.enable_anti_aliasing("ssaa"),
                   lambda: self.plotter.add_camera_orientation_widget()):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        v.addWidget(self.plotter.interactor, 1)
        self.overlay = QLabel("Připravuji model pro CFD…", self.plotter.interactor)
        self.overlay.setAlignment(Qt.AlignCenter)
        self.overlay.setStyleSheet("background: transparent; color: %s;" % K["muted"])

        bar = QWidget()
        bar.setStyleSheet("background: %s;" % K["panel"])
        h = QHBoxLayout(bar)
        h.setContentsMargins(10, 6, 10, 6)
        h.setSpacing(12)
        for col, lab in ((K["acc"], "vstup"), (K["amber"], "výstup"), (SEL_COLOR, "vybraný"),
                         (K["chan"], "kanál"), (K["heat"], "heatbox"),
                         ("#E0532F", "hotend"), ("#4F78B0", "dráty"), ("#A3ABA6", "šroub")):
            d = QLabel()
            d.setStyleSheet("color: %s; background: transparent;" % K["muted"])
            d.setTextFormat(Qt.RichText)
            d.setText('<span style="color:%s">●</span>&nbsp;%s' % (col, lab))
            h.addWidget(d)
        h.addStretch(1)
        fit = QToolButton()
        fit.setIcon(icon("fit", K["muted"], 14))
        fit.setProperty("flat", True)
        fit.setToolTip("Přizpůsobit pohled")
        fit.clicked.connect(self.reset_camera)
        h.addWidget(fit)
        v.addWidget(bar)
        self.has_geo = False
        self.out_actors, self.out_centers = {}, {}
        self.selected = None
        self._press = None
        iren = self.plotter.iren
        iren.add_observer("LeftButtonPressEvent", self._on_press)
        iren.add_observer("LeftButtonReleaseEvent", self._on_release)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.overlay.setGeometry(self.plotter.interactor.rect())

    def set_message(self, text):
        self.overlay.setText(text)
        self.overlay.setVisible(bool(text))
        self.overlay.setGeometry(self.plotter.interactor.rect())

    def clear(self, message=""):
        self.plotter.clear_actors()
        self.out_actors, self.out_centers = {}, {}
        self.set_message(message)
        self.plotter.render()

    def set_geometry(self, geo):
        p = self.plotter
        p.clear_actors()
        kw = dict(smooth_shading=True, specular=0.25, specular_power=25, pickable=False)
        if geo.get("heatbox") is not None:
            p.add_mesh(geo["heatbox"], color=K["heat"], opacity=0.45, **kw)
        for zone, poly in geo.get("hb_parts") or []:     # hotend (60 °C) a adiabatické překážky uvnitř
            p.add_mesh(poly, color={"hotend": "#E0532F", "hb_wires": "#4F78B0"}.get(zone, "#A3ABA6"), **kw)
        for _name, _mirror, w in geo["walls"].values():
            p.add_mesh(w, color=K["chan"], opacity=1.0, **kw)
        self.out_actors, self.out_centers = {}, {}
        for role, name, poly, _area in geo["bounds"]:
            if role == "inlet":
                p.add_mesh(poly, color=K["acc"], smooth_shading=False, pickable=False)
            else:
                self.out_actors[name] = p.add_mesh(poly, color=K["amber"], smooth_shading=False, pickable=True)
                self.out_centers[name] = np.asarray(poly.points).mean(axis=0)
        self.set_message("" if (geo["walls"] or geo["bounds"]) else "Návrh nemá žádný kanál.")
        self._paint()
        if not self.has_geo:
            self.reset_camera()
            self.has_geo = True
        p.render()

    def set_labels(self, texts):
        """Popisky výstupů ve 3D: {zóna: text}."""
        p = self.plotter
        try:
            p.remove_actor("outlet_labels")
        except Exception:  # noqa: BLE001
            pass
        zones = [z for z in texts if z in self.out_centers]
        if zones:
            p.add_point_labels(np.array([self.out_centers[z] for z in zones]), [texts[z] for z in zones],
                               name="outlet_labels", font_size=11, text_color=K["text"], shape_color=K["panel2"],
                               shape_opacity=0.85, point_size=1, show_points=False, always_visible=True,
                               pickable=False, margin=4)
        p.render()

    def select(self, zone):
        self.selected = zone
        self._paint()
        self.plotter.render()

    def _paint(self):
        for z, a in self.out_actors.items():
            a.GetProperty().SetColor(QColor(SEL_COLOR if z == self.selected else K["amber"]).getRgbF()[:3])

    # --- výběr kliknutím (bez pohybu myši), otáčení zůstává normální
    def _on_press(self, *_):
        self._press = self.plotter.iren.get_event_position()

    def _on_release(self, *_):
        pos = self.plotter.iren.get_event_position()
        start, self._press = self._press, None
        if start is None or abs(pos[0] - start[0]) + abs(pos[1] - start[1]) > 4 or not self.out_actors:
            return
        from vtkmodules.vtkRenderingCore import vtkCellPicker
        picker = vtkCellPicker()
        picker.SetTolerance(0.004)
        picker.Pick(pos[0], pos[1], 0, self.plotter.renderer)
        act = picker.GetActor()
        for z, a in self.out_actors.items():
            if act is not None and a == act:
                self.outletPicked.emit(z)
                return

    def reset_camera(self):
        p = self.plotter
        p.camera_position = [(-430, -470, 300), (20, 0, 55), (0, 0, 1)]
        p.reset_camera()
        p.camera.zoom(1.1)
        p.render()

    def close_view(self):
        try:
            self.plotter.close()
        except Exception:  # noqa: BLE001
            pass




TAB_CSS = """
QTabWidget::pane {{ border: none; border-top: 1px solid {line}; }}
QTabBar::tab {{ background: transparent; color: {muted}; padding: 6px 16px; border: none;
    border-bottom: 2px solid transparent; font-weight: 500; }}
QTabBar::tab:selected {{ color: {text}; border-bottom: 2px solid {acc}; }}
QTabBar::tab:hover {{ color: {text}; }}
""".format(**K)

LIST_CSS = """
QListWidget {{ background: {panel}; border: none; color: {text}; outline: 0; }}
QListWidget::item {{ padding: 6px 6px; border-bottom: 1px solid {line}; }}
QListWidget::item:selected {{ background: {sel}; color: {text}; }}
QListWidget::indicator {{ width: 13px; height: 13px; border: 1px solid #4A564B; border-radius: 3px; background: {bg}; }}
QListWidget::indicator:checked {{ background: {acc}; border-color: {acc}; }}
""".format(**K)


class SetupTab(QWidget):
    """Nastavení dávky: seznam návrhů s kanály (zaškrtnuté jdou do dávky), 3D náhled vybraného návrhu,
    společné podmínky (rychlosti, vzduch, Cp0 vstupu) a tlaky výstupů vybraného návrhu."""
    changed = Signal()
    rerunRequested = Signal()          # přepočítat stažené výsledky s novým heatboxem (řeší záložka Odeslání)
    _geoReady = Signal(str, object)

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.settings = ctrl.cooling_cfd
        self.settings.setdefault("outlets_by_item", {})
        self.cands = cb.candidates(ctrl)
        self.geo_cache, self.designs = {}, {}
        self._closing = False
        self.current = None
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- seznam návrhů
        left = QWidget()
        left.setFixedWidth(260)
        left.setStyleSheet("background: %s;" % K["panel"])
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 8, 0, 8)
        lv.setSpacing(4)
        hl = QHBoxLayout()
        hl.setContentsMargins(12, 0, 8, 0)
        hl.addWidget(_section("Modely s kanály"))
        hl.addStretch(1)
        self.all_box = QCheckBox("vše")
        self.all_box.setToolTip("Zaškrtnout nebo odškrtnout všechny návrhy")
        hl.addWidget(self.all_box)
        lv.addLayout(hl)
        self.list = QListWidget()
        self.list.setStyleSheet(LIST_CSS)
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        self._fill_list()
        lv.addWidget(self.list, 1)
        self.sel_label = QLabel()
        self.sel_label.setStyleSheet("color: %s; padding: 0 12px;" % K["dim"])
        lv.addWidget(self.sel_label)
        hint = QLabel("Konec každé větve historie a aktuální krok každého modelu, pokud má kanály, a importované "
                      "soustavy. Zaškrtnuté návrhy se odešlou v jedné dávce.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: %s; padding: 0 12px;" % K["dim"])
        lv.addWidget(hint)
        ib = QHBoxLayout()
        ib.setContentsMargins(12, 4, 12, 0)
        self.import_btn = QPushButton("Importovat soustavu…")
        self.import_btn.setToolTip("Sestava z Inventoru (.iam, .ipt) nebo STEP – přidá se jen sem ke srovnání, "
                                   "do žádného modelu")
        self.import_btn.clicked.connect(self.import_system)
        ib.addWidget(self.import_btn)
        ib.addStretch(1)
        lv.addLayout(ib)
        rb = QHBoxLayout()
        rb.setContentsMargins(12, 2, 12, 0)
        self.rerun_btn = QPushButton("Přepočítat s novým heatboxem…")
        self.rerun_btn.setToolTip("Ze stažených výsledků starších dávek vezme uloženou geometrii kanálů, starý "
                                  "heatbox nahradí novým (hotend, dráty, šroub) a spustí tepelný výpočet jako novou "
                                  "dávku – stačí vybrat návrhy, rychlosti, síť a uzly.")
        self.rerun_btn.clicked.connect(self.rerunRequested.emit)
        rb.addWidget(self.rerun_btn)
        rb.addStretch(1)
        lv.addLayout(rb)
        root.addWidget(left)
        root.addWidget(_vline())

        self.preview = CoolingPreview()
        self.preview.setMinimumWidth(320)
        root.addWidget(self.preview, 1)
        root.addWidget(_vline())

        # --- nastavení (posuvné, aby se okno vešlo i na menší obrazovku)
        from PySide6.QtWidgets import QScrollArea
        panel = QWidget()
        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setFixedWidth(600)
        root.addWidget(scroll)
        v = QVBoxLayout(panel)
        v.setContentsMargins(18, 10, 18, 12)
        v.setSpacing(6)
        self.title = QLabel("")
        self.title.setFont(ui_font(10.5, QFont.DemiBold))
        v.addWidget(self.title)
        v.addWidget(_section("Soustava"))
        self.sys_table = _table(["Kanál", "Konec A", "Konec B", "A konec A", "A konec B", "A min", "Délka"], stretch=2)
        v.addWidget(self.sys_table)

        grid = QGridLayout()
        grid.setHorizontalSpacing(22)
        lcol, rcol = QVBoxLayout(), QVBoxLayout()
        lcol.setSpacing(5)
        rcol.setSpacing(5)
        grid.addLayout(lcol, 0, 0)
        grid.addLayout(rcol, 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        v.addLayout(grid)
        s = cc.merged_setup(self.settings)

        lcol.addWidget(_section("Rychlosti (všechny návrhy)"))
        rv = QHBoxLayout()
        rv.setSpacing(10)
        self.speed_boxes = []
        for sv in cc.SPEEDS:
            b = QCheckBox("%g m/s" % sv)
            b.setChecked(any(abs(float(x) - sv) < 1e-6 for x in s["speeds"]))
            b.toggled.connect(self._global_changed)
            rv.addWidget(b)
            self.speed_boxes.append((sv, b))
        rv.addStretch(1)
        lcol.addLayout(rv)
        lcol.addWidget(_section("Vzduch"))
        ah = QHBoxLayout()
        self.air_T = QDoubleSpinBox()
        self.air_T.setRange(-10.0, 50.0)
        self.air_T.setDecimals(1)
        self.air_T.setSuffix(" °C")
        self.air_T.setFixedWidth(96)
        self.air_T.setValue(float(s["air_T"]))
        self.rho_label = QLabel()
        self.rho_label.setFont(mono_font(8.5))
        self.rho_label.setStyleSheet("color: %s;" % K["muted"])
        ah.addWidget(self.air_T)
        ah.addWidget(self.rho_label, 1)
        lcol.addLayout(ah)
        self.q_label = QLabel()
        self.q_label.setFont(mono_font(8.5))
        self.q_label.setStyleSheet("color: %s;" % K["muted"])
        lcol.addWidget(self.q_label)
        lcol.addWidget(_section("Hotend – přenos tepla"))
        hh = QHBoxLayout()
        self.hot_T = QDoubleSpinBox()
        self.hot_T.setRange(30.0, 150.0)
        self.hot_T.setDecimals(1)
        self.hot_T.setSuffix(" °C")
        self.hot_T.setFixedWidth(96)
        self.hot_T.setValue(float(s["hot_T"]))
        self.hot_T.setToolTip("Teplota hliníkového bloku hotendu. Pravidla měří výkon topení potřebný k udržení "
                              "bloku na 60 °C – výsledkem výpočtu je právě tento výkon (odvedené teplo).")
        self.hot_label = QLabel()
        self.hot_label.setFont(mono_font(8.5))
        self.hot_label.setStyleSheet("color: %s;" % K["muted"])
        hh.addWidget(QLabel("blok"))
        hh.addWidget(self.hot_T)
        hh.addWidget(self.hot_label, 1)
        lcol.addLayout(hh)
        bh = QHBoxLayout()
        self.bolt = QComboBox()
        for key, lab in (("ocel", "ocelový – vede teplo (λ 45 W/m·K)"), ("nerez", "nerezový A2 – vede teplo (λ 16)"),
                         ("adiabaticky", "nevede teplo (adiabatický)")):
            self.bolt.addItem(lab, key)
        self.bolt.setCurrentIndex(max(0, self.bolt.findData(s.get("bolt", "ocel"))))
        self.bolt.setToolTip("Šroub M5 (ISO 4017) je zašroubovaný v bloku a odvádí teplo jako žebro. Jeho povrch má "
                             "ve výpočtu teplotu bloku, vedení oceli se započítá účinností žebra. Ocel třídy 8.8 "
                             "vede ~45 W/(m·K), nerez A2 ~16.")
        bh.addWidget(QLabel("šroub"))
        bh.addWidget(self.bolt, 1)
        lcol.addLayout(bh)
        hn = QLabel("Blok s topnou patronou a snímačem má pevnou teplotu, šroub M5 odvádí teplo jako žebro, dráty a "
                    "stěny heatboxu jsou adiabatické. Otvory pro dráty jsou utěsněné.")
        hn.setWordWrap(True)
        hn.setStyleSheet("color: %s;" % K["dim"])
        lcol.addWidget(hn)
        lcol.addWidget(_section("Nestacionární dopočet"))
        th = QHBoxLayout()
        self.tr_mode = QComboBox()
        for k, lab in cc.TRANSIENT_MODES.items():
            self.tr_mode.addItem(lab, k)
        self.tr_mode.setCurrentIndex(max(0, self.tr_mode.findData(s["transient"]["mode"])))
        self.tr_mode.setToolTip("Když ustálený výpočet nekonverguje, výstup nasává nebo se zrcadlené výstupy liší "
                                "o víc než 15 %, dopočítá se proudění v čase a výsledky (průtoky, tlaky, řezy, "
                                "proudnice) jsou časové průměry. Trvá zhruba 2–4× déle než ustálený výpočet (podle kroku a okna).")
        self.tr_window = QDoubleSpinBox()
        self.tr_window.setRange(1.0, 10.0)
        self.tr_window.setDecimals(1)
        self.tr_window.setSingleStep(0.5)
        self.tr_window.setSuffix(" τ")
        self.tr_window.setFixedWidth(80)
        self.tr_window.setValue(float(s["transient"]["window"]))
        self.tr_window.setToolTip("Nejmenší délka průměrování v dobách průchodu soustavou τ = objem / objemový "
                                  "průtok (před ním 1 τ náběh). Dokud se průměr tepla nebo průtoku mezi první a druhou "
                                  "polovinou okna liší o víc než 1 %, okno se prodlužuje po 1 τ, nejvýš na 8 τ.")
        self.tr_step = QComboBox()
        for n, lab in cc.STEPS_PER_TAU.items():
            self.tr_step.addItem(lab, n)
        self.tr_step.setCurrentIndex(max(0, self.tr_step.findData(int(s["transient"].get("steps_per_tau", 80)))))
        self.tr_step.setToolTip("Časový krok dopočtu jako díl doby průchodu τ. Menší krok = přesnější průběh v čase, "
                                "ale delší výpočet (τ/40 je zhruba poloviční, τ/160 dvojnásobný oproti τ/80). "
                                "Na kroku by se Q nemělo měnit o víc než 1–2 %.")
        th.addWidget(self.tr_mode, 1)
        th.addWidget(QLabel("průměr"))
        th.addWidget(self.tr_window)
        th.addWidget(self.tr_step)
        lcol.addLayout(th)
        lcol.addStretch(1)
        lcol = rcol
        lcol.addWidget(_section("Vstup kanálu – celkový tlak"))
        ih = QHBoxLayout()
        lab = QLabel("p0 = Cp0 · q∞,  Cp0")
        self.cp0 = QDoubleSpinBox()
        self.cp0.setRange(0.0, 1.2)
        self.cp0.setDecimals(2)
        self.cp0.setSingleStep(0.05)
        self.cp0.setFixedWidth(80)
        self.cp0.setValue(float(s["inlet"]["cp0"]))
        ih.addWidget(lab)
        ih.addStretch(1)
        ih.addWidget(self.cp0)
        lcol.addLayout(ih)
        h2 = QLabel("Cp0 = 1: plný náporový tlak (hrdlo ve volném proudu), NACA nebo otvor v mezní vrstvě "
                    "má méně. Stejné pro všechny návrhy.")
        h2.setWordWrap(True)
        h2.setStyleSheet("color: %s;" % K["dim"])
        lcol.addWidget(h2)
        lcol.addStretch(1)

        rcol.addStretch(1)
        v.addWidget(_section("Výstupy vybraného návrhu – statický přetlak"))
        self.out_box = QVBoxLayout()
        self.out_box.setSpacing(4)
        v.addLayout(self.out_box)
        self.out_rows = {}
        h3 = QLabel("Výstup vyber kliknutím ve 3D nebo v seznamu. Záporná hodnota = podtlak, který nasává (úplav, "
                    "venturi). Cp · q∞ roste s rychlostí jako skutečný tlak na karoserii, pevný tlak v Pa ne.")
        h3.setWordWrap(True)
        h3.setStyleSheet("color: %s;" % K["dim"])
        v.addWidget(h3)
        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color: %s;" % K["amber"])
        v.addWidget(self.warn)
        v.addWidget(_section("Případy vybraného návrhu"))
        self.case_table = _table(["Případ"])
        v.addWidget(self.case_table)
        v.addStretch(1)
        foot = QHBoxLayout()
        self.status = QLabel("")
        self.status.setStyleSheet("color: %s;" % K["muted"])
        foot.addWidget(self.status, 1)
        self.export_btn = QPushButton("Exportovat podklady vybraného…")
        self.export_btn.setToolTip("Uloží STL, cases.csv, setup.json a README vybraného návrhu do složky (bez clusteru)")
        self.export_btn.clicked.connect(self.export)
        foot.addWidget(self.export_btn)
        v.addLayout(foot)

        self.list.currentRowChanged.connect(self._select_row)
        self.list.itemChanged.connect(self._checked)
        self.all_box.toggled.connect(self._check_all)
        self.air_T.valueChanged.connect(self._global_changed)
        self.hot_T.valueChanged.connect(self._global_changed)
        self.bolt.currentIndexChanged.connect(self._global_changed)
        self.cp0.valueChanged.connect(self._global_changed)
        self.tr_mode.currentIndexChanged.connect(self._global_changed)
        self.tr_window.valueChanged.connect(self._global_changed)
        self.tr_step.currentIndexChanged.connect(self._global_changed)
        self.tr_window.setEnabled(s["transient"]["mode"] != "off")
        self.tr_step.setEnabled(s["transient"]["mode"] != "off")
        self.preview.outletPicked.connect(self.select_outlet)
        self._geoReady.connect(self._on_geo)
        self.selected_zone = None
        self._update_sel_label()
        if self.cands:
            ck = next((i for i, c in enumerate(self.cands)
                       if c["mi"] == ctrl.active and c["nid"] == str(ctrl.model["current"])), 0)
            self.list.setCurrentRow(ck)
        else:
            self.preview.set_message("Žádný model zatím nemá kanály.")
            self.title.setText("Žádný návrh s kanály")
            self.export_btn.setEnabled(False)

    # --- seznam
    def _fill_list(self):
        self.list.blockSignals(True)
        self.list.clear()
        sel = set(self.settings.get("selected") or [c["key"] for c in self.cands])
        for c in self.cands:
            it = QListWidgetItem("%s\n%s%s" % (c["model"], c["title"], "  (rozpracováno)" if c["draft"] else ""))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if c["key"] in sel else Qt.Unchecked)
            tip = "%s\n%d kanálů · složka na clusteru ~/SKODA/%s" % (c["label"], c["n_channels"], c["slug"])
            if c.get("imported"):
                tip += "\nImportovaná soustava bez auta – pravým tlačítkem odebrat"
            it.setToolTip(tip)
            self.list.addItem(it)
        self.list.blockSignals(False)
        self.all_box.blockSignals(True)
        self.all_box.setChecked(bool(self.cands) and all(c["key"] in sel for c in self.cands))
        self.all_box.blockSignals(False)

    def _reload(self, select_key=None):
        self.cands = cb.candidates(self.ctrl)
        self._fill_list()
        self._update_sel_label()
        row = next((i for i, c in enumerate(self.cands) if c["key"] == select_key), 0 if self.cands else -1)
        if row >= 0:
            self.list.setCurrentRow(row)
            self._select_row(row)
        self.export_btn.setEnabled(bool(self.cands))
        self.changed.emit()

    def import_system(self):
        """Import soustavy z Inventoru / STEP jen do tohoto seznamu (ke srovnání)."""
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from .inventor_io import inventor_installed
        from .import_dialog import CoolingImportDialog
        start = self.settings.get("import_dir") or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(self, "Importovat chladicí soustavu", start,
                                              "Inventor nebo STEP (*.iam *.ipt *.stp *.step);;Inventor (*.iam *.ipt);;"
                                              "STEP (*.stp *.step)")
        if not path:
            return
        self.settings["import_dir"] = os.path.dirname(path)
        if path.lower().endswith((".iam", ".ipt")) and not inventor_installed():
            QMessageBox.warning(self, "Import soustavy", "Inventor není na tomto počítači nainstalovaný. Uložte "
                                "sestavu v Inventoru jako STEP a importujte STEP.")
            return
        dlg = CoolingImportDialog(self.ctrl, path, self, target="cfd")
        dlg.exec()
        if dlg.created_key:
            sel = self.settings.get("selected")
            if sel is not None and dlg.created_key not in sel:
                sel.append(dlg.created_key)
            self.preview.has_geo = False          # nová soustava: náhled se jednou přizpůsobí jejím rozměrům
            self._reload(dlg.created_key)

    def _list_menu(self, pos):
        from PySide6.QtWidgets import QMenu
        it = self.list.itemAt(pos)
        if it is None:
            return
        cand = self.cands[self.list.row(it)]
        if not cand.get("imported"):
            return
        menu = QMenu(self)
        a = menu.addAction("Odebrat importovanou soustavu")
        if menu.exec(self.list.viewport().mapToGlobal(pos)) == a:
            imp = self.settings.get("imported") or []
            self.settings["imported"] = [i for i in imp if i["id"] != cand["nid"]]
            if self.settings.get("selected"):
                self.settings["selected"] = [k for k in self.settings["selected"] if k != cand["key"]]
            self.geo_cache.pop(cand["key"], None)
            self.designs.pop(cand["key"], None)
            self._reload()

    def checked(self):
        return [c for i, c in enumerate(self.cands) if self.list.item(i).checkState() == Qt.Checked]

    def _checked(self, *_):
        self.settings["selected"] = [c["key"] for c in self.checked()]
        self._update_sel_label()
        self.changed.emit()

    def _check_all(self, on):
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.list.blockSignals(False)
        self._checked()

    def _update_sel_label(self):
        n = len(self.checked())
        self.sel_label.setText("V dávce: %d z %d návrhů" % (n, len(self.cands)))

    def _select_row(self, row):
        if row < 0 or row >= len(self.cands):
            return
        cand = self.cands[row]
        self.current = cand
        design = self.designs.get(cand["key"])
        if design is None:
            design = self.designs[cand["key"]] = cb.design_of(self.ctrl, cand)
        self.design = design
        self.title.setText(cand["label"])
        rows = cc.system_summary(design)
        _fill(self.sys_table, [(r["name"] + ("  ×2" if r["copies"] > 1 else ""), r["a"], r["b"],
                                "%.0f mm²" % r["A_a"], "%.0f mm²" % r["A_b"], "%.0f mm²" % r["A_min"],
                                "%.0f mm" % r["length"]) for r in rows], align_from=3, max_rows=3)
        self._build_outlets()
        self.selected_zone = None
        if self.zones:
            self.select_outlet(self.zones[0][0])
        geo = self.geo_cache.get(cand["key"])
        if geo is None:
            self.preview.clear("Připravuji model pro CFD…")
            self._start_geo(cand, design)
        else:
            self.preview.set_geometry(geo)
            self.preview.select(self.selected_zone)
        self._refresh()

    def _build_outlets(self):
        for row in self.out_rows.values():
            row.setParent(None)
            row.deleteLater()
        self.out_rows = {}
        self.zones = cc.outlet_zones(self.design)
        bcs = self.settings["outlets_by_item"].get(self.current["key"], {})
        for zone, label in self.zones:
            row = OutletRow(zone, label, cc.outlet_bc({"outlets": bcs}, zone))
            row.changed.connect(self._outlet_changed)
            row.clicked.connect(self.select_outlet)
            self.out_box.addWidget(row)
            self.out_rows[zone] = row

    def _start_geo(self, cand, design):
        import threading
        platform = self.ctrl.platform

        def work():
            try:
                geo = cc.build_geometry(design, platform, cancel=lambda: self._closing)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                geo = e
            if not self._closing:
                self._geoReady.emit(cand["key"], geo)
        threading.Thread(target=work, daemon=True).start()

    def _on_geo(self, key, geo):
        if self._closing:
            return
        if isinstance(geo, Exception):
            if self.current and key == self.current["key"]:
                self.preview.set_message("Model se nepodařilo připravit:\n%s" % geo)
            return
        self.geo_cache[key] = geo
        if self.current and key == self.current["key"]:
            self.preview.set_geometry(geo)
            self.preview.select(self.selected_zone)
            self._refresh()

    # --- hodnoty
    def select_outlet(self, zone):
        self.selected_zone = zone
        for z, row in self.out_rows.items():
            row.set_selected(z == zone)
        self.preview.select(zone)
        row = self.out_rows.get(zone)
        if row is not None:
            row.val.setFocus()
            row.val.selectAll()

    def _outlet_changed(self):
        self.settings["outlets_by_item"][self.current["key"]] = {z: r.data() for z, r in self.out_rows.items()}
        self._refresh()
        self.changed.emit()

    def _global_changed(self, *_):
        self.settings["speeds"] = [sv for sv, b in self.speed_boxes if b.isChecked()]
        self.settings["air_T"] = round(self.air_T.value(), 2)
        self.settings["hot_T"] = round(self.hot_T.value(), 2)
        self.settings["bolt"] = self.bolt.currentData()
        self.settings["inlet"] = {"type": "total", "cp0": round(self.cp0.value(), 3)}
        self.settings["transient"] = {"mode": self.tr_mode.currentData(), "window": round(self.tr_window.value(), 2),
                                      "steps_per_tau": int(self.tr_step.currentData())}
        self.tr_window.setEnabled(self.tr_mode.currentData() != "off")
        self.tr_step.setEnabled(self.tr_mode.currentData() != "off")
        self._refresh()
        self.changed.emit()

    def item_setup(self):
        s = cc.merged_setup(self.settings)
        if self.current is not None:
            s["outlets"] = dict(self.settings["outlets_by_item"].get(self.current["key"], {}))
        return s

    def _refresh(self):
        s = self.item_setup()
        self.rho_label.setText("ρ = %.4f kg/m³" % cc.rho(s["air_T"]))
        a = cc.air_props(s)
        self.hot_label.setText("film %.0f °C: λ = %.4f W/(m·K), μ = %.3g Pa·s" % (a["t_film"], a["k"], a["viscosity"]))
        self.q_label.setText("q∞ = %s Pa" % " / ".join("%.0f" % (0.5 * cc.rho(s["air_T"]) * v * v)
                                                       for v in sorted(s["speeds"])))
        if self.current is None:
            return
        zones = [z for z, _ in self.zones]
        cs = cc.cases(s, zones)
        labels = {}
        for z, row in self.out_rows.items():
            vals = [c["p_out"][z] for c in cs]
            row.pa.setText(" / ".join("%.0f" % p for p in vals) + (" Pa" if vals else ""))
            labels[z] = "%s  %s" % (z.replace("outlet_", ""), cc.outlet_label(cc.outlet_bc(s, z)))
        geo = self.geo_cache.get(self.current["key"])
        if geo is not None:
            self.preview.set_labels(labels)
        msgs = []
        if not s["speeds"]:
            msgs.append("Vyber aspoň jednu rychlost.")
        if not zones:
            msgs.append("Návrh nemá volný výstup – do CFD nepůjde.")
        if geo is not None:
            msgs += geo.get("warnings", [])
            if not any(b[0] == "inlet" for b in geo["bounds"]):
                msgs.append("Návrh nemá volný vstup – do CFD nepůjde.")
        self.warn.setText("\n".join(msgs))
        self.warn.setVisible(bool(msgs))
        heads = ["Případ", "v∞", "q∞", "p0 vstup"] + ["p " + z.replace("outlet_", "") for z in zones]
        if len(zones) == 1:
            heads.append("Δp")
        self.case_table.setColumnCount(len(heads))
        self.case_table.setHorizontalHeaderLabels(heads)
        self.case_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.case_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        rows = []
        for c in cs:
            row = [c["name"], "%g m/s" % c["v"], "%.0f Pa" % c["q"], "%.0f Pa" % c["p0_in"]] + \
                  ["%.0f Pa" % c["p_out"][z] for z in zones]
            if len(zones) == 1:
                row.append("%.0f Pa" % c["dp"][zones[0]])
            rows.append(row)
        _fill(self.case_table, rows, max_rows=3)
        self.status.setText("%d případů na návrh" % len(cs) + ("" if geo is not None else " · připravuji model…"))
        self.export_btn.setEnabled(bool(cs) and geo is not None)

    # --- export jednoho návrhu (bez clusteru)
    def export(self):
        if self.current is None:
            return
        base = QFileDialog.getExistingDirectory(self, "Složka pro podklady CFD", self.settings.get("export_dir")
                                                or cb.APP_DIR)
        if not base:
            return
        self.settings["export_dir"] = base
        name = "cfd_" + cb.slug(self.current["label"])
        folder, k = os.path.join(base, name), 2
        while os.path.exists(folder) and os.listdir(folder):
            folder, k = os.path.join(base, "%s_%d" % (name, k)), k + 1
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            res = cc.export_package(self.design, self.ctrl.platform, self.item_setup(), folder,
                                    self.current["label"], geo=self.geo_cache.get(self.current["key"]))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "CFD chladicí soustavy", "Export selhal:\n%s" % e)
            return
        QApplication.restoreOverrideCursor()
        box = QMessageBox(self)
        box.setWindowTitle("CFD chladicí soustavy")
        box.setText("Podklady uloženy do:\n%s\n\n%d souborů geometrie, %d případů." % (
            folder, len(res["files"]), len(res["cases"])))
        open_btn = box.addButton("Otevřít složku", QMessageBox.AcceptRole)
        box.addButton("Zavřít", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is open_btn and hasattr(os, "startfile"):
            os.startfile(folder)

    def shutdown(self):
        self._closing = True
        self.preview.close_view()


def _vline():
    f = QFrame()
    f.setFixedWidth(1)
    f.setStyleSheet("background: %s;" % K["line"])
    return f


class CoolingCfdDialog(QDialog):
    """CFD chladicích soustav: taby Nastavení / Odeslání / Výsledky."""

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        from .cfd_send import SendTab
        from .cfd_results import ResultsTab
        self.ctrl = ctrl
        self.setWindowTitle("CFD chladicí soustavy")
        self.setWindowFlags(Qt.Window | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint
                            | Qt.WindowCloseButtonHint)
        # velikost podle obrazovky (vejde se i na notebook), plocha jde zvětšit tlačítkem nebo F11
        scr = (parent.screen() if parent is not None else QApplication.primaryScreen()).availableGeometry()
        self.resize(min(1400, int(scr.width() * 0.92)), min(800, int(scr.height() * 0.88)))
        self.setMinimumSize(1000, 560)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setStyleSheet(TAB_CSS)
        self.setup_tab = SetupTab(ctrl)
        self.send_tab = SendTab(ctrl, self.setup_tab)
        self.results_tab = ResultsTab(ctrl)
        self.tabs.addTab(self.setup_tab, "Nastavení")
        self.tabs.addTab(self.send_tab, "Odeslání")
        self.tabs.addTab(self.results_tab, "Výsledky")
        v.addWidget(self.tabs)
        self.full_btn = QPushButton("Celá obrazovka")
        self.full_btn.setToolTip("Přepnout na celou obrazovku (F11, zpět také Esc)")
        self.full_btn.setFlat(True)
        self.full_btn.clicked.connect(self.toggle_fullscreen)
        self.tabs.setCornerWidget(self.full_btn, Qt.TopRightCorner)
        from PySide6.QtGui import QShortcut, QKeySequence
        QShortcut(QKeySequence("F11"), self, activated=self.toggle_fullscreen)
        self.setup_tab.changed.connect(lambda: ctrl._set_dirty(True))
        self.send_tab.changed.connect(lambda: ctrl._set_dirty(True))
        self.send_tab.batchStarted.connect(self.results_tab.reload)
        self.setup_tab.rerunRequested.connect(self._rerun)
        self.tabs.currentChanged.connect(self._tab)

    def _rerun(self):
        self.tabs.setCurrentWidget(self.send_tab)        # průběh a stav nové dávky jsou v Odeslání
        self.send_tab.rerun_old()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.full_btn.setText("Celá obrazovka")
        else:
            self.showFullScreen()
            self.full_btn.setText("Zmenšit (Esc)")

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self.isFullScreen():
            self.toggle_fullscreen()                 # Esc na celé obrazovce okno nezavře, jen ho zmenší
            return
        super().keyPressEvent(e)

    def _tab(self, i):
        w = self.tabs.widget(i)
        if hasattr(w, "activated"):
            w.activated()

    def done(self, r):
        for t in (self.setup_tab, self.send_tab, self.results_tab):
            try:
                t.shutdown()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        super().done(r)
