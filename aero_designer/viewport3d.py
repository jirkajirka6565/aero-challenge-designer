"""3D pohled (PyVista/VTK): platforma, karoserie, obrysy a průřezy.

Režimy: pracovní (průhledná karoserie), vizualizace (neprůhledná, stínovaná), úprava sítě
(tahání bodů mřížky a šipky X/Y/Z; změny se zapisují do průřezů) a otáčení heatboxu (kroužky os X/Y/Z
kolem jeho středu, přichytávání úhlu, Shift = bez přichytávání).
"""
import os
import threading
import traceback

os.environ.setdefault("QT_API", "pyside6")

import numpy as np
import pyvista as pv
from pyvistaqt import QtInteractor
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QIcon
from PySide6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSlider, QToolButton,
                               QVBoxLayout, QWidget)

from . import experiments, fairing, interior
from .editor2d import INNER_U, glued_at, put_line_point, put_side_point, set_section_point, set_station_u
from .geometry import fit_controls, insert_point, is_end, line_free
from .theme import K, icon

pv.global_theme.allow_empty_mesh = True

PART_STYLE = {
    "podvozek": dict(color=K["wood"], opacity=1.0),
    "kola": dict(color="#2B312C", opacity=1.0),
    "interier": dict(color=K["inter"], opacity=0.35),
    "heatbox": dict(color=K["heat"], opacity=0.6),
    "drzaky": dict(color="#56625A", opacity=1.0),
    "ostatni": dict(color="#56625A", opacity=1.0),
}
PAINTS = {"Perleťová": "#D9E0DA", "Grafitová": "#2F3532", "Zelená": "#2E6B4A", "Stříbrná": "#B9C0C4"}
MOVABLE = ("interier", "heatbox")
AXIS_COLORS = {0: "#E2574C", 1: "#5CD88E", 2: "#4DA3FF"}
GIZMO_LEN = 26.0
RING_PX = 9.0          # vzdálenost kurzoru od kroužku (px), do které ho lze chytit
# v kroku CFD se místo mřížky podlahy a hranic pravidel kreslí tunel; obrysy a průřezy by jen rušily
TUNNEL_HIDES = {"grid", "limits", "side", "plan", "sections"}


def _lines(polylines, closed=False):
    pts, cells, off = [], [], 0
    for pl in polylines:
        pl = np.asarray(pl, float)
        if len(pl) < 2:
            continue
        if closed:
            pl = np.vstack([pl, pl[:1]])
        pts.append(pl)
        cells.append(np.concatenate([[len(pl)], np.arange(off, off + len(pl))]))
        off += len(pl)
    if not pts:
        return pv.PolyData()
    return pv.PolyData(np.vstack(pts), lines=np.concatenate(cells))


def _luma(hexcol):
    r, g, b = pv.Color(hexcol).float_rgb
    return 0.299 * r + 0.587 * g + 0.114 * b


HB_ROLE_COLOR = {"hotend": "#E0532F", "wires": "#4F78B0", "bolt": "#A3ABA6"}   # vnitřek heatboxu – vždy plný
OPACITY_DEFAULT = {"body": 0.5, "interier": 0.35, "heatbox": 0.6}


class ViewOptions(QFrame):
    """Panel v levém horním rohu 3D okna: zobrazení karoserie a viditelnost karoserie, interiéru a heatboxu."""
    bodyToggled = Signal(bool)
    opacityChanged = Signal(str, float)
    ROWS = (("body", "Karoserie"), ("interier", "Interiér"), ("heatbox", "Heatbox"))

    def __init__(self, op, parent=None):
        super().__init__(parent)
        self.setObjectName("ViewOpts")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#ViewOpts { background: %s; border: 1px solid %s; border-radius: 6px; }"
                           "QLabel { color: %s; background: transparent; } QCheckBox { background: transparent; }"
                           % (K["panel"], K["line"], K["muted"]))
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 6, 10, 8)
        v.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.body = QCheckBox("Karoserie")
        self.body.setChecked(True)
        self.body.setToolTip("Zobrazit / skrýt karoserii (kanály a díly uvnitř zůstanou)")
        self.body.toggled.connect(self.bodyToggled)
        self.fold = QToolButton()
        self.fold.setText("▾")
        self.fold.setToolTip("Sbalit / rozbalit viditelnost dílů")
        self.fold.setStyleSheet("QToolButton { border: none; background: transparent; color: %s; padding: 0 2px; }"
                                % K["dim"])
        self.fold.clicked.connect(self._toggle_fold)
        head.addWidget(self.body)
        head.addStretch(1)
        head.addWidget(self.fold)
        v.addLayout(head)
        self.box = QWidget()
        self.box.setStyleSheet("background: transparent;")
        g = QGridLayout(self.box)
        g.setContentsMargins(0, 2, 0, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(2)
        cap = QLabel("Viditelnost")
        cap.setStyleSheet("color: %s; font-size: 10px;" % K["dim"])
        g.addWidget(cap, 0, 0, 1, 3)
        self.sliders, self.values = {}, {}
        for r, (key, name) in enumerate(self.ROWS, start=1):
            sl = QSlider(Qt.Horizontal)
            sl.setRange(5, 100)
            sl.setFixedWidth(110)
            sl.setValue(int(round(op[key] * 100)))
            val = QLabel("%d %%" % sl.value())
            val.setFixedWidth(34)
            sl.valueChanged.connect(lambda x, k=key, lab=val: (lab.setText("%d %%" % x),
                                                              self.opacityChanged.emit(k, x / 100.0)))
            g.addWidget(QLabel(name), r, 0)
            g.addWidget(sl, r, 1)
            g.addWidget(val, r, 2)
            self.sliders[key], self.values[key] = sl, val
        v.addWidget(self.box)
        self.adjustSize()

    def _toggle_fold(self):
        on = not self.box.isVisible()
        self.box.setVisible(on)
        self.fold.setText("▾" if on else "▸")
        self.adjustSize()

    def set_body_checked(self, on):
        self.body.blockSignals(True)
        self.body.setChecked(bool(on))
        self.body.blockSignals(False)

    def set_body_slider(self, enabled, why=""):
        sl = self.sliders["body"]
        sl.setEnabled(enabled)
        sl.setToolTip("" if enabled else why)


class FitChip(QFrame):
    """Proužek dole ve 3D okně: o kolik interiér z karoserie vyčnívá, tlačítko s automatickou opravou a její výsledek."""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FitChip")
        self.setAttribute(Qt.WA_StyledBackground, True)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 4, 5, 4)
        h.setSpacing(10)
        self.lab = QLabel("")
        self.lab.setTextFormat(Qt.RichText)
        self.btn = QPushButton("")
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self.clicked)
        h.addWidget(self.lab)
        h.addWidget(self.btn)
        self.set_state("")

    def set_state(self, text, button="", color="red", tip="", steps=()):
        """steps = co se změnilo (řádky pod textem)"""
        self.lab.setText(text + "".join("<br><span style='color:%s; font-size:11px'>%s</span>" % (K["muted"], s)
                                        for s in steps))
        self.btn.setText(button)
        self.btn.setToolTip(tip)
        self.btn.setVisible(bool(button))
        self.setStyleSheet("#FitChip { background: %s; border: 1px solid %s; border-radius: 6px; } QLabel { color: %s; "
                           "background: transparent; }" % (K["panel"], K[color], K["text"]))
        self.adjustSize()


