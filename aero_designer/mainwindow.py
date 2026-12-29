"""Hlavní okno Aero Challenge Designer."""
import glob
import os
import sys
import traceback

import numpy as np

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFontMetrics, QIcon, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMainWindow,
                               QMenu, QMessageBox, QPushButton, QScrollArea, QSplitter, QStackedWidget, QToolButton,
                               QVBoxLayout, QWidget)

from .car_panel import CarLeft, CarSetupPanel, CarStep, plural
from .editor2d import Editor2D, ViewState
from .exp_panel import ExperimentsPanel
from .geometry import Design
from .model import DATA_KEYS, EDITABLE, STAGE_LABEL, Controller
from . import experiments, rules
from .platform_step import load_platform
from .theme import K
from .viewport3d import PAINTS, Viewport3D
from .widgets import (FUTURE, ChannelsPanel, ChannelStrip, HistoryView, LayersPanel, PlaceholderPage, PlanPanel, RulesPopup,
                      SectionsPanel, SectionStrip, SidePanel, Toolbar, hline, icon_button, segment, text_button, vsep)

APP_NAME = "Aero Challenge Designer"
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(APP_DIR, ".cache")
PROJECT_FILTER = "Projekt Aero Challenge (*.acd);;Všechny soubory (*)"
STEP_FILTER = "STEP (*.step *.stp *.STEP *.STP)"


def default_platform_path():
    for pattern in ("platforms/*.step", "platforms/*.stp", "*.step", "*.stp"):
        found = sorted(glob.glob(os.path.join(APP_DIR, pattern)))
        if found:
            return found[0]
    return None


