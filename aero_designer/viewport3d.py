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
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QSlider, QToolButton,
                               QVBoxLayout, QWidget)

from .theme import K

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


class Viewport3D(QWidget):
    picked = Signal(object)        # výběr bodu kanálu: {"kind": "point"|"port", "p": (3,), "key": ...} nebo None
    _cutDone = Signal(object)      # výsledek řezu kanálů z vlákna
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
        self._sgn = 1.0
        self.pick = None               # "a" | "b" – čeká se na klik pro vstup/výstup kanálu
        self._body_tri = None
        self._port_pts, self._port_keys = np.zeros((0, 3)), []
        self.chan_actors = {}
        self._mesh_design, self._mesh_fine = None, False
        self._cut_gen, self._cut_active, self._walls = 0, False, {}
        self._cutDone.connect(self._on_cut)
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

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "opts", None) is not None:
            self.opts.show()
            self.opts.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if getattr(self, "opts", None) is not None:
            self.opts.move(10, 10)
            self.opts.raise_()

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
                  "walls", "walls_sel"):
            self.meshes[k] = pv.PolyData()
        self.chan_actors = {}
        self._mesh_design, self._cut_active, self._walls = None, False, {}
        self._body_sig, self._body_fine = None, None
        self._has_camera = False
        self._first = True
        self._apply_visibility()

    def _reg(self, layer, actor):
        self.layers.setdefault(layer, []).append(actor)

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
        self._reg("sections", p.add_mesh(self.meshes["sel"], color=K["amber"], line_width=3.5, name="selring"))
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
            pd = pv.Arrow()
            mp = vtkPolyDataMapper()
            mp.SetInputData(pd)
            act = vtkActor()
            act.SetMapper(mp)
            act.GetProperty().SetColor(pv.Color(AXIS_COLORS[ax]).float_rgb)
            act.GetProperty().SetAmbient(0.4)
            act.SetVisibility(False)
            self._overlay.AddActor(act)
            self.gizmo_actors[ax] = (act, pd)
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
            if body_same:
                # mění se jen kanály nebo rozmístění: síť karoserie zůstává, jen se zruší starý řez
                if self._cut_active:
                    self.meshes["body"].copy_from(self._body_fine, deep=True)
            else:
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
                b = design.bhalf(xs)
                self.meshes["plan"].copy_from(_lines([np.column_stack([xs, b, zb + 0.3]),
                                                      np.column_stack([xs, -b, zb + 0.3])]), deep=True)
                if not coarse or self.show_wire:
                    self._update_wire(design)
            self._cut_active = False
            self._mesh_design, self._mesh_fine = design, (not coarse) or body_same
            if self._mesh_fine:
                self._cut_design = design
                self._cut_timer.start()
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
            for a in self.part_actors.get(cat, []):
                a.SetPosition(0.0, 0.0, 0.0)
                a.SetUserMatrix(vm)
        self._ensure_design_actors()
        self._update_channels(design)
        self._update_edit_grid()
        self._update_gizmo()
        self._update_rot_gizmo()
        if not self._has_camera:
            self.reset_camera()
            self._has_camera = True
        self.plotter.render()

    def _update_wire(self, design):
        xs = np.linspace(design.xf, design.xr, 60)
        G = design.body_grid(xs)
        R = G.shape[1]
        cols = np.unique(np.r_[np.arange(0, R, 6), R // 2])
        G2 = design.body_grid(np.linspace(design.xf, design.xr, 200))
        lines = [np.vstack([g, g[:1]]) for g in G] + [G2[:, c] for c in cols]
        self.meshes["wire"].copy_from(_lines(lines), deep=True)

    # ------------------------------------------------------------ řez kanálů (booleovský rozdíl)
    @staticmethod
    def _body_signature(design):
        import json
        d = design.data
        return json.dumps([d.get(k) for k in ("side", "plan", "sections", "arches")], sort_keys=True,
                          default=str) + repr((d.get("_platform") or {}).get("wheels"))

    def _start_cut(self):
        design = getattr(self, "_cut_design", None)
        if design is None or design is not self._mesh_design or self._body_fine is None:
            return
        chs = design.channels
        if not any(c is not None for c in chs):
            self._walls = {}
            return
        gen = self._cut_gen
        # síť s normálami rozdělenými na ostrých hranách (čelo, podběhy) – po řezu se jen interpolují
        body = self._body_fine.triangulate()

        def work():
            from . import cut as cutmod
            try:
                res = cutmod.cut(design, body, chs, cancel=lambda: gen != self._cut_gen)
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
        self._apply_visibility()

    def set_pick_mode(self, what):
        """Klik ve 3D určí bod vstupu ("a") nebo výstupu ("b") kanálu; None = konec výběru."""
        self.pick = what
        self.meshes.get("pick_hover", pv.PolyData()).copy_from(pv.PolyData(), deep=True)
        self._install_style()
        self._apply_visibility()
        self.plotter.render()

    def _pick_target(self):
        ex, ey = self._event_pos()
        if len(self._port_pts):
            xy, _ = self._to_display(self._port_pts)
            dist = np.hypot(xy[:, 0] - ex, xy[:, 1] - ey)
            k = int(np.argmin(dist))
            if dist[k] < 16:
                return {"kind": "port", "key": self._port_keys[k], "p": self._port_pts[k].copy()}
        if self._body_tri is not None and self._body_tri.n_points:
            from vtkmodules.vtkCommonCore import vtkIdList, vtkPoints
            from vtkmodules.vtkCommonDataModel import vtkCellLocator
            if getattr(self, "_body_tree", None) is None:
                loc = vtkCellLocator()
                loc.SetDataSet(self._body_tri)
                loc.BuildLocator()
                self._body_tree = loc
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
            if P and not self.render_mode:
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
            on = self.visible.get(layer, True)
            if self.render_mode and layer in hidden_in_render:
                on = False
            if self.opaque and layer in ("interier", "heatbox"):
                on = False
            if self.render_mode and layer == "sections":
                on = on and self.render_sections
            if self.render_mode and layer == "body":
                on = True
            for a in actors:
                a.SetVisibility(on)
        if self.wire_actor is not None:
            self.wire_actor.SetVisibility(self.show_wire)
        if self.chan_actors:
            on = self.visible.get("channels", True)
            helpers = on and self._chan_stage() and not self.render_mode
            for k in ("chan_axis", "chan_ring", "chan_a", "chan_b", "chan_p"):
                self.chan_actors[k].SetVisibility(helpers)
            for k in ("chan", "chan_sel"):
                self.chan_actors[k].SetVisibility(on and not self._cut_active and not self.render_mode)
            for k in ("walls", "walls_sel"):
                self.chan_actors[k].SetVisibility(on and self._cut_active)
            self.chan_actors["ports"].SetVisibility((self._chan_stage() or self.pick is not None) and not self.render_mode)
            self.chan_actors["pick_hover"].SetVisibility(self.pick is not None)
        for a in self.grid_actors:
            a.SetVisibility(self.edit_mode and not self.render_mode)
        self._update_gizmo()
        self._update_rot_gizmo()
        self._update_marks()

    def reset_camera(self):
        p = self.plotter
        p.camera_position = [(-620, -520, 330), (0, 0, 40), (0, 0, 1)]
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
        """Vlastní obsluha myši při úpravě sítě a při výběru bodů kanálu, jinak původní styl."""
        iren = self.plotter.iren.interactor
        if self.edit_mode or self.pick is not None or self.rotate_mode:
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
        obj.OnKeyPress()

    def _update_edit_grid(self):
        if not self.edit_mode or self.design is None or "grid3d" not in self.meshes:
            return
        d = self.design
        xs = np.linspace(d.xf, d.xr, 44)
        xs = np.unique(np.round(np.concatenate([xs, [d.station_x(i) for i in range(len(d.st_u))]]), 2))
        G = d.body_grid(xs)
        R = G.shape[1]
        cols = np.unique(np.r_[np.arange(0, R, 6), R // 2])
        lines = [np.vstack([g, g[:1]]) for g in G] + [G[:, c] for c in cols]
        self.meshes["grid3d"].copy_from(_lines(lines), deep=True)
        cand = G[:, cols].reshape(-1, 3)
        self._cand = cand
        self.meshes["verts"].copy_from(pv.PolyData(cand), deep=True)

    def _sel_point(self):
        """Světová poloha vybraného řídicího bodu průřezu (pro šipky) nebo None."""
        d, vs = self.design, self.vs
        if d is None or vs is None or vs.sec_pt is None or not len(d.st_u):
            return None
        i = min(vs.station, len(d.st_u) - 1)
        ctrl = d.station_controls(i)
        j = vs.sec_pt
        if j >= len(ctrl) or j in (0, len(ctrl) - 1):
            return None
        y, z = ctrl[j]
        return np.array([d.station_x(i), self._sgn * y, z]), i, j

    def _update_gizmo(self):
        if not self.gizmo_actors:
            return
        sp = self._sel_point() if (self.edit_mode and not self.render_mode) else None
        if getattr(self, "_overlay", None) is not None:
            self._overlay.SetActiveCamera(self.plotter.renderer.GetActiveCamera())
        for ax, (a, pd) in self.gizmo_actors.items():
            show = sp is not None
            if show:
                P = sp[0]
                d = np.zeros(3)
                d[ax] = 1.0
                if ax == 1:
                    d[1] = self._sgn
                pd.copy_from(pv.Arrow(start=P, direction=d, scale=self._gizmo_len(P), tip_length=0.3,
                                      tip_radius=0.12, shaft_radius=0.04), deep=True)
                pd.Modified()
            a.SetVisibility(show)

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

    def _pick_axis(self):
        """Šipka pod kurzorem (vzdálenost kurzoru od úsečky šipky na obrazovce)."""
        sp = self._sel_point()
        if sp is None:
            return None
        P = sp[0]
        ex, ey = self._event_pos()
        best, bd = None, 9.0
        for ax in range(3):
            d = np.zeros(3)
            d[ax] = self._sgn if ax == 1 else 1.0
            gl = self._gizmo_len(P)
            a2, _ = self._to_display(np.array([P + d * gl * 0.15, P + d * gl]))
            p0, p1 = a2
            v = p1 - p0
            t = np.clip(np.dot(np.array([ex, ey]) - p0, v) / max(np.dot(v, v), 1e-9), 0, 1)
            dist = np.linalg.norm(p0 + t * v - np.array([ex, ey]))
            if dist < bd:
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
            return
        if self.rotate_mode and self.ctrl is not None:
            ring = self._pick_ring()
            if ring is not None:
                self._start_rot_drag(ring)
                return
            if not self.edit_mode:
                obj.OnLeftButtonDown()
                return
        if not self.edit_mode or self.ctrl is None:
            obj.OnLeftButtonDown()
            return
        ax = self._pick_axis()
        if ax is not None:
            self._start_axis_drag(ax)
            return
        v = self._pick_vertex()
        if v is None:
            obj.OnLeftButtonDown()
            return
        self._start_drag(v)

    def _on_move(self, obj, ev):
        if self._drag is not None:
            if self._drag[0] == "axis":
                self._axis_drag_to()
            elif self._drag[0] == "rot":
                self._rot_drag_to(bool(obj.GetInteractor().GetShiftKey()))
            else:
                self._drag_to()
            return
        obj.OnMouseMove()
        if self.rotate_mode:
            ring = self._pick_ring()
            if ring != self._rot_hover:
                self._rot_hover = ring
                self._update_rot_gizmo()
                self.plotter.render()
        if self.pick is not None:
            tgt = self._pick_target()
            self.meshes["pick_hover"].copy_from(pv.PolyData(np.array([tgt["p"]])) if tgt else pv.PolyData(), deep=True)
            self.chan_actors["pick_hover"].GetProperty().SetColor(
                pv.Color(K["acc"] if (tgt and tgt.get("snap")) else K["amber"]).float_rgb)
            self.plotter.render()
            return
        if self.edit_mode:
            v = self._pick_vertex()
            self.meshes["hover"].copy_from(pv.PolyData(np.array([v])) if v is not None else pv.PolyData(), deep=True)
            self.plotter.render()

    def _on_release(self, obj, ev):
        if self._drag is not None:
            was_rot = self._drag[0] == "rot"
            self._drag = None
            if was_rot:
                self._update_rot_gizmo()
                self.plotter.render()
            return
        obj.OnLeftButtonUp()

    def _start_drag(self, v):
        from .geometry import fit_controls
        ctrl = self.ctrl
        d = ctrl.design()
        x, y, z = map(float, v)
        self._drag_n += 1
        key = "mesh%d" % self._drag_n
        n = len(d.st_u)
        i = int(np.argmin([abs(d.station_x(k) - x) for k in range(n)])) if n else -1
        if i < 0 or abs(d.station_x(i) - x) > 1.5:
            obj = fit_controls(d.profiles([x])[0])
            obj["u"] = round(float(np.clip(d.u_of(x), 0.0, 1.0)), 4)
            box = {}

            def add(data):
                st = data["stations"]
                st.append(obj)
                st.sort(key=lambda s: s["u"])
                box["i"] = st.index(obj)
            ctrl.edit("sections", add, key=key)
            i = box["i"]
            d = ctrl.design()
        xs = d.station_x(i)
        b, zb, zt = float(d.bhalf(xs)), float(d.zbot(xs)), float(d.ztop(xs))
        h = max(zt - zb, 1e-6)
        q = np.array([min(abs(y) / b, 1.0), (z - zb) / h])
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
                s = sorted(data["stations"], key=lambda s: s["u"])
                data["stations"] = s
                s[i]["pts"].insert(j, [round(float(q[0]), 4), round(float(q[1]), 4)])
                if j <= s[i]["iw"]:
                    s[i]["iw"] += 1
            ctrl.edit("sections", ins, key=key)
        self._sgn = 1.0 if y >= 0 else -1.0
        self._drag = ("free", i, j, xs, key, np.array([x, y, z]))
        if self.vs is not None:
            self.vs.set(station=i, sec_pt=j)

    def _drag_to(self):
        from .editor2d import set_section_point
        _, i, j, xs, key, v0 = self._drag
        o, dvec = self._ray()
        if abs(dvec[0]) > 0.2 * np.linalg.norm(dvec):
            P = o + (xs - o[0]) / dvec[0] * dvec
        else:
            nrm = dvec / np.linalg.norm(dvec)
            P = o + np.dot(v0 - o, nrm) / max(np.dot(dvec, nrm), 1e-9) * dvec
        d = self.ctrl.design()
        b, zb, zt = float(d.bhalf(xs)), float(d.zbot(xs)), float(d.ztop(xs))
        eta = min(abs(P[1]) / b, 1.0)
        zeta = (P[2] - zb) / max(zt - zb, 1e-6)
        self.ctrl.edit("sections", lambda data: set_section_point(data, i, j, eta, zeta), key=key)
        self.meshes["hover"].copy_from(pv.PolyData(np.array([[xs, self._sgn * eta * b, zb + zeta * (zt - zb)]])), deep=True)

    def _start_axis_drag(self, ax):
        P, i, j = self._sel_point()
        self._drag_n += 1
        d = np.zeros(3)
        d[ax] = 1.0
        a2, _ = self._to_display(np.array([P, P + d * 10.0]))
        sdir = (a2[1] - a2[0]) / 10.0           # pixely na 1 mm podél osy
        self._drag = ("axis", ax, i, j, P.copy(), np.array(self._event_pos(), float), sdir, "axis%d" % self._drag_n)

    def _axis_drag_to(self):
        from .editor2d import set_section_point, set_station_u
        _, ax, i, j, P0, m0, sdir, key = self._drag
        m = np.array(self._event_pos(), float)
        nn = float(np.dot(sdir, sdir))
        if nn < 1e-6:
            return
        delta = float(np.dot(m - m0, sdir) / nn)
        P = P0.copy()
        P[ax] += delta
        d = self.ctrl.design()
        if ax == 0:
            u = float(np.clip(d.u_of(P[0]), 0.0, 1.0))
            box = {}
            self.ctrl.edit("sections", lambda data: box.__setitem__("i", set_station_u(data, i, u)), key=key)
            ni = box.get("i", i)
            if ni != i:
                self._drag = ("axis", ax, ni, j, P0, m0, sdir, key)
                self.vs.set(station=ni)
            return
        xs = d.station_x(i)
        b, zb, zt = float(d.bhalf(xs)), float(d.zbot(xs)), float(d.ztop(xs))
        eta = min(abs(P[1]) / b, 1.0)
        zeta = (P[2] - zb) / max(zt - zb, 1e-6)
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