class Viewport3D(QWidget):
    picked = Signal(object)        # výběr bodu kanálu: {"kind": "point"|"port", "p": (3,), "key": ...} nebo None
    _pokeDone = Signal(object)     # přesah interiéru spočítaný ve vlákně
    fitClicked = Signal()          # tlačítko v proužku o přesahu interiéru
    lineClicked = Signal()         # tlačítko Podélná čára (při výběru místa Zrušit)
    pointAdded = Signal(str, object, float)   # dvojklik na čáře ("line", čára, u) nebo obrysu ("side", křivka, x)
    pointDelete = Signal()         # Delete s vybranou podélnou čárou nebo bodem bočního obrysu
    _cutDone = Signal(object)      # výsledek řezu kanálů z vlákna
    _vanesDone = Signal(object)    # vířiče spočítané ve vlákně
    expReady = Signal()            # vířiče a clona jsou spočítané (panel Experimenty ukáže rozměry)
    rowPicked = Signal(int)        # klik na řadu vířičů
    rowMoved = Signal(int, object)      # řada vířičů přetažená na jiné místo {"x", "s"}
    rowDelete = Signal()           # Delete v kroku Experimenty
    partContext = Signal(str, object)   # pravé tlačítko na dílu (kategorie, globální poloha kurzoru)
    rotateModeChanged = Signal(bool)    # otáčení heatboxu vypnuté z pohledu (Esc)
    bodyToggled = Signal(bool)          # zaškrtávátko Karoserie v panelu vlevo nahoře

    def __init__(self, ctrl=None, vs=None, parent=None):
        super().__init__(parent)
        self.ctrl, self.vs = ctrl, vs
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.plotter = QtInteractor(self, auto_update=False)
        lay.addWidget(self.plotter.interactor)
        self.plotter.set_background(K["vp"])
        try:                           # dvojklik by vrátil obsluhu myši PyVisty (kvůli grafům, které tu nejsou)
            self.plotter.iren.untrack_click_position("left")
        except Exception:
            pass
        try:
            self.plotter.enable_depth_peeling(number_of_peels=6)
        except Exception:
            pass
        try:
            self.plotter.enable_anti_aliasing("ssaa")
        except Exception:
            pass
        try:
            self.plotter.add_camera_orientation_widget()
        except Exception:
            pass
        self.layers, self.visible, self.meshes = {}, {}, {}
        self.part_actors = {}
        self.render_mode = False
        self.render_sections = False   # průřezy na neprůhledném modelu
        self.show_wire = False         # síť na modelu
        self.opaque = False            # neprůhledná karoserie i při úpravách
        self.rings_actor = None
        self.paint = PAINTS["Perleťová"]
        self.body_actor = None
        self.wire_actor = None
        self.grid_actors = []
        self.gizmo_actors = {}
        self._gizmo_obs = None
        self.mark_actors = {}
        self._marks = []
        self._overlay = None
        self._pending = None
        self._timer = QTimer(self, singleShot=True, interval=30, timeout=lambda: self._apply(coarse=True))
        self._fine = QTimer(self, singleShot=True, interval=280, timeout=lambda: self._apply(coarse=False))
        self._has_camera = False
        self._first = True
        self.edit_mode = False
        self.design = None
        self._edit_style = None
        self._orig_style = None
        self._drag = None
        self._drag_n = 0
        self._cand = None
        self._gizmo = None             # vybraný bod, u kterého jsou šipky (_handle)
        self._sgn, self._sgn_of = 1.0, None    # na kterém boku šipky jsou a pro který bod to platí
        self._axis_hover = None
        self.tunnel_mode = False       # krok CFD: tunel, podlaha a místa snímačů
        self.results_mode = False      # výsledky CFD: auto z projektu je schované, kreslí car_scene.CarScene
        self.results_bounds = None     # obálka auta ve výsledcích [x0, x1, y0, y1, z0, z1]
        self.legend = None             # panel se stupnicemi výsledků (místo panelu viditelnosti)
        self.tunnel_frame = "auto"     # záběr v kroku CFD: "auto" | "tunel"
        self._tunnel = None            # (rozměry oblasti z car_cfd.tunnel_box, x snímačů, z spodku desky)
        self.pick = None               # "a" | "b" – čeká se na klik pro vstup/výstup kanálu
        self._body_tri = None
        self._port_pts, self._port_keys = np.zeros((0, 3)), []
        self.chan_actors = {}
        self._mesh_design, self._mesh_fine = None, False
        self._cut_gen, self._cut_active, self._walls = 0, False, {}
        self._cut_sig = None           # pro jaké kanály, díly a clonu platí zobrazený řez
        self._vanes, self.vane_actors = [], {}      # vířiče po řadách: síť, středy lamel a jejich normály
        self._sel_actor = None         # obrys vybraného průřezu
        self._cutDone.connect(self._on_cut)
        self._vanesDone.connect(self._on_vanes)
        self._body_sig, self._body_fine = None, None
        self._cut_timer = QTimer(self, singleShot=True, interval=350, timeout=self._start_cut)
        self.rotate_mode = False       # kroužky pro otáčení heatboxu
        self.rot_snap = 15.0           # krok přichytávání úhlu [°], 0 = vypnuto
        self.rot_actors = {}
        self.rot_text = None
        self._rot_hover = None
        self._rpress = None
        iren = self.plotter.iren.interactor
        iren.AddObserver("RightButtonPressEvent", self._on_rpress, 10.0)
        iren.AddObserver("RightButtonReleaseEvent", self._on_rrelease, 10.0)
        # panel viditelnosti vlevo nahoře (vlastní nativní okno – leží nad OpenGL plochou VTK)
        from . import local_settings as ls
        self.op = {}
        for k, dv in OPACITY_DEFAULT.items():
            try:
                self.op[k] = min(max(float(ls.get("view/opacity_" + k, dv)), 0.05), 1.0)
            except (TypeError, ValueError):
                self.op[k] = dv
        self.inner_actors = []
        self.opts = ViewOptions(self.op, self)
        self.opts.setAttribute(Qt.WA_NativeWindow, True)
        self.opts.bodyToggled.connect(self.bodyToggled)
        self.opts.opacityChanged.connect(self.set_opacity)
        self.opts.move(10, 10)
        self.opts.show()
        self.opts.raise_()
        # interiér, který z neprůhledné karoserie vyčnívá: červeně a s proužkem dole
        self.fit = None                # stav automatické opravy pro proužek (FitChip.set_state) místo přesahu
        self.poke_actors = {}
        self._poke = None              # (podpis návrhu, největší přesah [mm]) posledního dokončeného výpočtu
        self._poke_busy = False
        self._poke_sigs = (None, "")   # návrh a jeho podpis
        self._poke_timer = QTimer(self, singleShot=True, interval=60, timeout=self._start_poke)
        self._pokeDone.connect(self._on_poke)
        self.chip = FitChip(self)
        self.chip.setAttribute(Qt.WA_NativeWindow, True)
        self.chip.clicked.connect(self.fitClicked)
        self.chip.hide()
        # podélné čáry v kroku Průřezy: tlačítko vlevo dole; s nimi i body bočního obrysu
        self.line_actors = {}
        self.line_btn = QPushButton("Podélná čára", self)
        self.line_btn.setAttribute(Qt.WA_NativeWindow, True)
        self.line_btn.setCursor(Qt.PointingHandCursor)
        self.line_btn.setIcon(icon("plus", K["guide"], 14))
        self.line_btn.setToolTip("Přidá čáru podél celého auta, kudy povede, ukáže kurzor na karoserii.\nJejí body "
                                 "tvarují oba boky stejně. Dvojklik na čáře přidá další bod.")
        self.line_btn.clicked.connect(self.lineClicked)
        self.line_btn.hide()

    def showEvent(self, e):
        super().showEvent(e)
        self._place_corner()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_corner()

    def _place_corner(self):
        """Panel v levém horním rohu: viditelnost dílů, ve výsledcích CFD stupnice barev."""
        if getattr(self, "opts", None) is None:
            return
        self.opts.setVisible(not self.results_mode)
        for w in (self.opts, self.legend):
            if w is not None:
                w.move(10, 10)
                w.raise_()
        y = self.height() - 10
        if not self.line_btn.isHidden():
            self.line_btn.resize(self.line_btn.sizeHint())
            y -= self.line_btn.height()
            self.line_btn.move(10, y)
            self.line_btn.raise_()
            y -= 8
        self.chip.move(10, y - self.chip.height())
        self.chip.raise_()

    def set_opacity(self, key, val):
        """Viditelnost (neprůhlednost) karoserie, interiéru nebo stěn heatboxu; pamatuje se v tomto počítači."""
        from . import local_settings as ls
        self.op[key] = float(val)
        ls.put("view/opacity_" + key, round(float(val), 2))
        if key == "body":
            self._style_body()
        else:
            for a in self.part_actors.get(key, []):
                if a not in self.inner_actors:
                    a.GetProperty().SetOpacity(self.op[key])
        self.plotter.render()

    # ------------------------------------------------------------ platforma
    def set_platform(self, plat):
        self.plotter.clear_actors()
        self.layers, self.meshes, self.part_actors = {}, {}, {}
        self.inner_actors = []
        self.body_actor = None
        self.wire_actor = None
        self.grid_actors = []
        self.gizmo_actors = {}
        self.vane_actors, self._vanes = {}, []
        for k, part in enumerate(plat.parts):
            faces = np.column_stack([np.full(len(part.tris), 3), part.tris]).ravel()
            mesh = pv.PolyData(part.points, faces).compute_normals(split_vertices=True, feature_angle=35, auto_orient_normals=False)
            st = PART_STYLE.get(part.category, PART_STYLE["ostatni"])
            inner = bool(getattr(part, "inner", False))
            color = HB_ROLE_COLOR.get(getattr(part, "role", ""), "#C0563F") if inner else st["color"]
            opacity = 1.0 if inner else self.op.get(part.category, st["opacity"])
            a = self.plotter.add_mesh(mesh, color=color, opacity=opacity, smooth_shading=True,
                                      specular=0.25, specular_power=25, name="part_%d" % k)
            if inner:
                self.inner_actors.append(a)
            if part.category == "podvozek":
                m = a.GetMapper()
                m.SetResolveCoincidentTopologyToPolygonOffset()
                m.SetRelativeCoincidentTopologyPolygonOffsetParameters(1.5, 3)
            self._reg(part.category, a)
            self.part_actors.setdefault(part.category, []).append(a)
        xl, xr = plat.x_lim
        zg = plat.z_ground
        g = []
        for x in np.arange(np.floor((xl - 120) / 20) * 20, xr + 121, 20):
            g.append([[x, -180, zg], [x, 180, zg]])
        for y in np.arange(-180, 181, 20):
            g.append([[xl - 120, y, zg], [xr + 120, y, zg]])
        self._reg("grid", self.plotter.add_mesh(_lines(g), color=K["grid2"], line_width=1, name="grid", pickable=False))
        h = plat.top_of_payload() + 60
        for x in (xl, xr):
            rect = [[x, -plat.half_width, plat.z_bottom], [x, plat.half_width, plat.z_bottom],
                    [x, plat.half_width, h], [x, -plat.half_width, h]]
            self._reg("limits", self.plotter.add_mesh(pv.PolyData(np.array(rect, float), faces=[4, 0, 1, 2, 3]),
                                                      color=K["red"], opacity=0.05, name="lim_f_%d" % x, pickable=False))
            self._reg("limits", self.plotter.add_mesh(_lines([rect], closed=True), color=K["red"], opacity=0.5,
                                                      line_width=1, name="lim_l_%d" % x, pickable=False))
        for k in ("body", "side", "plan", "rings", "sel", "wire", "grid3d", "verts", "hover",
                  "chan", "chan_sel", "chan_axis", "chan_a", "chan_b", "chan_p", "chan_ring", "ports", "pick_hover",
                  "walls", "walls_sel", "vanes", "vanes_sel", "vane_line",
                  "lines", "lines_sel", "line_pts", "line_free", "line_pt", "line_new", "side_pts", "side_pt",
                  "tun_floor", "tun_grid", "tun_edges", "tun_sensors", "tun_wind"):
            self.meshes[k] = pv.PolyData()
        self._build_poke(plat)
        self._build_tunnel()
        self.chan_actors = {}
        self._mesh_design, self._cut_active, self._walls = None, False, {}
        self._cut_sig = None
        self._body_sig, self._body_fine = None, None
        self._has_camera = False
        self._first = True
        self._apply_visibility()

    def _reg(self, layer, actor):
        self.layers.setdefault(layer, []).append(actor)

    # ------------------------------------------------------------ interiér, který z karoserie vyčnívá
    def _build_poke(self, plat):
        """Červený interiér: celý (poke_all) a jen část, která vyčnívá (poke, v souřadnicích platformy)."""
        P, T = interior.skin(plat)[:2]
        self.meshes["poke"] = pv.PolyData()
        self.meshes["poke_all"] = pv.PolyData(P, np.column_stack([np.full(len(T), 3), T]).ravel()) if len(P) \
            else pv.PolyData()
        self._poke, self._poke_sigs = None, (None, "")
        self.poke_actors = {k: self.plotter.add_mesh(self.meshes[k], color=K["red"], ambient=0.35, diffuse=0.75,
                                                     specular=0.1, name=k, pickable=False)
                            for k in ("poke", "poke_all") if len(P)}

    def _poke_signature(self, design):
        import json
        if self._poke_sigs[0] is not design:
            place = json.dumps((design.data.get("layout") or {}).get("interier"), default=str)
            self._poke_sigs = (design, self._body_signature(design) + place)
        return self._poke_sigs[1]

    def _update_poke(self):
        """Přesah interiéru z neprůhledné karoserie. Přesně se počítá ve vlákně až po úpravě; do té doby se kreslí celý
        interiér – co je z něj uvnitř, zakryje karoserie sama."""
        if not self.poke_actors:
            self.chip.hide()
            return
        elsewhere = self.results_mode or self.tunnel_mode          # tam se návrh neupravuje
        d = self._mesh_design
        on = (self.opaque and d is not None and not self.render_mode and not self.results_mode
              and self.visible.get("body", True))
        done = on and self._poke is not None and self._poke[0] == self._poke_signature(d)
        self.poke_actors["poke_all"].SetVisibility(on and not done)
        self.poke_actors["poke"].SetVisibility(done and self._poke[1] > 0)
        if on and not done and self._mesh_fine and not self._poke_busy:
            self._poke_timer.start()
        if self.fit is not None and not elsewhere:
            self.chip.set_state(**self.fit)
        elif done and self._poke[1] > 0:
            self.chip.set_state("Interiér přesahuje až o %s mm" % ("%.1f" % self._poke[1]).replace(".", ","),
                                "" if elsewhere else "Opravit", tip=fairing.TIP)
        elif done or not on:
            self.chip.hide()
            return
        else:
            return                                                 # počítá se, proužek zatím zůstane
        self.chip.show()
        self._place_corner()

    def set_fit(self, state):
        """Stav automatické opravy v proužku (slovník pro FitChip.set_state), None = zpátky přesah interiéru."""
        self.fit = state
        self._update_poke()

    def _start_poke(self):
        d, plat = self._mesh_design, self.ctrl.platform if self.ctrl is not None else None
        if self._poke_busy or d is None or plat is None or not self.opaque:
            return
        self._poke_busy = True
        sig = self._poke_signature(d)

        def work():
            try:
                res = interior.outside(d, plat)
            except Exception:  # noqa: BLE001 – vyznačení nesmí shodit zobrazení
                traceback.print_exc()
                res = (None, 0.0)
            self._pokeDone.emit((sig, plat, res))
        threading.Thread(target=work, daemon=True).start()

    def _on_poke(self, payload):
        sig, plat, (mesh, worst) = payload
        self._poke_busy = False
        if not self.poke_actors or self.ctrl.platform is not plat:
            return
        self.meshes["poke"].copy_from(mesh if mesh is not None else pv.PolyData(), deep=True)
        self._poke = (sig, worst)
        self._update_poke()                        # mezitím přišla další úprava – počítá se znovu
        self.plotter.render()

    # ------------------------------------------------------------ tunel (krok CFD)
    def _build_tunnel(self):
        p = self.plotter
        for key, st in (("tun_floor", dict(color="#1A241E", opacity=0.55)),
                        ("tun_grid", dict(color=K["grid2"], line_width=1)),
                        ("tun_edges", dict(color="#5E7567", line_width=1.5)),
                        ("tun_sensors", dict(color=K["amber"], ambient=0.35)),
                        ("tun_wind", dict(color=K["chan"], ambient=0.35))):
            self._reg("tunnel", p.add_mesh(self.meshes[key], name=key, pickable=False, **st))
        self._update_tunnel()

    def set_tunnel(self, box, sensors, z_plate):
        """Rozměry tunelu (car_cfd.tunnel_box), x míst snímačů a výška spodku desky podvozku."""
        new = (dict(box), [float(x) for x in sensors], float(z_plate))
        if new == self._tunnel:
            return
        self._tunnel = new
        self._update_tunnel()
        self.plotter.render()

    def _update_tunnel(self):
        if self._tunnel is None or "tun_floor" not in self.meshes:
            return
        b, sensors, zp = self._tunnel
        x0, x1, y, z0, z1 = b["x0"], b["x1"], b["y"], b["z0"], b["z1"]
        floor = np.array([[x0, -y, z0], [x1, -y, z0], [x1, y, z0], [x0, y, z0]], float)
        # mřížka podlahy po 100 mm od místa auta, ať je z ní poznat měřítko; o chlup nad podlahou kvůli hloubce
        g = [[[x, -y, z0 + 0.2], [x, y, z0 + 0.2]] for x in np.arange(np.ceil(x0 / 100) * 100, x1 + 1e-6, 100)]
        g += [[[x0, v, z0 + 0.2], [x1, v, z0 + 0.2]] for v in np.arange(np.ceil(-y / 100) * 100, y + 1e-6, 100)]
        top = floor + [0, 0, z1 - z0]
        edges = [np.vstack([floor, floor[:1]]), np.vstack([top, top[:1]])]
        edges += [np.array([a, c]) for a, c in zip(floor, top)]
        self.meshes["tun_floor"].copy_from(pv.PolyData(floor, faces=[4, 0, 1, 2, 3]), deep=True)
        self.meshes["tun_grid"].copy_from(_lines(g), deep=True)
        self.meshes["tun_edges"].copy_from(_lines(edges), deep=True)
        # místa snímačů: sloupek od podlahy k zapuštěné ploše podvozku
        posts = [pv.Arrow(start=(x, 0.0, z0), direction=(0, 0, 1), scale=max(zp - z0, 1.0), tip_length=0.35,
                          tip_radius=0.13, shaft_radius=0.05) for x in sensors]
        self.meshes["tun_sensors"].copy_from(posts[0].merge(posts[1:]) if posts else pv.PolyData(), deep=True)
        xc = float(np.mean(sensors)) if sensors else 0.0
        self.meshes["tun_wind"].copy_from(pv.Arrow(start=(xc - 470.0, 0.0, 60.0), direction=(1, 0, 0), scale=130.0,
                                                   tip_length=0.22, tip_radius=0.05, shaft_radius=0.014), deep=True)

    def set_tunnel_mode(self, on):
        """Krok CFD: místo mřížky a hranic pravidel tunel; obrysy a průřezy se schovají (vrstvy se nemění)."""
        if bool(on) == self.tunnel_mode:
            return
        self.tunnel_mode = bool(on)
        self._apply_visibility()
        self.plotter.render()

    def set_results_mode(self, on, bounds=None):
        """Výsledky CFD místo auta z projektu; bounds = obálka zobrazeného auta (pro Přizpůsobit pohled)."""
        self.results_bounds = bounds if on else None
        if bool(on) == self.results_mode:
            return
        self.results_mode = bool(on)
        if not on and not self._cut_active:
            self._cut_timer.start(350)             # řez kanálů se během výsledků nepočítal
        self._place_corner()
        self._apply_visibility()

    def set_tunnel_frame(self, frame):
        self.tunnel_frame = frame
        self.reset_camera()

    def camera_state(self):
        c = self.plotter.camera
        return (tuple(c.position), tuple(c.focal_point), tuple(c.up), float(c.view_angle),
                bool(c.parallel_projection), float(c.parallel_scale))

    def restore_camera(self, st):
        c = self.plotter.camera
        c.position, c.focal_point, c.up, c.view_angle, c.parallel_projection, c.parallel_scale = st
        self.plotter.renderer.reset_camera_clipping_range()
        self.plotter.render()

    def _ensure_design_actors(self):
        if self.body_actor is not None:
            return
        p = self.plotter
        self.body_actor = p.add_mesh(self.meshes["body"], color=K["secc"], opacity=0.5, smooth_shading=True,
                                     specular=0.35, specular_power=20, name="body")
        m = self.body_actor.GetMapper()
        m.SetResolveCoincidentTopologyToPolygonOffset()
        m.SetRelativeCoincidentTopologyPolygonOffsetParameters(1.0, 2.0)
        self._reg("body", self.body_actor)
        self._reg("side", p.add_mesh(self.meshes["side"], color=K["acc"], line_width=3, name="sidecurve"))
        self._reg("plan", p.add_mesh(self.meshes["plan"], color=K["teal"], line_width=2.5, name="plancurve"))
        self.rings_actor = p.add_mesh(self.meshes["rings"], color=K["secc"], line_width=1.6, name="rings")
        self._reg("sections", self.rings_actor)
        self._sel_actor = p.add_mesh(self.meshes["sel"], color=K["amber"], line_width=3.5, name="selring")
        self._reg("sections", self._sel_actor)
        ca = self.chan_actors
        ca["chan"] = p.add_mesh(self.meshes["chan"], color=K["chan"], opacity=0.55, smooth_shading=True,
                                specular=0.3, specular_power=20, name="chan")
        ca["chan_sel"] = p.add_mesh(self.meshes["chan_sel"], color=K["chan"], opacity=0.8, smooth_shading=True,
                                    specular=0.3, specular_power=20, name="chan_sel")
        ca["chan_axis"] = p.add_mesh(self.meshes["chan_axis"], color=K["chan"], line_width=2, name="chan_axis", pickable=False)
        ca["chan_ring"] = p.add_mesh(self.meshes["chan_ring"], color=K["amber"], line_width=3.5, name="chan_ring", pickable=False)
        ca["chan_a"] = p.add_mesh(self.meshes["chan_a"], color=K["acc"], point_size=12, render_points_as_spheres=True,
                                  name="chan_a", pickable=False)
        ca["chan_b"] = p.add_mesh(self.meshes["chan_b"], color=K["chan"], point_size=12, render_points_as_spheres=True,
                                  name="chan_b", pickable=False)
        ca["chan_p"] = p.add_mesh(self.meshes["chan_p"], color=K["text"], point_size=8, render_points_as_spheres=True,
                                  name="chan_p", pickable=False)
        ca["walls"] = p.add_mesh(self.meshes["walls"], color=K["chan"], opacity=0.85, smooth_shading=True,
                                 specular=0.25, specular_power=20, name="walls")
        ca["walls_sel"] = p.add_mesh(self.meshes["walls_sel"], color=K["chan"], opacity=1.0, smooth_shading=True,
                                     specular=0.25, specular_power=20, name="walls_sel")
        ca["ports"] = p.add_mesh(self.meshes["ports"], color=K["heat"], line_width=3, name="ports", pickable=False)
        ca["pick_hover"] = p.add_mesh(self.meshes["pick_hover"], color=K["amber"], point_size=15,
                                      render_points_as_spheres=True, name="pick_hover", pickable=False)
        for k in ("chan", "chan_sel", "chan_axis", "chan_ring", "chan_a", "chan_b", "chan_p"):
            self._reg("channels", ca[k])
        # vířiče: součást karoserie, vybraná řada v kroku Experimenty oranžová; čára = kam řada při umísťování přijde
        va = self.vane_actors
        va["vanes"] = p.add_mesh(self.meshes["vanes"], color=K["secc"], name="vanes")
        va["vanes_sel"] = p.add_mesh(self.meshes["vanes_sel"], color=K["amber"], name="vanes_sel")
        va["vane_line"] = p.add_mesh(self.meshes["vane_line"], color=K["amber"], line_width=5, name="vane_line",
                                     pickable=False)
        for k in ("vanes", "vanes_sel"):
            self._reg("body", va[k])
        # podélné čáry: vybraná silnější, line_new = kudy nová čára povede; body čar (volné menší a tmavší) a obrysu jen
        # v krocích, kde jdou tahat
        la = self.line_actors
        la["lines"] = p.add_mesh(self.meshes["lines"], color=K["guide"], line_width=2, name="lines", pickable=False)
        la["lines_sel"] = p.add_mesh(self.meshes["lines_sel"], color=K["guide"], line_width=4, name="lines_sel",
                                     pickable=False)
        la["line_new"] = p.add_mesh(self.meshes["line_new"], color=K["guide"], line_width=4, name="line_new",
                                    pickable=False)
        dim = pv.Color(tuple(0.55 * a + 0.45 * b for a, b in zip(pv.Color(K["guide"]).float_rgb,
                                                                pv.Color(K["vp"]).float_rgb)))
        for k, col, size in (("line_pts", K["guide"], 13), ("line_free", dim, 10), ("line_pt", K["text"], 16),
                             ("side_pts", K["acc"], 13), ("side_pt", K["text"], 16)):
            la[k] = p.add_mesh(self.meshes[k], color=col, point_size=size, render_points_as_spheres=True, name=k,
                               ambient=0.4, pickable=False)
            mp = la[k].GetMapper()
            mp.SetResolveCoincidentTopologyToPolygonOffset()
            mp.SetRelativeCoincidentTopologyPointOffsetParameter(-60.0)      # body nezapadnou do povrchu
        for k in ("lines", "lines_sel"):
            self._reg("sections", la[k])
        # stejný hloubkový posun jako karoserie: plášť hrdla (součást karoserie) a stěny kanálu jsou
        # od sebe jen o tloušťku stěny – bez toho by stěny při šikmém pohledu překryly plášť
        for k in ("chan", "chan_sel", "walls", "walls_sel"):
            mp = ca[k].GetMapper()
            mp.SetResolveCoincidentTopologyToPolygonOffset()
            mp.SetRelativeCoincidentTopologyPolygonOffsetParameters(1.0, 2.0)
        self.wire_actor = p.add_mesh(self.meshes["wire"], color="#26302A", line_width=1, opacity=0.7, name="wire", pickable=False)
        self.grid_actors = [
            p.add_mesh(self.meshes["grid3d"], color=K["acc"], opacity=0.35, line_width=1, name="grid3d", pickable=False),
            p.add_mesh(self.meshes["verts"], color=K["acc"], point_size=5, render_points_as_spheres=True, name="verts", pickable=False),
            p.add_mesh(self.meshes["hover"], color=K["amber"], point_size=13, render_points_as_spheres=True, name="hover", pickable=False),
        ]
        # šipky X/Y/Z ve vlastní vrstvě nad modelem (jsou vidět i přes karoserii)
        from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper, vtkRenderer
        if getattr(self, "_overlay", None) is None:
            rw = p.ren_win
            rw.SetNumberOfLayers(2)
            ov = vtkRenderer()
            ov.SetLayer(1)
            ov.InteractiveOff()
            rw.AddRenderer(ov)
            self._overlay = ov
        self._overlay.RemoveAllViewProps()
        for ax in range(3):
            mp = vtkPolyDataMapper()
            mp.SetInputData(pv.Arrow(direction=np.eye(3)[ax], tip_length=0.3, tip_radius=0.12, shaft_radius=0.04))
            act = vtkActor()
            act.SetMapper(mp)
            act.GetProperty().SetAmbient(0.4)
            act.SetVisibility(False)
            self._overlay.AddActor(act)
            self.gizmo_actors[ax] = act
        if self._gizmo_obs is None:
            self._gizmo_obs = p.renderer.AddObserver("StartEvent", self._place_gizmo)
        # kroužky pro otáčení heatboxu (osy X/Y/Z auta středem heatboxu)
        self.rot_actors = {}
        for ax in range(3):
            pd = pv.PolyData()
            mp = vtkPolyDataMapper()
            mp.SetInputData(pd)
            act = vtkActor()
            act.SetMapper(mp)
            pr = act.GetProperty()
            pr.SetColor(pv.Color(AXIS_COLORS[ax]).float_rgb)
            pr.SetLineWidth(3.0)
            pr.SetAmbient(1.0)
            pr.SetDiffuse(0.0)
            pr.SetRenderLinesAsTubes(True)
            act.SetVisibility(False)
            self._overlay.AddActor(act)
            self.rot_actors[ax] = (act, pd)
        from vtkmodules.vtkRenderingCore import vtkTextActor
        self.rot_text = vtkTextActor()
        tp = self.rot_text.GetTextProperty()
        tp.SetFontSize(15)
        tp.SetColor(pv.Color(K["text"]).float_rgb)
        tp.SetBackgroundColor(pv.Color(K["panel"]).float_rgb)
        tp.SetBackgroundOpacity(0.85)
        self.rot_text.SetDisplayPosition(14, 14)
        self.rot_text.SetVisibility(False)
        self._overlay.AddViewProp(self.rot_text)
        # značky porušení pravidel (vždy navrchu)
        self.mark_actors = {}
        for st, col, size in (("warn", K["amber"], 7), ("fail", K["red"], 8)):
            pd = pv.PolyData()
            mp = vtkPolyDataMapper()
            mp.SetInputData(pd)
            act = vtkActor()
            act.SetMapper(mp)
            pr = act.GetProperty()
            pr.SetColor(pv.Color(col).float_rgb)
            pr.SetPointSize(size)
            pr.SetRenderPointsAsSpheres(True)
            pr.SetAmbient(0.6)
            act.SetVisibility(False)
            self._overlay.AddActor(act)
            self.mark_actors[st] = (act, pd)
        self._update_marks()
        self._style_body()
        self._apply_visibility()

    # ------------------------------------------------------------ návrh
    def update_design(self, design, sel_station):
        self._pending = (design, sel_station)
        if self._first:
            self._apply(coarse=False)
            return
        if not self._timer.isActive():        # při tažení nejvýš ~30 obnovení za sekundu
            self._timer.start()
        self._fine.start()

    def _apply(self, coarse=False):
        if self._pending is None or "body" not in self.meshes:
            return
        design, sel = self._pending
        if not coarse:
            self._pending = None
        self._first = False
        self.design = design
        same = design is self._mesh_design and (self._mesh_fine or coarse)
        if not same:
            self._cut_gen += 1                     # rozpracovaný řez je zastaralý
            self._cut_timer.stop()
            sig = self._body_signature(design)
            body_same = sig == self._body_sig and self._body_fine is not None
            cut_sig = sig + self._cut_signature(design)
            keep = body_same and self._cut_active and cut_sig == self._cut_sig      # změnily se jen vířiče
            if body_same:
                # mění se jen kanály nebo rozmístění: síť karoserie zůstává, jen se zruší starý řez
                if self._cut_active and not keep:
                    self.meshes["body"].copy_from(self._body_fine, deep=True)
            else:
                self._vanes = []                       # na novém tvaru by vířiče visely ve vzduchu
                pts, faces = design.body_mesh(coarse=coarse)
                body = pv.PolyData(pts, faces).compute_normals(split_vertices=True, feature_angle=80,
                                                               auto_orient_normals=False, consistent_normals=False)
                self.meshes["body"].copy_from(body, deep=True)
                if not coarse:
                    self._body_sig, self._body_fine = sig, body
                    self._body_raw = pv.PolyData(pts, faces)
                else:
                    self._body_sig, self._body_fine = None, None
                if not coarse or self._body_tri is None:
                    self._body_tri = body.triangulate()
                    self._body_tree = None
                xs, zt, zb = design.side_samples(200)
                self.meshes["side"].copy_from(_lines([np.column_stack([xs, np.zeros_like(xs), zt]),
                                                      np.column_stack([xs, np.zeros_like(xs), zb])]), deep=True)
                # půdorys vede po spodní hraně karoserie; u šikmého konce končí v jeho spodním rohu
                s = np.unique(np.clip(np.r_[xs, np.linspace(*design.ring_range, 200)], *design.ring_range))
                _xt, _zt, xb, zb = design.ring_frame(s)
                b = design.bhalf(xb)
                self.meshes["plan"].copy_from(_lines([np.column_stack([xb, b, zb + 0.3]),
                                                      np.column_stack([xb, -b, zb + 0.3])]), deep=True)
                if not coarse or self.show_wire:
                    self._update_wire(design)
            self._cut_active = keep
            self._mesh_design, self._mesh_fine = design, (not coarse) or body_same
            if self._mesh_fine:
                self._cut_design, self._cut_sig = design, cut_sig
                self._cut_timer.start(60 if keep else 350)
        n = len(design.st_u)
        if n:
            sx = np.array([design.station_x(i) for i in range(n)])
            G = design.body_grid(sx)       # skutečný tvar v místě průřezů (i s podběhy)
            rings = [G[i] for i in range(n) if i != sel]
            selring = [G[i] for i in range(n) if i == sel]
        else:
            rings, selring = [], []
        self.meshes["rings"].copy_from(_lines(rings, closed=True), deep=True)
        self.meshes["sel"].copy_from(_lines(selring, closed=True), deep=True)
        from vtkmodules.vtkCommonMath import vtkMatrix4x4
        for cat in MOVABLE:
            M = design.part_pose(cat).matrix()
            vm = vtkMatrix4x4()
            for r in range(4):
                for c in range(4):
                    vm.SetElement(r, c, float(M[r, c]))
            for a in self.part_actors.get(cat, []) + (list(self.poke_actors.values()) if cat == "interier" else []):
                a.SetPosition(0.0, 0.0, 0.0)
                a.SetUserMatrix(vm)
        self._ensure_design_actors()
        self._update_lines(design)
        self._update_channels(design)
        self._update_edit_grid()
        self._update_gizmo()
        self._update_rot_gizmo()
        if not self._has_camera:
            self.reset_camera()
            self._has_camera = True
        self.plotter.render()

    # ------------------------------------------------------------ podélné čáry a boční obrys
    def _line_stage(self):
        return (self.vs is not None and self.vs.stage == "sections"
                and not (self.render_mode or self.results_mode or self.tunnel_mode))

    def _curve_kinds(self):
        """Čí body jdou v tomhle kroku ve 3D tahat: bočního obrysu ("side"), v Průřezech i podélných čar ("line")."""
        if self.vs is None or self.design is None or self.render_mode or self.results_mode or self.tunnel_mode:
            return ()
        kinds = {"side": ("side",), "sections": ("line", "side")}.get(self.vs.stage, ())
        return tuple(k for k in kinds if self.visible.get("sections" if k == "line" else k, True))

    def _update_lines(self, design):
        """Podélné čáry na obou bocích, jejich body a body bočního obrysu."""
        kinds = self._curve_kinds()
        sel, pt = (self.vs.line, self.vs.line_pt) if "line" in kinds else (None, None)
        curves = {"lines": [], "lines_sel": []}
        pts = {k: [] for k in ("line_pts", "line_free", "line_pt", "side_pts", "side_pt")}
        for i, (C, P) in enumerate(design.line_curves()):
            for sg in (1.0, -1.0):
                curves["lines_sel" if i == sel else "lines"].append(C * [1.0, sg, 1.0])
                for j, q in enumerate(P):
                    free = len(design.lines[i].get("knots", [()] * len(P))[j]) == 1
                    pts["line_pt" if i == sel and j == pt else "line_free" if free else "line_pts"].append(q * [1.0, sg, 1.0])
        for which, Q in (("top", design.top), ("bottom", design.bottom)) if "side" in kinds else ():
            for k, (x, z) in enumerate(Q):
                pts["side_pt" if self.vs.side_sel == (which, k) else "side_pts"].append([x, 0.0, z])
        for k, v in curves.items():
            self.meshes[k].copy_from(_lines(v), deep=True)
        for k, v in pts.items():
            self.meshes[k].copy_from(pv.PolyData(np.array(v, float)) if v else pv.PolyData(), deep=True)

    def _line_target(self):
        """Kudy povede nová čára pod kurzorem: vzorek průřezu (geometry.line_free) nebo None."""
        tgt = self._pick_target()
        if tgt is None or self.design is None:
            return None
        return line_free(self.design.lines, self.design.surface_col(tgt["p"])[0])

    def _show_new_line(self, col):
        C = [] if col is None else self.design.half_grid(np.linspace(*self.design.ring_range, 90))[:, col]
        self.meshes["line_new"].copy_from(_lines([C, C * [1.0, -1.0, 1.0]] if len(C) else []), deep=True)
        self.line_actors["line_new"].SetVisibility(len(C) > 0)

    def _seen(self, P):
        """Jsou místa P vidět, nebo je zakrývá bližší část karoserie?"""
        if not self.visible.get("body", True):
            return np.ones(len(P), bool)
        cam = self.plotter.renderer.GetActiveCamera()
        eye, out = np.array(cam.GetPosition()), []
        for p in np.atleast_2d(P):
            a = p - 1e4 * np.array(cam.GetDirectionOfProjection()) if cam.GetParallelProjection() else eye
            hit = self._first_hit(a, p)
            out.append(hit is None or np.linalg.norm(hit - a) > np.linalg.norm(p - a) - 4.0)
        return np.array(out, bool)

    def _curves(self):
        """Křivky, které jdou tahat za body: [(druh, čára nebo "top" / "bottom", bok ±1, křivka (n, 3), body (m, 3))]."""
        d, out = self.design, []
        for kind in self._curve_kinds():
            if kind == "line":
                out += [("line", i, sg, C * [1.0, sg, 1.0], P * [1.0, sg, 1.0])
                        for i, (C, P) in enumerate(d.line_curves()) for sg in (1.0, -1.0)]
            else:
                xs, zt, zb = d.side_samples(200)
                out += [("side", which, 1.0, np.column_stack([xs, 0.0 * xs, z]), np.insert(Q, 1, 0.0, axis=1))
                        for which, z, Q in (("top", zt, d.top), ("bottom", zb, d.bottom))]
        return out

    def _pick_curve(self):
        """Podélná čára nebo boční obrys pod kurzorem: (druh, která, bod nebo None, bok ±1, místo ve 3D) nebo None.
        Přednost mají body. Co zakrývá karoserie, jde vybrat jen přesně za bod, a když je průhledná."""
        m, found = np.array(self._event_pos(), float), []
        for kind, which, sg, C, P in self._curves():
            dist = np.hypot(*(self._to_display(P)[0] - m).T)
            found += [(0, dist[j], (kind, which, int(j), sg, P[j])) for j in np.nonzero(dist < 11.0)[0]]
            xy = self._to_display(C)[0]
            V = np.diff(xy, axis=0)
            t = np.clip(((m - xy[:-1]) * V).sum(1) / np.maximum((V * V).sum(1), 1e-9), 0.0, 1.0)
            dist = np.hypot(*(xy[:-1] + t[:, None] * V - m).T)
            k = int(np.argmin(dist))
            if dist[k] < 7.0:
                found.append((1, dist[k], (kind, which, None, sg, C[k] + t[k] * (C[k + 1] - C[k]))))
        found = sorted(found, key=lambda f: f[:2])[:8]
        seen = self._seen(np.array([f[2][-1] for f in found])) if found else ()
        for ok in (True, False):
            for (curve, dist, hit), visible in zip(found, seen):
                if visible if ok else not (curve or self.opaque or dist > 6.0):
                    return hit
        return None

    def _update_wire(self, design):
        G, G2 = (design.body_grid(np.linspace(*design.ring_range, n)) for n in (60, 200))
        R = G2.shape[1]                             # u podběhů má každá síť jiný počet bodů v prstenci
        cols = np.unique(np.r_[np.arange(0, R, 6), R // 2])
        lines = [np.vstack([g, g[:1]]) for g in G] + [G2[:, c] for c in cols]
        self.meshes["wire"].copy_from(_lines(lines), deep=True)

    # ------------------------------------------------------------ řez kanálů (booleovský rozdíl)
    @staticmethod
    def _body_signature(design):
        import json
        d = design.data
        return json.dumps([d.get(k) for k in ("side", "plan", "sections", "arches")], sort_keys=True,
                          default=str) + repr((d.get("_platform") or {}).get("wheels"))

    @staticmethod
    def _cut_signature(design):
        """Na čem kromě karoserie závisí řez: kanály, poloha dílů, vzduchová clona a vyhlazená hrdla."""
        import json
        d, x = design.data, experiments.data_of(design.data.get("experiments"))
        return json.dumps([d.get("channels"), d.get("layout"), x["curtain"], x["cowl"]], sort_keys=True, default=str)

    def _start_cut(self):
        design = getattr(self, "_cut_design", None)
        if design is None or design is not self._mesh_design or self._body_fine is None or self.results_mode:
            return
        exp, keep = experiments.active(design.data.get("experiments")), self._cut_active
        chs = design.channels                      # vyhodnotit kanály v hlavním vlákně
        if not exp:
            self._set_vanes([])
        if not exp and not any(c is not None for c in chs):
            self._walls = {}
            return
        gen = self._cut_gen
        # síť s normálami rozdělenými na ostrých hranách (čelo, podběhy) – po řezu se jen interpolují
        body = None if keep else self._body_fine.triangulate()

        def work():
            from . import cut as cutmod
            tubes = chs
            try:
                if exp:
                    rows = [(experiments.row_mesh(design, r), np.array([v.O for v in r.vanes]).reshape(-1, 3),
                             np.array([v.n for v in r.vanes]).reshape(-1, 3)) for r in design.vg_rows]
                    tubes, _cowls = design.tubes, design.cowls         # spočítat obojí, než se panel zeptá
                    if gen != self._cut_gen:
                        return
                    self._vanesDone.emit((gen, rows))
                if keep or not any(c is not None for c in tubes):
                    return
                res = cutmod.cut(design, body, tubes, cancel=lambda: gen != self._cut_gen)
                if res is not None:
                    bc, walls = res
                    walls = {ci: w.compute_normals(auto_orient_normals=False, consistent_normals=False)
                             for ci, w in walls.items()}
                    res = (bc, walls)
            except cutmod.Cancelled:
                return
            except Exception:  # noqa: BLE001 – řez nesmí shodit zobrazení
                traceback.print_exc()
                res = None
            if gen == self._cut_gen:
                self._cutDone.emit((gen, res))
        threading.Thread(target=work, daemon=True).start()

    def _on_cut(self, payload):
        gen, res = payload
        if gen != self._cut_gen or res is None or "body" not in self.meshes:
            return
        body, walls = res
        self.meshes["body"].copy_from(body, deep=True)
        self._walls = walls
        self._cut_active = True
        self._set_walls()
        self._apply_visibility()
        self.plotter.render()

    # ------------------------------------------------------------ vířiče (krok Experimenty)
    def _exp_stage(self):
        return self.vs is not None and self.vs.stage == "experiments" and not self.results_mode

    def _on_vanes(self, payload):
        gen, rows = payload
        if gen != self._cut_gen or "vanes" not in self.meshes:
            return
        self._set_vanes(rows)
        self.expReady.emit()
        self.plotter.render()

    def _set_vanes(self, rows=None):
        """Vířiče do 3D: vybraná řada v kroku Experimenty zvlášť."""
        if rows is not None:
            self._vanes = rows
        if "vanes" not in self.meshes:
            return
        sel = min(self.vs.vg, len(self._vanes) - 1) if self._exp_stage() else -1
        for key, items in (("vanes_sel", [r[0] for i, r in enumerate(self._vanes) if i == sel]),
                           ("vanes", [r[0] for i, r in enumerate(self._vanes) if i != sel])):
            P, F, off = [], [], 0
            for pts, tri in items:
                P.append(pts)
                F.append(tri + off)
                off += len(pts)
            m = pv.PolyData()
            if off:
                F = np.vstack(F)
                m = pv.PolyData(np.vstack(P), np.column_stack([np.full(len(F), 3), F]).ravel())
            self.meshes[key].copy_from(m, deep=True)

    def _row_line(self, r):
        """Čára na karoserii, kam řada r = {"x", "s", "w"} přijde (None = schovat)."""
        lines = experiments.track(self.design, r) if r else []
        n = experiments.skin(self.design) if lines else None
        lift = []
        for L in lines:                                      # o chlup nad povrch, ať v něm čára nezapadne
            mid = L[len(L) // 2]
            lift.append(L + 0.6 * n.normal(mid, 3.0) if len(lines) > 1 else L + [0.0, 0.0, 0.6])
        self.meshes["vane_line"].copy_from(_lines(lift), deep=True)
        self.vane_actors["vane_line"].SetVisibility(bool(lift))
        self.plotter.render()

    def _row_target(self, width=None):
        """Kam přijde řada pod kurzorem: {"x", "s", "w"} nebo None (kurzor mimo karoserii)."""
        tgt = self._pick_target()
        r = experiments.closest(self.design, tgt["p"]) if tgt else None
        if r is None:
            return None
        return dict(r, w=experiments.free_width(self.design, r["x"], r["s"]) if width is None else width)

    def _pick_row(self):
        """Řada vířičů pod kurzorem (jen lamely přivrácené ke kameře) nebo None."""
        ex, ey = self._event_pos()
        cam = np.array(self.plotter.renderer.GetActiveCamera().GetPosition())
        best, bd = None, 14.0
        for i, (_mesh, O, N) in enumerate(self._vanes):
            front = ((cam - O) * N).sum(axis=1) > 0 if len(O) else np.zeros(0, bool)
            if front.any():
                xy, _ = self._to_display(O[front])
                d = float(np.hypot(xy[:, 0] - ex, xy[:, 1] - ey).min())
                if d < bd:
                    best, bd = i, d
        return best

    def _set_walls(self):
        if "walls" not in self.meshes:
            return
        edit = self._chan_stage()
        sel = self.vs.ch if (self.vs is not None and edit) else -1
        mine = [w for ci, w in self._walls.items() if ci == sel]
        others = [w for ci, w in self._walls.items() if ci != sel]
        for key, items in (("walls_sel", mine), ("walls", others)):
            m = pv.PolyData() if not items else (items[0] if len(items) == 1 else items[0].merge(items[1:]))
            self.meshes[key].copy_from(m, deep=True)

    # ------------------------------------------------------------ kanály
    def _chan_stage(self):
        return self.vs is not None and self.vs.stage == "channels"

    def _update_channels(self, design):
        if not self.chan_actors:
            return
        chs = design.channels
        edit = self._chan_stage()
        sel = min(max(self.vs.ch, 0), len(chs) - 1) if (chs and self.vs is not None) else -1

        def merge(items):
            P, F, N, off = [], [], [], 0
            for ch in items:
                for pts, f5, nrm in ch.view_mesh():
                    f = f5.copy()
                    f[:, 1:] += off
                    P.append(pts)
                    F.append(f.ravel())
                    N.append(nrm)
                    off += len(pts)
            if not P:
                return pv.PolyData()
            m = pv.PolyData(np.vstack(P), np.concatenate(F))
            m.point_data["Normals"] = np.vstack(N)
            m.GetPointData().SetActiveNormals("Normals")
            return m
        others = [c for i, c in enumerate(chs) if c is not None and not (edit and i == sel)]
        mine = [chs[sel]] if (edit and sel >= 0 and chs[sel] is not None) else []
        self.meshes["chan"].copy_from(merge(others), deep=True)
        self.meshes["chan_sel"].copy_from(merge(mine), deep=True)
        self.chan_actors["chan"].GetProperty().SetOpacity(0.3 if edit and mine else 0.6)
        if edit:
            self.meshes["chan_axis"].copy_from(_lines([a for c in chs if c is not None for a in c.axis_sets()]), deep=True)
        else:
            self.meshes["chan_axis"].copy_from(pv.PolyData(), deep=True)
        ring, A, B, Pp = pv.PolyData(), [], [], []
        if mine:
            ch = mine[0]
            k = min(max(self.vs.ch_sec, 0), len(ch.secs) - 1)
            ring = _lines([ch.ring_at(ch.secs[k][0])], closed=True)
            for P, src in zip(ch.knots, ch.knot_src):
                (A if src[0] == "a" else B if src[0] == "b" else Pp if src[0] == "p" else []).append(P)
        self.meshes["chan_ring"].copy_from(ring, deep=True)
        for key, pts in (("chan_a", A), ("chan_b", B), ("chan_p", Pp)):
            self.meshes[key].copy_from(pv.PolyData(np.array(pts, float)) if pts else pv.PolyData(), deep=True)
        # otvory heatboxu
        circles, cpts, keys = [], [], []
        pl = design.data.get("_platform") or {}
        hpose = design.part_pose("heatbox")
        for port in pl.get("ports", []):
            c = hpose.apply(port["c"])
            n = hpose.dir(port["n"])
            a = np.array([0.0, 0.0, 1.0]) if abs(n[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
            u = np.cross(n, a)
            u /= np.linalg.norm(u)
            v = np.cross(n, u)
            ang = np.linspace(0, 2 * np.pi, 40, endpoint=False)
            circles.append(c + n * 0.3 + port["r"] * (np.cos(ang)[:, None] * u + np.sin(ang)[:, None] * v))
            cpts.append(c)
            keys.append(port["key"])
        self.meshes["ports"].copy_from(_lines(circles, closed=True) if circles else pv.PolyData(), deep=True)
        self._port_pts = np.array(cpts, float).reshape(-1, 3)
        self._port_keys = keys
        if self._cut_active:
            self._set_walls()
        self._set_vanes()
        self._install_style()
        self._apply_visibility()

    def set_pick_mode(self, what):
        """Klik ve 3D určí bod vstupu ("a") nebo výstupu ("b") kanálu, u "vg" místo řady vířičů, u "line" kudy povede
        podélná čára; None = konec výběru."""
        self.pick = what
        self.meshes.get("pick_hover", pv.PolyData()).copy_from(pv.PolyData(), deep=True)
        if self.vane_actors:
            self._row_line(None)
        if self.line_actors:
            self._show_new_line(None)
        self.line_btn.setText("Zrušit" if what == "line" else "Podélná čára")
        self.line_btn.setIcon(icon("plus", K["guide"], 14) if what != "line" else QIcon())
        self._install_style()
        self._apply_visibility()
        self.plotter.render()

    def _pick_target(self):
        ex, ey = self._event_pos()
        if len(self._port_pts) and self.pick in ("a", "b"):
            xy, _ = self._to_display(self._port_pts)
            dist = np.hypot(xy[:, 0] - ex, xy[:, 1] - ey)
            k = int(np.argmin(dist))
            if dist[k] < 16:
                return {"kind": "port", "key": self._port_keys[k], "p": self._port_pts[k].copy()}
        if self._make_tree():
            from vtkmodules.vtkCommonCore import vtkIdList, vtkPoints
            o, dvec = self._ray()
            hits, ids = vtkPoints(), vtkIdList()
            self._body_tree.IntersectWithLine(o, o + dvec, 0.0, hits, ids)
            pts = np.array([hits.GetPoint(i) for i in range(hits.GetNumberOfPoints())]).reshape(-1, 3)
            if len(pts):
                k = int(np.argmin(np.linalg.norm(pts - o, axis=1)))
                P = np.asarray(pts[k], float)
                snapped = self._snap_center(P, ids.GetId(k) if k < ids.GetNumberOfIds() else -1)
                if snapped is not None:
                    return {"kind": "point", "p": snapped, "snap": True}
                return {"kind": "point", "p": P}
        return None

    def _make_tree(self):
        """Vyhledávání průsečíků paprsku s karoserií; False = karoserie ještě není."""
        if self._body_tri is None or not self._body_tri.n_points:
            return False
        if getattr(self, "_body_tree", None) is None:
            from vtkmodules.vtkCommonDataModel import vtkCellLocator
            loc = vtkCellLocator()
            loc.SetDataSet(self._body_tri)
            loc.BuildLocator()
            self._body_tree = loc
        return True

    def _first_hit(self, a, b):
        """Kde úsečka z a do b (a kousek za b) poprvé protne karoserii, nebo None."""
        if not self._make_tree():
            return None
        from vtkmodules.vtkCommonCore import vtkIdList, vtkPoints
        a, b = np.asarray(a, float), np.asarray(b, float)
        hits = vtkPoints()
        self._body_tree.IntersectWithLine(a, b + 5.0 * (b - a) / max(np.linalg.norm(b - a), 1e-9), 0.0, hits, vtkIdList())
        pts = np.array([hits.GetPoint(i) for i in range(hits.GetNumberOfPoints())]).reshape(-1, 3)
        return pts[int(np.argmin(np.linalg.norm(pts - a, axis=1)))] if len(pts) else None

    def _snap_center(self, P, cell):
        """Bod blízko osy auta (do 14 px na obrazovce) se přichytí na povrch v rovině y = 0."""
        Q = P.copy()
        Q[1] = 0.0
        xy, _ = self._to_display(np.array([P, Q]))
        if abs(P[1]) < 1e-6 or np.hypot(*(xy[0] - xy[1])) > 14:
            return None
        from vtkmodules.vtkCommonCore import vtkIdList, vtkPoints
        n = np.array([0.0, 0.0, 1.0])
        if cell >= 0:
            ids = self._body_tri.get_cell(cell).point_ids
            A, B, C = self._body_tri.points[ids[:3]]
            n = np.cross(B - A, C - A)
        n[1] = 0.0
        if np.linalg.norm(n) < 1e-9:
            return Q
        n /= np.linalg.norm(n)
        hits = vtkPoints()
        self._body_tree.IntersectWithLine(Q + n * 25, Q - n * 25, 0.0, hits, vtkIdList())
        cand = np.array([hits.GetPoint(i) for i in range(hits.GetNumberOfPoints())]).reshape(-1, 3)
        if not len(cand):
            return Q
        R = cand[int(np.argmin(np.linalg.norm(cand - Q, axis=1)))]
        R[1] = 0.0
        return R

    # ------------------------------------------------------------ režimy zobrazení
    def set_render_mode(self, on):
        self.render_mode = bool(on)
        p = self.plotter
        if on:
            p.set_background("#1B211D", top="#050605")
            try:
                p.enable_ssao(radius=12, bias=0.5, kernel_size=128)
            except Exception:
                pass
        else:
            p.set_background(K["vp"])
            try:
                p.disable_ssao()
            except Exception:
                pass
        self._style_body()
        self._apply_visibility()
        p.render()

    def set_overlays(self, sections=None, wire=None):
        if sections is not None:
            self.render_sections = bool(sections)
        if wire is not None:
            self.show_wire = bool(wire)
            if self.show_wire and self.design is not None:
                self._update_wire(self.design)
        self._style_body()
        self._apply_visibility()
        self.plotter.render()

    def set_opaque(self, on):
        self.opaque = bool(on)
        self._style_body()
        self._apply_visibility()
        self.plotter.render()

    def set_paint(self, color):
        self.paint = color
        self._style_body()
        self.plotter.render()

    def _style_body(self):
        if getattr(self, "opts", None) is not None:
            why = ("Vizualizace je vždy neprůhledná" if self.render_mode else
                   "Vypni Neprůhledný" if self.opaque else "Při úpravě sítě je karoserie skoro plná" if self.edit_mode
                   else "")
            self.opts.set_body_slider(not why, why)
        if self.body_actor is None:
            return
        prop = self.body_actor.GetProperty()
        if self.render_mode:
            prop.SetColor(pv.Color(self.paint).float_rgb)
            prop.SetOpacity(1.0)
            prop.SetAmbient(0.12)
            prop.SetDiffuse(0.8)
            prop.SetSpecular(0.7)
            prop.SetSpecularPower(60)
        elif self.opaque:
            prop.SetColor(pv.Color("#B9C6BC").float_rgb)
            prop.SetOpacity(1.0)
            prop.SetAmbient(0.12)
            prop.SetDiffuse(0.85)
            prop.SetSpecular(0.35)
            prop.SetSpecularPower(30)
        elif self.edit_mode:
            prop.SetColor(pv.Color(K["secc"]).float_rgb)
            prop.SetOpacity(0.85)
            prop.SetAmbient(0.1)
            prop.SetDiffuse(0.9)
            prop.SetSpecular(0.3)
            prop.SetSpecularPower(20)
        else:
            prop.SetColor(pv.Color(K["secc"]).float_rgb)
            prop.SetOpacity(self.op.get("body", 0.5))
            prop.SetAmbient(0.0)
            prop.SetDiffuse(1.0)
            prop.SetSpecular(0.35)
            prop.SetSpecularPower(20)
        if self.rings_actor is not None:
            solid = self.render_mode or self.opaque
            light_body = not self.render_mode or _luma(self.paint) >= 0.4
            col = ("#2C3A30" if light_body else "#C8D8CC") if solid else K["secc"]
            self.rings_actor.GetProperty().SetColor(pv.Color(col).float_rgb)
        if self.grid_actors:
            self.grid_actors[0].GetProperty().SetColor(pv.Color("#2E7A50" if self.opaque else K["acc"]).float_rgb)
            self.grid_actors[0].GetProperty().SetOpacity(0.7 if self.opaque else 0.35)
            self.grid_actors[1].GetProperty().SetColor(pv.Color("#1E9A5A" if self.opaque else K["acc"]).float_rgb)
        if self.vane_actors:                          # stejná barva jako karoserie, vybraná řada oranžová
            col = self.paint if self.render_mode else "#B9C6BC" if self.opaque else K["secc"]
            self.vane_actors["vanes"].GetProperty().SetColor(pv.Color(col).float_rgb)
            self.vane_actors["vanes_sel"].GetProperty().SetColor(
                pv.Color(col if self.render_mode else K["amber"]).float_rgb)
        if self.chan_actors.get("walls") is not None:
            if self.render_mode:
                col = np.array(pv.Color(self.paint).float_rgb) * 0.72
            else:
                col = np.array(pv.Color(K["chan"]).float_rgb)
            for k, op in (("walls", 1.0 if (self.render_mode or self.opaque) else 0.75), ("walls_sel", 1.0)):
                pr = self.chan_actors[k].GetProperty()
                pr.SetColor(*col)
                pr.SetOpacity(op)
        if self.wire_actor is not None:
            dark_paint = self.render_mode and _luma(self.paint) < 0.4
            wp = self.wire_actor.GetProperty()
            wp.SetColor(pv.Color("#9FB3A5" if dark_paint else ("#26302A" if self.render_mode else K["acc"])).float_rgb)
            wp.SetOpacity(0.75 if self.render_mode else 0.45)

    def set_marks(self, marks):
        """marks: [(body (n,3), "fail"|"warn")] – místa porušení pravidel."""
        self._marks = marks or []
        self._update_marks()
        self.plotter.render()

    def _update_marks(self):
        if not self.mark_actors:
            return
        if getattr(self, "_overlay", None) is not None:
            self._overlay.SetActiveCamera(self.plotter.renderer.GetActiveCamera())
        for st, (act, pd) in self.mark_actors.items():
            P = [np.asarray(m, float) for m, s in self._marks if s == st and len(m)]
            if P and not self.render_mode and not self.results_mode:
                pts = np.vstack(P)
                pd.copy_from(pv.PolyData(pts), deep=True)
                pd.Modified()
                act.SetVisibility(True)
            else:
                act.SetVisibility(False)

    def set_layer_visible(self, layer, on):
        self.visible[layer] = on
        self._apply_visibility()
        self.plotter.render()

    def _apply_visibility(self):
        hidden_in_render = {"side", "plan", "limits", "interier", "heatbox"}
        for layer, actors in self.layers.items():
            on = self.tunnel_mode if layer == "tunnel" else self.visible.get(layer, True)
            if self.tunnel_mode and layer in TUNNEL_HIDES or self.results_mode and layer != "tunnel":
                on = False
            if self.render_mode and layer in hidden_in_render:
                on = False
            if self.opaque and layer in ("interier", "heatbox"):
                on = False
            if self.render_mode and layer == "sections":
                on = on and self.render_sections
            if self.render_mode and layer == "body" and not self.results_mode:
                on = True
            for a in actors:
                a.SetVisibility(on)
        if self._exp_stage() and self._sel_actor is not None:
            self._sel_actor.SetVisibility(False)              # vybraná je tu řada vířičů, ne průřez
        if self.wire_actor is not None:
            self.wire_actor.SetVisibility(self.show_wire and not self.results_mode)
        if self.chan_actors:
            on = self.visible.get("channels", True) and not self.results_mode
            helpers = on and self._chan_stage() and not self.render_mode
            for k in ("chan_axis", "chan_ring", "chan_a", "chan_b", "chan_p"):
                self.chan_actors[k].SetVisibility(helpers)
            for k in ("chan", "chan_sel"):
                self.chan_actors[k].SetVisibility(on and not self._cut_active and not self.render_mode)
            for k in ("walls", "walls_sel"):
                self.chan_actors[k].SetVisibility(on and self._cut_active)
            self.chan_actors["ports"].SetVisibility((self._chan_stage() or self.pick in ("a", "b"))
                                                    and not self.render_mode)
            self.chan_actors["pick_hover"].SetVisibility(self.pick in ("a", "b"))
        for a in self.grid_actors:
            a.SetVisibility(self.edit_mode and not self.render_mode)
        lines, kinds = self._line_stage(), self._curve_kinds()
        if self.line_actors:
            for k in ("line_pts", "line_free", "line_pt", "side_pts", "side_pt"):
                self.line_actors[k].SetVisibility(k[:4] in kinds)
            self.line_actors["line_new"].SetVisibility(lines and self.pick == "line")
        if self.line_btn.isHidden() == lines:
            self.line_btn.setVisible(lines)
            self._place_corner()
        self._update_poke()
        self._update_gizmo()
        self._update_rot_gizmo()
        self._update_marks()

    def reset_camera(self):
        p = self.plotter
        p.camera_position = [(-620, -520, 330), (0, 0, 40), (0, 0, 1)]
        if self.tunnel_mode and self._tunnel is not None:       # tunel je velký, záběr se řídí volbou Auto / Tunel
            b = self._tunnel[0]
            d = self.design
            if self.tunnel_frame == "tunel" or d is None and self.results_bounds is None:
                box = (b["x0"], b["x1"], -b["y"], b["y"], b["z0"], b["z1"])
            elif self.results_bounds is not None:
                box = self.results_bounds
            else:
                box = (d.xf, d.xr, -100.0, 100.0, b["z0"], float(np.max(d.side_samples(60)[1])))
            p.renderer.reset_camera(render=False, bounds=box)
        else:
            p.reset_camera()
        p.camera.zoom(1.25)
        p.render()

    def close(self):
        self.plotter.close()

    # ------------------------------------------------------------ úprava bodů sítě
    def set_edit_mode(self, on):
        """Režim úpravy sítě: body mřížky lze tahat myší, vybraný bod i šipkami X/Y/Z."""
        self.edit_mode = bool(on)
        self._install_style()
        if "hover" in self.meshes:
            self.meshes["hover"].copy_from(pv.PolyData(), deep=True)
        self._update_edit_grid()
        self._style_body()
        self._apply_visibility()
        self.plotter.render()

    def _install_style(self):
        """Vlastní obsluha myši při úpravě sítě, výběru bodů kanálu, v kroku Experimenty a kde jdou tahat body obrysu
        a podélných čar, jinak původní styl."""
        iren = self.plotter.iren.interactor
        if self.pick is not None or not (self.edit_mode or self._curve_kinds()):
            self.plotter.interactor.setCursor(Qt.ArrowCursor)
        if self.edit_mode or self.pick is not None or self.rotate_mode or self._exp_stage() or self._curve_kinds():
            from vtkmodules.vtkInteractionStyle import vtkInteractorStyleTrackballCamera
            if self._edit_style is None:
                st = vtkInteractorStyleTrackballCamera()
                st.AddObserver("LeftButtonPressEvent", self._on_press)
                st.AddObserver("MouseMoveEvent", self._on_move)
                st.AddObserver("LeftButtonReleaseEvent", self._on_release)
                st.AddObserver("KeyPressEvent", self._on_key)
                self._edit_style = st
            cur = iren.GetInteractorStyle()
            if cur is not self._edit_style:
                self._orig_style = cur
            iren.SetInteractorStyle(self._edit_style)
        elif self._orig_style is not None:
            iren.SetInteractorStyle(self._orig_style)

    def _on_key(self, obj, ev):
        if self.pick is not None and obj.GetInteractor().GetKeySym() == "Escape":
            self.picked.emit(None)
            return
        if self.rotate_mode and self._drag is None and obj.GetInteractor().GetKeySym() == "Escape":
            self.set_rotate_mode(False)
            self.rotateModeChanged.emit(False)
            return
        if self._exp_stage() and self.pick is None and obj.GetInteractor().GetKeySym() in ("Delete", "BackSpace"):
            self.rowDelete.emit()
            return
        if (self._curve_kinds() and (self.vs.line is not None or self.vs.side_sel)
                and obj.GetInteractor().GetKeySym() in ("Delete", "BackSpace")):
            self.pointDelete.emit()
            return
        obj.OnKeyPress()

    def _update_edit_grid(self):
        if not self.edit_mode or self.design is None or "grid3d" not in self.meshes:
            return
        d = self.design
        xs = np.linspace(*d.ring_range, 44)
        xs = np.unique(np.round(np.concatenate([xs, [d.station_x(i) for i in range(len(d.st_u))]]), 2))
        G = d.body_grid(xs)
        R = G.shape[1]
        cols = np.unique(np.r_[np.arange(0, R, 6), R // 2])
        lines = [np.vstack([g, g[:1]]) for g in G] + [G[:, c] for c in cols]
        self.meshes["grid3d"].copy_from(_lines(lines), deep=True)
        cand = G[:, cols].reshape(-1, 3)
        self._cand = cand
        self.meshes["verts"].copy_from(pv.PolyData(cand), deep=True)

    def _handle(self, d=None):
        """Vybraný bod, kterým jde hýbat: (co, místo na karoserii, poloha v datech, osy) nebo None. Co = ("line", čára,
        bod), ("side", křivka obrysu, bod), při úpravě sítě i ("sec", průřez, bod). Poloha v datech je na pravém boku:
        u čáry bez podběhů, u průřezu bez čar."""
        d, vs, kinds = d or self.design, self.vs, self._curve_kinds()
        if d is None or vs is None or self.render_mode or self.pick is not None:
            return None
        side = np.array([1.0, self._sgn, 1.0])
        if "line" in kinds and vs.line is not None:
            i, j = vs.line, vs.line_pt
            if i >= len(d.lines) or j is None or j >= len(d.lines[i]["knots"]):
                return None
            inner = 0 < j < len(d.lines[i]["knots"]) - 1
            return ("line", i, j), d.line_curves()[i][1][j] * side, d.line_place(i, j), (0, 1, 2) if inner else (1, 2)
        if "side" in kinds and vs.side_sel:
            curve, k = vs.side_sel
            pts = d.top if curve == "top" else d.bottom
            if k >= len(pts):
                return None
            P = np.array([pts[k][0], 0.0, pts[k][1]])
            return ("side", curve, k), P, P, (0,) if glued_at(d, self.ctrl.platform, curve, P[0]) else (0, 2)
        if self.edit_mode and vs.sec_pt is not None and len(d.st_u):
            i, j = min(vs.station, len(d.st_u) - 1), vs.sec_pt
            if 0 < j < len(d.stations[i]["pts"]) - 1:
                x, (y, z), Q = d.station_x(i), d.station_controls(i, lines=True)[j], d.station_controls(i)[j]
                return (("sec", i, j), np.array([float(d.ring_x(x, z)), y, z]) * side, np.array([x, *Q]),
                        (1, 2) if is_end(d.stations[i]) else (0, 1, 2))
        return None

    def _update_gizmo(self):
        """Šipky X/Y/Z u vybraného bodu. Bod vybraný jinde než ve 3D je má na boku, který je blíž ke kameře."""
        if not self.gizmo_actors:
            return
        cam = self.plotter.renderer.GetActiveCamera()
        g = self._handle()
        if g is not None and g[0] != self._sgn_of and self._drag is None:
            self._sgn, self._sgn_of = 1.0 if cam.GetPosition()[1] >= 0 else -1.0, g[0]
            g = self._handle()
        if self._gizmo is None or g is None or g[0] != self._gizmo[0]:
            self._axis_hover = None
        self._gizmo = g
        if getattr(self, "_overlay", None) is not None:
            self._overlay.SetActiveCamera(cam)
        for ax, a in self.gizmo_actors.items():
            a.SetVisibility(g is not None and ax in g[3])
            a.GetProperty().SetColor(pv.Color(K["amber"] if ax == self._axis_hover else AXIS_COLORS[ax]).float_rgb)
        self._place_gizmo()
        if self.edit_mode and g is not None and self._drag is not None and self._drag[0] == "point":
            self.meshes["hover"].copy_from(pv.PolyData(np.array([g[1]])), deep=True)

    def _place_gizmo(self, *_):
        """Šipky k bodu a na velikost, která je na obrazovce pořád stejná (volá se před každým vykreslením)."""
        if self._gizmo is None:
            return
        P = self._gizmo[1]
        for ax, a in self.gizmo_actors.items():
            a.SetPosition(*P)
            a.SetScale(self._gizmo_len(P))
            a.SetOrientation(0.0, 0.0, 180.0 if ax == 1 and self._sgn < 0 else 0.0)

    def _gizmo_len(self, P):
        cam = self.plotter.renderer.GetActiveCamera()
        dist = float(np.linalg.norm(np.array(cam.GetPosition()) - P))
        if cam.GetParallelProjection():
            dist = cam.GetParallelScale() * 4
        return float(np.clip(0.07 * dist, 8.0, 80.0))

    def _event_pos(self):
        return self.plotter.iren.interactor.GetEventPosition()

    def _to_display(self, P):
        cam = self.plotter.renderer.GetActiveCamera()
        ren = self.plotter.renderer
        M = np.array([[cam.GetCompositeProjectionTransformMatrix(ren.GetTiledAspectRatio(), -1, 1).GetElement(r, c)
                       for c in range(4)] for r in range(4)])
        P = np.atleast_2d(P)
        H = np.c_[P, np.ones(len(P))] @ M.T
        ndc = H[:, :3] / H[:, 3:4]
        w, h = ren.GetSize()
        ox, oy = ren.GetOrigin()
        return np.c_[ox + (ndc[:, 0] + 1) * w / 2, oy + (ndc[:, 1] + 1) * h / 2], ndc[:, 2]

    def _pick_vertex(self):
        if self._cand is None or not len(self._cand):
            return None
        ex, ey = self._event_pos()
        xy, depth = self._to_display(self._cand)
        dist = np.hypot(xy[:, 0] - ex, xy[:, 1] - ey)
        near = np.nonzero(dist < 12)[0]
        if not len(near):
            return None
        k = near[np.argmin(depth[near] + dist[near] * 1e-4)]
        return self._cand[k]

    def _pick_axis(self, point=False):
        """Šipka pod kurzorem (vzdálenost kurzoru od úsečky šipky na obrazovce). point: pod kurzorem je i bod křivky –
        šipka má před ním přednost jen za hrot."""
        if self._gizmo is None:
            return None
        P, L, m = self._gizmo[1], self._gizmo_len(self._gizmo[1]), np.array(self._event_pos(), float)
        best, bd = None, 9.0
        for ax in self._gizmo[3]:
            e = np.eye(3)[ax] * (self._sgn if ax == 1 else 1.0)
            p0, p1 = self._to_display(np.array([P + 0.15 * L * e, P + L * e]))[0]
            v = p1 - p0
            if np.hypot(*v) < 12.0:                      # šipka míří do kamery, táhnout po ní nejde
                continue
            t = np.clip(np.dot(m - p0, v) / np.dot(v, v), 0, 1)
            dist = np.linalg.norm(p0 + t * v - m)
            if dist < bd and not (point and t < 0.6):
                best, bd = ax, dist
        return best

    def _ray(self):
        ren = self.plotter.renderer
        ex, ey = self._event_pos()
        pts = []
        for z in (0.0, 1.0):
            ren.SetDisplayPoint(ex, ey, z)
            ren.DisplayToWorld()
            w = ren.GetWorldPoint()
            pts.append(np.array(w[:3]) / (w[3] if w[3] else 1.0))
        return pts[0], pts[1] - pts[0]

    def _on_press(self, obj, ev):
        if self.pick is not None:
            tgt = self._pick_target()
            if tgt is None:
                obj.OnLeftButtonDown()
                return
            self.picked.emit(tgt)
            self._turn(1.0 if tgt["p"][1] >= 0 else -1.0)
            return
        if self.rotate_mode and self.ctrl is not None:
            ring = self._pick_ring()
            if ring is not None:
                self._start_rot_drag(ring)
                return
            if not self.edit_mode:
                obj.OnLeftButtonDown()
                return
        if self._exp_stage() and not self.edit_mode and not self.render_mode:
            i = self._pick_row()
            if i is not None:
                self._drag = ("row", i, None, self._event_pos())
                self.rowPicked.emit(i)
                return
        if self.ctrl is None:
            obj.OnLeftButtonDown()
            return
        twice = bool(obj.GetInteractor().GetRepeatCount())
        kind, which, j, sg, P = self._pick_curve() or (None,) * 5
        if twice and kind is not None and j is None:               # dvojklik mezi body: nový bod
            at = P[0] if kind == "side" else self.design.u_of(self.design.ring_of(P[0], P[2]))
            self.pointAdded.emit(kind, which, float(at))
            self._turn(sg)
            return
        ax = self._pick_axis(point=j is not None)
        if ax is not None:
            self._grab(ax)
            return
        if kind is not None and (kind == "line" or j is not None):
            self.vs.set(**({"line": which, "line_pt": j} if kind == "line" else {"side_sel": (which, j)}))
            self._turn(sg)
            if j is not None:
                self._grab()
            return
        v = self._pick_vertex() if self.edit_mode else None
        if v is not None:
            self._start_drag(v)
            return
        if twice and self._curve_kinds() and self._pick_target() is not None:
            self.ctrl.notice.emit("Dvojklik přidá bod na bočním obrysu%s." % (
                "" if self.vs.stage == "side" else " nebo na podélné čáře. Novou čáru přidá tlačítko vlevo dole"))
        obj.OnLeftButtonDown()

    def _on_move(self, obj, ev):
        if self._drag is not None:
            if self._drag[0] == "rot":
                self._rot_drag_to(bool(obj.GetInteractor().GetShiftKey()))
            elif self._drag[0] == "row":               # řada se přesune až po puštění, při tažení se kreslí jen čára
                rows = experiments.data_of(self.design.data.get("experiments"))["vg"]
                _, i, r, p0 = self._drag
                if r is None and np.hypot(*np.subtract(self._event_pos(), p0)) < 5:      # jen klik, ne tažení
                    return
                r = self._row_target(rows[i]["w"]) if i < len(rows) else None
                self._drag = ("row", i, r, p0)
                self._row_line(r)
            else:
                self._drag_point()
            return
        obj.OnMouseMove()
        if self.rotate_mode:
            ring = self._pick_ring()
            if ring != self._rot_hover:
                self._rot_hover = ring
                self._update_rot_gizmo()
                self.plotter.render()
        if self.pick == "vg":
            self._row_line(self._row_target())
            return
        if self.pick == "line":
            self._show_new_line(self._line_target())
            self.plotter.render()
            return
        if self.pick is not None:
            tgt = self._pick_target()
            self.meshes["pick_hover"].copy_from(pv.PolyData(np.array([tgt["p"]])) if tgt else pv.PolyData(), deep=True)
            self.chan_actors["pick_hover"].GetProperty().SetColor(
                pv.Color(K["acc"] if (tgt and tgt.get("snap")) else K["amber"]).float_rgb)
            self.plotter.render()
            return
        if obj.GetState() or not (self._curve_kinds() or self.edit_mode):        # kamera se právě otáčí nebo posouvá
            return
        hit = self._pick_curve()
        ax = self._pick_axis(point=hit is not None and hit[2] is not None)
        if ax != self._axis_hover:
            self._axis_hover = ax
            self._update_gizmo()
            self.plotter.render()
        hot = hit is not None or ax is not None
        self.plotter.interactor.setCursor(Qt.PointingHandCursor if hot else Qt.ArrowCursor)
        if self.edit_mode:
            v = None if hot else self._pick_vertex()
            self.meshes["hover"].copy_from(pv.PolyData(np.array([v])) if v is not None else pv.PolyData(), deep=True)
            self.plotter.render()

    def _on_release(self, obj, ev):
        if self._drag is not None:
            was_rot, row = self._drag[0] == "rot", self._drag if self._drag[0] == "row" else None
            self._drag = None
            if row is not None:
                self._row_line(None)
                if row[2] is not None:
                    self.rowMoved.emit(row[1], row[2])
                return
            if was_rot:
                self._update_rot_gizmo()
                self.plotter.render()
            return
        obj.OnLeftButtonUp()

    def _start_drag(self, v):
        """Tažení vrcholu sítě v: bod nejbližšího průřezu, a když tam žádný není, vznikne nový bod i průřez."""
        ctrl = self.ctrl
        d = ctrl.design()
        x, y, z = map(float, v)
        s = d.ring_of(x, z)                              # u šikmého konce jsou průřezy natočené
        key = "point%d" % (self._drag_n + 1)             # stejný krok zpět jako tažení, které začne na konci
        n = len(d.st_u)
        i = int(np.argmin([abs(d.station_x(k) - s) for k in range(n)])) if n else -1
        if i < 0 or abs(d.station_x(i) - s) > 1.5:
            obj = fit_controls(d.profiles([s], lines=False)[0], d.creases)
            obj["u"] = round(float(np.clip(d.u_of(s), INNER_U, 1.0 - INNER_U)), 4)
            box = {}

            def add(data):
                st = data["stations"]
                st.append(obj)
                st.sort(key=lambda s: s["u"])
                box["i"] = next(k for k, s in enumerate(st) if s is obj)
            ctrl.edit("sections", add, key=key)
            i = box["i"]
            d = ctrl.design()
        q = np.array(d.to_section(i, y, z))
        pts = np.asarray(d.stations[i]["pts"], float)
        cand = list(range(1, len(pts) - 1))
        dist = [np.linalg.norm(pts[j] - q) for j in cand]
        j = cand[int(np.argmin(dist))]
        if min(dist) > 0.06:
            best, bk = 1e9, 0
            for k in range(len(pts) - 1):
                p0, p1 = pts[k], pts[k + 1]
                vv = p1 - p0
                t = np.clip(np.dot(q - p0, vv) / max(np.dot(vv, vv), 1e-12), 0, 1)
                dd = np.linalg.norm(p0 + t * vv - q)
                if dd < best:
                    best, bk = dd, k
            j = bk + 1

            def ins(data):
                data["stations"].sort(key=lambda s: s["u"])
                insert_point(data["stations"][i], j, q)
            ctrl.edit("sections", ins, key=key)
        self.vs.set(station=i, sec_pt=j)
        self._turn(1.0 if y >= 0 else -1.0)
        self._grab()

    def _turn(self, sgn):
        """Vybraný bod má šipky na boku sgn – na tom, kam se ve 3D kliklo."""
        g = self._handle(self.ctrl.design())
        if g is not None:
            self._sgn, self._sgn_of = sgn, g[0]
            self._update_gizmo()

    def _grab(self, ax=None):
        """Začátek tažení vybraného bodu: po šipce ax, nebo volně v rovině, na kterou se kamera dívá nejvíc zpříma."""
        what, P, base, _axes = self._handle(self.ctrl.design())
        self._drag_n += 1
        g = {"what": what, "base": np.array(base, float), "ax": ax, "key": "point%d" % self._drag_n, "on": False,
             "m0": np.array(self._event_pos(), float)}
        if ax is None:
            g["P"], g["n"] = P, self._free_normal(what)
            g["Q"] = self._on_plane(P, g["n"])
        else:
            p0, p1 = self._to_display(np.array([P, P + 10.0 * np.eye(3)[ax]]))[0]
            g["dir"] = (p1 - p0) / 10.0                  # pixely na 1 mm podél osy
        self._drag = ("point", g)

    def _free_normal(self, what):
        """Normála roviny, ve které se bod táhne bez šipky. Bod průřezu zůstává v rovině průřezu a boční obrys v rovině
        souměrnosti, dokud na ni je aspoň trochu vidět."""
        v = self._ray()[1]
        v = v / np.linalg.norm(v)
        own = None
        if what[0] == "side":
            own = np.array([0.0, 1.0, 0.0])
        elif what[0] == "sec":
            d = self.ctrl.design()
            xt, zt, xb, zb = (float(q) for q in d.ring_frame(d.station_x(what[1])))
            own = np.array([max(zt - zb, 0.2), 0.0, xb - xt])          # svislý průřez: osa x
            own /= np.linalg.norm(own)
        if own is not None and abs(np.dot(v, own)) > 0.2:
            return own
        return v if what[0] == "sec" else np.eye(3)[int(np.argmax(np.abs(v) * [0.7, 1.0, 1.0]))]

    def _on_plane(self, P, n):
        """Kde paprsek kurzoru protne rovinu, která prochází bodem P a má normálu n."""
        o, v = self._ray()
        v = v / np.linalg.norm(v)
        c = float(np.dot(v, n))
        return o + np.dot(P - o, n) / (c if abs(c) > 0.05 else np.copysign(0.05, c)) * v

    def _drag_point(self):
        """Bod se posune o tolik, o kolik kurzor od začátku tažení (_grab) – v rovině, nebo podél šipky."""
        g, m = self._drag[1], np.array(self._event_pos(), float)
        if not g["on"] and np.hypot(*(m - g["m0"])) < 4:               # jen klik, ne tažení
            return
        g["on"] = True
        if g["ax"] is None:
            D = self._on_plane(g["P"], g["n"]) - g["Q"]
        else:
            D = np.zeros(3)
            D[g["ax"]] = np.dot(m - g["m0"], g["dir"]) / max(np.dot(g["dir"], g["dir"]), 1e-9)
        D[1] *= self._sgn
        self._put(g, g["base"] + D)

    def _put(self, g, P):
        """Taženému bodu dá polohu P (na pravém boku auta)."""
        (kind, i, j), key = g["what"], g["key"]
        if kind == "line":
            put_line_point(self.ctrl, i, j, P, key, along=g["ax"] == 0)
        elif kind == "side":
            put_side_point(self.ctrl, i, j, float(P[0]), float(P[2]), key)
        elif g["ax"] == 0:                                             # celý průřez po délce, může předběhnout jiný
            box, u = {}, float(np.clip(self.ctrl.design().u_of(P[0]), 0.0, 1.0))
            self.ctrl.edit("sections", lambda data: box.update(i=set_station_u(data, i, u)), key=key)
            if box["i"] != i:
                g["what"] = self._sgn_of = (kind, box["i"], j)
                self.vs.set(station=box["i"])
        else:
            d = self.ctrl.design()
            eta, zeta = d.from_world(d.station_x(i), max(P[1], 0.0), P[2])
            self.ctrl.edit("sections", lambda data: set_section_point(data, i, j, eta, zeta), key=key)

    # ------------------------------------------------------------ otáčení heatboxu
    def set_rotate_mode(self, on):
        self.rotate_mode = bool(on)
        self._rot_hover = None
        self._install_style()
        self._update_rot_gizmo()
        self.plotter.render()

    def set_rot_snap(self, step):
        self.rot_snap = float(step)

    def _rot_geom(self):
        """(střed, poloměr kroužků) heatboxu v návrhu nebo None."""
        d = self.design
        if d is None:
            return None
        box = (d.data.get("_platform") or {}).get("hb_box")
        if box is None:
            return None
        size = float(np.max(np.asarray(box[1], float) - np.asarray(box[0], float)))
        return d.part_pose("heatbox").center(), 0.8 * size

    @staticmethod
    def _ring_basis(ax):
        """(u, v) v rovině kroužku, u × v = osa ax (kladný úhel podle pravidla pravé ruky)."""
        e = np.eye(3)
        return e[(ax + 1) % 3], e[(ax + 2) % 3]

    def _ring_pts(self, ax, c, R, n=96):
        u, v = self._ring_basis(ax)
        t = np.linspace(0, 2 * np.pi, n + 1)
        return c + R * (np.cos(t)[:, None] * u + np.sin(t)[:, None] * v)

    def _update_rot_gizmo(self):
        if not self.rot_actors:
            return
        g = self._rot_geom() if (self.rotate_mode and not self.render_mode) else None
        drag_ax = self._drag[1] if (self._drag is not None and self._drag[0] == "rot") else None
        for ax, (a, pd) in self.rot_actors.items():
            if g is None:
                a.SetVisibility(False)
                continue
            c, R = g
            pd.copy_from(_lines([self._ring_pts(ax, c, R)]), deep=True)
            pd.Modified()
            hot = ax == drag_ax or (drag_ax is None and ax == self._rot_hover)
            pr = a.GetProperty()
            pr.SetColor(pv.Color(K["amber"] if hot else AXIS_COLORS[ax]).float_rgb)
            pr.SetLineWidth(5.0 if hot else 3.0)
            a.SetVisibility(drag_ax is None or ax == drag_ax)
        if self.rot_text is not None:
            if g is None:
                self.rot_text.SetVisibility(False)
            else:
                rot = self.design.part_pose("heatbox").rot
                snap = ("krok %g°" % self.rot_snap) if self.rot_snap > 0 else "volně"
                head = ""
                if drag_ax is not None:
                    head = "kolem %s %+.1f°  ·  " % ("xyz"[drag_ax], getattr(self, "_rot_shown", 0.0))
                self.rot_text.SetInput("%sHeatbox x %.1f°  y %.1f°  z %.1f°  ·  %s  ·  Shift volně  ·  Esc konec"
                                       % (head, rot[0], rot[1], rot[2], snap))
                self.rot_text.SetVisibility(True)

    def _pick_ring(self):
        g = self._rot_geom()
        if g is None:
            return None
        c, R = g
        ex, ey = self._event_pos()
        m = np.array([ex, ey], float)
        best, bd = None, RING_PX
        for ax in range(3):
            xy, _ = self._to_display(self._ring_pts(ax, c, R, 72))
            p0, p1 = xy[:-1], xy[1:]
            v = p1 - p0
            t = np.clip(np.einsum("ij,ij->i", m - p0, v) / np.maximum(np.einsum("ij,ij->i", v, v), 1e-9), 0, 1)
            dist = float(np.min(np.linalg.norm(p0 + t[:, None] * v - m, axis=1)))
            if dist < bd:
                best, bd = ax, dist
        return best

    def _plane_angle(self, ax, c):
        """Úhel kurzoru v rovině kroužku [°], nebo None, když je rovina vidět skoro z boku."""
        o, dvec = self._ray()
        e = np.zeros(3)
        e[ax] = 1.0
        dn = dvec / max(np.linalg.norm(dvec), 1e-12)
        if abs(float(np.dot(dn, e))) < 0.17:
            return None
        t = float(np.dot(c - o, e) / np.dot(dvec, e))
        w = o + t * dvec - c
        u, v = self._ring_basis(ax)
        return float(np.degrees(np.arctan2(np.dot(w, v), np.dot(w, u))))

    def _start_rot_drag(self, ax):
        c, R = self._rot_geom()
        d = self.design
        self._drag_n += 1
        a0 = self._plane_angle(ax, c)
        # záloha pro kroužek viděný z boku: posun kurzoru podél tečny kroužku v místě uchopení
        m0 = np.array(self._event_pos(), float)
        pts = self._ring_pts(ax, c, R, 360)
        xy, _ = self._to_display(pts)
        k = int(np.argmin(np.linalg.norm(xy - m0, axis=1)))
        tan = xy[min(k + 1, len(xy) - 1)] - xy[max(k - 1, 0)]
        tan = tan / max(np.linalg.norm(tan), 1e-9)
        start = self.ctrl.rotate_start()
        self._rot_shown = 0.0
        self._drag = ("rot", ax, a0, m0, tan, start, 0.0, d.part_pose("heatbox").R.copy(), a0, "rot%d" % self._drag_n)
        self._update_rot_gizmo()
        self.plotter.render()

    def _rot_drag_to(self, free=False):
        from .pose import axis_matrix, euler_deg, snap
        _, ax, a0, m0, tan, start, total, R0, last, key = self._drag
        c, _R = self._rot_geom()
        a = self._plane_angle(ax, c) if a0 is not None else None
        if a is not None and last is not None:
            da = (a - last + 180.0) % 360.0 - 180.0         # spojitě přes ±180°
            total += da
            last = a
        else:
            m = np.array(self._event_pos(), float)
            total = float(np.dot(m - m0, tan)) * 0.6        # 0,6° na pixel
        ang = total if free else snap(total, self.rot_snap)
        self._drag = ("rot", ax, a0, m0, tan, start, total, R0, last, key)
        self._rot_shown = ang                               # úhel po přichycení (popisek)
        rot = self.ctrl.rotate_part(euler_deg(axis_matrix(ax, ang) @ R0), key=key, start=start, drag=True)
        if rot is not None:                                 # o jiný díl se otočení zastaví – ukázat skutečný úhel
            from .pose import rot_matrix
            M = rot_matrix(rot) @ R0.T
            u, v = self._ring_basis(ax)
            self._rot_shown = float(np.degrees(np.arctan2(float(v @ M @ u), float(u @ M @ u))))
            self._update_rot_gizmo()

    # ------------------------------------------------------------ pravé tlačítko na dílu
    def _on_rpress(self, obj, ev):
        self._rpress = obj.GetEventPosition()

    def _on_rrelease(self, obj, ev):
        p0, self._rpress = self._rpress, None
        if p0 is None or self.ctrl is None or self.design is None:
            return
        x, y = obj.GetEventPosition()
        if abs(x - p0[0]) + abs(y - p0[1]) > 3:          # tažení = přiblížení kamery
            return
        if self._pick_part(x, y) == "heatbox":
            pos = QCursor.pos()
            QTimer.singleShot(0, lambda: self.partContext.emit("heatbox", pos))

    def _pick_part(self, x, y):
        """Díl (jen heatbox) pod kurzorem."""
        acts = [a for a in self.part_actors.get("heatbox", []) if a.GetVisibility()]
        if not acts:
            return None
        from vtkmodules.vtkRenderingCore import vtkCellPicker
        pk = vtkCellPicker()
        pk.SetTolerance(0.002)
        pk.PickFromListOn()
        for a in acts:
            pk.AddPickList(a)
        return "heatbox" if pk.Pick(x, y, 0, self.plotter.renderer) else None