class PlatformLoader(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        try:
            plat = load_platform(self.path, CACHE_DIR)
            from .channels import heatbox_ports
            heatbox_ports(plat)          # otvory heatboxu (pro kanály) – spočítat mimo hlavní vlákno
            self.done.emit(plat)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.failed.emit(str(e))


def section_header(text):
    lab = QLabel(text)
    lab.setFixedHeight(40)
    lab.setStyleSheet("color: %s; font-weight: 600; padding-left: 14px;" % K["muted"])
    return lab


def dot_icon(color):
    pm = QPixmap(14, 14)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(1, 1, 12, 12)
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


class MainWindow(QMainWindow):
    _rulesDone = Signal(object)
    _updateChecked = Signal(object, bool)      # výsledek kontroly aktualizací, tichá kontrola
    _exportDone = Signal(object)               # (cesta, (síť, info) | výjimka | None = zrušeno)
    _fitTick = Signal(str)                     # co automatická oprava zrovna dělá
    _autoDone = Signal(object)                 # (model, návrh, výsledek automatické úpravy nebo None, kdo ho převezme)

    def __init__(self):
        super().__init__()
        self.ctrl = Controller()
        self.vs = ViewState()
        self.view_mode = "side"
        self.split3d = False
        self._loader = None
        self._after_load = None
        self.rule_results, self.rule_focus, self.rule_highlight = [], None, False
        self._pick = None          # výběr bodů kanálu ve 3D: {"what": "new"|"a"|"b", "a": cíl}
        self._auto_busy = False    # běží automatická úprava tvaru (interiér do karoserie, zaoblení přídě)
        self._fitted = None        # (opravený návrh, jde vrátit) – dokud ho uživatel nezmění
        self.resize(1600, 960)
        self.setMinimumSize(1200, 720)
        self._build_menu()
        self._build_body()
        self._connect()
        self._update_title()
        QTimer.singleShot(0, self._startup)
        # aktualizace z GitHubu: první kontrola chvíli po startu, pak pravidelně
        from . import updater
        self._skip_confirm = False
        self._updateChecked.connect(self._on_update_checked)
        self._exportDone.connect(self._on_export_done)
        self._export_dlg = None
        self._upd_timer = QTimer(self, interval=updater.CHECK_EVERY_MIN * 60 * 1000,
                                 timeout=lambda: self.check_updates(silent=True))
        if updater.available():
            self._upd_timer.start()
            QTimer.singleShot(60 * 1000, lambda: self.check_updates(silent=True))

    # ================================================================== stavba UI
    def _build_menu(self):
        mb = self.menuBar()
        def act(menu, text, slot, shortcut=None, enabled=True):
            a = QAction(text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.triggered.connect(slot)
            a.setEnabled(enabled)
            menu.addAction(a)
            return a

        m = mb.addMenu("Soubor")
        act(m, "Nový projekt", self.new_project, "Ctrl+N")
        act(m, "Otevřít…", self.open_project, "Ctrl+O")
        act(m, "Uložit", self.save_project, "Ctrl+S")
        act(m, "Uložit jako…", self.save_project_as, "Ctrl+Shift+S")
        m.addSeparator()
        act(m, "Exportovat karoserii (STL)…", self.export_stl)
        m.addSeparator()
        act(m, "Konec", self.close, "Ctrl+Q")

        m = mb.addMenu("Importovat")
        sm = m.addMenu("Chladicí soustava")
        act(sm, "Inventor (.iam, .ipt)…", lambda: self.import_cooling("inventor"))
        act(sm, "STEP (.stp, .step)…", lambda: self.import_cooling("step"))

        m = mb.addMenu("Úpravy")
        self.a_undo = act(m, "Zpět", self.ctrl.undo, "Ctrl+Z")
        self.a_redo = act(m, "Znovu", self.ctrl.redo, "Ctrl+Y")
        m.addSeparator()
        act(m, "Změnit platformu…", self.change_platform)
        m.addSeparator()
        self.a_save_step = act(m, "Uložit krok", self.save_step, "Ctrl+Return")
        self.a_overwrite = act(m, "Přepsat vybraný krok", self.overwrite_step)
        self.a_discard = act(m, "Zahodit rozpracované změny", self.discard_draft)
        act(m, "Smazat vybraný krok", self.delete_current)

        m = mb.addMenu("Zobrazení")
        for key, label, sc in (("3d", "3D", "1"), ("side", "Bok", "2"), ("plan", "Půdorys", "3"), ("front", "Čelo", "4")):
            act(m, label, lambda _=False, k=key: self._view_key(k), sc)
        m.addSeparator()
        act(m, "Přizpůsobit pohled", self.fit_view, "F")
        self.a_split = act(m, "3D vedle 2D", lambda: self.set_split(not self.split3d), "Ctrl+3")
        self.a_ghost = act(m, "Předchozí krok", lambda: self.set_ghost(not self.vs.ghost), "G")
        act(m, "Vizualizace", lambda: self.set_render(not self.view3d.render_mode), "V")
        act(m, "Úprava sítě ve 3D", lambda: self.set_mesh_edit(not self.view3d.edit_mode), "E")
        act(m, "Otáčet heatbox ve 3D", lambda: self.set_rotate_mode(not self.view3d.rotate_mode), "R")
        act(m, "Neprůhledný model", lambda: self.set_opaque(not self.view3d.opaque), "O")

        m = mb.addMenu("Model")
        act(m, "Nový model", self.ctrl.add_model, "Ctrl+M")
        act(m, "Duplikovat model", lambda: self.ctrl.duplicate_model(self.ctrl.active))
        act(m, "Přejmenovat model…", lambda: self.rename_model(self.ctrl.active))
        act(m, "Smazat model", lambda: self.delete_model(self.ctrl.active))
        m.addSeparator()
        act(m, "Přepnout model…", lambda: self.toolbar.open_picker(), "Ctrl+K")
        act(m, "Předchozí model", lambda: self.toolbar.step_model(-1), "Ctrl+PgUp")
        act(m, "Další model", lambda: self.toolbar.step_model(1), "Ctrl+PgDown")

        m = mb.addMenu("Výpočty")
        act(m, "Kontrola pravidel", self.show_rules, "Ctrl+R")
        self.a_rule_hl = act(m, "Zvýraznit porušení pravidel", lambda: self.set_rule_highlight(not self.rule_highlight), "Ctrl+Shift+R")
        self.a_rule_hl.setCheckable(True)
        m.addSeparator()
        act(m, "Optimalizace CFD (připravujeme)", lambda: None, enabled=False)
        act(m, "CFD chlazení…", self.show_cooling_cfd)
        act(m, "CFD celého auta – nová simulace", lambda: self.open_car_cfd("new"))
        act(m, "CFD celého auta – vyhodnocení výsledků", lambda: self.open_car_cfd("results"))

        m = mb.addMenu("Nápověda")
        act(m, "Ovládání", self.show_controls, "F1")
        act(m, "Zkontrolovat aktualizace", lambda: self.check_updates(silent=False))
        act(m, "O aplikaci", self.show_about)

        self.plat_label = QLabel("")
        self.plat_label.setStyleSheet("color: %s; padding-right: 12px; background: transparent;" % K["dim"])
        self.plat_label.setFixedHeight(30)

        mb.setCornerWidget(self.plat_label, Qt.TopRightCorner)
        self.setWindowIcon(QIcon(self._logo_pixmap()))

    def _logo_pixmap(self):
        from PySide6.QtCore import QByteArray, QRectF
        from PySide6.QtSvg import QSvgRenderer
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="M2 16c3-6 8-9 14-9 3 0 5 1 6 3v6z" fill="%s"/>'
               '<circle cx="7" cy="17" r="2.6" fill="%s" stroke="%s" stroke-width="1.6"/><circle cx="17" cy="17" r="2.6" fill="%s" stroke="%s" stroke-width="1.6"/></svg>'
               ) % (K["acc"], K["menubar"], K["acc"], K["menubar"], K["acc"])
        pm = QPixmap(36, 36)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, 36, 36))
        p.end()
        pm.setDevicePixelRatio(2)
        return pm

    def _build_body(self):
        root = QWidget()
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self._build_update_bar())
        self.toolbar = Toolbar()
        v.addWidget(self.toolbar)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        v.addLayout(body, 1)

        # ---- levý panel
        left = QWidget()
        left.setObjectName("Panel")
        left.setAttribute(Qt.WA_StyledBackground, True)
        left.setFixedWidth(280)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        lv.addWidget(section_header("Historie"))
        self.history = HistoryView(self.ctrl)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setWidget(self.history)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lv.addWidget(sa, 1)
        hb = QWidget()
        hbl = QHBoxLayout(hb)
        hbl.setContentsMargins(14, 10, 14, 14)
        hbl.setSpacing(6)
        self.btn_save = text_button("Uložit krok", "check", primary=True)
        self.btn_save.setToolTip("Uložit rozpracované změny jako nový krok historie (Ctrl+Enter). "
                                 "Pokud vybraný krok už má pokračování, vznikne odbočka.")
        self.btn_overwrite = text_button("Přepsat")
        self.btn_overwrite.setToolTip("Zapsat změny do vybraného kroku – promítnou se do všech navazujících kroků")
        self.btn_discard = icon_button("trash", "Zahodit rozpracované změny", 30)
        hbl.addWidget(self.btn_save)
        hbl.addWidget(self.btn_overwrite)
        hbl.addStretch(1)
        hbl.addWidget(self.btn_discard)
        lv.addWidget(hb)
        lv.addWidget(hline())
        lv.addWidget(section_header("Vrstvy"))
        self.layers = LayersPanel()
        lv.addWidget(self.layers)
        # krok CFD má vlevo místo historie a vrstev výběr aut a připojení na Chronos
        self.car = CarStep(self.ctrl, self)
        self.car_mode, self.car_page = "new", "3d"       # záložka kroku CFD a stránka výsledků (car_results.PAGES)
        self.res = self.scene = None                     # výsledky aut; vytvoří se při prvním otevření záložky
        self.left_stack = QStackedWidget()
        self.left_stack.setFixedWidth(280)
        self.left_stack.addWidget(left)
        self.car_left = CarLeft(self.car)
        self.left_stack.addWidget(self.car_left)
        body.addWidget(self.left_stack)
        body.addWidget(self._vline())

        # ---- střed
        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(self._build_view_header())
        self.center_stack = QStackedWidget()
        self.loading = QLabel("Načítám platformu…")
        self.loading.setAlignment(Qt.AlignCenter)
        self.loading.setStyleSheet("background: %s; color: %s; font-size: 13px;" % (K["vp"], K["dim"]))
        self.center_stack.addWidget(self.loading)
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(1)
        self.view3d = Viewport3D(self.ctrl, self.vs)
        self.editor = Editor2D(self.ctrl, self.vs)
        self.splitter.addWidget(self.view3d)
        self.splitter.addWidget(self.editor)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.center_stack.addWidget(self.splitter)
        cv.addWidget(self.center_stack, 1)
        cv.addWidget(self._build_car_bar())
        self.strip = SectionStrip(self.ctrl, self.vs)
        cv.addWidget(self.strip)
        self.chan_strip = ChannelStrip(self.ctrl, self.vs)
        self.chan_strip.hide()
        cv.addWidget(self.chan_strip)
        body.addWidget(center, 1)
        body.addWidget(self._vline())

        # ---- pravý panel
        self.right = QStackedWidget()
        self.right.setFixedWidth(320)
        self.p_side = SidePanel(self.ctrl, self.vs, self.editor)
        self.p_plan = PlanPanel(self.ctrl, self.vs, self.editor)
        self.p_sec = SectionsPanel(self.ctrl, self.vs, self.editor)
        self.p_chan = ChannelsPanel(self.ctrl, self.vs, self.editor)
        self.p_exp = ExperimentsPanel(self.ctrl, self.vs)
        self.p_future = {k: PlaceholderPage(STAGE_LABEL[k]) for k in FUTURE}
        self.p_car = CarSetupPanel(self.car)
        for w in (self.p_side, self.p_plan, self.p_sec, self.p_chan, self.p_exp, self.p_car, *self.p_future.values()):
            self.right.addWidget(w)
        body.addWidget(self.right)

        # ---- stavový řádek
        sb = QWidget()
        sb.setObjectName("StatusBar")
        sb.setAttribute(Qt.WA_StyledBackground, True)
        sb.setFixedHeight(26)
        sh = QHBoxLayout(sb)
        sh.setContentsMargins(12, 0, 12, 0)
        sh.setSpacing(20)
        sh.addWidget(QLabel("mm"))
        self.cursor_label = QLabel("")
        sh.addWidget(self.cursor_label)
        sh.addStretch(1)
        self.msg_label = QLabel("")
        self.msg_label.setStyleSheet("color: %s;" % K["amber"])
        sh.addWidget(self.msg_label)
        self._msg_timer = QTimer(self, singleShot=True, timeout=lambda: self.msg_label.setText(""))
        self.node_label = QLabel("")
        sh.addWidget(self.node_label)
        self.cluster_label = QLabel("")
        sh.addWidget(self.cluster_label)
        self._cluster_timer = QTimer(self, interval=4000, timeout=self._update_cluster)
        self._cluster_timer.start()
        self._cluster_on = None
        v.addWidget(sb)
        self.setCentralWidget(root)

    def _vline(self):
        from PySide6.QtWidgets import QFrame
        f = QFrame()
        f.setObjectName("Sep")
        f.setFixedWidth(1)
        return f

    def _build_car_bar(self):
        """Dvě záložky kroku CFD vlevo dole pod 3D oknem."""
        self.car_bar = QWidget()
        self.car_bar.setObjectName("CarBar")
        self.car_bar.setAttribute(Qt.WA_StyledBackground, True)
        self.car_bar.setFixedHeight(31)
        self.car_bar.setStyleSheet(
            "#CarBar { background: %s; border-top: 1px solid %s; }"
            "QPushButton { border: none; border-top: 2px solid transparent; border-right: 1px solid %s;"
            " border-radius: 0; background: transparent; color: %s; padding: 0 14px 2px 14px; min-height: 26px; }"
            "QPushButton:hover { color: %s; }"
            "QPushButton:checked { background: %s; border-top-color: %s; color: %s; font-weight: 600; }"
            % (K["panel"], K["line"], K["line"], K["muted"], K["text"], K["vp"], K["acc"], K["text"]))
        h = QHBoxLayout(self.car_bar)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        group, self.car_tabs = QButtonGroup(self.car_bar), {}
        bold = self.font()
        bold.setBold(True)
        for key, label in (("new", "Nová simulace"), ("results", "Vyhodnocení výsledků")):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setIconSize(QSize(7, 7))
            b.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(label) + 44)
            b.clicked.connect(lambda _=False, k=key: self.set_car_mode(k))
            group.addButton(b)
            h.addWidget(b)
            self.car_tabs[key] = b
        h.addStretch(1)
        self.car_tabs["new"].setChecked(True)
        self.car_bar.hide()
        return self.car_bar

    def _build_view_header(self):
        bar = QWidget()
        bar.setObjectName("ViewHeader")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bar.setFixedHeight(44)
        h = QHBoxLayout(bar)
        h.setContentsMargins(12, 0, 12, 0)
        h.setSpacing(6)
        self.view_seg, self.view_btns = segment(
            (("3d", "3D", ""), ("side", "Bok", ""), ("plan", "Půdorys", ""), ("front", "Čelo", "")), self.set_view,
            self.font())
        h.addWidget(self.view_seg)
        # krok CFD: jen 3D, místo pohledů se volí stránka výsledků a záběr
        from .car_results import PAGES
        self.page_seg, self.page_btns = segment(PAGES, self.set_car_page, self.font())
        self.frame_seg, self.frame_btns = segment(
            (("auto", "Auto", "Záběr na auto"), ("tunel", "Tunel", "Záběr na celou měřicí část")),
            lambda k: self.view3d.set_tunnel_frame(k), self.font())
        for seg in (self.page_seg, self.frame_seg):
            seg.hide()
            h.addWidget(seg)
        h.addStretch(1)
        self.btn_split = icon_button("split", "3D vedle 2D (Ctrl+3)")
        self.btn_split.setCheckable(True)
        self.btn_ghost = icon_button("ghost", "Zobrazit předchozí krok (G)")
        self.btn_ghost.setCheckable(True)
        self.btn_ghost.setChecked(True)
        self.btn_fit = icon_button("fit", "Přizpůsobit pohled (F)")
        self.btn_render = QToolButton()
        self.btn_render.setText("Vizualizace")
        self.btn_render.setCheckable(True)
        self.btn_render.setToolTip("Neprůhledné stínované zobrazení celého návrhu (V)")
        self.btn_render.setPopupMode(QToolButton.MenuButtonPopup)
        pm = QMenu(self)
        for name, col in PAINTS.items():
            pm.addAction("Barva: " + name, lambda c=col: (self.view3d.set_paint(c), self.set_render(True)))
        pm.addSeparator()
        self.a_rsec = pm.addAction("Průřezy na modelu")
        self.a_rsec.setCheckable(True)
        self.a_rsec.toggled.connect(lambda on: self.view3d.set_overlays(sections=on))
        self.a_wire = pm.addAction("Síť na modelu")
        self.a_wire.setCheckable(True)
        self.a_wire.toggled.connect(lambda on: self.view3d.set_overlays(wire=on))
        self.btn_render.setMenu(pm)
        # podklad (blueprint) a průhlednost auta pro 2D pohledy
        self.bp_box = QWidget()
        bl = QHBoxLayout(self.bp_box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)
        self.btn_bp = QToolButton()
        self.btn_bp.setText("Podklad")
        self.btn_bp.setToolTip("Obrázek (blueprint) za autem v tomto pohledu. Ctrl+tažení posune, Ctrl+kolečko zvětší.")
        self.btn_bp.setPopupMode(QToolButton.InstantPopup)
        bm = QMenu(self)
        bm.addAction("Načíst obrázek…", self.load_blueprint)
        self.a_bp_cal = bm.addAction("Zarovnat na karoserii (3 kliknutí)", lambda: self.editor.start_calibration())
        self.a_bp_flip = bm.addAction("Zrcadlit vodorovně")
        self.a_bp_flip.setCheckable(True)
        self.a_bp_flip.toggled.connect(self._bp_flip)
        bm.addSeparator()
        from PySide6.QtWidgets import QWidgetAction, QSlider
        wa = QWidgetAction(self)
        ww = QWidget()
        wl = QHBoxLayout(ww)
        wl.setContentsMargins(14, 4, 14, 4)
        lab = QLabel("Viditelnost podkladu")
        lab.setStyleSheet("color: %s;" % K["muted"])
        self.bp_op = QSlider(Qt.Horizontal)
        self.bp_op.setRange(5, 100)
        self.bp_op.setFixedWidth(110)
        self.bp_op.valueChanged.connect(self._bp_opacity)
        wl.addWidget(lab)
        wl.addWidget(self.bp_op)
        wa.setDefaultWidget(ww)
        bm.addAction(wa)
        # viditelnost auta nad podkladem (dřív posuvník přímo v liště – zabíral místo)
        wa2 = QWidgetAction(self)
        ww2 = QWidget()
        wl2 = QHBoxLayout(ww2)
        wl2.setContentsMargins(14, 4, 14, 4)
        lab2 = QLabel("Viditelnost auta")
        lab2.setStyleSheet("color: %s;" % K["muted"])
        self.car_op = QSlider(Qt.Horizontal)
        self.car_op.setRange(0, 100)
        self.car_op.setValue(100)
        self.car_op.setFixedWidth(110)
        self.car_op.setToolTip("Průhlednost auta v 2D pohledu (kvůli podkladu)")
        self.car_op.valueChanged.connect(lambda v: self.vs.set(car_opacity=v / 100.0))
        wl2.addWidget(lab2)
        wl2.addStretch(1)
        wl2.addWidget(self.car_op)
        wa2.setDefaultWidget(ww2)
        bm.addAction(wa2)
        bm.addSeparator()
        self.a_bp_rm = bm.addAction("Odebrat podklad", self._bp_remove)
        bm.aboutToShow.connect(self._bp_menu_state)
        self.btn_bp.setMenu(bm)
        bl.addWidget(self.btn_bp)
        bl.addSpacing(4)
        bl.addWidget(vsep())
        h.addWidget(self.bp_box)
        self.btn_render.clicked.connect(lambda on: self.set_render(on))
        self.btn_mesh = QPushButton("Úprava sítě")
        self.btn_mesh.setCheckable(True)
        self.btn_mesh.setToolTip("Tahání bodů mřížky karoserie ve 3D (E). Změna se zapíše do průřezů – "
                                 "v místě bez průřezu se nový průřez vytvoří.")
        self.btn_mesh.clicked.connect(lambda on: self.set_mesh_edit(on))
        self.btn_opaque = QPushButton("Neprůhledný")
        self.btn_opaque.setCheckable(True)
        self.btn_opaque.setToolTip("Neprůhledná karoserie ve 3D i při úpravě sítě a průřezů (O)")
        self.btn_opaque.clicked.connect(lambda on: self.set_opaque(on))
        self.rot_snap = 15.0
        self.btn_rot = QToolButton()
        self.btn_rot.setText("Otočit heatbox")
        self.btn_rot.setCheckable(True)
        self.btn_rot.setPopupMode(QToolButton.MenuButtonPopup)
        self.btn_rot.setToolTip("Kroužky os X/Y/Z kolem heatboxu ve 3D – chyť kroužek a otáčej (R). Shift = bez "
                                "přichytávání, Esc = konec. Šipka: krok přichytávání a rychlé otočení.")
        self.btn_rot.setMenu(self._heatbox_menu(QMenu(self), header=False))
        self.btn_rot.clicked.connect(lambda on: self.set_rotate_mode(on))
        h.addWidget(self.btn_opaque)
        h.addWidget(self.btn_rot)
        h.addWidget(self.btn_mesh)
        h.addWidget(self.btn_render)
        # úzké okno: nástroje, které se nevejdou, se schovají do nabídky „⋯“
        self.btn_more = QToolButton()
        self.btn_more.setText("⋯")
        self.btn_more.setToolTip("Další nástroje (nevešly se do lišty)")
        self.btn_more.setPopupMode(QToolButton.InstantPopup)
        self.btn_more.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.btn_more.setMinimumWidth(34)
        self.btn_more.setMenu(QMenu(self))
        self.btn_more.menu().aboutToShow.connect(self._fill_more_menu)
        self.btn_more.hide()
        h.addWidget(self.btn_more)
        self.hdr_tools = [self.btn_opaque, self.btn_rot, self.btn_mesh, self.btn_render]
        self.hdr_collapse = [self.btn_render, self.btn_opaque, self.btn_mesh, self.btn_rot]   # pořadí schovávání
        self.hdr_stage_ok = {b: True for b in self.hdr_tools}
        self.hdr_hidden = []
        self.view_header = bar
        bar.installEventFilter(self)
        h.addSpacing(4)
        h.addWidget(vsep())
        h.addSpacing(4)
        self.btn_split.clicked.connect(lambda on: self.set_split(on))
        self.btn_ghost.clicked.connect(lambda on: self.set_ghost(on))
        self.btn_fit.clicked.connect(self.fit_view)
        for b in (self.btn_ghost, self.btn_split, self.btn_fit):
            h.addWidget(b)
        return bar

    def _header_for_stage(self, stage):
        """Nástroje lišty jen tam, kde dávají smysl: úprava sítě u tvaru karoserie, otáčení heatboxu
        tam, kde se heatbox umisťuje (zkratky E a R fungují dál)."""
        self.hdr_stage_ok[self.btn_mesh] = stage in ("side", "plan", "sections")
        self.hdr_stage_ok[self.btn_rot] = stage in ("side", "plan", "channels")
        cfd = stage == "cfd"
        results = cfd and self.car_mode == "results"
        for b in (self.btn_opaque, self.btn_render):         # ve výsledcích není vidět auto z projektu
            self.hdr_stage_ok[b] = not results
        self.view_seg.setVisible(not cfd)
        self.page_seg.setVisible(results)
        self.frame_seg.setVisible(cfd and (not results or self.car_page == "3d"))
        self.btn_fit.setEnabled(not results or self.car_page == "3d")
        for b in (self.btn_ghost, self.btn_split):
            b.setVisible(not cfd)
        self._fit_header()

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "view_header", None) and ev.type() == QEvent.Resize:
            QTimer.singleShot(0, self._fit_header)
        return super().eventFilter(obj, ev)

    def _fit_header(self):
        """Ukáže nástroje platné pro krok; co se do šířky lišty nevejde, přesune do nabídky „⋯“."""
        bar = getattr(self, "view_header", None)
        if bar is None:
            return
        for b in self.hdr_tools:
            b.setVisible(self.hdr_stage_ok[b])
        self.btn_more.hide()
        self.hdr_hidden = []
        lay = bar.layout()
        for b in self.hdr_collapse:
            lay.invalidate()
            if lay.sizeHint().width() <= bar.width():
                break
            if b.isVisible():
                b.hide()
                self.hdr_hidden.append(b)
                self.btn_more.show()

    def _fill_more_menu(self):
        m = self.btn_more.menu()
        m.clear()
        for b in self.hdr_tools:                       # v pořadí jako v liště
            if b not in self.hdr_hidden:
                continue
            a = m.addAction(b.text())
            a.setToolTip(b.toolTip())
            a.setCheckable(b.isCheckable())
            a.setChecked(b.isChecked())
            a.triggered.connect(lambda _=False, bb=b: bb.click())
            if b.menu() is not None:
                sub = b.menu()
                sub.setTitle("%s – volby" % b.text())
                m.addMenu(sub)
            m.addSeparator()

    def _connect(self):
        c = self.ctrl
        tb = self.toolbar
        tb.stageClicked.connect(self.set_stage)
        tb.modelClicked.connect(c.set_active)
        tb.addModel.connect(c.add_model)
        tb.modelContext.connect(self.model_menu)
        tb.undo_btn.clicked.connect(c.undo)
        tb.redo_btn.clicked.connect(c.redo)
        c.modelsChanged.connect(self._models_changed)
        c.historyChanged.connect(self._history_changed)
        c.designChanged.connect(self._design_changed)
        c.undoStateChanged.connect(self._undo_state)
        c.dirtyChanged.connect(lambda _: self._update_title())
        c.platformChanged.connect(self._platform_changed)
        self.vs.changed.connect(self._design_changed)
        self.vs.layersChanged.connect(lambda: None)
        self.history.nodeClicked.connect(self._node_clicked)
        self.history.nodeContext.connect(self.node_menu)
        self.history.nodeDoubleClicked.connect(self.rename_node)
        self.btn_save.clicked.connect(self.save_step)
        self.btn_overwrite.clicked.connect(self.overwrite_step)
        self.btn_discard.clicked.connect(self.discard_draft)
        self.editor.message.connect(self.flash)
        self.editor.partContext.connect(self._part_context)
        self.view3d.partContext.connect(self._part_context)
        self.view3d.rotateModeChanged.connect(lambda on: self.btn_rot.setChecked(bool(on)))
        self.layers.toggled.connect(self._layer_toggled)
        self.view3d.bodyToggled.connect(lambda on: self.layers.set_visible("body", on))
        self.editor.cursorMoved.connect(self.cursor_label.setText)
        self.strip.selected.connect(lambda i: self.vs.set(station=i, sec_pt=None))
        self.strip.addRequested.connect(self.p_sec.add_station)
        self.strip.removeRequested.connect(self.p_sec.remove_station)
        self.view3d.lineClicked.connect(self.start_line_pick)
        self.view3d.pointAdded.connect(self.editor.add_curve_point)
        self.view3d.pointDelete.connect(self.editor.delete_selected)
        self.p_sec.lineRequested.connect(self.start_line_pick)
        self.chan_strip.selected.connect(lambda i: self.vs.set(ch_sec=i, ch_pt=None, ch_item=None))
        self.chan_strip.addRequested.connect(self.p_chan.add_section)
        self.chan_strip.removeRequested.connect(self.p_chan.remove_section)
        self.p_chan.pickRequested.connect(self.start_channel_pick)
        self.p_chan.pickCancelled.connect(lambda: self._end_pick("Výběr zrušen."))
        self.view3d.picked.connect(self._channel_picked)
        self.p_exp.pickRequested.connect(self.start_vane_pick)
        self.p_exp.pickCancelled.connect(lambda: self._end_pick("Výběr zrušen."))
        self.view3d.expReady.connect(self._exp_ready)
        self.view3d.rowPicked.connect(lambda i: self.vs.set(vg=i))
        self.view3d.rowMoved.connect(self.p_exp.move_to)
        self.view3d.rowDelete.connect(lambda: self.p_exp.remove())
        self.rules_popup = RulesPopup(self)
        self._rules_timer = QTimer(self, singleShot=True, interval=450, timeout=self.run_rules_async)
        self._rules_gen = 0
        self._rulesDone.connect(self._rules_ready)
        tb.rules_btn.clicked.connect(self.show_rules)
        tb.cfd_btn.clicked.connect(self.show_cooling_cfd)
        self.car.shownChanged.connect(self._design_changed)
        self.car.shownChanged.connect(self._rules_timer.start)
        self.car.carsChanged.connect(self._node_text)
        self.car.setupChanged.connect(self._update_tunnel)
        self.car.connChanged.connect(self._update_cluster)
        self.car.batchesChanged.connect(self._car_dot)
        self.car_left.tests.opened.connect(self.open_car_batch)
        self.p_car.rulesRequested.connect(self.show_rules)
        self._update_cluster()
        self.rules_popup.ruleClicked.connect(self._rule_clicked)
        self.rules_popup.highlightToggled.connect(self.set_rule_highlight)
        c.designChanged.connect(self._rules_timer.start)
        c.platformChanged.connect(self._rules_timer.start)
        c.colliderReady.connect(self._rules_timer.start)
        c.notice.connect(self.flash)
        c.collisionBlocked.connect(self._collision_blocked)
        self._fitTick.connect(lambda text: self._show_fit(text, color="acc"))
        self._autoDone.connect(self._auto_ready)
        self.p_side.nose.clicked.connect(self.round_nose)
        self.p_sec.nose.fix.clicked.connect(self.round_nose)
        self.view3d.fitClicked.connect(self.fit_interior)
        self.rules_popup.fitClicked.connect(self.fit_interior)
        for p in (self.p_side, self.p_plan):
            p.layout_block.fitClicked.connect(self.fit_interior)
        self._models_changed()
        self._undo_state()

    # ================================================================== start a platforma
    def _startup(self):
        self._set_dark_titlebar()
        path = default_platform_path()
        if path is None:
            QMessageBox.information(self, APP_NAME, "Vyberte STEP soubor platformy.")
            path, _ = QFileDialog.getOpenFileName(self, "Platforma (STEP)", APP_DIR, STEP_FILTER)
            if not path:
                self.loading.setText("Není načtená platforma. Zvolte Úpravy → Změnit platformu…")
                return
        self.load_platform(path)

    def load_platform(self, path, then=None):
        if self._loader is not None and self._loader.isRunning():
            return
        self.loading.setText("Načítám platformu…\n%s" % os.path.basename(path))
        self.center_stack.setCurrentIndex(0)
        self._after_load = then
        self._loader = PlatformLoader(path)
        self._loader.done.connect(self._platform_loaded)
        self._loader.failed.connect(self._platform_failed)
        self._loader.start()

    def _platform_loaded(self, plat):
        self.ctrl.set_platform(plat)
        self.center_stack.setCurrentWidget(self.splitter)
        if self._after_load:
            fn, self._after_load = self._after_load, None
            fn()
        self.set_stage(self.vs.stage, force=True)
        self.editor.fit()

    def _platform_failed(self, msg):
        self.loading.setText("Platformu se nepodařilo načíst.")
        QMessageBox.critical(self, APP_NAME, "Platformu se nepodařilo načíst:\n%s" % msg)
        if self.ctrl.platform is not None:
            self.center_stack.setCurrentWidget(self.splitter)
            self._car_layout()

    def _platform_changed(self):
        plat = self.ctrl.platform
        self.view3d.set_platform(plat)
        for k, on in self.vs.layers.items():
            if not on:
                self.view3d.set_layer_visible(k, False)
        self.layers.build(plat)
        self.plat_label.setText("Platforma: " + plat.name)
        self.plat_label.setToolTip(plat.path)
        self.plat_label.setFixedWidth(self.plat_label.sizeHint().width() + 8)
        self.menuBar().adjustSize()
        self.menuBar().updateGeometry()
        self._update_tunnel()
        if self.scene is not None:
            self.scene.rebuild()                      # změna platformy smaže ze 3D i výsledky

    def _update_tunnel(self):
        """Tunel ve 3D podle nastavení (mezera pod koly, poloha auta); u výsledků ho kreslí scéna podle výpočtu."""
        plat = self.ctrl.platform
        if plat is None or self.view3d.results_mode:
            return
        from . import car_cfd
        self.view3d.set_tunnel(car_cfd.tunnel_box(self.car.setup(), plat), car_cfd.sensor_x(plat), plat.z_bottom)

    def _update_cluster(self):
        from .cfd_send import connection
        c = connection()
        if (c is not None) != self._cluster_on:
            lost = self._cluster_on and c is None
            self._cluster_on = c is not None
            self.cluster_label.setText("●  Chronos připojen" if c is not None else "●  Chronos nepřipojen")
            self.cluster_label.setStyleSheet("color: %s;" % (K["acc"] if c is not None else K["disabled"]))
            if lost or c is not None:                     # změna mimo panel (spojení spadlo, okno CFD chlazení)
                self.car.connChanged.emit()

    def change_platform(self):
        start = os.path.dirname(self.ctrl.platform.path) if self.ctrl.platform else APP_DIR
        path, _ = QFileDialog.getOpenFileName(self, "Změnit platformu (STEP)", start, STEP_FILTER)
        if path:
            self.load_platform(path, then=lambda: self.ctrl._set_dirty(True))

    # ================================================================== etapy a pohledy
    def set_stage(self, stage, force=False):
        if stage in FUTURE:
            return
        changed = stage != self.vs.stage
        self.vs.stage = stage
        if changed and stage == "sections":
            self.vs.side_sel = None                   # panel začne průřezem, ne bodem z Bočního obrysu
        if self._pick is not None and stage != {"vg": "experiments", "line": "sections"}.get(self._pick["what"],
                                                                                             "channels"):
            self._end_pick(None)
        cfd = stage == "cfd"
        if not cfd:
            self._car_layout()                        # výsledky ze 3D schovat dřív, než se vrátí auto z projektu
        if cfd != self.view3d.tunnel_mode:
            self._cfd_view(cfd)
        self.left_stack.setCurrentIndex(1 if cfd else 0)
        page = ({"side": self.p_side, "plan": self.p_plan, "sections": self.p_sec, "channels": self.p_chan,
                 "experiments": self.p_exp, "cfd": self.p_car}.get(stage) or self.p_future.get(stage))
        self.right.setCurrentWidget(page)
        self.strip.setVisible(stage == "sections")
        self.chan_strip.setVisible(stage == "channels")
        self.toolbar.cfd_btn.setVisible(stage == "channels")
        self.toolbar.fit()
        self._header_for_stage(stage)
        if cfd:
            self._car_layout()
        if changed:
            self._update_rule_marks()                 # kolize kanálů se ukazují jen v kroku Kanály
        if changed or force:
            has_ch = self.ctrl.platform is not None and bool(self.ctrl.design().channels)
            default = {"side": ("side", False), "plan": ("plan", False), "sections": ("front", True),
                       "channels": ("side", True) if has_ch else ("3d", False)}.get(stage, ("3d", False))
            self.split3d = default[1]
            self.set_view(default[0])
        self._history_changed()
        self.vs.changed.emit()
        if cfd or changed:
            self._rules_timer.start()                 # pravidla platí pro auto, které je právě vidět

    def _cfd_view(self, on):
        """Vstup do kroku CFD a návrat: 3D s tunelem, úpravy tvaru vypnuté; po návratu stejný záběr jako předtím."""
        if on:
            if self.view3d.edit_mode:
                self.set_mesh_edit(False)
            if self.view3d.rotate_mode:
                self.set_rotate_mode(False)
            self._camera = self.view3d.camera_state() if self.view3d._has_camera else None
            self.frame_btns["auto"].setChecked(True)
            self.view3d.tunnel_frame = "auto"
            self._update_tunnel()
        self.car.set_active(on)
        self.view3d.set_tunnel_mode(on)
        if on:
            self.view3d.reset_camera()
        elif getattr(self, "_camera", None) is not None:
            self.view3d.restore_camera(self._camera)

    # ---- záložky kroku CFD: Nová simulace a Vyhodnocení výsledků
    def open_car_cfd(self, mode):
        if self.ctrl.platform is not None:
            if self.vs.stage != "cfd":
                self.set_stage("cfd")
            self.set_car_mode(mode)

    def set_car_mode(self, mode):
        """Záložka kroku CFD: "new" = Nová simulace, "results" = Vyhodnocení výsledků."""
        if mode == "results" and self.res is None:
            self._make_results()
        self.car_mode = mode
        self.car_tabs[mode].setChecked(True)
        self._header_for_stage(self.vs.stage)
        self._car_layout()

    def open_car_batch(self, bid, slug=""):
        """Podrobnosti dávky, testu nebo studie v záložce Vyhodnocení výsledků; slug = který výpočet přitom vybrat."""
        self.car_page = "batch"                  # rovnou tahle stránka, ať se zbytečně nenačítá 3D předchozího auta
        self.open_car_cfd("results")
        self.res.show_batch(bid, slug)
        self.set_car_page("batch")

    def _make_results(self):
        from .car_results import BatchBox, Pages, ResultPanel, Results
        from .car_scene import CarScene
        self.res = Results(self.car, self)
        self.car_left.pages.addWidget(BatchBox(self.res))
        self.p_res = ResultPanel(self.res)
        self.right.addWidget(self.p_res)
        self.car_pages = Pages(self.res)
        self.center_stack.addWidget(self.car_pages)
        self.scene = CarScene(self.view3d, self.res, self.p_res, self)
        self.res.pageRequested.connect(self.set_car_page)
        self.res.listChanged.connect(self._car_pages_state)
        self.res.shownChanged.connect(self._node_text)

    def set_car_page(self, key):
        """Stránka výsledků: 3D, nebo místo něj grafy, tabulky a řezy (car_results.PAGES)."""
        self.car_page = key
        self.page_btns[key].setChecked(True)
        self._header_for_stage(self.vs.stage)
        self._car_layout()

    def _car_pages_state(self):
        """Stránky s grafy jdou otevřít, až když je co ukázat."""
        ready = any(c["ready"] for g in self.res.groups for c in g["cars"])
        for key, b in self.page_btns.items():
            b.setEnabled(key == "3d" or (bool(self.res.groups) if key == "batch" else ready))
        if not self.page_btns[self.car_page].isEnabled():
            self.set_car_page("3d")

    def _car_layout(self):
        """Sloupce, střed okna a 3D podle záložky kroku CFD; mimo tento krok výsledky vypne."""
        cfd = self.vs.stage == "cfd"
        on = cfd and self.car_mode == "results"
        self.car_bar.setVisible(cfd)
        if self.res is not None:
            changed = on != self.res.active
            if on and changed and self.view3d.render_mode:
                self.set_render(False)
                self._render_back = True
            if changed:
                self.res.set_active(on)
            page = self.car_page if on else "3d"
            if self.ctrl.platform is not None:
                if page != "3d":
                    self.car_pages.show_page(page)
                self.center_stack.setCurrentWidget(self.splitter if page == "3d" else self.car_pages)
            self.car_left.pages.setCurrentIndex(1 if on else 0)
            if cfd:
                self.right.setCurrentWidget(self.p_res if on else self.p_car)
            self.p_res.set_page(page)
            self.scene.set_shown(on, on and page == "3d")
            if changed and not on:
                self._update_tunnel()
                self._design_changed()                       # během výsledků se auto z projektu nepřekreslovalo
                if getattr(self, "_render_back", False):
                    self._render_back = False
                    self.set_render(True)
        self._car_dot()
        self._node_text()

    def _car_dot(self):
        """Tečka na záložce s výsledky: dávka se počítá, nebo hotové výsledky čekají na stažení."""
        if self.vs.stage != "cfd":
            return
        from .car_results import tab_state
        level, text = tab_state()
        b = self.car_tabs["results"]
        b.setIcon(dot_icon(K["chan"] if level == "run" else K["acc"]) if level != "none" else QIcon())
        b.setToolTip(text)

    def _results_shown(self, what=""):
        """Ve výsledcích není vidět auto z projektu, jeho zobrazení a export se tam proto nemění."""
        if self.vs.stage != "cfd" or self.car_mode != "results":
            return False
        self.flash("%s v záložce Nová simulace." % what)
        return True

    def _view_key(self, mode):
        if mode == "3d" and self.vs.stage == "cfd" and self.car_mode == "results":
            self.set_car_page("3d")
        else:
            self.set_view(mode)

    def _only_3d(self):
        """V kroku CFD jsou zkratky 2D pohledů a úprav tvaru vypnuté (je tam jen 3D)."""
        if self.vs.stage != "cfd":
            return False
        self.flash("V kroku CFD je jen 3D pohled.")
        return True

    def set_view(self, mode):
        if mode != "3d" and self._only_3d():
            return
        self.view_mode = mode
        self.view_btns[mode].setChecked(True)
        if mode == "3d":
            self.view3d.show()
            self.editor.hide()
        else:
            self.editor.set_mode(mode)
            self.editor.show()
            self.view3d.setVisible(self.split3d)
            if self.split3d:
                w = self.splitter.width()
                self.splitter.setSizes([int(w * 0.55), int(w * 0.45)])
        self.btn_split.setChecked(self.split3d)
        self.btn_split.setEnabled(mode != "3d")
        self.bp_box.setVisible(mode != "3d")
        self._fit_header()
        self.editor.setFocus()

    def set_split(self, on):
        if self._only_3d():
            return
        self.split3d = bool(on)
        self.set_view(self.view_mode if self.view_mode != "3d" else "side")

    def set_ghost(self, on):
        self.btn_ghost.setChecked(bool(on))
        self.vs.set(ghost=bool(on))

    def fit_view(self):
        if self.editor.isVisible():
            self.editor.fit()
        if self.view3d.isVisible():
            self.view3d.reset_camera()

    def _layer_toggled(self, key, on):
        self.vs.set_layer(key, on)
        self.view3d.set_layer_visible(key, on)
        if key == "body":                          # zaškrtávátko v panelu 3D okna drží stejný stav
            self.view3d.opts.set_body_checked(on)

    # ================================================================== reakce na změny
    def _models_changed(self):
        self.toolbar.set_models([m["name"] for m in self.ctrl.models], self.ctrl.active)
        self._update_title()

    def _history_changed(self):
        if self.ctrl.platform is None:
            return
        done = self.ctrl.stages_in_path() & set(EDITABLE)
        self.toolbar.set_stages(self.vs.stage, done)
        cur = self.ctrl.current
        dr = self.ctrl.has_draft()
        self.btn_save.setEnabled(dr)
        self.btn_overwrite.setEnabled(dr and cur["parent"] is not None)
        self.btn_discard.setEnabled(dr)
        self.a_save_step.setEnabled(dr)
        self.a_overwrite.setEnabled(dr and cur["parent"] is not None)
        self.a_discard.setEnabled(dr)
        self._node_text()

    def _node_text(self):
        cur, dr = self.ctrl.current, self.ctrl.has_draft()
        c = self.car.car() if self.car.active else None
        if self.res is not None and self.res.active:
            e = self.res.ent()
            c = {"label": "%s · %s" % (e["entry"]["label"], e["title"])} if e else c
        self.node_label.setText(c["label"] if c is not None else "%s · %s%s" % (
            self.ctrl.model["name"], cur["title"], " · neuloženo" if dr else ""))

    def _shown_design(self):
        """Návrh, který je vidět: v kroku CFD vybrané auto, jinak rozpracovaný stav projektu."""
        return self.car.design() if self.car.active else self.ctrl.design()

    def _design_changed(self):
        if self.ctrl.platform is None:
            return
        d = self.ctrl.design()
        if self._fitted is not None and d is not self._fitted[0] and not self._auto_busy:
            self._fitted = None                    # opravený návrh se dál změnil, výsledek opravy už neplatí
            self._show_fit()
        n = len(d.st_u)
        if n and self.vs.station >= n:
            self.vs.station = n - 1
        if self.vs.line is not None and self.vs.line >= len(d.lines):
            self.vs.line = self.vs.line_pt = None
        elif self.vs.line_pt is not None and self.vs.line_pt >= len(d.lines[self.vs.line]["knots"]):
            self.vs.line_pt = None
        if self.vs.side_sel and self.vs.side_sel[1] >= len(d.top if self.vs.side_sel[0] == "top" else d.bottom):
            self.vs.side_sel = None
        if not self.view3d.results_mode:                                # u podélné čáry se průřez neoznačuje
            self.view3d.update_design(self.car.design() if self.car.active else d,
                                      -1 if self.car.active or self.vs.line is not None else self.vs.station)
        self.p_side.refresh(d)
        self.p_plan.refresh(d)
        self.p_sec.refresh(d)
        if d.channels and self.vs.ch >= len(d.channels):
            self.vs.ch = len(d.channels) - 1
        self.p_chan.refresh(d)
        self.p_exp.refresh(d)

    def _exp_ready(self):
        """Vířiče a clona jsou spočítané: rozměry do panelu, lamely do 2D pohledů."""
        self.p_exp.refresh(self.ctrl.design())
        self.editor.update()

    def _collision_blocked(self):
        """Kolize omezila posun / otočení dílu: pole v panelech ukážou skutečnou polohu."""
        if self.ctrl.platform is None:
            return
        d = self.ctrl.design()
        for p in (self.p_side, self.p_plan):
            p.layout_block.refresh(d)

    def _undo_state(self):
        self.toolbar.undo_btn.setEnabled(self.ctrl.can_undo())
        self.toolbar.redo_btn.setEnabled(self.ctrl.can_redo())
        self.a_undo.setEnabled(self.ctrl.can_undo())
        self.a_redo.setEnabled(self.ctrl.can_redo())

    def _node_clicked(self, nid):
        if nid != self.ctrl.model["current"] and self.ctrl.has_draft():
            r = QMessageBox.question(self, APP_NAME, "Vybraný krok má neuložené změny. Uložit je jako nový krok?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Save:
                self.ctrl.save_step()
        self.ctrl.select(nid)
        n = self.ctrl.node(nid)
        if n and n["type"] in EDITABLE and n["type"] != self.vs.stage:
            self.set_stage(n["type"])

    # ================================================================== historie a modely
    def save_step(self):
        if self.ctrl.save_step():
            self.flash("Krok uložen do historie.")

    def overwrite_step(self):
        cur = self.ctrl.current
        k = len(self.ctrl.descendants(cur["id"]))
        if k and QMessageBox.question(self, APP_NAME, "Přepsat krok „%s“? Změna se promítne do %d navazujících kroků."
                                      % (cur["title"], k)) != QMessageBox.Yes:
            return
        if self.ctrl.overwrite_step():
            self.flash("Krok přepsán.")

    def discard_draft(self):
        self.ctrl.discard_draft()

    # ---- podklad
    def load_blueprint(self):
        path, _ = QFileDialog.getOpenFileName(self, "Podklad pro pohled", APP_DIR, "Obrázky (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
        if path and self.editor.load_blueprint(path):
            self.flash("Podklad načten. Zarovnejte ho: Podklad → Zarovnat na karoserii.")
            self.editor.start_calibration()

    def _bp_menu_state(self):
        bp = self.editor.blueprint()
        for a in (self.a_bp_cal, self.a_bp_flip, self.a_bp_rm):
            a.setEnabled(bp is not None)
        self.bp_op.setEnabled(bp is not None)
        if bp:
            self.a_bp_flip.blockSignals(True)
            self.a_bp_flip.setChecked(bool(bp.get("flip")))
            self.a_bp_flip.blockSignals(False)
            self.bp_op.blockSignals(True)
            self.bp_op.setValue(int(bp.get("opacity", 0.6) * 100))
            self.bp_op.blockSignals(False)

    def _bp_flip(self, on):
        bp = self.editor.blueprint()
        if bp:
            bp["flip"] = bool(on)
            self.ctrl.blueprints_changed()

    def _bp_opacity(self, v):
        bp = self.editor.blueprint()
        if bp:
            bp["opacity"] = v / 100.0
            self.ctrl.blueprints_changed()

    def _bp_remove(self):
        self.ctrl.blueprints.pop(self.editor.mode, None)
        self.ctrl.blueprints_changed()

    def set_opaque(self, on):
        if self._results_shown("Neprůhledný model je"):
            return
        self.btn_opaque.setChecked(bool(on))
        self.view3d.set_opaque(on)

    def set_mesh_edit(self, on):
        if on and self._only_3d():
            return
        self.btn_mesh.setChecked(bool(on))
        if on:
            if self.view3d.render_mode:
                self.set_render(False)
            if not self.view3d.isVisible():
                self.split3d = True
                self.set_view(self.view_mode if self.view_mode != "3d" else "front")
            self.flash("Táhněte body mřížky. Změny se zapisují do průřezů.")
        self.view3d.set_edit_mode(on)

    # ---- otáčení heatboxu
    def set_rotate_mode(self, on):
        if self.ctrl.platform is None or (on and self._only_3d()):
            on = False
        self.btn_rot.setChecked(bool(on))
        if on:
            if self.view3d.render_mode:
                self.set_render(False)
            if not self.view3d.isVisible():
                self.split3d = True
                self.set_view(self.view_mode if self.view_mode != "3d" else "side")
            self.flash("Chyť barevný kroužek kolem heatboxu a otáčej. Shift = bez přichytávání, Esc = konec.")
        self.view3d.set_rotate_mode(on)

    def set_rot_snap(self, step):
        self.rot_snap = float(step)
        self.view3d.set_rot_snap(step)
        for a in getattr(self, "_snap_actions", []):
            for act in a:
                act.blockSignals(True)
                act.setChecked(abs(act.data() - step) < 1e-9)
                act.blockSignals(False)

    def _heatbox_menu(self, m, header=True):
        """Nabídka otáčení heatboxu (tlačítko v liště pohledu i pravé tlačítko na heatboxu)."""
        from .pose import SNAP_STEPS
        if header:
            t = m.addAction("Heatbox")
            t.setEnabled(False)
            m.addAction("Otáčet kroužky ve 3D", lambda: self.set_rotate_mode(True))
            m.addSeparator()
        for ax in range(3):
            sub = m.addMenu("Otočit kolem osy %s" % "xyz"[ax])
            for deg in (90, -90, 45, -45, 180):
                sub.addAction("%+d°" % deg, lambda a=ax, d=deg: self.rotate_heatbox_by(a, d))
        m.addAction("Nastavit úhly…", self.heatbox_angles_dialog)
        m.addAction("Zrušit otočení", lambda: self.ctrl.rotate_part([0.0, 0.0, 0.0]))
        m.addSeparator()
        sm = m.addMenu("Přichytávání úhlu")
        from PySide6.QtGui import QActionGroup
        grp = QActionGroup(sm)
        acts = []
        for st in SNAP_STEPS:
            a = sm.addAction("vypnuto" if st == 0 else "%g°" % st)
            a.setCheckable(True)
            a.setData(float(st))
            a.setChecked(abs(st - self.rot_snap) < 1e-9)
            a.triggered.connect(lambda _=False, v=st: self.set_rot_snap(v))
            grp.addAction(a)
            acts.append(a)
        self._snap_actions = getattr(self, "_snap_actions", []) + [acts]
        return m

    def _part_context(self, cat, pos):
        if cat != "heatbox" or self.ctrl.platform is None or self.vs.stage == "cfd":
            return
        self._heatbox_menu(QMenu(self)).exec(pos)

    def rotate_heatbox_by(self, ax, deg):
        from .pose import axis_matrix, euler_deg
        R = self.ctrl.design().part_pose("heatbox").R
        self.ctrl.rotate_part(euler_deg(axis_matrix(ax, deg) @ R))

    def heatbox_angles_dialog(self):
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout
        dlg = QDialog(self)
        dlg.setWindowTitle("Otočení heatboxu")
        f = QFormLayout(dlg)
        rot = self.ctrl.design().hb_rot
        spins = []
        for ax in range(3):
            sp = QDoubleSpinBox()
            sp.setRange(-180.0, 180.0)
            sp.setDecimals(1)
            sp.setSuffix(" °")
            sp.setValue(float(rot[ax]))
            f.addRow("Kolem osy %s" % "xyz"[ax], sp)
            spins.append(sp)
        hint = QLabel("Otáčí se kolem středu heatboxu: nejdřív kolem x, pak y, pak z (pevné osy auta).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: %s;" % K["dim"])
        f.addRow(hint)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if dlg.exec() == QDialog.Accepted:
            self.ctrl.rotate_part([sp.value() for sp in spins])

    def set_render(self, on):
        if on and self._results_shown("Vizualizace je"):
            return
        self.btn_render.setChecked(bool(on))
        if on and not self.view3d.isVisible():
            self.set_view("3d")
        if on and self.view3d.edit_mode:
            self.btn_mesh.setChecked(False)
            self.view3d.set_edit_mode(False)
        self.view3d.set_render_mode(on)

    # ================================================================== kanály
    def start_channel_pick(self, what):
        """what: "new" (vstup a pak výstup nového kanálu), "a" nebo "b" (nové umístění konce)."""
        if self.ctrl.platform is None:
            return
        if what != "new" and not self.ctrl.design().channels:
            return
        if self.view3d.edit_mode:
            self.set_mesh_edit(False)
        if self.view3d.render_mode:
            self.set_render(False)
        if not self.view3d.isVisible():
            self.split3d = True
            self.set_view(self.view_mode if self.view_mode != "3d" else "side")
        self._pick = {"what": what, "a": None}
        self.view3d.set_pick_mode("b" if what == "b" else "a")
        self._pick_hint()

    def start_vane_pick(self):
        """Klik ve 3D na místo nové řady vířičů."""
        if self.ctrl.platform is None:
            return
        if self.view3d.render_mode:
            self.set_render(False)
        if not self.view3d.isVisible():
            self.set_view("3d")
        self._pick = {"what": "vg", "a": None}
        self.view3d.set_pick_mode("vg")
        self.p_exp.set_picking(True)
        self.flash("Klikněte ve 3D na místo, kam řada vířičů přijde. Esc = zrušit.")

    def start_line_pick(self):
        """Klik ve 3D na místo, kudy povede nová podélná čára; druhé stisknutí tlačítka výběr zruší."""
        if self._pick is not None:
            self._end_pick("Výběr zrušen.")
            return
        if self.ctrl.platform is None:
            return
        if self.view3d.render_mode:
            self.set_render(False)
        if not self.view3d.isVisible():
            self.set_split(True)
        self._pick = {"what": "line", "a": None}
        self.view3d.set_pick_mode("line")
        self.flash("Klikněte ve 3D na místo, kudy čára povede. Esc = zrušit.")

    def _pick_hint(self):
        what = self._pick["what"]
        if what == "b" or (what == "new" and self._pick["a"] is not None):
            txt = "Klikněte ve 3D na místo výstupu vzduchu."
        else:
            txt = "Klikněte ve 3D na místo vstupu vzduchu."
        txt += " Oranžové kroužky jsou otvory heatboxu. Esc = zrušit."
        self.p_chan.set_picking(txt)
        self.flash(txt)

    def _end_pick(self, msg):
        self._pick = None
        self.view3d.set_pick_mode(None)
        self.p_chan.set_picking(None)
        self.p_exp.set_picking(None)
        if msg:
            self.flash(msg)

    def _channel_picked(self, tgt):
        from . import channels as CH
        if self._pick is None:
            return
        if tgt is None:
            self._end_pick("Výběr zrušen.")
            return
        what = self._pick["what"]
        if what == "vg":
            self._end_pick("Řadu jde přetáhnout myší, klávesa Delete ji smaže.")
            self.p_exp.add_at(tgt["p"])
            return
        if what == "line":
            self._end_pick(None)
            self.editor.add_line_at(*self.ctrl.design().surface_col(tgt["p"]))
            return
        if what == "new" and self._pick["a"] is None:
            self._pick["a"] = tgt
            self.view3d.set_pick_mode("b")
            self._pick_hint()
            return
        ports = {p["key"]: p for p in CH.heatbox_ports(self.ctrl.platform)}

        def end_of(t):
            key = t.get("key") if t["kind"] == "port" else None
            r = round(ports[key]["r"], 2) if key in ports else CH.DEFAULT_R
            return [float(v) for v in t["p"]], key, r
        if what == "new":
            (A, ka, ra), (B, kb, rb) = end_of(self._pick["a"]), end_of(tgt)
            if np.linalg.norm(np.subtract(A, B)) < 3:
                self.flash("Vstup a výstup jsou příliš blízko, zvolte výstup jinde.")
                return
            box = {}

            def fn(data):
                items = data.setdefault("items", [])
                items.append(CH.new_channel(CH.next_name(items), A, B, ka, kb, ra, rb))
                box["i"] = len(items) - 1
            self.ctrl.edit("channels", fn)
            self.vs.set(ch=box["i"], ch_item=None, ch_sec=0, ch_pt=None)
            self._end_pick("Kanál vytvořen – tvar upravte v pohledech Bok, Půdorys a Čelo.")
            return
        P, key, r = end_of(tgt)
        ci = min(max(self.vs.ch, 0), len(self.ctrl.design().channels) - 1)

        def fn(data):
            c = data["items"][ci]
            c[what]["p"] = [round(v, 2) for v in P]
            c[what]["port"] = key
            if key:
                c["secs"] = sorted(c["secs"], key=lambda q: q["t"])
                c["secs"][0 if what == "a" else -1]["pts"] = CH.circle_pts(r)
        self.ctrl.edit("channels", fn)
        self._end_pick("Vstup přesunut." if what == "a" else "Výstup přesunut.")

    # ================================================================== kontrola pravidel
    def run_rules_async(self):
        """Kontrola pravidel ve vlákně na pozadí (po úpravách), výsledek se použije jen pokud je aktuální."""
        if self.ctrl.platform is None or not self.ctrl.models:
            return
        # nikdy dvě kontroly naráz (běží v Pythonu a berou kreslení procesor) a ne během tažení myší
        if getattr(self, "_rules_running", False):
            self._rules_pending = True
            return
        if QApplication.mouseButtons() != Qt.NoButton:
            self._rules_timer.start()
            return
        import threading
        self._rules_running = True
        self._rules_pending = False
        self._rules_gen += 1
        gen, design, plat = self._rules_gen, self._shown_design(), self.ctrl.platform
        design.channels            # vyhodnotit kanály v hlavním vlákně

        def work():
            try:
                res = rules.check(design, plat)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                res = None
            self._rulesDone.emit((gen, res))
        threading.Thread(target=work, daemon=True).start()

    def _rules_ready(self, payload):
        gen, res = payload
        self._rules_running = False
        if getattr(self, "_rules_pending", False):         # mezitím přišla další úprava – zkontrolovat znovu
            self._rules_pending = False
            self._rules_timer.start()
        if gen != self._rules_gen:
            return
        if res is None:
            self.rule_results = []
            self.toolbar.set_rules_state("", 0, 0)
            return
        self.rule_results = res
        self.p_car.set_rules(res)
        self.toolbar.set_rules_state(*rules.summary(res))
        if self.rules_popup.isVisible():
            self.rules_popup.set_results(self.rule_results, self.rule_focus, self.rule_highlight)
        self._update_rule_marks()
        self._show_collisions()

    # ------------------------------------------------------------ automatické úpravy tvaru
    def _auto_start(self, make, ready):
        """Automatická úprava tvaru ve vlákně: make(návrh, platforma, kolize dílů) vrátí výsledek s novými daty etap
        (data). Když se návrh mezitím nezmění, použije se jako jeden krok zpět. ready(výsledek) ho potom převezme
        v hlavním vlákně, None = nepoužil se."""
        import threading
        from . import collision
        shown, plat, model = self.ctrl.design(), self.ctrl.platform, self.ctrl.model
        d = Design(shown.data)
        d.tubes                                    # kanály a clonu vyhodnotit v hlavním vlákně
        self._auto_busy = True
        for b in (self.p_side.nose, self.p_sec.nose.fix):
            b.setEnabled(False)

        def work():
            try:
                res = make(d, plat, collision.get(plat))
            except Exception:  # noqa: BLE001 – automatická úprava nesmí shodit editor
                traceback.print_exc()
                res = None
            self._autoDone.emit((model, shown, res, ready))
        threading.Thread(target=work, daemon=True).start()

    def _auto_ready(self, payload):
        model, shown, res, ready = payload
        now = self.ctrl.design()
        if res is None:
            self.flash("Automatická úprava se nepovedla.")
        elif self.ctrl.model is not model or any(now.data.get(k) != shown.data.get(k) for k in DATA_KEYS):
            self.flash("Návrh se mezitím změnil, úprava se nepoužila.")
            res = None
        else:
            self.ctrl.set_stages(res.data)
        ready(res)
        self._auto_busy = False
        for b in (self.p_side.nose, self.p_sec.nose.fix):
            b.setEnabled(True)

    def fit_interior(self):
        """Tlačítko Opravit: poloha interiéru, podběhy a tvar karoserie se upraví tak, aby se interiér vešel
        (fairing.fit_interior). Po opravě totéž tlačítko vrátí předchozí tvar."""
        if self._auto_busy or self.ctrl.platform is None:
            return
        if self._fitted is not None:
            if self._fitted[1]:
                self.ctrl.undo()
            return
        from . import fairing
        self.rules_popup.hide()
        self._show_fit("Připravuji opravu…", color="acc")
        self._auto_start(lambda d, plat, col: fairing.fit_interior(d, plat, col, self._fitTick.emit), self._fit_ready)

    def _fit_ready(self, res):
        if res is None:
            self._show_fit()
            return
        self._fitted = (self.ctrl.design(), bool(res.data))
        self._show_fit(res.headline(), "Vrátit" if res.data else "", "acc" if res.ok else "amber", res.steps())
        self.flash(res.headline() + ".")

    def round_nose(self):
        """Tlačítko Zaoblit a zjemnit příď (nose.soft_nose, asi vteřina)."""
        if self._auto_busy or self.ctrl.platform is None:
            return
        from . import nose
        self.flash("Zaobluji příď…")
        self._auto_start(nose.soft_nose, lambda res: res and self.flash(res.headline() + "."))

    def _show_fit(self, text="", button="", color="red", steps=()):
        """Stav opravy do proužku ve 3D a do panelů Rozmístění dílů; bez textu zpátky přesah interiéru."""
        self.view3d.set_fit(dict(text=text, button=button, color=color, steps=steps) if text else None)
        r = next((r for r in self.rule_results if r.key == "interier"), None)
        if not text and r is not None and r.status != "ok":
            text = "Interiér se nevejde do karoserie." if r.status == "fail" else "Interiér: %s k povrchu karoserie." % r.value
            button = "Opravit"
        for p in (self.p_side, self.p_plan):
            p.layout_block.set_fit(". ".join([text] + [s[:1].upper() + s[1:] for s in steps]), button, color)

    def _show_collisions(self):
        """Kolize dílů z kontroly pravidel do panelů Rozmístění (upozornění a tlačítko k odsunutí)."""
        r = next((r for r in self.rule_results if r.key == "ulozeni"), None)
        items = (r.data or []) if r is not None else []
        for p in (self.p_side, self.p_plan):
            p.layout_block.set_collisions(items)
        if not self._auto_busy and self._fitted is None:
            self._show_fit()

    def run_rules(self):
        if self.ctrl.platform is None or not self.ctrl.models:
            return
        self._rules_gen += 1
        try:
            self.rule_results = rules.check(self._shown_design(), self.ctrl.platform)
        except Exception:  # noqa: BLE001 – kontrola nesmí shodit editor
            traceback.print_exc()
            self.rule_results = []
            self.toolbar.set_rules_state("", 0, 0)
            return
        self.p_car.set_rules(self.rule_results)
        self.toolbar.set_rules_state(*rules.summary(self.rule_results))
        if self.rules_popup.isVisible():
            self.rules_popup.set_results(self.rule_results, self.rule_focus, self.rule_highlight)
        self._update_rule_marks()
        self._show_collisions()

    def show_rules(self):
        self._rules_timer.stop()
        self.run_rules()
        pop, btn = self.rules_popup, self.toolbar.rules_btn
        pop.set_results(self.rule_results, self.rule_focus, self.rule_highlight)
        pos = btn.mapToGlobal(QPoint(btn.width() - pop.width(), btn.height() + 6))
        pop.move(pos)
        pop.show()

    def _rule_clicked(self, key):
        self.rule_focus = None if self.rule_focus == key else key
        res = next((r for r in self.rule_results if r.key == key), None)
        if self.rule_focus and res is not None and res.status != "ok":
            self.rule_highlight = True
        self.rules_popup.set_results(self.rule_results, self.rule_focus, self.rule_highlight)
        self._update_rule_marks()

    def set_rule_highlight(self, on):
        self.rule_highlight = bool(on)
        if not on:
            self.rule_focus = None
        if self.rules_popup.isVisible():
            self.rules_popup.set_results(self.rule_results, self.rule_focus, self.rule_highlight)
        self._update_rule_marks()

    def _update_rule_marks(self):
        marks = []
        if self.rule_highlight:
            for r in self.rule_results:
                if r.status != "ok" and (self.rule_focus is None or r.key == self.rule_focus):
                    marks.append((r.points, r.status))
        elif self.vs.stage in ("channels", "experiments"):
            # vždy ukázat, kde kanál nebo clona prochází interiérem nebo heatboxem (i bez zvýraznění pravidel)
            key = "kanaly" if self.vs.stage == "channels" else "clona"
            for r in self.rule_results:
                if r.key == key and r.status == "fail" and r.points is not None and len(r.points):
                    marks.append((r.points, "fail"))
        self.a_rule_hl.setChecked(self.rule_highlight)
        self.vs.marks = marks
        self.view3d.set_marks(marks)
        self.editor.update()

    def flash(self, text):
        self.msg_label.setText(text)
        self._msg_timer.start(4000)

    def delete_current(self):
        self.delete_node(self.ctrl.model["current"])

    def delete_node(self, nid):
        n = self.ctrl.node(nid)
        if n is None or n["parent"] is None:
            return
        k = len(self.ctrl.descendants(nid))
        msg = "Smazat krok „%s“%s?" % (n["title"], (" a %d navazujících kroků" % k) if k else "")
        if QMessageBox.question(self, APP_NAME, msg) == QMessageBox.Yes:
            self.ctrl.delete_node(nid)

    def rename_node(self, nid):
        n = self.ctrl.node(nid)
        if n is None:
            return
        t, ok = QInputDialog.getText(self, "Přejmenovat krok", "Název kroku:", text=n["title"])
        if ok:
            self.ctrl.rename_node(nid, t)

    def node_menu(self, nid, pos):
        n = self.ctrl.node(nid)
        m = QMenu(self)
        m.addAction("Přejmenovat…", lambda: self.rename_node(nid))
        m.addSeparator()
        a = m.addAction("Smazat", lambda: self.delete_node(nid))
        a.setEnabled(n["parent"] is not None)
        m.exec(pos)

    def model_menu(self, i, pos):
        m = QMenu(self)
        m.addAction("Přejmenovat…", lambda: self.rename_model(i))
        m.addAction("Duplikovat", lambda: self.ctrl.duplicate_model(i))
        a = m.addAction("Smazat", lambda: self.delete_model(i))
        a.setEnabled(len(self.ctrl.models) > 1)
        m.exec(pos)

    def rename_model(self, i):
        t, ok = QInputDialog.getText(self, "Přejmenovat model", "Název modelu:", text=self.ctrl.models[i]["name"])
        if ok:
            self.ctrl.rename_model(i, t)

    def delete_model(self, i):
        if len(self.ctrl.models) <= 1:
            return
        if QMessageBox.question(self, APP_NAME, "Smazat model „%s“ i s celou historií?" % self.ctrl.models[i]["name"]) == QMessageBox.Yes:
            self.ctrl.delete_model(i)

    # ================================================================== soubory
    def _update_title(self):
        name = os.path.basename(self.ctrl.file_path) if self.ctrl.file_path else "Nový projekt"
        self.setWindowTitle("%s%s — %s" % (name, " •" if self.ctrl.dirty else "", APP_NAME))

    def _confirm_discard(self):
        if not self.ctrl.dirty:
            return True
        r = QMessageBox.question(self, APP_NAME, "Projekt obsahuje neuložené změny. Uložit je?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Save:
            return self.save_project()
        return r == QMessageBox.Discard

    def new_project(self):
        if self._confirm_discard():
            self.ctrl.new_project()
            self.vs.set(side_sel=None, plan_sel=None, station=4)
            self.set_stage("side", force=True)
            self._update_title()

    def open_project(self):
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Otevřít projekt", APP_DIR, PROJECT_FILTER)
        if not path:
            return
        try:
            d, plat = Controller.read_project(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, APP_NAME, "Projekt se nepodařilo otevřít:\n%s" % e)
            return
        if plat and not os.path.exists(plat):
            QMessageBox.warning(self, APP_NAME, "Platforma projektu nebyla nalezena:\n%s\nVyberte ji prosím." % plat)
            plat, _ = QFileDialog.getOpenFileName(self, "Platforma (STEP)", APP_DIR, STEP_FILTER)
        if not plat and self.ctrl.platform is None:
            QMessageBox.warning(self, APP_NAME, "Projekt nejde otevřít bez platformy.")
            return
        apply = lambda: (self.ctrl.apply_project(d, path), self.vs.set(side_sel=None, plan_sel=None), self._update_title())
        if plat and (self.ctrl.platform is None or os.path.abspath(plat) != os.path.abspath(self.ctrl.platform.path)):
            self.load_platform(plat, then=apply)
        else:
            apply()

    def save_project(self, path=None):
        path = (path if isinstance(path, str) else None) or self.ctrl.file_path      # z menu přijde bool
        if not path:
            return self.save_project_as()
        try:
            self.ctrl.save(path)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            QMessageBox.critical(self, APP_NAME, "Uložení se nezdařilo (původní soubor zůstal beze změny):\n%s" % e)
            return False
        self._update_title()
        return True

    def save_project_as(self):
        start = self.ctrl.file_path or os.path.join(APP_DIR, "projekt.acd")
        path, _ = QFileDialog.getSaveFileName(self, "Uložit projekt", start, PROJECT_FILTER)
        if not path:
            return False
        if not os.path.splitext(path)[1]:
            path += ".acd"
        return self.save_project(path)        # cesta projektu se změní až po úspěšném uložení

    def import_cooling(self, kind):
        """Import chladicí soustavy do nového modelu (kanály zamčené k heatboxu, karoserie beze změny)."""
        if self.ctrl.platform is None:
            return
        from .inventor_io import inventor_installed
        if kind == "inventor":
            if not inventor_installed():
                QMessageBox.warning(self, "Import z Inventoru",
                                    "Inventor není na tomto počítači nainstalovaný. Uložte sestavu v Inventoru jako "
                                    "STEP a použijte Importovat → Chladicí soustava → STEP.")
                return
            flt = "Inventor (*.iam *.ipt)"
        else:
            flt = "STEP (*.stp *.step)"
        start = self.ctrl.cooling_cfd.get("import_dir") or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(self, "Importovat chladicí soustavu", start, flt)
        if not path:
            return
        self.ctrl.cooling_cfd["import_dir"] = os.path.dirname(path)
        from .import_dialog import CoolingImportDialog
        dlg = CoolingImportDialog(self.ctrl, path, self)
        dlg.exec()
        if dlg.created:
            self.set_stage("channels")
            msg = ("Soustava je v novém modelu „%s“. Kanály jsou zamčené k heatboxu – soustavu napolohujete "
                   "posunem heatboxu v panelu Rozmístění (Bok / Půdorys) nebo tažením v pohledu." % self.ctrl.model["name"])
            if dlg.place_msg:
                msg += "\n\n" + dlg.place_msg
            QMessageBox.information(self, "Import chladicí soustavy", msg)

    def show_cooling_cfd(self):
        if self.ctrl.platform is None:
            return
        from .cooling_dialog import CoolingCfdDialog
        dlg = CoolingCfdDialog(self.ctrl, self)
        dlg.exec()
        self._update_cluster()

    def export_stl(self):
        """Karoserie (s vyříznutými kanály) jako uzavřená síť do STL. Řez a sešití běží na pozadí."""
        if self.ctrl.platform is None or self._export_dlg is not None or self._results_shown("Export karoserie je"):
            return
        c = self.car.car() if self.car.active else None      # v kroku CFD se exportuje auto, které je vidět
        names = (c["model"], c["title"]) if c is not None else (self.ctrl.model["name"], self.ctrl.current["title"])
        name = "%s_%s.stl" % tuple(n.replace(" ", "_") for n in names)
        path, _ = QFileDialog.getSaveFileName(self, "Exportovat karoserii", os.path.join(APP_DIR, name), "STL (*.stl)")
        if not path:
            return
        import threading
        import pyvista as pv
        from PySide6.QtWidgets import QProgressDialog
        from . import cut
        d = self._shown_design()
        pts, faces = d.body_mesh()
        body = pv.PolyData(pts, faces).triangulate()
        n_ch = sum(c is not None for c in d.channels) + experiments.data_of(d.data.get("experiments"))["curtain"]["on"]
        state = {"cancel": False}
        dlg = QProgressDialog("Vyřezávám kanály a sešívám síť karoserie…" if n_ch else "Připravuji síť karoserie…",
                              "Zrušit", 0, 0, self)
        dlg.setWindowTitle("Export STL")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.canceled.connect(lambda: state.update(cancel=True))
        self._export_dlg = dlg

        def work():
            try:
                res = cut.closed_body(d, body, d.tubes, cancel=lambda: state["cancel"])
            except cut.Cancelled:
                res = None
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                res = e
            self._exportDone.emit((path, res))
        threading.Thread(target=work, daemon=True).start()
        dlg.show()

    def _on_export_done(self, payload):
        path, res = payload
        if self._export_dlg is not None:
            self._export_dlg.close()
            self._export_dlg.deleteLater()
            self._export_dlg = None
        if res is None:
            return
        if isinstance(res, Exception):
            QMessageBox.warning(self, APP_NAME, "Export se nepovedl: %s" % res)
            return
        mesh, info = res
        try:
            mesh.save(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, "Soubor se nepodařilo uložit:\n%s\n\n%s" % (path, e))
            return
        msg = "Karoserie uložena do:\n%s" % path
        if info.get("channels"):
            msg += "\n\nKanály jsou z karoserie vyříznuté."
        done, want = info.get("vanes") or (0, 0)
        if want:
            msg += "\n\nVířiče jsou součástí karoserie (%s)." % plural(done, "lamela", "lamely", "lamel") + (
                " Do sítě se nepodařilo přidat %s, posuňte jejich řadu." % plural(
                    want - done, "lamelu", "lamely", "lamel") if done < want else "")
        if info["open"] or info["nonmanifold"]:
            QMessageBox.warning(self, APP_NAME, msg + (
                "\n\nSíť se ale nepodařilo úplně uzavřít (%d volných hran, %d hran s víc než dvěma plochami). "
                "Obvykle to způsobí kanál, který prochází sám sebou nebo se s jiným kanálem překrývá v dlouhém "
                "úseku – zkontroluj trasu kanálů. Slicer nebo oprava sítě (např. v Prusa/Bambu Studiu) zbylé "
                "díry obvykle zacelí." % (info["open"], info["nonmanifold"])))
            return
        QMessageBox.information(self, APP_NAME, msg + "\nSíť je uzavřená (vodotěsná, jednotně orientovaná) – "
                                "připravená pro 3D tisk nebo import do CAD.")

    # ================================================================== nápověda
    def show_controls(self):
        """Nápověda k ovládání v okně s posuvníkem (celá by se na obrazovku nevešla)."""
        import re
        from html import escape
        from PySide6.QtWidgets import QDialog, QTextBrowser
        text = (
            "2D pohledy (Bok, Půdorys, Čelo)\n"
            "• tažení bodu levým tlačítkem – úprava tvaru\n"
            "• Shift + tažení – pouze svislý posun bodu v boku\n"
            "• dvojklik na prázdné místo – přidání bodu\n"
            "• Delete nebo pravé tlačítko na bodu – smazání bodu\n"
            "• kolečko – zoom, pravé/prostřední tlačítko – posun, F – přizpůsobit\n\n"
            "• tažení interiéru nebo heatboxu – posun dílu (interiér drží střed auta, jde jen po délce a na výšku)\n\n"
            "3D pohled v krocích Boční obrys a Průřezy: body bočního obrysu (zelené) a podélných čar (fialové) jdou táhnout "
            "přímo na karoserii – za bod volně, za barevnou šipku jen podél jedné osy. Dvojklik na obrysu nebo na čáře "
            "přidá bod, Delete ho smaže. Boční obrys určuje výšku všech průřezů, ty se mění s ním.\n\n"
            "Čelo: průřez je volná křivka. Zelené čtverečky jsou výška bočního obrysu v místě průřezu, tažením nahoru "
            "a dolů se mění. Tyrkysový kosočtverec (napojení na půdorys) se posouvá jen svisle. Body nad 100 % výšky "
            "vystoupí nad boční obrys (např. blatníky). Pravé tlačítko na bodu nebo na čáře: ostrá hrana a ostré "
            "spojení bodů (rovná úsečka), stejně i v panelu vpravo. Pás pod pohledem začíná průřezem přídě a končí "
            "průřezem zádě.\n\n"
            "Odtržení proudu: panel průřezu zádě ukazuje, jestli je hrana zádě ostrá a jestli se k ní karoserie "
            "zužuje nejvýš o 12°, na bocích za kolem o 10° – tak má proud vydržet až na konec a odtrhnout se vždy na "
            "stejném místě. Strmější tvar upraví tlačítko Pozvolný ostrý konec. Tenké čáry u zádě v Boku a Půdorysu "
            "ukazují úhly 5 až 30°, každá začíná tam, odkud je obrys strmější než ona.\n\n"
            "Podélné čáry: v kroku Průřezy tlačítko Podélná čára vlevo dole ve 3D a klik na karoserii. Čára vede po celé "
            "délce auta na obou bocích a její body karoserii plynule tvarují. Na průřezech nezávisí: posunutý bod (plný) "
            "drží svou polohu, i když se průřezy změní, a čára zase nemění je – výsledný tvar v Čele ukazuje čárkovaná "
            "křivka. Prázdný bod je volný a řídí se průřezy. Delete smaže vybraný bod, bez výběru bodu celou čáru.\n\n"
            "Zaoblení přídě: tlačítko Zaoblit a zjemnit příď (Boční obrys a průřez přídě) zaoblí její hrany co největším "
            "poloměrem do 25 mm. Poloměry jdou změnit i ručně v poli Čelo nahoře a Čelo dole.\n\n"
            "Interiér v karoserii: v neprůhledném režimu (O) je červeně vyznačené, kde z ní vyčnívá. Tlačítko Opravit "
            "dole ve 3D, v Rozmístění a v Pravidlech posune interiér, stáhne podběhy ke kolům a zbytek dotvaruje tak, "
            "aby čelní plocha auta vzrostla co nejméně.\n\n"
            "Historie: úpravy se dělají v rozpracovaném stavu. Uložit krok (Ctrl+Enter) přidá krok do historie – "
            "pokud vybraný krok už má pokračování, vznikne odbočka. Přepsat zapíše změnu do vybraného kroku "
            "a promítne ji do všech navazujících.\n\n"
            "Kanály: Nový kanál, potom ve 3D klik na vstup a na výstup vzduchu (oranžové kroužky = otvory heatboxu). "
            "Trasu kanálu tvarujte v Boku a Půdorysu (tažení bodů, dvojklik přidá bod), průřez v Čele. "
            "Průřezy kanálu vybíráte v pásu pod pohledem. Rozvětvit = kanál končí ve vybraném bodě a pokračuje "
            "větví zrcadlenou na obě strany; po vypnutí symetrie vznikne samostatná druhá větev. Odbočka = nová "
            "větev z vybraného bodu. Vstup u osy auta se ve 3D i v půdorysu přichytí na střed (zelená značka). "
            "Kanály se z karoserie ve 3D i v exportu STL vyřezávají. Volný konec může mít typ otvoru: výřez, "
            "sací hrdlo se stěnou (část nad karoserií je součástí karoserie, jako sání F-16) nebo NACA – "
            "zapuštěná rampa, z jejíhož hrdla vede kanál.\n\n"
            "Experimenty: vířiče drží proud na strmé zádi. Přidat řadu = klik ve 3D kamkoli na karoserii, řada jde pak "
            "přetáhnout myší a smazat klávesou Delete. Navrhnout ji umístí na střechu před strmou záď. Velikost lamel "
            "se spočítá z tloušťky mezní vrstvy. Vzduchové clony vedou vzduch z rohu přídě štěrbinou podél předních "
            "kol.\n\n"
            "CFD (krok v horní liště): celé auto v tunelu včetně chladicí soustavy. Dole pod 3D jsou dvě záložky. "
            "Nová simulace: vlevo zaškrtni auta z otevřeného projektu (klik na řádek ukáže auto ve 3D) a připoj se "
            "na Chronos, vpravo nastav výpočet a dávku odešli. Vyhodnocení výsledků: vlevo dávky, jejich stažení, "
            "zastavení a dopočítání; ve 3D tlak na autě, řezy a proudnice (co se kreslí, se volí vpravo), nahoře "
            "se místo 3D přepne srovnání aut, průběh výpočtu, řezy se sítí, kanály a podrobnosti dávky.\n\n"
            "CFD chlazení (tlačítko v horní liště na záložce Kanály, jen chladicí soustava bez auta): Nastavení – "
            "návrhy s kanály do dávky, rychlosti, Cp0 vstupu a tlak každého výstupu (výběr kliknutím ve 3D); "
            "Odeslání – připojení na Chronos "
            "(VPN), výběr uzlů a odeslání dávky do ~/SKODA; Výsledky – stažení, srovnání K, φ a průtoku, řezy "
            "heatboxem a 3D proudnice.\n\n"
            "Importovat → Chladicí soustava → Inventor: sestava .iam (nebo díl .ipt) se otevře v nainstalovaném "
            "Inventoru na pozadí (bez ručního převodu na STEP). Potrubí se převede na editovatelné kanály, záslepky "
            "otvorů se zahodí a soustava vznikne jako nový model s kanály zamčenými k heatboxu. Karoserie se "
            "nemění – soustavu napolohujte posunem heatboxu (pole v panelu Kanály / Rozmístění nebo tažením "
            "v pohledu) a kanály se do karoserie vyříznou. Zámek jde vypnout zaškrtávátkem „Kanály zamčené "
            "k heatboxu“.\n\n"
            "Otočení heatboxu: tlačítko Otočit heatbox v liště pohledu (R) ukáže ve 3D kroužky os X/Y/Z kolem "
            "středu heatboxu – chyť kroužek a otáčej. Úhel se přichytává na zvolený krok (šipka u tlačítka: "
            "vypnuto, 1°–90°), Shift při tažení přichytávání dočasně vypne, Esc otáčení ukončí. Pravé tlačítko "
            "na heatboxu (2D i 3D) nabízí otočení o ±45°/±90°/180° kolem os, zadání úhlů a zrušení otočení; "
            "úhly jsou i v panelu Rozmístění. Se zámkem se kanály otočí s heatboxem. U souměrného kanálu "
            "musí heatbox zůstat souměrný podle osy auta (otočení kolem y nebo po 90° kolem z), jinak "
            "zrcadlená kopie mine otvor – CFD na to upozorní.\n\n"
            "V okně CFD chlazení vlevo dole: Importovat soustavu… – soustava z Inventoru nebo STEP se "
            "přidá jen do seznamu ke srovnání (do žádného modelu, uloží se s projektem). Bez auta se vstupy "
            "a výstupy uzavřou koncovými plochami potrubí. Odebrat ji jde pravým tlačítkem v seznamu.\n\n"
            "Pravidla: tlačítko v horní liště (Ctrl+R) – kontrola se přepočítává po každé úpravě. "
            "Klik na pravidlo zvýrazní místo porušení ve 3D i 2D (Ctrl+Shift+R zapne/vypne zvýraznění).\n\n"
            "Pohledy 1–4, V vizualizace, O neprůhledný model, E úprava sítě, Ctrl+Z / Ctrl+Y zpět a znovu.")
        dlg, view, close = QDialog(self), QTextBrowser(), text_button("Zavřít")
        dlg.setWindowTitle("Ovládání")
        view.setStyleSheet("QTextBrowser { background: transparent; border: none; padding: 4px 8px; }")
        heads = re.sub(r"(^|\n\n)([^•:(\n]{2,45}?)(?= ?[:(])", r"\1<b>\2</b>", escape(text))     # témata tučně
        view.setHtml(heads.replace("\n", "<br>"))
        close.clicked.connect(dlg.accept)
        v = QVBoxLayout(dlg)
        v.addWidget(view, 1)
        v.addWidget(close, 0, Qt.AlignRight)
        dlg.resize(660, min(780, int(0.85 * self.screen().availableGeometry().height())))
        dlg.exec()

    def show_about(self):
        from . import updater
        QMessageBox.about(self, APP_NAME, "%s\nNávrh karoserie pro ŠKODA Aero Challenge.\nVerze %s%s" % (
            APP_NAME, updater.version(),
            "\nAktualizace: z GitHubu (větev %s)%s" % (updater.BRANCH, " – vývojářský počítač, jen upozornění"
                                                     if updater.is_dev() else "")
            if updater.available() else "\nAktualizace: vypnuté (složka není klon repozitáře)"))

    # ================================================================== aktualizace
    def _build_update_bar(self):
        bar = QWidget()
        bar.setObjectName("UpdateBar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bar.setStyleSheet("#UpdateBar { background: %s; border-bottom: 1px solid %s; }" % (K["sel"], K["acc"]))
        h = QHBoxLayout(bar)
        h.setContentsMargins(14, 5, 10, 5)
        h.setSpacing(10)
        self.upd_label = QLabel("")
        self.upd_label.setStyleSheet("color: %s;" % K["text"])
        h.addWidget(self.upd_label, 1)
        go = text_button("Aktualizovat a restartovat", primary=True)
        go.clicked.connect(self.apply_update)
        later = text_button("Později")
        later.clicked.connect(bar.hide)
        h.addWidget(go)
        h.addWidget(later)
        bar.hide()
        self.upd_bar = bar
        return bar

    def check_updates(self, silent=True):
        """Kontrola GitHubu ve vlákně; výsledek přijde signálem _updateChecked."""
        from . import updater
        import threading
        if getattr(self, "_upd_running", False):
            return
        self._upd_running = True

        def run():
            try:
                res = updater.check()
            except Exception as e:  # noqa: BLE001
                res = {"behind": 0, "error": str(e)}
            self._updateChecked.emit(res, silent)
        threading.Thread(target=run, daemon=True).start()

    def _on_update_checked(self, res, silent):
        from . import updater
        self._upd_running = False
        n = res.get("behind", 0)
        if n:
            log = res.get("log") or []
            self.upd_label.setText("Je k dispozici nová verze aplikace (%d %s)%s%s" % (
                n, "změna" if n == 1 else "změny" if n < 5 else "změn",
                (": " + "; ".join(log[:3]) + ("…" if len(log) > 3 else "")) if log else "",
                " · doinstaluje i knihovny" if res.get("deps") else ""))
            self.upd_label.setToolTip("\n".join(log))
            self.upd_bar.show()
        if silent:
            return
        if res.get("error"):
            QMessageBox.warning(self, "Aktualizace", "Kontrola se nepovedla: %s" % res["error"])
        elif not n:
            QMessageBox.information(self, "Aktualizace", "Máš nejnovější verzi (%s)." % updater.version())

    def apply_update(self):
        """Uloží/zahodí rozpracovaný projekt, nahraje novou verzi a spustí aplikaci znovu."""
        from . import updater
        if not self._confirm_discard():
            return
        self._skip_confirm = True
        app = QApplication.instance()
        app.setQuitOnLastWindowClosed(False)
        if not self.close():
            self._skip_confirm = False
            app.setQuitOnLastWindowClosed(True)
            return
        from PySide6.QtWidgets import QProgressDialog
        dlg = QProgressDialog("Nahrávám novou verzi…", None, 0, 0)
        dlg.setWindowTitle("Aktualizace")
        dlg.setMinimumDuration(0)
        dlg.show()
        out = updater._in_thread(app, updater.apply)
        dlg.close()
        if not out.get("ok"):
            QMessageBox.warning(None, "Aktualizace", "Aktualizace se nepovedla: %s\n\nAplikace se spustí znovu ve "
                                "stávající verzi." % out.get("error"))
        elif out.get("backups"):
            QMessageBox.information(None, "Aktualizace", "Nová verze přepsala soubory, které jsi měl upravené. "
                                    "Tvoje verze jsou uložené vedle:\n\n" + "\n".join(out["backups"]))
        updater.restart()
        app.quit()

    # ================================================================== okno
    def _set_dark_titlebar(self):
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = int(self.winId())
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
            cap = ctypes.c_int(0x00070907)  # COLORREF 0x00BBGGRR
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap), ctypes.sizeof(cap))
        except Exception:
            pass

    def closeEvent(self, e):
        if not getattr(self, "_skip_confirm", False) and not self._confirm_discard():
            e.ignore()
            return
        busy = self.car.busy
        if busy is not None and busy["kind"] != "check" and QMessageBox.question(
                self, APP_NAME, "Dávka pro CFD se právě připravuje nebo nahrává na Chronos. Zavřít program a odeslání "
                                "přerušit?") != QMessageBox.Yes:
            e.ignore()
            return
        self.car.closing = True
        self.car.cancel()
        if self._loader is not None and self._loader.isRunning():
            self._loader.wait(15000)
        self.view3d.close()
        e.accept()
