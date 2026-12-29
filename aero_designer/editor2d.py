"""2D editor: boční obrys (Bok), půdorys a volné průřezy (Čelo) kolem promítnuté platformy.

Interiér a heatbox jdou v pohledech přesouvat tažením.
"""
import math

import numpy as np
from PySide6.QtCore import QLineF, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QMenu, QWidget

from .channels import sec_full
from .geometry import (ETA_MAX, LINE_DU, N_LOW, ZETA_MAX, Design, add_line_point, insert_point, is_end, line_col,
                       line_free, move_line_point, remove_line_point, remove_point, section_corners, section_flags,
                       store_flags)
from .model import CENTERED
from .theme import K, MONO, qcolor

PART_ORDER = [("podvozek", K["wood"], 0.85), ("drzaky", K["holder"], 0.9), ("ostatni", K["holder"], 0.9),
              ("kola", K["wheel"], 0.9), ("interier", K["inter"], 0.32), ("heatbox", K["heat"], 0.55)]
MOVABLE = ("heatbox", "interier")
PPM = 4.0  # rozlišení rastru platformy [px/mm]
HIT = 9
GHOST = "#6E7C71"
TAIL_ANGLES = (10, 20, 30, 15, 5)     # čáry úhlů u zádě [°]; kde se popisky nevejdou vedle sebe, zůstanou dřívější
TAIL_EDGE = 30.0                      # kratší šikmý kus u konce je jen hrana zádě a čáry nedostane [mm]
NEAR_SECTION = 6.0                    # bod bočního obrysu do této vzdálenosti patří v Čele k průřezu [mm]


class ViewState(QObject):
    """Stav rozhraní sdílený widgety (co je vybrané, co je vidět)."""
    changed = Signal()
    layersChanged = Signal()

    def __init__(self):
        super().__init__()
        self.stage = "side"
        self.side_sel = None      # ("top"|"bottom", index)
        self.plan_sel = None      # index
        self.station = 4          # index průřezu (Design.stations, 0 = příď, poslední = záď)
        self.sec_pt = None        # index řídicího bodu vybraného průřezu
        self.line = None          # vybraná podélná čára (Design.lines)
        self.line_pt = None       # její vybraný bod
        self.ghost = True
        self.car_opacity = 1.0    # průhlednost auta ve 2D pohledech (kvůli podkladu)
        self.marks = []           # [(body (n,3), "fail"|"warn")] – porušení pravidel
        self.ch = 0               # vybraný kanál
        self.ch_item = None       # ("a",) | ("b",) | ("p", i) – vybraný bod trasy kanálu
        self.ch_sec = 0           # průřez kanálu (index v pořadí po délce, vč. automatických)
        self.ch_pt = None         # řídicí bod vybraného průřezu kanálu
        self.vg = 0               # vybraná řada vířičů
        self.layers = {k: True for k in ("body", "side", "plan", "sections", "channels", "podvozek", "kola",
                                          "interier", "heatbox", "drzaky", "ostatni", "limits")}

    def set(self, **kw):
        """Vybraný je vždycky jen jeden bod: průřezu, podélné čáry, nebo obrysu. Výběr průřezu zruší čáru i obrys."""
        picked = [k for k in ("line", "side_sel", "plan_sel", "sec_pt") if kw.get(k) is not None]
        if picked or "station" in kw:
            for k in ("line", "side_sel", "plan_sel", "sec_pt"):
                if k not in picked and (picked or k in ("line", "side_sel")):
                    kw.setdefault(k, None)
        if "line" in kw:
            kw.setdefault("line_pt", None)
        for k, v in kw.items():
            setattr(self, k, v)
        self.changed.emit()

    def set_layer(self, layer, on):
        self.layers[layer] = on
        self.layersChanged.emit()


def fmt(v):
    return ("%.1f" % v).replace(".", ",")


def _raster(tris2d, color, a0, a1, b0, b1):
    """Rastrování průmětu trojúhelníků (matplotlib Agg) do QImage."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import PolyCollection
    from matplotlib.figure import Figure
    w, h = max(int((a1 - a0) * PPM), 2), max(int((b1 - b0) * PPM), 2)
    fig = Figure(figsize=(w / 100.0, h / 100.0), dpi=100)
    fig.patch.set_alpha(0)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(a0, a1)
    ax.set_ylim(b0, b1)
    ax.axis("off")
    ax.patch.set_alpha(0)
    ax.add_collection(PolyCollection(tris2d, facecolors=color, edgecolors=color, linewidths=0.3, antialiaseds=True))
    canvas.draw()
    buf = np.asarray(canvas.buffer_rgba())
    hh, ww = buf.shape[:2]
    return QImage(buf.tobytes(), ww, hh, 4 * ww, QImage.Format_RGBA8888).copy()


class Editor2D(QWidget):
    cursorMoved = Signal(str)
    message = Signal(str)
    partContext = Signal(str, object)      # pravé tlačítko na dílu (kategorie, globální poloha)

    AXES = {"side": ("x", "z"), "plan": ("x", "y"), "front": ("y", "z")}

    def __init__(self, ctrl, vs, parent=None):
        super().__init__(parent)
        self.ctrl, self.vs = ctrl, vs
        self.mode = "side"
        self.tf, self.auto = {}, {}
        self.raster = {}            # (mode, kategorie) -> (QImage, a0, b1)
        self.drag = None
        self._grab = None           # odkud se táhne bod podélné čáry nebo obrysu (až od prvního pohybu)
        self._drag_n = 0
        self._press = None
        self._pan = None
        self.design = None
        self.prev = None
        self.bp_img = {}            # cesta -> QImage
        self.calib = None           # zarovnání podkladu: {"pts": [...]}
        self._bp_drag = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(300, 200)
        ctrl.designChanged.connect(self.refresh)
        ctrl.platformChanged.connect(self._platform_changed)
        vs.changed.connect(self.update)
        vs.layersChanged.connect(self.update)
        ctrl.blueprintsChanged.connect(self.update)

    # ------------------------------------------------------------ data
    def refresh(self):
        if self.ctrl.platform is None:
            return
        self.design = self.ctrl.design()
        self.prev = self.ctrl.previous_design()
        n = len(self.design.st_u)
        if n and self.vs.station >= n:
            self.vs.station = n - 1
        self.update()

    def _platform_changed(self):
        self.raster.clear()
        self.tf.clear()
        self.auto.clear()
        self.refresh()

    def set_mode(self, mode):
        self.mode = mode
        self.drag = None
        self.update()

    # ------------------------------------------------------------ transformace
    def _world_box(self):
        p = self.ctrl.platform
        xl, xr = p.x_lim
        top = p.top_of_payload() + 50
        if self.design is not None:
            top = max(top, float(self.design.top[:, 1].max()) + 30)
        w = p.half_width
        if self.mode == "side":
            return xl - 50, xr + 50, p.z_ground - 15, top
        if self.mode == "plan":
            return xl - 50, xr + 50, -w - 45, w + 45
        return -w - 60, w + 60, p.z_ground - 15, top

    def fit(self):
        if self.ctrl.platform is None or self.width() < 10:
            return
        a0, a1, b0, b1 = self._world_box()
        W, H = self.width(), self.height()
        s = min(W / (a1 - a0), H / (b1 - b0)) * 0.9
        self.tf[self.mode] = (s, W / 2 - s * (a0 + a1) / 2, H / 2 + s * (b0 + b1) / 2)
        self.auto[self.mode] = True
        self.update()

    def _t(self):
        if self.mode not in self.tf:
            self.fit()
        return self.tf.get(self.mode, (1.0, 0.0, 0.0))

    def S(self, a, b):
        s, ox, oy = self._t()
        return QPointF(ox + s * a, oy - s * b)

    def W(self, pt):
        s, ox, oy = self._t()
        return (pt.x() - ox) / s, (oy - pt.y()) / s

    def resizeEvent(self, e):
        dx = (e.size().width() - e.oldSize().width()) / 2
        dy = (e.size().height() - e.oldSize().height()) / 2
        for mode, (s, ox, oy) in list(self.tf.items()):          # i pohledy, které zrovna nejsou vidět
            if self.auto.get(mode, True) and (mode != self.mode or self.drag is None):
                self.tf.pop(mode)
            elif e.oldSize().width() > 0:
                self.tf[mode] = (s, ox + dx, oy + dy)
        super().resizeEvent(e)

    # ------------------------------------------------------------ platforma
    def _proj(self, pts):
        if self.mode == "side":
            return pts[..., 0], pts[..., 2]
        if self.mode == "plan":
            return pts[..., 0], pts[..., 1]
        return pts[..., 1], pts[..., 2]

    def _offset2d(self, cat):
        if cat not in MOVABLE or self.design is None:
            return 0.0, 0.0
        o = self.design.layout.get(cat, np.zeros(3))
        a, b = self._proj(np.asarray(o, float))
        return float(a), float(b)

    def _cat_raster(self, cat, col):
        pose = self.design.part_pose(cat) if (cat in MOVABLE and self.design is not None) else None
        rot = tuple(round(v, 3) for v in pose.rot) if (pose is not None and pose.rotated) else None
        key = (self.mode, cat, rot)                     # otočený díl má vlastní průmět (posun se přičte až při kreslení)
        if key not in self.raster:
            if len(self.raster) > 40:
                self.raster.clear()
            parts = [p for p in self.ctrl.platform.parts if p.category == cat]
            tris = []
            for p in parts:
                pts = pose.apply(p.points) - pose.off if rot is not None else p.points
                a, b = self._proj(pts)
                t = np.stack([np.column_stack([a[p.tris[:, k]], b[p.tris[:, k]]]) for k in range(3)], axis=1)
                ar = np.abs((t[:, 1, 0] - t[:, 0, 0]) * (t[:, 2, 1] - t[:, 0, 1]) - (t[:, 2, 0] - t[:, 0, 0]) * (t[:, 1, 1] - t[:, 0, 1]))
                tris.append(t[ar > 1e-3])
            if not tris:
                self.raster[key] = None
                return None
            T = np.concatenate(tris)
            a0, a1 = T[:, :, 0].min() - 1, T[:, :, 0].max() + 1
            b0, b1 = T[:, :, 1].min() - 1, T[:, :, 1].max() + 1
            self.raster[key] = (_raster(T, col, a0, a1, b0, b1), a0, b1, a1, b0)
        return self.raster[key]

    def _part_box(self, cat):
        """Obdélník průmětu dílu (se započteným posunem) ve světových souřadnicích."""
        r = self._cat_raster(cat, dict((c, col) for c, col, _ in PART_ORDER)[cat])
        if r is None:
            return None
        _, a0, b1, a1, b0 = r
        da, db = self._offset2d(cat)
        return a0 + da, a1 + da, b0 + db, b1 + db

    # ------------------------------------------------------------ kreslení
    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(K["vp"]))
        if self.ctrl.platform is None or self.design is None:
            p.end()
            return
        p.setRenderHint(QPainter.Antialiasing, True)
        self._grid(p)
        self._paint_blueprint(p)
        s = self._t()[0]
        cats = {pp.category for pp in self.ctrl.platform.parts}
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        for cat, col, alpha in PART_ORDER:
            if cat not in cats or not self.vs.layers.get(cat, True):
                continue
            r = self._cat_raster(cat, col)
            if r is None:
                continue
            img, a0, b1, _, _ = r
            da, db = self._offset2d(cat)
            tl = self.S(a0 + da, b1 + db)
            p.setOpacity(alpha * self.vs.car_opacity)
            p.drawImage(QRectF(tl.x(), tl.y(), img.width() / PPM * s, img.height() / PPM * s), img)
        p.restore()
        if self.drag and self.drag[0][0] == "part":
            box = self._part_box(self.drag[0][1])
            if box:
                p.setPen(self._dash(K["heat"] if self.drag[0][1] == "heatbox" else K["inter"], 1.2, 0.9))
                p.setBrush(Qt.NoBrush)
                p.drawRect(QRectF(self.S(box[0], box[3]), self.S(box[1], box[2])))
        self._limits(p)
        self._paint_local_slice(p)
        p.save()
        p.setOpacity(max(self.vs.car_opacity, 0.25))
        if self.mode == "side":
            self._paint_side(p)
        elif self.mode == "plan":
            self._paint_plan(p)
        elif self._chan():
            self._paint_front_body(p)
        else:
            self._paint_front(p)
        self._paint_lines(p)
        p.restore()
        if self.vs.layers.get("channels", True):
            if self.mode in ("side", "plan"):
                self._paint_channels(p)
            elif self._chan():
                self._paint_channel_front(p)
        if self.mode in ("side", "plan") and self.vs.layers.get("body", True):
            self._paint_experiments(p)
        self._paint_marks(p)
        if self.calib is not None:
            self._paint_calib(p)
        p.end()

    # ------------------------------------------------------------ místní řez díly (kanály)
    SLICE_CATS = (("interier", "#F0D9A0", "interiér"), ("heatbox", K["heat"], "heatbox"),
                  ("drzaky", "#B9C4BA", "držáky"), ("ostatni", "#B9C4BA", "ostatní"))
    SLICE_AXIS = {"plan": (2, "z"), "side": (1, "y"), "front": (0, "x")}

    def _slice_band(self):
        """Pás hloubky pro místní půdorys: rozsah průřezu kanálu (podél osy pohledu) ve vybraném bodě trasy,
        jinak ve vybraném průřezu. -> (lo, hi) nebo None."""
        ci, ch = self._sel_channel()
        if ch is None:
            return None
        axis = self.SLICE_AXIS[self.mode][0]
        it = self.vs.ch_item
        path = ch.data.get("path", [])
        if it and it[0] == "p" and 0 <= it[1] < len(path):
            P = np.asarray(path[it[1]], float)
            k = int(np.argmin(np.linalg.norm(ch.C - P, axis=1)))
        else:
            t = ch.secs[self._ch_sec_index(self.vs, ch)][0]
            k = int(np.argmin(np.abs(ch.t - t)))
        ring = ch.rings[k]
        lo, hi = float(ring[:, axis].min()), float(ring[:, axis].max())
        if hi - lo < 1.0:
            c = (lo + hi) / 2
            lo, hi = c - 0.5, c + 0.5
        return lo, hi

    def _slab_layer(self, cat, axis, lo, hi, col):
        """Část dílu v pásu lo..hi (podél osy pohledu): rastr průmětu (výplň) a úsečky řezů na hranách pásu
        (obrys). -> (QImage, a0, b1, a1, b0, úsečky (n, 2, 2)) nebo None. Výsledek se pamatuje."""
        pose = self.design.part_pose(cat) if cat in MOVABLE else None
        key = (self.mode, cat, round(lo, 0), round(hi, 0),
               None if pose is None else (tuple(np.round(pose.off, 1)), tuple(pose.rot)))
        cache = self.__dict__.setdefault("_slabs", {})
        if key in cache:
            self._slab_last[cat] = cache[key]
            return cache[key]
        if self.drag is not None and cat in self._slab_last:
            return self._slab_last[cat]        # během tažení nepřepočítávat – plynulost; po puštění se dopočítá
        if len(cache) > 60:
            cache.clear()
        out = None
        try:
            from .rules import _surface
            if self.ctrl.platform.parts_of(cat):
                S = _surface(self.ctrl.platform, cat)
                if pose is not None:
                    S = pose.poly(S)
                lo_, hi_ = round(lo, 0) - 0.5, round(hi, 0) + 0.5
                bb = list(S.bounds)
                bb[2 * axis], bb[2 * axis + 1] = lo_, hi_
                slab = S.clip_box(bb, invert=False).extract_surface(algorithm="dataset_surface").triangulate()
                if slab.n_cells:
                    P = np.asarray(slab.points)
                    T = slab.faces.reshape(-1, 4)[:, 1:]
                    a, b = self._proj(P)
                    tri = np.stack([np.column_stack([a[T[:, k]], b[T[:, k]]]) for k in range(3)], axis=1)
                    a0, a1 = tri[:, :, 0].min() - 1, tri[:, :, 0].max() + 1
                    b0, b1 = tri[:, :, 1].min() - 1, tri[:, :, 1].max() + 1
                    img = _raster(tri, col, a0, a1, b0, b1)
                    segs = []
                    for d in (lo_, hi_):
                        origin = np.zeros(3)
                        origin[axis] = d
                        sl = S.slice(normal=np.eye(3)[axis], origin=origin)
                        if sl.n_cells:
                            Ls = np.asarray(sl.lines).reshape(-1, 3)[:, 1:]
                            sa, sb = self._proj(np.asarray(sl.points))
                            segs.append(np.stack([np.column_stack([sa[Ls[:, 0]], sb[Ls[:, 0]]]),
                                                  np.column_stack([sa[Ls[:, 1]], sb[Ls[:, 1]]])], axis=1))
                    segs = np.concatenate(segs) if segs else np.zeros((0, 2, 2))
                    out = (img, a0, b1, a1, b0, segs)
        except Exception:  # noqa: BLE001 – místní půdorys je jen pomůcka, nesmí shodit kreslení
            out = None
        cache[key] = out
        self._slab_last[cat] = out
        return out

    def _paint_local_slice(self, p):
        """Kanály: místní půdorys interiéru a dalších dílů – jen jejich část v rozsahu průřezu kanálu
        (Půdorys: z, Bok: y, Čelo: x) ve vybraném místě. Hranice, kolem které se kanál ohýbá."""
        if not self._chan() or self.mode not in self.SLICE_AXIS or not self.vs.layers.get("channels", True):
            return
        band = self._slice_band()
        if band is None:
            return
        if not hasattr(self, "_slab_last"):
            self._slab_last = {}
        axis, axname = self.SLICE_AXIS[self.mode]
        s = self._t()[0]
        labels = []
        for cat, col, name in self.SLICE_CATS:
            if not self.vs.layers.get(cat, True):
                continue
            lay = self._slab_layer(cat, axis, band[0], band[1], col)
            if lay is None:
                continue
            img, a0, b1, a1, b0, segs = lay
            tl = self.S(a0, b1)
            p.save()
            p.setOpacity(0.3)
            p.drawImage(QRectF(tl.x(), tl.y(), img.width() / PPM * s, img.height() / PPM * s), img)
            p.restore()
            if len(segs):
                pen = QPen(QColor(col), 1.6)
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                p.drawLines([QLineF(self.S(float(q[0, 0]), float(q[0, 1])), self.S(float(q[1, 0]), float(q[1, 1])))
                             for q in segs])
            labels.append((self.S((a0 + a1) / 2, b1), name, col))
        for i, (q, name, col) in enumerate(labels):
            self._label(p, q + QPointF(4, -4 - 12 * i),
                        "%s · %s %s až %s mm (rozsah kanálu)" % (name, axname, fmt(band[0]), fmt(band[1])), col, 0.9)

    def _paint_marks(self, p):
        if not self.vs.marks:
            return
        for pts, st in self.vs.marks:
            if not len(pts):
                continue
            a, b = self._proj(np.asarray(pts, float))
            col = QColor(K["red"] if st == "fail" else K["amber"])
            p.setPen(QPen(col, 1.2))
            fill = QColor(col)
            fill.setAlphaF(0.35)
            p.setBrush(fill)
            seen = set()
            for x, y in zip(a, b):
                q = self.S(float(x), float(y))
                key = (int(q.x()) // 3, int(q.y()) // 3)
                if key in seen:
                    continue
                seen.add(key)
                p.drawEllipse(q, 3.2, 3.2)

    # ------------------------------------------------------------ podklad (blueprint)
    def blueprint(self, mode=None):
        return self.ctrl.blueprints.get(mode or self.mode)

    def _image(self, bp):
        path = bp["path"]
        img = self.bp_img.get(path)
        if img is None:
            img = QImage(path)
            self.bp_img[path] = img
        return img

    def _bp_rect(self, bp, img):
        s = self._t()[0]
        tl = self.S(bp["a0"], bp["b1"])
        return QRectF(tl.x(), tl.y(), img.width() * bp["mmpp"] * s, img.height() * bp["mmpp"] * s)

    def _paint_blueprint(self, p):
        bp = self.blueprint()
        if not bp:
            return
        img = self._image(bp)
        if img.isNull():
            return
        r = self._bp_rect(bp, img)
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setOpacity(bp.get("opacity", 0.6))
        if bp.get("flip"):
            p.translate(r.center().x(), 0)
            p.scale(-1, 1)
            p.translate(-r.center().x(), 0)
        p.drawImage(r, img)
        p.restore()

    def _px_of(self, bp, img, a, b):
        """Světový bod -> pixel neotočeného obrázku."""
        px = (a - bp["a0"]) / bp["mmpp"]
        py = (bp["b1"] - b) / bp["mmpp"]
        if bp.get("flip"):
            px = img.width() - px
        return px, py

    def load_blueprint(self, path):
        img = QImage(path)
        if img.isNull():
            self.message.emit("Obrázek se nepodařilo načíst.")
            return False
        self.bp_img[path] = img
        a0, a1, b0, b1 = self._world_box()
        mmpp = (a1 - a0) / img.width()
        self.ctrl.blueprints[self.mode] = {"path": path, "a0": a0, "b1": (b0 + b1) / 2 + img.height() * mmpp / 2,
                                           "mmpp": mmpp, "opacity": 0.6, "flip": False}
        self.ctrl.blueprints_changed()
        self.update()
        return True

    def start_calibration(self):
        if not self.blueprint():
            return
        self.calib = {"pts": []}
        self.message.emit(self._calib_hint())
        self.setCursor(Qt.CrossCursor)
        self.update()

    CALIB_TEXT = {
        "side": ("přední okraj auta", "zadní okraj auta", "zem (spodek kola)"),
        "plan": ("přední okraj auta", "zadní okraj auta", "osu auta"),
        "front": ("levý okraj karoserie", "pravý okraj karoserie", "zem (spodek kola)"),
    }

    def _calib_hint(self):
        k = len(self.calib["pts"])
        return "Zarovnání podkladu %d/3: klikněte na obrázku na %s. (Esc = zrušit)" % (k + 1, self.CALIB_TEXT[self.mode][k])

    def _calib_click(self, pos):
        bp = self.blueprint()
        img = self._image(bp)
        a, b = self.W(pos)
        self.calib["pts"].append(self._px_of(bp, img, a, b))
        if len(self.calib["pts"]) < 3:
            self.message.emit(self._calib_hint())
            self.update()
            return
        (x1, _), (x2, _), (_, y3) = self.calib["pts"]
        self.calib = None
        plat, d = self.ctrl.platform, self.design
        if self.mode in ("side", "plan"):
            A1, A2 = d.xf, d.xr
        else:
            A1, A2 = -plat.half_width, plat.half_width
        B3 = plat.z_ground if self.mode in ("side", "front") else 0.0
        flip = x2 < x1
        if flip:
            x1, x2 = img.width() - x1, img.width() - x2
        if abs(x2 - x1) < 2:
            self.message.emit("Body jsou příliš blízko, zarovnání zrušeno.")
            return
        mmpp = (A2 - A1) / (x2 - x1)
        bp.update({"mmpp": mmpp, "flip": flip, "a0": A1 - x1 * mmpp, "b1": B3 + y3 * mmpp})
        self.ctrl.blueprints_changed()
        self.message.emit("Podklad zarovnán.")
        self.update()

    def _paint_calib(self, p):
        bp = self.blueprint()
        if not bp:
            return
        img = self._image(bp)
        p.setPen(QPen(QColor(K["amber"]), 1.5))
        for px, py in self.calib["pts"]:
            if bp.get("flip"):
                px = img.width() - px
            c = self.S(bp["a0"] + px * bp["mmpp"], bp["b1"] - py * bp["mmpp"])
            p.drawLine(c + QPointF(-8, 0), c + QPointF(8, 0))
            p.drawLine(c + QPointF(0, -8), c + QPointF(0, 8))

    def _grid(self, p):
        s = self._t()[0]
        a0, b1 = self.W(QPointF(0, 0))
        a1, b0 = self.W(QPointF(self.width(), self.height()))
        step = 10 if s * 10 >= 7 else 50
        for major in (False, True):
            st = 50 if major else step
            if not major and step == 50:
                continue
            p.setPen(QPen(QColor(K["grid2"] if major else K["grid"]), 1))
            for a in np.arange(math.floor(a0 / st) * st, a1 + st, st):
                if not major and a % 50 == 0:
                    continue
                x = self.S(a, 0).x()
                p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            for b in np.arange(math.floor(b0 / st) * st, b1 + st, st):
                if not major and b % 50 == 0:
                    continue
                y = self.S(0, b).y()
                p.drawLine(QPointF(0, y), QPointF(self.width(), y))
        p.setPen(QColor(K["dim"]))
        f = p.font()
        f.setFamily(MONO.split(",")[0])
        f.setPointSizeF(8)
        p.setFont(f)
        lab = 100 if s * 100 > 40 else 200
        for a in np.arange(math.floor(a0 / lab) * lab, a1 + lab, lab):
            p.drawText(QPointF(self.S(a, 0).x() + 3, self.height() - 8), "%d" % a)

    def _dash(self, col, w=1.0, alpha=1.0, pattern=(4, 4)):
        pen = QPen(qcolor(col, alpha), w)
        pen.setDashPattern(list(pattern))
        return pen

    def _limits(self, p):
        plat = self.ctrl.platform
        if not self.vs.layers.get("limits", True):
            return
        H, Wd = self.height(), self.width()
        p.setPen(self._dash(K["red"], 1, 0.6))
        if self.mode in ("side", "plan"):
            for x in plat.x_lim:
                sx = self.S(x, 0).x()
                p.drawLine(QPointF(sx, 0), QPointF(sx, H))
        if self.mode in ("side", "front"):
            p.setPen(self._dash(K["red"], 1, 0.45, (2, 4)))
            sy = self.S(0, plat.z_bottom).y()
            p.drawLine(QPointF(0, sy), QPointF(Wd, sy))
        if self.mode in ("plan", "front"):
            p.setPen(self._dash(K["red"], 1, 0.6))
            for y in (-plat.half_width, plat.half_width):
                if self.mode == "plan":
                    sy = self.S(0, y).y()
                    p.drawLine(QPointF(0, sy), QPointF(Wd, sy))
                else:
                    sx = self.S(y, 0).x()
                    p.drawLine(QPointF(sx, 0), QPointF(sx, H))
        if self.mode == "side" and self.vs.layers.get("kola", True):
            s = self._t()[0]
            p.setPen(self._dash(K["red"], 1, 0.5, (2, 3)))
            p.setBrush(Qt.NoBrush)
            for w in plat.wheels:
                r = (w.r + 2.0) * s
                p.drawEllipse(self.S(w.cx, w.cz), r, r)

    def _poly(self, pts):
        A = np.asarray(pts if isinstance(pts, (np.ndarray, list, tuple)) else list(pts), float).reshape(-1, 2)
        if not len(A):
            return QPolygonF()
        s, ox, oy = self._t()
        X, Y = (ox + s * A[:, 0]).tolist(), (oy - s * A[:, 1]).tolist()
        return QPolygonF([QPointF(x, y) for x, y in zip(X, Y)])

    def _point(self, p, pt, col, selected, small=False, square=False, filled=False):
        """Řídicí bod; square = ostrá hrana (čtvereček místo kolečka), filled = bod podélné čáry s vlastní polohou"""
        r = 6.5 if selected else (3.5 if small else 4.5)
        p.setPen(QPen(QColor(K["text"]), 2) if selected else QPen(QColor(col), 1.8))
        p.setBrush(QColor(col if selected or filled else K["vp"]))
        if square:
            r *= 0.9
            p.drawRect(QRectF(pt.x() - r, pt.y() - r, 2 * r, 2 * r))
        else:
            p.drawEllipse(pt, r, r)

    def _station_lines(self, p, ends):
        """Čáry průřezů v Boku a Půdorysu; ends(x) = krajní body čáry průřezu s polohou x."""
        if not self.vs.layers.get("sections", True) or self._chan():
            return
        d = self.design
        for i in range(len(d.st_u)):
            sel = i == self.vs.station and self.vs.stage == "sections"
            p.setPen(self._dash(K["amber"] if sel else K["secc"], 1.4 if sel else 1, 0.9 if sel else 0.25, (3, 3)))
            a, b = ends(d.station_x(i))
            p.drawLine(self.S(*a), self.S(*b))

    def _paint_angles(self, p, which):
        """Tenké čáry pod různými úhly u zádě, aby šel sklon obrysu odhadnout od oka. Každá vychází z místa, od kterého
        se obrys zužuje strměji než ona."""
        if self.vs.stage not in ("side", "plan", "sections"):
            return
        d, down = self.design, -1.0 if which == "bottom" else 1.0
        right = min(self.S(max(d.xr, self.ctrl.platform.x_lim[1]), 0).x() + 8, self.width() - 32)
        used = []
        for a, x, z in d.tail_angles(which, TAIL_ANGLES, TAIL_EDGE):
            c = self.S(x, z)
            e = QPointF(right, c.y() + down * (right - c.x()) * math.tan(math.radians(a)))
            if right - c.x() < 30 or any(abs(e.y() - y) < 11 for y in used):
                continue
            used.append(e.y())
            p.setPen(QPen(qcolor(K["muted"], 0.65), 1))
            p.drawLine(c, e)
            self._label(p, e + QPointF(-4, 12), "%d°" % a, K["muted"])

    def _paint_side(self, p):
        d = self.design
        xs, zt, zb = d.side_samples(260)
        top, bot = list(zip(xs, zt)), list(zip(xs, zb))
        sx, smax = d.silhouette_top(200)
        if self.vs.layers.get("body", True):
            path = QPainterPath()
            path.addPolygon(self._poly(list(zip(sx, np.maximum(smax, d.ztop(sx)))) + bot[::-1]))
            path.closeSubpath()
            s_ = self._t()[0]
            for xs_t, z_t, z_o, (cx, cz, rin, rout, yt) in d.arch_track():
                # podběh tvaruje jen bok vně stopy kola (|y| > y_cíl): oblouk se kreslí jen pod výškou boku v místě
                # kola – obrys v ose bývá výš, průřez je u kraje nižší
                floor = cz - rout - 30
                zt_ = np.where(np.isfinite(z_t), z_t, floor)
                band = QPainterPath()
                band.addPolygon(self._poly([(xs_t[0], floor)] + list(zip(xs_t, zt_)) + [(xs_t[-1], floor)]))
                band.closeSubpath()
                c = QPainterPath()
                c.addEllipse(self.S(cx, cz), rin * s_, rin * s_)
                p.save()
                p.setClipPath(path.intersected(band))
                p.setPen(QPen(qcolor(K["acc"], 0.35), 1, Qt.DashLine))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(self.S(cx, cz), rout * s_, rout * s_)
                p.setPen(QPen(QColor(K["acc"]), 1.6))
                p.drawEllipse(self.S(cx, cz), rin * s_, rin * s_)
                p.restore()
                path = path.subtracted(c)
                ok = np.isfinite(z_t)
                if ok.sum() > 1:
                    p.setPen(self._dash(K["acc"], 1.1, 0.55, (3, 3)))
                    p.setBrush(Qt.NoBrush)
                    p.drawPolyline(self._poly(np.column_stack([xs_t[ok], z_t[ok]])))
                mid = np.abs(xs_t - cx) < 0.35 * rin
                zc_ = np.where(np.isfinite(z_t[mid]), z_t[mid], floor).min() if mid.any() else floor
                zo_ = np.where(np.isfinite(z_o[mid]), z_o[mid], floor).min() if mid.any() else floor
                txt = None
                if zc_ < cz + rout:
                    txt = ("nad kolem bez materiálu (bok do z %s)" % fmt(zc_) if zc_ > floor
                           else "nad kolem bez materiálu")
                elif zo_ < cz + rout:                 # materiál jen u vnitřního boku pneumatiky
                    txt = "kolo shora odkryté – Lem blatníku (Podběhy kol)"
                if txt:
                    self._label(p, self.S(cx - rin - 6, cz - rout - 8), txt, K["amber"], 0.9)    # pod kolem
            p.fillPath(path, qcolor(K["acc"], 0.07 * self.vs.car_opacity))
            if np.any(smax > d.ztop(sx) + 0.5):
                p.setPen(QPen(qcolor(K["secc"], 0.45), 1.2))
                p.setBrush(Qt.NoBrush)
                p.drawPolyline(self._poly(list(zip(sx, smax))))
        if self.vs.ghost and self.prev is not None:
            gx, gt, gb = self.prev.side_samples(200)
            p.setPen(self._dash(GHOST, 1.3, 1, (5, 4)))
            p.setBrush(Qt.NoBrush)
            p.drawPolyline(self._poly(list(zip(gx, gt))))
            p.drawPolyline(self._poly(list(zip(gx, gb))))
        def ring_line(x):
            xt, zt_, xb, zb_ = (float(v) for v in d.ring_frame(x))
            return (xb, zb_), (xt, zt_)
        self._station_lines(p, ring_line)
        if not self.vs.layers.get("side", True):
            return
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(K["acc"]), 2.2))
        p.drawPolyline(self._poly(top))
        p.setPen(QPen(QColor(K["acc"]), 1.6))
        p.drawPolyline(self._poly(bot))
        p.drawLine(self.S(xs[0], zb[0]), self.S(xs[0], zt[0]))
        p.drawLine(self.S(xs[-1], zb[-1]), self.S(xs[-1], zt[-1]))
        if self._chan():
            return
        for curve in ("top", "bottom"):
            pts = d.top if curve == "top" else d.bottom
            for i, (x, z) in enumerate(pts):
                self._point(p, self.S(x, z), K["acc"], self.vs.side_sel == (curve, i))
        self._paint_angles(p, "top")
        self._paint_angles(p, "bottom")

    def _paint_plan(self, p):
        d = self.design
        xs = np.linspace(d.xf, d.xr, 260)
        b = d.bhalf(xs)
        up, lo = list(zip(xs, b)), list(zip(xs, -b))
        if self.vs.layers.get("body", True):
            path = QPainterPath()
            path.addPolygon(self._poly(up + lo[::-1]))
            path.closeSubpath()
            p.fillPath(path, qcolor(K["teal"], 0.07 * self.vs.car_opacity))
        if self.vs.ghost and self.prev is not None:
            gx = np.linspace(self.prev.xf, self.prev.xr, 200)
            gb = self.prev.bhalf(gx)
            p.setPen(self._dash(GHOST, 1.3, 1, (5, 4)))
            p.setBrush(Qt.NoBrush)
            p.drawPolyline(self._poly(list(zip(gx, gb))))
            p.drawPolyline(self._poly(list(zip(gx, -gb))))
        def ring_line(x):
            xt, _zt, xb, _zb = (float(v) for v in d.ring_frame(x))
            x = (xt + xb) / 2                         # natočený průřez u šikmého konce: uprostřed jeho výšky
            return (x, -float(d.bhalf(x))), (x, float(d.bhalf(x)))
        self._station_lines(p, ring_line)
        if not self.vs.layers.get("plan", True):
            return
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(K["teal"]), 2.2))
        p.drawPolyline(self._poly(up))
        p.setPen(QPen(qcolor(K["teal"], 0.6), 1.6))
        p.drawPolyline(self._poly(lo))
        p.drawLine(self.S(xs[0], -b[0]), self.S(xs[0], b[0]))
        p.drawLine(self.S(xs[-1], -b[-1]), self.S(xs[-1], b[-1]))
        if self._chan():
            return
        for i, (u, y) in enumerate(d.plan):
            x = float(d.x_of(u))
            self._point(p, self.S(x, y), K["teal"], self.vs.plan_sel == i)
            p.setPen(QPen(qcolor(K["teal"], 0.45), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(self.S(x, -y), 3, 3)
        self._paint_angles(p, "plan")

    def _sel_station(self):
        n = len(self.design.st_u)
        return min(self.vs.station, n - 1) if n else None

    def _paint_front(self, p):
        d = self.design
        i = self._sel_station()
        if i is None:
            return
        if self.vs.layers.get("sections", True):
            for k in range(len(d.st_u)):
                if k != i:
                    p.setPen(QPen(qcolor(K["secc"], 0.25), 1.1))
                    p.setBrush(Qt.NoBrush)
                    p.drawPolygon(self._poly(d.ring(d.station_half(k))))
        x = d.station_x(i)
        if self.vs.ghost and self.prev is not None and len(self.prev.st_u) > i:
            p.setPen(self._dash(GHOST, 1.3, 1, (5, 4)))
            p.drawPolygon(self._poly(self.prev.ring(self.prev.station_half(i))))
        # obálka z obrysů: šířka z půdorysu, výška z bočního obrysu
        p.setPen(self._dash(K["dim"], 1, 0.6, (3, 3)))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(self._poly(d.ring(d.station_envelope(i))))
        act = d.ring(d.actual_half(x))
        ring = d.ring(d.station_half(i))
        if np.abs(act - ring).max() > 0.5:
            p.setPen(QPen(qcolor(K["secc"], 0.7), 1.2, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(self._poly(act))
        path = QPainterPath()
        path.addPolygon(self._poly(ring))
        path.closeSubpath()
        p.fillPath(path, qcolor(K["amber"], 0.08))
        p.setPen(QPen(QColor(K["amber"]), 2.2))
        p.drawPath(path)
        ctrl = d.station_controls(i)
        iw = d.stations[i]["iw"]
        corner = section_corners(d.stations[i])
        low = d.low_locked(i)             # spodek na hraně podvozku: body pod napojením na půdorys tvar nemění
        p.setPen(self._dash(K["amber"], 1, 0.35, (2, 3)))
        p.drawPolyline(self._poly(ctrl[iw:] if low else ctrl))
        for j, (yy, zz) in enumerate(ctrl):
            if low and 0 < j < iw:
                continue
            fixed = {0: "bottom", len(ctrl) - 1: "top"}.get(j)
            for sgn in (1, -1):
                c = self.S(sgn * yy, zz)
                if sgn == -1:
                    if fixed:
                        continue
                    p.setPen(QPen(qcolor(K["amber"], 0.4), 1.2))
                    p.setBrush(Qt.NoBrush)
                    p.drawEllipse(c, 3, 3)
                    continue
                if fixed:                             # výška bočního obrysu v místě průřezu
                    k = self._outline_at(fixed, i)[0]
                    sel = k is not None and self.vs.side_sel == (fixed, k)
                    r = 5.5 if sel else 4.5 if self._outline_moves(fixed, i) else 3.0
                    p.setPen(QPen(QColor(K["text"] if sel else K["vp"]), 1.8))
                    p.setBrush(QColor(K["acc"] if r > 3.0 else K["dim"]))
                    p.drawRect(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r))
                elif j == iw:
                    sel = self.vs.sec_pt == j
                    r = 7 if sel else 5.5
                    p.setPen(QPen(QColor(K["text"] if sel else K["vp"]), 1.8))
                    p.setBrush(QColor(K["teal"]))
                    if corner[j]:
                        p.drawRect(QRectF(c.x() - 0.85 * r, c.y() - 0.85 * r, 1.7 * r, 1.7 * r))
                    else:
                        p.drawPolygon(QPolygonF([c + QPointF(0, -r), c + QPointF(r, 0), c + QPointF(0, r),
                                                 c + QPointF(-r, 0)]))
                else:
                    self._point(p, c, K["amber"], self.vs.sec_pt == j, square=bool(corner[j]))

    # ------------------------------------------------------------ podélné čáry (krok Průřezy)
    def _line_shapes(self):
        """Podélné čáry v tomto pohledu: [(čára, bok ±1, její průmět nebo None, {bod: jeho průmět})]. V Čele je z čáry
        vidět jen místo, kde v rovině vybraného průřezu protíná karoserii (bod None = čára tam svůj bod nemá)."""
        d, out = self.design, []
        if self.vs.stage != "sections" or not d.lines or not self.vs.layers.get("sections", True):
            return out
        if self.mode == "front":
            i = self._sel_station()
            half, u = d.actual_half(d.station_x(i)), float(d.st_u[i])
            for n, q in enumerate(d.lines):
                j = next((j for j, pt in enumerate(q["knots"]) if abs(pt[0] - u) < LINE_DU / 2), None)
                out += [(n, sg, None, {j: half[line_col(q["q"])] * [sg, 1.0]}) for sg in (1.0, -1.0)]
            return out
        cols = [0, 2] if self.mode == "side" else [0, 1]
        for n, (C, P) in enumerate(d.line_curves()):
            for sg in (1.0,) if self.mode == "side" else (1.0, -1.0):
                f = np.array([1.0, sg, 1.0])
                out.append((n, sg, (C * f)[:, cols], dict(enumerate((P * f)[:, cols]))))
        return out

    def _paint_lines(self, p):
        for n, _sg, C, pts in self._line_shapes():
            sel, knots = n == self.vs.line, self.design.lines[n]["knots"]
            if C is not None:
                p.setPen(QPen(qcolor(K["guide"], 1.0 if sel else 0.75), 2.6 if sel else 1.5))
                p.setBrush(Qt.NoBrush)
                p.drawPolyline(self._poly(C))
            for j, q in pts.items():
                if j is None:                         # čára tu bod nemá, jen tudy prochází
                    p.setPen(Qt.NoPen)
                    p.setBrush(qcolor(K["guide"], 1.0 if sel else 0.75))
                    p.drawEllipse(self.S(*q), 2.5, 2.5)
                    continue
                self._point(p, self.S(*q), K["guide"], sel and j == self.vs.line_pt, small=not sel,
                            filled=len(knots[j]) > 1)

    def _hit_line(self, pos):
        """Podélná čára pod kurzorem mezi svými body: ("line", čára, None, místo po délce u, bok ±1) nebo None."""
        best, bd = None, 7.0
        m = np.array([pos.x(), pos.y()])
        for n, sg, C, _pts in self._line_shapes():
            if C is None:
                continue
            s, ox, oy = self._t()
            A = np.column_stack([ox + s * C[:, 0], oy - s * C[:, 1]])
            V = np.diff(A, axis=0)
            t = np.clip(((m - A[:-1]) * V).sum(1) / np.maximum((V * V).sum(1), 1e-9), 0.0, 1.0)
            dist = np.hypot(*(A[:-1] + t[:, None] * V - m).T)
            k = int(np.argmin(dist))
            if dist[k] < bd:
                Q = self.design.line_curves()[n][0]
                q = Q[k] + t[k] * (Q[k + 1] - Q[k])
                best, bd = ("line", n, None, float(self.design.u_of(self.design.ring_of(q[0], q[2]))), sg), dist[k]
        return best

    def _drag_line(self, hit, a, b, key, start):
        """Tažení bodu podélné čáry v rovině pohledu. Mezi body se čára jen vybírá, nový bod přidá dvojklik."""
        _, i, j, _u, sg = hit
        d = self.ctrl.design()
        if j is None or i >= len(d.lines):
            return
        da, db = a - start[0], b - start[1]
        if self._grab is None:
            if math.hypot(da, db) * self._t()[0] < 3:                                   # jen klik, ne tažení
                return
            self._grab = d.line_place(i, j)
        move = {"side": (da, 0.0, db), "plan": (da, sg * db, 0.0), "front": (0.0, sg * da, db)}[self.mode]
        put_line_point(self.ctrl, i, j, self._grab + move, key)

    def add_line_point(self, i, u):
        """Nový bod čáry i v místě u; tvar se nezmění."""
        box, spot = {}, self.ctrl.design().line_spot(i, u)
        self.ctrl.edit("sections", lambda data: box.update(j=add_line_point(data, i, u, spot)))
        self.vs.set(line=i, line_pt=box["j"])

    def add_line_at(self, col, u):
        """Nová podélná čára vedená co nejblíž vzorku průřezu col, vybraný má bod v místě u. Tvar nezmění, mezi
        vytaženými čarami jen o desetiny mm."""
        d = self.ctrl.design()
        col = line_free(d.lines, col)
        if col is None:
            self.message.emit("Další čára se mezi stávající nevejde.")
            return
        line = d.new_line(col, u)
        self.ctrl.edit("sections", lambda data: data.setdefault("lines", []).append(line))
        self.vs.set(line=len(d.lines), line_pt=int(np.argmin([abs(p[0] - u) for p in line["knots"]])))
        self.message.emit("Bod táhněte myší nebo za šipku osy, dvojklik na čáře přidá další. Delete bod smaže.")

    def delete_line(self, whole=False):
        """Smaže vybraný bod podélné čáry (krajní jen uvolní); když žádný vybraný není (nebo whole), celou čáru."""
        i, j, lines = self.vs.line, None if whole else self.vs.line_pt, self.ctrl.design().lines
        if i is None or i >= len(lines):
            return
        end = j is not None and not 0 < j < len(lines[i]["knots"]) - 1
        if end and len(lines[i]["knots"][j]) == 1:
            self.message.emit("Krajní bod čáry leží na konci auta, smazat ho nejde.")
            return
        self.ctrl.edit("sections", lambda data: remove_line_point(data, i, j))
        self.vs.set(line=None if j is None else i, line_pt=j if end else None)

    # ------------------------------------------------------------ boční obrys v Čele a z 3D pohledu
    def _outline_at(self, curve, i):
        """Bod horní ("top") nebo spodní křivky bočního obrysu, který patří k průřezu i, nebo None, když tam žádný není;
        a místo x, ve kterém průřez křivku protíná."""
        d = self.design
        xt, _zt, xb, _zb = (float(v) for v in d.ring_frame(d.station_x(i)))
        x, pts = (xt, d.top) if curve == "top" else (xb, d.bottom)
        end = is_end(d.stations[i])
        k = {-1: 0, 1: len(pts) - 1}.get(end, int(np.argmin(np.abs(pts[:, 0] - x))))
        return (k if end or abs(pts[k, 0] - x) <= NEAR_SECTION else None), x

    def _outline_moves(self, curve, i):
        """Jde výškou obrysu v průřezu i hýbat?"""
        return not glued_at(self.design, self.ctrl.platform, curve, self._outline_at(curve, i)[1])

    def _drag_outline(self, curve, i, b, key, start):
        """Tažení zeleného čtverečku v Čele: boční obrys projde v místě průřezu i výškou b. Když tam svůj bod nemá,
        dostane ho."""
        if self._grab is None:
            if abs(b - start[1]) * self._t()[0] < 3:                                    # jen klik, ne tažení
                return
            self._grab = start[1] - self._outline_z(self.design, curve, i)
            k, x = self._outline_at(curve, i)
            if k is None:
                self.add_side_point(curve, x, key=key)
        d, (k, _x) = self.design, self._outline_at(curve, i)
        if k is None:
            return
        want, x = b - self._grab, float((d.top if curve == "top" else d.bottom)[k, 0])
        z = [float((d.top if curve == "top" else d.bottom)[k, 1])]
        z.append(z[0] + want - self._outline_z(d, curve, i))
        side = {c: [list(p) for p in d.data["side"][c]] for c in ("top", "bottom")}
        side[curve][k][1] = z[1]                       # u zaoblené hrany nebo vedle bodu křivka jeho posun celý nepřevezme
        got = self._outline_z(Design(dict(d.data, side=dict(d.data["side"], **side))), curve, i) if z[1] != z[0] else want
        rate = (got - want) / (z[1] - z[0]) + 1.0 if z[1] != z[0] else 1.0
        put_side_point(self.ctrl, curve, k, x, z[0] + (z[1] - z[0]) / min(max(rate, 0.3), 1.5), key)
        if self.vs.side_sel != (curve, k):
            self.vs.set(side_sel=(curve, k))

    @staticmethod
    def _outline_z(d, curve, i):
        """Výška bočního obrysu v místě průřezu i."""
        return float(d.ring_frame(d.station_x(i))[1 if curve == "top" else 3])

    def add_side_point(self, curve, x, z=None, key=None):
        """Nový bod horní ("top") nebo spodní křivky bočního obrysu v místě x: na křivce, nebo ve výšce z. Vybere ho."""
        d = self.ctrl.design()
        pts = (d.top if curve == "top" else d.bottom)[:, 0]
        k = int(np.searchsorted(pts, x))
        if not 0 < k < len(pts):
            self.message.emit("Bod musí ležet mezi krajními body %s křivky." % ("horní" if curve == "top" else "spodní"))
            return
        if min(x - pts[k - 1], pts[k] - x) < 1:
            self.message.emit("Příliš blízko existujícímu bodu.")
            return
        z = float((d.ztop if curve == "top" else d.zbot)(x)) if z is None else z
        bd = side_bounds(self.ctrl.platform)

        def fn(data):
            data[curve].insert(k, [round(x, 1), round(z, 1)])
            move_side_point(data, curve, k, x, z, **bd)              # meze (podvozek, přilepený spodek)
        self.ctrl.edit("side", fn, key=key)
        self.vs.set(side_sel=(curve, k))

    def add_curve_point(self, kind, which, at):
        """Dvojklik ve 3D na podélnou čáru which v místě u = at, nebo na křivku bočního obrysu which v místě x = at."""
        if kind == "line":
            self.add_line_point(which, at)
        else:
            self.add_side_point(which, at)

    # ------------------------------------------------------------ kanály
    def _chan(self):
        return self.vs.stage == "channels"

    def _sel_channel(self):
        chs = self.design.channels if self.design is not None else []
        if not chs:
            return None, None
        i = min(max(self.vs.ch, 0), len(chs) - 1)
        return i, chs[i]

    @staticmethod
    def _ch_sec_index(vs, ch):
        return min(max(vs.ch_sec, 0), len(ch.secs) - 1)

    def _front_map(self, ch, t):
        """Střed průřezu a zobrazení (u, v) -> (y, z) v pohledu Čelo: matice 2×2 s ortonormálními sloupci.
        Průřez se kreslí ve skutečném tvaru a natočený jako trubka – rámec kanálu nemusí ležet podél os
        (NACA sání na šikmém boku má osu v podél normály povrchu). Zpětný převod je transpozice."""
        C, T, U, V = ch.frame_at(t)
        Uy, Vy = np.array([U[1], U[2]], float), np.array([V[1], V[2]], float)
        nu, nv = np.linalg.norm(Uy), np.linalg.norm(Vy)
        if nu >= 0.3 and nu >= 0.5 * nv:
            eu = Uy / nu
            ev = np.array([-eu[1], eu[0]])
            if np.dot(ev, Vy) < 0:
                ev = -ev
        elif nv >= 0.3:
            ev = Vy / nv
            eu = np.array([ev[1], -ev[0]])
            if np.dot(eu, Uy) < 0:
                eu = -eu
        else:                                   # osa míří skoro kolmo k pohledu z boku – jen znaménka
            eu = np.array([-1.0 if U[1] < -0.3 else 1.0, 0.0])
            ev = np.array([0.0, -1.0 if V[2] < -0.3 else 1.0])
        M = np.column_stack([eu, ev])
        ang = np.degrees(np.arctan2(eu[1], eu[0]))
        k = np.round(ang / 90.0)
        if abs(ang - 90.0 * k) < 2.0:           # skoro podél os – zarovnat přesně (bez šikmého „chvění“)
            M = np.round(M)
        return C, M

    @staticmethod
    def _fwd(C, M, u, v):
        """Bod průřezu (u, v) -> (y, z) v pohledu Čelo."""
        return C[1] + M[0, 0] * u + M[0, 1] * v, C[2] + M[1, 0] * u + M[1, 1] * v

    @staticmethod
    def _inv(C, M, a, b):
        """(y, z) v pohledu Čelo -> bod průřezu (u, v)."""
        q = M.T @ np.array([a - C[1], b - C[2]])
        return float(q[0]), float(q[1])

    def _chan_outline(self, ch, rings=None, C=None):
        """Obrys trubice v aktuálním průmětu (polygon), nebo None když osa míří do pohledu."""
        a, b = self._proj(ch.rings if rings is None else rings)
        ca, cb = self._proj(ch.C if C is None else C)
        da, db = np.gradient(ca), np.gradient(cb)
        n = np.hypot(da, db)
        if (n > 1e-6).sum() < 2:
            return None
        valid = n > 0.05 * np.median(n[n > 1e-6])
        idx = np.where(valid, np.arange(len(n)), -1)
        idx = np.maximum.accumulate(idx)
        idx[idx < 0] = int(np.argmax(valid))
        na, nb = -db[idx] / n[idx], da[idx] / n[idx]
        off = (a - ca[:, None]) * na[:, None] + (b - cb[:, None]) * nb[:, None]
        hi, lo = off.max(axis=1), off.min(axis=1)
        left = np.column_stack([ca + na * hi, cb + nb * hi])
        right = np.column_stack([ca + na * lo, cb + nb * lo])
        return np.vstack([left, right[::-1]])

    def _paint_experiments(self, p):
        """Vířiče a vzduchová clona (upravují se ve 3D v kroku Experimenty); kreslí se, až když jsou spočítané."""
        from .experiments import ready
        res = ready(self.design)
        if res is None:
            return
        rows, curtain, cowls = res
        p.setPen(QPen(qcolor(K["secc"], 0.8), 1.1))
        p.setBrush(qcolor(K["secc"], 0.12))
        axes = {"side": [0, 2], "plan": [0, 1]}.get(self.mode, [1, 2])
        for c in cowls:
            if c.problem is None:
                p.drawPolygon(self._poly(c.outline(self.design, axes)))
        edit = self.vs.stage == "experiments"
        for i, row in enumerate(rows):
            on = edit and i == self.vs.vg
            p.setPen(QPen(qcolor(K["amber"] if on else K["secc"], 1.0 if on else 0.75), 1.4))
            p.setBrush(qcolor(K["amber"] if on else K["secc"], 0.35))
            for v in row.vanes:
                a, b = v.O - v.u * v.len / 2, v.O + v.u * v.len / 2
                P = np.array([a, b, b + v.n * v.h, a + v.n * v.nose])
                p.drawPolygon(self._poly(zip(*self._proj(P))))
        if curtain.channel is not None:
            ch, (t0, t1) = curtain.channel, curtain.span
            m = (ch.t >= t0) & (ch.t <= t1)
            p.setPen(QPen(qcolor(K["chan"], 0.8), 1.1))
            p.setBrush(qcolor(K["chan"], 0.1))
            for rings, C in zip(ch.ring_sets(), ch.axis_sets()):
                out = self._chan_outline(ch, rings[m], C[m])
                if out is not None:
                    p.drawPolygon(self._poly(out))

    def _paint_channels(self, p):
        d = self.design
        chs = d.channels
        if not chs:
            return
        edit = self._chan()
        ci, _ = self._sel_channel()
        for k, ch in enumerate(chs):
            if ch is None:
                continue
            active = edit and k == ci
            alpha = 1.0 if active else (0.55 if edit else 0.45)
            if ch.mirror:
                mo = self._chan_outline(ch, ch.ring_sets()[1], ch.axis_sets()[1])
                if mo is not None:
                    mp = QPainterPath()
                    mp.addPolygon(self._poly(mo))
                    mp.closeSubpath()
                    p.fillPath(mp, qcolor(K["chan"], 0.06))
                    p.setPen(self._dash(K["chan"], 1.2, 0.55 * alpha, (4, 3)))
                    p.setBrush(Qt.NoBrush)
                    p.drawPath(mp)
            out = self._chan_outline(ch)
            path = QPainterPath()
            if out is not None:
                path.addPolygon(self._poly(out))
                path.closeSubpath()
            for ring in (ch.rings[0], ch.rings[-1]):
                ra, rb = self._proj(ring)
                path.addPolygon(self._poly(zip(ra, rb)))
                path.closeSubpath()
            p.fillPath(path, qcolor(K["chan"], 0.16 if active else 0.07))
            p.setPen(QPen(qcolor(K["chan"], alpha), 2.2 if active else 1.1))
            p.setBrush(Qt.NoBrush)
            if out is not None:
                p.drawPolygon(self._poly(out))
            for ring in (ch.rings[0], ch.rings[-1]):
                ra, rb = self._proj(ring)
                p.drawPolygon(self._poly(zip(ra, rb)))
            ca, cb = self._proj(ch.C)
            p.setPen(self._dash(K["chan"], 1, 0.6 * alpha, (5, 3)))
            p.drawPolyline(self._poly(zip(ca, cb)))
            self._paint_openings(p, ch, alpha)
            if not active:
                if edit:
                    a0, b0 = self._proj(ch.C[len(ch.C) // 2])
                    self._label(p, self.S(float(a0), float(b0)), ch.name, K["chan"], 0.7)
                continue
            # průřezy
            ks = self._ch_sec_index(self.vs, ch)
            for k2, (t, R, src) in enumerate(ch.secs):
                ra, rb = self._proj(ch.ring_at(t))
                sel = k2 == ks
                p.setPen(QPen(qcolor(K["amber"] if sel else K["chan"], 1.0 if sel else 0.45), 2.0 if sel else 1.0))
                p.setBrush(Qt.NoBrush)
                p.drawPolygon(self._poly(zip(ra, rb)))
                if src[0] == "u" and 0 < t < 1:
                    C = ch.frame_at(t)[0]
                    a0, b0 = self._proj(C)
                    c = self.S(float(a0), float(b0))
                    r = 6.5 if sel else 5
                    p.setPen(QPen(QColor(K["text"] if sel else K["vp"]), 1.5))
                    p.setBrush(QColor(K["amber"]))
                    p.drawPolygon(QPolygonF([c + QPointF(0, -r), c + QPointF(r, 0), c + QPointF(0, r), c + QPointF(-r, 0)]))
            self._paint_size_handles(p, k, ch)
            # body trasy
            for P, src in zip(ch.knots, ch.knot_src):
                a0, b0 = self._proj(P)
                c = self.S(float(a0), float(b0))
                if src[0] in ("a", "b"):
                    col = K["acc"] if src[0] == "a" else K["chan"]
                    kind = ch.end_kind(src[0])
                    sel = self.vs.ch_item == src
                    r = 6 if sel else 5
                    p.setPen(QPen(QColor(K["text"] if sel else (K["heat"] if kind == "port" else K["amber"] if kind == "join" else K["vp"])), 1.8))
                    p.setBrush(QColor(col))
                    if kind == "join":
                        p.drawEllipse(c, r, r)
                    else:
                        p.drawRect(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r))
                    extra = {"port": " · heatbox", "join": " · větev z %s" % ch.join_parent(src[0])}.get(kind, "")
                    if kind != "join" or src[0] == "b":
                        self._label(p, c, ("vstup" if src[0] == "a" else "výstup") + extra, col, 0.9)
                elif src[0] == "p":
                    self._point(p, c, K["chan"], self.vs.ch_item == src)
                else:
                    p.setPen(QPen(qcolor(K["chan"], 0.6), 1.2))
                    p.setBrush(Qt.NoBrush)
                    p.drawEllipse(c, 2.5, 2.5)

    def _size_handles(self, ci, ch):
        """Úchyty šířky (Půdorys) nebo výšky (Bok) vybraného průřezu kanálu."""
        if self.mode not in ("side", "plan") or ch is None:
            return None
        k = self._ch_sec_index(self.vs, ch)
        tg = section_target(self.design, ci, k)
        if tg is None:
            return None
        t, R, src = ch.secs[k]
        C, T, U, V = ch.frame_at(t)
        col = 0 if self.mode == "plan" else 1
        axis, other = (U, V) if col == 0 else (V, U)
        a2 = np.array(self._proj(axis), float)
        if np.hypot(*a2) < 0.35:
            return None                          # osa průřezu míří do pohledu
        lo, hi = float(R[:, col].min()), float(R[:, col].max())
        oc = float((R[:, 1 - col].max() + R[:, 1 - col].min()) / 2)
        base = C + other * oc
        return dict(tg=tg, col=col, axis=axis, a2=a2, lo=lo, hi=hi, base=base,
                    P={"lo": base + axis * lo, "hi": base + axis * hi})

    def _paint_size_handles(self, p, ci, ch):
        h = self._size_handles(ci, ch)
        if h is None:
            return
        A = self.S(*map(float, self._proj(h["P"]["lo"])))
        B = self.S(*map(float, self._proj(h["P"]["hi"])))
        p.setPen(self._dash(K["amber"], 1.2, 0.8, (2, 2)))
        p.drawLine(A, B)
        for q in (A, B):
            p.setPen(QPen(QColor(K["vp"]), 1.2))
            p.setBrush(QColor(K["amber"]))
            p.drawRect(QRectF(q.x() - 4, q.y() - 4, 8, 8))
        self._label(p, B, ("šířka %s" if h["col"] == 0 else "výška %s") % fmt(h["hi"] - h["lo"]), K["amber"], 0.95)

    def _paint_openings(self, p, ch, alpha):
        """NACA rampa (půdorys v Půdorysu, profil v Boku) a vnější obrys hrdla se stěnou."""
        from .cut import _offset, naca_outline
        if ch.naca is not None and self.mode in ("side", "plan"):
            nc = ch.naca
            if self.mode == "plan":
                poly = naca_outline(nc)
            else:
                poly = np.array([nc["A"] - nc["s"] * nc["L"], nc["A"], nc["A"] - nc["n"] * nc["H"]])
            a_, b_ = self._proj(poly)
            path = QPainterPath()
            path.addPolygon(self._poly(zip(a_, b_)))
            path.closeSubpath()
            p.fillPath(path, qcolor(K["chan"], 0.14 * alpha))
            p.setPen(QPen(qcolor(K["chan"], 0.9 * alpha), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            ta, tb = self._proj(nc["A"] - nc["s"] * nc["L"])
            self._label(p, self.S(float(ta), float(tb)), "NACA", K["chan"], 0.8 * alpha)
        for which in ("a", "b"):
            if ch.end_mode(which) != "scoop":
                continue
            k = 0 if which == "a" else len(ch.C) - 1
            R = _offset(ch.R[[k]], ch.wall(which))[0]
            ring = ch.C[k] + ch.U[k] * R[:, 0:1] + ch.V[k] * R[:, 1:2]
            a_, b_ = self._proj(ring)
            p.setPen(QPen(qcolor(K["chan"], 0.95 * alpha), 2.0))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(self._poly(zip(a_, b_)))

    def _label(self, p, c, text, col, alpha=1.0):
        f = p.font()
        f.setFamily(MONO.split(",")[0])
        f.setPointSizeF(8)
        p.setFont(f)
        p.setPen(qcolor(col, alpha))
        p.drawText(c + QPointF(9, -8), text)

    def _paint_front_body(self, p):
        """Čelo v etapě Kanály: řez karoserií v místě vybraného průřezu kanálu."""
        ci, ch = self._sel_channel()
        if ch is None or not self.vs.layers.get("body", True):
            return
        t = ch.secs[self._ch_sec_index(self.vs, ch)][0]
        x = float(ch.frame_at(t)[0][0])
        d = self.design
        if not d.xf < x < d.xr:
            return
        ring = d.slice_grid([x])[0][:, 1:3]
        path = QPainterPath()
        path.addPolygon(self._poly(ring))
        path.closeSubpath()
        p.fillPath(path, qcolor(K["secc"], 0.07))
        p.setPen(QPen(qcolor(K["secc"], 0.6), 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        top = ring[np.argmax(ring[:, 1])]
        self._label(p, self.S(float(top[0]), float(top[1])), "řez karoserií x %s" % fmt(x), K["secc"], 0.6)

    def _paint_channel_front(self, p):
        ci, ch = self._sel_channel()
        if ch is None:
            return
        k = self._ch_sec_index(self.vs, ch)
        t, R, src = ch.secs[k]
        C, M = self._front_map(ch, t)

        def to2(P):
            return [self._fwd(C, M, u, v) for u, v in P]
        for kk in (k - 1, k + 1):
            if 0 <= kk < len(ch.secs):
                p.setPen(self._dash(K["chan"], 1, 0.4, (3, 3)))
                p.setBrush(Qt.NoBrush)
                p.drawPolygon(self._poly(to2(ch.secs[kk][1])))
        s = self._t()[0]
        cc = self.S(C[1], C[2])
        for which, tt in (("a", 0.0), ("b", 1.0)):
            if abs(t - tt) < 1e-6 and ch.end_kind(which) == "port":
                r = ch.end(which)[2]
                p.setPen(self._dash(K["heat"], 1.3, 0.95, (3, 3)))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(cc, r * s, r * s)
                self._label(p, self.S(C[1] + r, C[2] + r), "otvor heatboxu Ø%s" % fmt(2 * r), K["heat"], 0.9)
        path = QPainterPath()
        path.addPolygon(self._poly(to2(R)))
        path.closeSubpath()
        p.fillPath(path, qcolor(K["chan"], 0.16))
        p.setPen(QPen(QColor(K["amber"]), 2.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.setPen(QPen(qcolor(K["chan"], 0.8), 1))
        p.drawLine(cc + QPointF(-5, 0), cc + QPointF(5, 0))
        p.drawLine(cc + QPointF(0, -5), cc + QPointF(0, 5))
        tg = section_target(self.design, ci, k)
        if tg is not None and src[0] == "j":
            top = R[np.argmax(R[:, 1])]
            self._label(p, self.S(*self._fwd(C, M, top[0], top[1])),
                        "společný průřez s %s" % self.design.channels[tg[0]].name, K["amber"], 0.85)
        if tg is not None:
            sec = self.design.channels[tg[0]].user_sections()[tg[1]]
            nh = len(sec["pts"])
            ctrl = to2(sec_full(sec))
            p.setPen(self._dash(K["amber"], 1, 0.35, (2, 3)))
            p.drawPolygon(self._poly(ctrl))
            if sec.get("sym"):
                ax = float(sec.get("axis", 0.0))
                p.setPen(self._dash(K["teal"], 1, 0.7, (6, 3)))
                vs_ = [v for _, v in sec_full(sec)]
                p.drawLine(self.S(*self._fwd(C, M, ax, min(vs_) - 6)), self.S(*self._fwd(C, M, ax, max(vs_) + 6)))
            for j, (a, b) in enumerate(ctrl):
                if j >= nh:
                    p.setPen(QPen(qcolor(K["amber"], 0.45), 1.2))
                    p.setBrush(Qt.NoBrush)
                    p.drawEllipse(self.S(a, b), 3, 3)
                    continue
                if sec.get("sym") and j in (0, nh - 1):
                    q = self.S(a, b)
                    sel = self.vs.ch_pt == j
                    p.setPen(QPen(QColor(K["text"] if sel else K["vp"]), 1.5))
                    p.setBrush(QColor(K["teal"]))
                    rr = 6 if sel else 4.5
                    p.drawRect(QRectF(q.x() - rr, q.y() - rr, 2 * rr, 2 * rr))
                    continue
                self._point(p, self.S(a, b), K["amber"], self.vs.ch_pt == j)
        else:
            top = R[np.argmax(R[:, 1])]
            txt = ("automaticky kolem heatboxu" if src[0] == "w"
                   else "převzato z %s v místě odbočky" % (ch.linked(src[1]) or ("?",))[0])
            self._label(p, self.S(*self._fwd(C, M, top[0], top[1])), txt, K["amber"], 0.85)

    def _t_on_channel(self, ch, a, b):
        ca, cb = self._proj(ch.C)
        k = int(np.argmin((ca - a) ** 2 + (cb - b) ** 2))
        return float(ch.t[k])

    def _hit_channel(self, pos):
        chs = self.design.channels
        if not chs:
            return None
        ci, ch = self._sel_channel()
        best, bd = None, HIT

        def chk(item, a, b):
            nonlocal best, bd
            q = self.S(float(a), float(b))
            dist = math.hypot(q.x() - pos.x(), q.y() - pos.y())
            if dist < bd:
                best, bd = item, dist

        if ch is not None:
            if self.mode in ("side", "plan"):
                h = self._size_handles(ci, ch)
                if h is not None:
                    tci, tku = h["tg"]
                    orig = [list(q) for q in self.design.channels[tci].user_sections()[tku]["pts"]]
                    for side in ("lo", "hi"):
                        a, b = self._proj(h["P"][side])
                        chk(("chw", tci, tku, h, orig), a, b)
                    if best is not None:
                        return best
                nu = len(ch.user_sections())
                for k, (t, R, s) in enumerate(ch.secs):
                    if s[0] == "u" and 0 < s[1] < nu - 1:
                        a, b = self._proj(ch.frame_at(t)[0])
                        chk(("chs", ci, k, s[1]), a, b)
                for P, src in zip(ch.knots, ch.knot_src):
                    if src[0] == "p" or (src[0] in ("a", "b") and not ch.is_locked(src[0])):
                        a, b = self._proj(P)
                        chk(("chk", ci, src), a, b)
            else:
                k = self._ch_sec_index(self.vs, ch)
                t, R, s = ch.secs[k]
                tg = section_target(self.design, ci, k)
                if tg is not None:
                    C, M = self._front_map(ch, t)
                    sec = self.design.channels[tg[0]].user_sections()[tg[1]]
                    for j, (u, v) in enumerate(sec["pts"]):      # u symetrického jen polovina
                        chk(("chp", tg[0], tg[1], j), *self._fwd(C, M, u, v))
        if best is None and self.mode in ("side", "plan"):
            for cj, c2 in enumerate(chs):
                if c2 is None or cj == ci:
                    continue
                a, b = self._proj(c2.C)
                s_, ox, oy = self._t()
                dd = np.hypot(ox + s_ * a - pos.x(), oy - s_ * b - pos.y()).min()
                if dd < 8:
                    return ("chsel", cj)
        return best

    def _add_channel_point(self, a, b):
        ci, ch = self._sel_channel()
        if ch is None:
            return
        if self.mode in ("side", "plan"):
            t = self._t_on_channel(ch, a, b)
            if t < 0.01 or t > 0.99:
                self.message.emit("Bod trasy musí ležet mezi vstupem a výstupem.")
                return
            P = [float(v) for v in ch.frame_at(t)[0]]
            if self.mode == "side":
                P[0], P[2] = a, b
            else:
                P[0], P[1] = a, b
            j = ch.path_insert_index(t)
            self.ctrl.edit("channels", lambda data: data["items"][ci]["path"].insert(j, [round(v, 2) for v in P]))
            self.vs.set(ch_item=("p", j))
        else:
            k = self._ch_sec_index(self.vs, ch)
            t, R, s = ch.secs[k]
            tg = section_target(self.design, ci, k)
            if tg is None:
                self.message.emit("Tento průřez se dopočítává automaticky a nelze ho upravovat.")
                return
            C, M = self._front_map(ch, t)
            q = np.array(self._inv(C, M, a, b))
            sec = self.design.channels[tg[0]].user_sections()[tg[1]]
            s = ("u", tg[1])
            ci = tg[0]
            ctrl = np.asarray(sec["pts"], float)
            n = len(ctrl)
            sym = bool(sec.get("sym"))
            if sym:
                ax = float(sec.get("axis", 0.0))
                q[0] = ax + abs(q[0] - ax)
            best, bk = 1e9, 0
            for k in range(n - 1 if sym else n):
                p0, p1 = ctrl[k], ctrl[(k + 1) % n]
                v = p1 - p0
                tt = np.clip(np.dot(q - p0, v) / max(np.dot(v, v), 1e-12), 0, 1)
                dist = np.linalg.norm(p0 + tt * v - q)
                if dist < best:
                    best, bk = dist, k
            ins = bk + 1
            self.ctrl.edit("channels", lambda data: _ch_secs(data, ci)[s[1]]["pts"].insert(ins, [round(float(q[0]), 3), round(float(q[1]), 3)]))
            self.vs.set(ch_pt=ins)

    def _delete_channel_item(self):
        ci, ch = self._sel_channel()
        if ch is None:
            return
        if self.mode == "front":
            tg = section_target(self.design, ci, self._ch_sec_index(self.vs, ch))
            j = self.vs.ch_pt
            if tg is None or j is None:
                return
            ci, s = tg[0], ("u", tg[1])
            sec = self.design.channels[ci].user_sections()[s[1]]
            if sec.get("sym") and j in (0, len(sec["pts"]) - 1):
                self.message.emit("Body na ose symetrie nelze smazat.")
                return
            if len(sec["pts"]) <= 3:
                self.message.emit("Průřez musí mít alespoň 3 body.")
                return
            self.ctrl.edit("channels", lambda data: _ch_secs(data, ci)[s[1]]["pts"].pop(j))
            self.vs.set(ch_pt=None)
            return
        it = self.vs.ch_item
        if it and it[0] == "p":
            self.ctrl.edit("channels", lambda data: data["items"][ci]["path"].pop(it[1]))
            self.vs.set(ch_item=None)
            return
        t, R, s = ch.secs[self._ch_sec_index(self.vs, ch)]
        if s[0] == "u" and 0 < s[1] < len(ch.user_sections()) - 1:
            self.ctrl.edit("channels", lambda data: _ch_secs(data, ci).pop(s[1]))
            self.vs.set(ch_sec=max(0, self.vs.ch_sec - 1), ch_pt=None)

    # ------------------------------------------------------------ zásah myší
    def _hit(self, pos):
        d = self.design
        if self._chan():
            return self._hit_channel(pos)
        best, bd = None, HIT

        def chk(item, pt):
            nonlocal best, bd
            dist = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
            if dist < bd:
                best, bd = item, dist

        if self.mode == "side" and self.vs.layers.get("side", True):
            for curve, arr in (("top", d.top), ("bottom", d.bottom)):
                for i, (x, z) in enumerate(arr):
                    chk(("side", curve, i), self.S(x, z))
        elif self.mode == "plan" and self.vs.layers.get("plan", True):
            for i, (u, y) in enumerate(d.plan):
                x = float(d.x_of(u))
                chk(("plan", i, 1), self.S(x, y))
                chk(("plan", i, -1), self.S(x, -y))
        elif self.mode == "front":
            i = self._sel_station()
            if i is not None:
                ctrl = d.station_controls(i)
                iw = d.stations[i]["iw"]
                for curve, (yy, zz) in (("top", ctrl[-1]), ("bottom", ctrl[0])):
                    if self._outline_moves(curve, i):
                        chk(("outline", curve, i), self.S(yy, zz))
                for j, (yy, zz) in enumerate(ctrl):
                    if j == 0 or j == len(ctrl) - 1 or (d.low_locked(i) and j < iw):
                        continue
                    chk(("sec", i, j, 1), self.S(yy, zz))
                    chk(("sec", i, j, -1), self.S(-yy, zz))
        for n, sg, _C, pts in self._line_shapes():
            for j, q in pts.items():
                u = float(d.st_u[self._sel_station()]) if j is None else d.lines[n]["knots"][j][0]
                chk(("line", n, j, u, sg), self.S(*q))
        return best or self._hit_line(pos)

    def _section_link(self, a, b):
        """Mezi kterými body (j, j + 1) vybraného průřezu leží místo (a, b) v Čele -> (j, eta, zeta). U přilepeného
        spodku se nabízejí jen spojení, která tvar opravdu mění."""
        d, i = self.design, self._sel_station()
        st = d.stations[i]
        P, q = d.station_controls(i), np.array([abs(a), b])
        first = st["iw"] if d.low_locked(i) else 0
        P = P[first:]
        V = np.diff(P, axis=0)
        t = np.clip(((q - P[:-1]) * V).sum(axis=1) / np.maximum((V * V).sum(axis=1), 1e-12), 0, 1)
        k = int(np.argmin(np.linalg.norm(P[:-1] + t[:, None] * V - q, axis=1)))
        return (first + k,) + d.from_world(d.station_x(i), a, b)

    def _near_section(self, a, b, px=25):
        """Leží místo (a, b) v Čele u křivky vybraného průřezu (do px pixelů)?"""
        half = self.design.station_half(self._sel_station())
        return float(np.hypot(half[:, 0] - abs(a), half[:, 1] - b).min()) * self._t()[0] < px

    def _hit_part(self, pos):
        a, b = self.W(pos)
        for cat in MOVABLE:
            if not self.vs.layers.get(cat, True) or not any(pp.category == cat for pp in self.ctrl.platform.parts):
                continue
            box = self._part_box(cat)
            if box and box[0] <= a <= box[1] and box[2] <= b <= box[3]:
                return cat
        return None

    def mousePressEvent(self, e):
        if self.design is None:
            return
        self.setFocus()
        if self.calib is not None and e.button() == Qt.LeftButton:
            self._calib_click(e.position())
            return
        if e.modifiers() & Qt.ControlModifier and e.button() == Qt.LeftButton and self.blueprint():
            bp = self.blueprint()
            self._bp_drag = (self.W(e.position()), bp["a0"], bp["b1"])
            return
        if e.button() in (Qt.RightButton, Qt.MiddleButton):
            self._pan = (e.position(), self._t())
            self._press = e.position()
            return
        if e.button() != Qt.LeftButton:
            return
        hit = self._hit(e.position())
        if hit is None:
            cat = self._hit_part(e.position())
            if cat is None:
                return
            off = self.design.layout.get(cat, np.zeros(3)).copy()
            hit = ("part", cat, off)
        if hit[0] == "chsel":
            self.vs.set(ch=hit[1], ch_item=None, ch_sec=0, ch_pt=None)
            return
        self._drag_n += 1
        self.drag, self._grab = (hit, "drag%d" % self._drag_n, self.W(e.position())), None
        if hit[0] == "chk":
            self.vs.set(ch_item=hit[2])
        elif hit[0] == "chs":
            self.vs.set(ch_sec=hit[2], ch_item=None, ch_pt=None)
        elif hit[0] == "chp":
            self.vs.set(ch_pt=hit[3])
        if hit[0] == "side":
            self.vs.set(side_sel=(hit[1], hit[2]))
        elif hit[0] == "plan":
            self.vs.set(plan_sel=hit[1])
        elif hit[0] == "sec":
            self.vs.set(sec_pt=hit[2])
        elif hit[0] == "line":
            self.vs.set(line=hit[1], line_pt=hit[2])
        elif hit[0] == "outline":
            k = self._outline_at(*hit[1:])[0]
            if k is not None:
                self.vs.set(side_sel=(hit[1], k))
            self.message.emit("Tažením nahoru a dolů se mění výška bočního obrysu v místě průřezu.")

    def mouseMoveEvent(self, e):
        if self.design is None:
            return
        a, b = self.W(e.position())
        ax = self.AXES[self.mode]
        self.cursorMoved.emit("%s %s   %s %s" % (ax[0], fmt(a), ax[1], fmt(b)))
        if self._bp_drag is not None:
            (a0, b0), ba, bb = self._bp_drag
            bp = self.blueprint()
            bp["a0"], bp["b1"] = ba + a - a0, bb + b - b0
            self.update()
            return
        if self._pan is not None:
            start, (s, ox, oy) = self._pan
            dp = e.position() - start
            self.tf[self.mode] = (s, ox + dp.x(), oy + dp.y())
            self.auto[self.mode] = False
            self.update()
            return
        if self.drag is None:
            hit = self._hit(e.position())
            part = None if hit else self._hit_part(e.position())
            if hit:
                self.setCursor(Qt.SizeVerCursor if hit[0] == "outline" else Qt.PointingHandCursor)
            elif part in CENTERED and self.mode != "side":         # jen podél auta (Půdorys) nebo na výšku (Čelo)
                self.setCursor(Qt.SizeHorCursor if self.mode == "plan" else Qt.SizeVerCursor)
            elif part:
                self.setCursor(Qt.SizeAllCursor)
            else:
                self.setCursor(Qt.CrossCursor)
            return
        hit, key, start = self.drag
        if e.modifiers() & Qt.ShiftModifier and hit[0] == "side":
            pts = self.design.top if hit[1] == "top" else self.design.bottom
            a = float(pts[hit[2]][0])
        elif e.modifiers() & Qt.ShiftModifier and hit[0] == "line" and self.mode == "side":
            a = start[0]
        self._apply_drag(hit, a, b, key, start)

    def mouseReleaseEvent(self, e):
        if self._bp_drag is not None:
            self._bp_drag = None
            self.ctrl.blueprints_changed()
            return
        if self._pan is not None:
            moved = (e.position() - self._press).manhattanLength() > 3
            self._pan = None
            if not moved and e.button() == Qt.RightButton:
                self._context(e)
            return
        self.drag = None
        self.update()

    def mouseDoubleClickEvent(self, e):
        if self.design is None or e.button() != Qt.LeftButton:
            return
        hit = self._hit(e.position())
        if hit:
            if hit[0] == "line" and hit[2] is None:
                self.add_line_point(hit[1], hit[3])
            elif hit[0] == "outline":
                k, x = self._outline_at(hit[1], hit[2])
                if k is None:
                    self.add_side_point(hit[1], x)
            return
        a, b = self.W(e.position())
        self.add_point_at(a, b)

    def add_point_at(self, a, b):
        """Přidá řídicí bod na místo (a, b) v aktuálním pohledu."""
        d = self.design
        if self._chan():
            self._add_channel_point(a, b)
            return
        if self.mode == "side":
            if not d.xf + 0.5 < a < d.xr - 0.5:
                self.message.emit("Bod musí ležet mezi přední a zadní hranou karoserie.")
                return
            self.add_side_point("top" if abs(b - float(d.ztop(a))) <= abs(b - float(d.zbot(a))) else "bottom", a, b)
        elif self.mode == "plan":
            u = float(d.u_of(a))
            us = d.plan[:, 0]
            if not 0.002 < u < 0.998:
                self.message.emit("Bod musí ležet mezi přední a zadní hranou karoserie.")
                return
            k = int(np.searchsorted(us, u))
            if k <= 0 or k >= len(us) or u - us[k - 1] < 0.004 or us[k] - u < 0.004:
                self.message.emit("Příliš blízko existujícímu bodu.")
                return
            half = plan_limit(self.ctrl.platform)

            def fn(data):
                data["pts"].insert(k, [round(u, 4), 1.0])
                move_plan_point(data, k, u, abs(b), half)
            self.ctrl.edit("plan", fn)
            self.vs.set(plan_sel=k)
        elif self.mode == "front":
            i = self._sel_station()
            if i is None:
                return
            k, eta, zeta = self._section_link(a, b)
            self.ctrl.edit("sections", lambda data: insert_point(_sorted_stations(data)[i], k + 1, (eta, zeta)))
            self.vs.set(sec_pt=k + 1)

    def wheelEvent(self, e):
        if self.design is None:
            return
        if e.modifiers() & Qt.ControlModifier and self.blueprint():
            bp = self.blueprint()
            a, b = self.W(e.position())
            f = 1.02 ** (e.angleDelta().y() / 120)
            bp["a0"] = a - (a - bp["a0"]) * f
            bp["b1"] = b - (b - bp["b1"]) * f
            bp["mmpp"] *= f
            self.ctrl.blueprints_changed()
            self.update()
            return
        s, ox, oy = self._t()
        f = 1.15 ** (e.angleDelta().y() / 120)
        ns = max(0.2, min(40.0, s * f))
        f = ns / s
        pos = e.position()
        self.tf[self.mode] = (ns, pos.x() - (pos.x() - ox) * f, pos.y() - (pos.y() - oy) * f)
        self.auto[self.mode] = False
        self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self.calib is not None:
            self.calib = None
            self.message.emit("Zarovnání podkladu zrušeno.")
            self.update()
            return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_selected()
        elif e.key() == Qt.Key_F:
            self.fit()
        else:
            super().keyPressEvent(e)

    def _context(self, e):
        hit = self._hit(e.position())
        # čára průřezu vede v Čele často přes heatbox: těsně u ní patří nabídka jí
        curve = (self.mode == "front" and not self._chan() and self._sel_station() is not None
                 and self._near_section(*self.W(e.position()), px=8))
        if hit is None and not curve and self._hit_part(e.position()) == "heatbox":
            self.partContext.emit("heatbox", e.globalPosition().toPoint())
            return
        m = QMenu(self)
        if self._chan():
            if hit and hit[0] == "chk" and hit[2][0] == "p":
                self.vs.set(ch_item=hit[2])
                m.addAction("Smazat bod trasy", self._delete_channel_item)
            elif hit and hit[0] == "chs":
                self.vs.set(ch_sec=hit[2], ch_item=None, ch_pt=None)
                m.addAction("Smazat průřez kanálu", self._delete_channel_item)
            elif hit and hit[0] == "chp":
                self.vs.set(ch_pt=hit[3])
                m.addAction("Smazat bod průřezu", self._delete_channel_item)
            else:
                a, b = self.W(e.position())
                m.addAction("Přidat bod průřezu sem" if self.mode == "front" else "Přidat bod trasy sem",
                            lambda: self.add_point_at(a, b))
            m.addSeparator()
            m.addAction("Přizpůsobit pohled", self.fit)
            m.exec(e.globalPosition().toPoint())
            return
        if hit and hit[0] == "line":
            self.vs.set(line=hit[1], line_pt=hit[2])
            if hit[2] is None:
                m.addAction("Přidat bod čáry sem", lambda: self.add_line_point(hit[1], hit[3]))
            elif 0 < hit[2] < len(self.design.lines[hit[1]]["knots"]) - 1:
                m.addAction("Smazat bod čáry", self.delete_line)
            elif len(self.design.lines[hit[1]]["knots"][hit[2]]) > 1:
                m.addAction("Uvolnit bod čáry", self.delete_line)
            m.addAction("Smazat podélnou čáru", lambda: self.delete_line(whole=True))
        elif hit and hit[0] in ("side", "plan", "sec"):
            if hit[0] == "side":
                self.vs.set(side_sel=(hit[1], hit[2]))
            elif hit[0] == "plan":
                self.vs.set(plan_sel=hit[1])
            else:
                self.vs.set(sec_pt=hit[2])
                self._sharp_menu(m, hit[1], hit[2])
            m.addAction("Smazat bod", self.delete_selected)
        else:
            a, b = self.W(e.position())
            i = self._sel_station() if self.mode == "front" else None
            if i is not None and self._near_section(a, b):
                k = self._section_link(a, b)[0]
                self._check(m, "Ostré spojení v tomto úseku", section_flags(self.design.stations[i])[1][k],
                            lambda on: self.ctrl.edit("sections", lambda data: set_link(data, i, k, on)))
            m.addAction("Přidat bod sem", lambda: self.add_point_at(a, b))
            if i is not None and self.vs.stage == "sections" and self._near_section(a, b):
                half, u = self.design.station_half(i)[N_LOW - 1:], float(self.design.st_u[i])
                at = N_LOW - 1 + int(np.argmin(np.hypot(half[:, 0] - abs(a), half[:, 1] - b)))
                m.addAction("Podélná čára tudy", lambda: self.add_line_at(at, u))
        m.addSeparator()
        m.addAction("Přizpůsobit pohled", self.fit)
        m.exec(e.globalPosition().toPoint())

    @staticmethod
    def _check(m, text, on, slot):
        act = m.addAction(text)
        act.setCheckable(True)
        act.setChecked(bool(on))
        act.toggled.connect(slot)
        return act

    def _sharp_menu(self, m, i, j):
        """Ostrá hrana a ostrá spojení bodu j průřezu i v nabídce pravého tlačítka."""
        st = self.design.stations[i]
        sharp, line = section_flags(st)
        low, up = link_range(self.design, i, j)
        edge = self._check(m, "Ostrá hrana", section_corners(st)[j],
                           lambda on: self.ctrl.edit("sections", lambda data: set_sharp(data, i, j, on)))
        edge.setEnabled(not (line[j - 1] or line[j]))                 # u ostrého spojení je roh vždycky
        for k, ok, text in ((j - 1, low, "Ostré spojení s bodem níž"), (j, up, "Ostré spojení s bodem výš")):
            if ok:
                self._check(m, text, line[k],
                            lambda on, k=k: self.ctrl.edit("sections", lambda data: set_link(data, i, k, on)))
        m.addAction("Ostrost ve všech průřezech", self.sharp_same)
        m.addSeparator()

    def sharp_same(self):
        """Hranu a spojení vybraného bodu dostane stejný bod všech průřezů."""
        i, j = self._sel_station(), self.vs.sec_pt
        if i is None or j is None:
            return
        box = {}
        self.ctrl.edit("sections", lambda data: box.update(n=sharp_everywhere(data, i, j)))
        self.message.emit("Ostrost bodu B%d mají stejnou i ostatní průřezy (%d)." % (j + 1, box["n"]) if box["n"] else
                          "Žádný jiný průřez nemá stejný počet bodů.")

    # ------------------------------------------------------------ úpravy
    def delete_selected(self, kind=None):
        if kind is None and self._chan():
            self._delete_channel_item()
            return
        if kind is None and self.vs.stage == "sections" and self.vs.line is not None:
            self.delete_line()
            return
        kind = kind or ("side" if self.vs.stage in ("side", "sections") and self.vs.side_sel else self.mode)
        d = self.design
        if d is None:
            return
        if kind == "side":
            sel = self.vs.side_sel
            if not sel:
                return
            curve, i = sel
            pts = d.top if curve == "top" else d.bottom
            if i == 0 or i == len(pts) - 1 or len(pts) <= 2:
                self.message.emit("Krajní body obrysu nelze smazat.")
                return
            self.ctrl.edit("side", lambda data: data[curve].pop(i))
            self.vs.set(side_sel=None)
        elif kind == "plan":
            i = self.vs.plan_sel
            if i is None:
                return
            if i == 0 or i == len(d.plan) - 1:
                self.message.emit("Krajní body půdorysu nelze smazat.")
                return
            self.ctrl.edit("plan", lambda data: data["pts"].pop(i))
            self.vs.set(plan_sel=None)
        elif kind in ("front", "sections"):
            i, j = self._sel_station(), self.vs.sec_pt
            if i is None or j is None:
                return
            st = d.stations[i]
            if j in (0, len(st["pts"]) - 1, st["iw"]):
                self.message.emit("Body napojení na obrysy nelze smazat.")
                return
            if len(st["pts"]) <= 4:
                return

            self.ctrl.edit("sections", lambda data: remove_point(_sorted_stations(data)[i], j))
            self.vs.set(sec_pt=None)

    def _apply_drag(self, hit, a, b, key, start):
        d = self.design
        if hit[0] == "chk":
            _, ci, src = hit
            mode = self.mode
            if mode == "plan" and abs(b) * self._t()[0] < 8:
                b = 0.0                              # přichycení na osu auta
            self.ctrl.edit("channels", lambda data: move_channel_knot(data, ci, src, mode, a, b), key=key)
            return
        if hit[0] == "chs":
            _, ci, k, ku = hit
            ch = d.channels[ci]
            t = self._t_on_channel(ch, a, b)
            self.ctrl.edit("channels", lambda data: set_channel_sec_t(data, ci, ku, t), key=key)
            return
        if hit[0] == "chw":
            _, tci, tku, h, orig = hit
            b0 = np.array(self._proj(h["base"]), float)
            sv_ = float(np.dot(np.array([a, b]) - b0, h["a2"]) / np.dot(h["a2"], h["a2"]))
            mid = (h["lo"] + h["hi"]) / 2
            half0 = max((h["hi"] - h["lo"]) / 2, 1e-6)
            f = max(abs(sv_ - mid), 0.5) / half0
            col = h["col"]

            def fn(data):
                sec = _ch_secs(data, tci)[tku]
                sec["pts"] = [[round(mid + (q[0] - mid) * f, 3) if col == 0 else q[0],
                               round(mid + (q[1] - mid) * f, 3) if col == 1 else q[1]] for q in orig]
            self.ctrl.edit("channels", fn, key=key)
            return
        if hit[0] == "chp":
            _, ci, ku, j = hit
            ch = self._sel_channel()[1]
            k = self._ch_sec_index(self.vs, ch)
            C, M = self._front_map(ch, ch.secs[k][0])
            u, v = self._inv(C, M, a, b)
            self.ctrl.edit("channels", lambda data: set_channel_sec_pt(data, ci, ku, j, u, v), key=key)
            return
        if hit[0] == "side":
            put_side_point(self.ctrl, hit[1], hit[2], a, b, key)
        elif hit[0] == "outline":
            self._drag_outline(hit[1], hit[2], b, key, start)
        elif hit[0] == "plan":
            _, i, _sgn = hit
            u, half = float(d.u_of(a)), plan_limit(self.ctrl.platform)
            self.ctrl.edit("plan", lambda data: move_plan_point(data, i, u, abs(b), half), key=key)
        elif hit[0] == "sec":
            _, i, j, _sgn = hit
            eta, zeta = d.from_world(d.station_x(i), a, b)
            self.ctrl.edit("sections", lambda data: set_section_point(data, i, j, eta, zeta), key=key)
        elif hit[0] == "line":
            self._drag_line(hit, a, b, key, start)
        elif hit[0] == "part":
            _, cat, off0 = hit
            da, db = a - start[0], b - start[1]
            off = list(map(float, off0))
            if self.mode == "side":
                off[0] += da
                off[2] += db                         # interiér jde zvednout nad desku, dolů ho nepustí kolize
            elif self.mode == "plan":
                off[0] += da
                off[1] += db
            else:
                off[1] += da
                off[2] += db
            if cat in CENTERED and self.mode != "side" and abs(db if self.mode == "plan" else da) > 8.0:
                self.message.emit("Interiér drží ve středu auta, do strany ho posunout nejde.")
            self.ctrl.move_part(cat, off, key=key, drag=True)     # zastaví se o jiný díl, po ploše klouže


# ---------------------------------------------------------------- funkce úprav dat (sdílené s panely a 3D pohledem)
def put_side_point(ctrl, curve, k, x, z, key=None):
    """Posune bod k horní ("top") nebo spodní křivky bočního obrysu na (x, z), nejdál na jeho meze."""
    bd = side_bounds(ctrl.platform)
    ctrl.edit("side", lambda data: move_side_point(data, curve, k, x, z, **bd), key=key)


def put_line_point(ctrl, i, j, P, key=None, along=False):
    """Posune bod j podélné čáry i do místa P = (x, y, z) na pravém boku. along = jen po délce auta: volný bod přitom
    klouže po karoserii a zůstane volný."""
    d = ctrl.design()
    spot = d.line_fit(i, j, P)
    if along and len(d.lines[i]["knots"][j]) == 1:
        spot = spot[:1]
    ctrl.edit("sections", lambda data: move_line_point(data, i, j, spot), key=key)


def side_bounds(plat):
    """Meze bočního obrysu z platformy: {"lim": (x přední, x zadní meze délky), "plate": (x přední hrany,
    x zadní hrany, z spodní plochy, z horní plochy podvozku)} – nebo prázdné bez platformy."""
    if plat is None:
        return {}
    return {"lim": tuple(map(float, plat.x_lim)),
            "plate": (float(plat.x_min), float(plat.x_max), float(plat.z_bottom), float(plat.z_top))}


ZTOP_MIN = 1.0        # horní obrys nejméně o tolik nad spodní plochou podvozku [mm]
SIDE_GAP = 0.2        # nejmenší vzdálenost sousedních bodů křivky v x [mm] (křivka je funkcí x)


def move_side_point(d, curve, i, x, z, lim=None, plate=None):
    """Posun bodu boční křivky (d = data etapy "side"). Body jdou zleva doprava (nejméně SIDE_GAP od sebe); krajní
    body horní a spodní křivky jsou nezávislé (čelo i záď mohou být šikmé). Posouvaný bod odsune body před / za sebou
    (i krajní bod, ať jde od meze odtáhnout). Bod se zastaví na mezích:
    lim = (x přední, x zadní meze délky auta) – bod smí až k mezi, ostatní body se k ní stáhnou s ním;
    plate = (x přední hrany, x zadní hrany, z spodní a horní plochy podvozku) – nic nejde pod podvozek. Přilepený spodek
    (d["glue_bottom"]): spodní body nad deskou leží na její spodní ploše (posouvají se jen v x), v přesahu za deskou
    jdou zvednout; krajní spodní body jdou jen ven za hranu desky (spodek kryje celou desku, roztáhnout jde do meze
    přesahu). Deska, ke které je spodek přilepený, se zapíše do d["glue_plate"] (geometrie z ní drží spodek rovný)."""
    cur = d[curve]
    n = len(cur)
    x, z = float(x), float(z)
    lo, hi = (float(lim[0]), float(lim[1])) if lim else (-np.inf, np.inf)
    glue = curve == "bottom" and plate is not None and bool(d.get("glue_bottom"))

    def gap(j):                                       # mezera bodu j k předchozímu
        return SIDE_GAP

    room_before = sum(gap(j) for j in range(1, i + 1))
    room_after = sum(gap(j) for j in range(i + 1, n))
    x = min(max(x, lo + room_before), hi - room_after)
    if glue and i == 0:
        x = min(x, plate[0])
    if glue and i == n - 1:
        x = max(x, plate[1])
    cur[i][0] = round(x, 1)
    for j in range(i + 1, n):                         # odsunout body za bodem ...
        if cur[j][0] < cur[j - 1][0] + gap(j):
            cur[j][0] = round(cur[j - 1][0] + gap(j), 1)
    for j in range(i - 1, -1, -1):                    # ... a před ním
        if cur[j][0] > cur[j + 1][0] - gap(j + 1):
            cur[j][0] = round(cur[j + 1][0] - gap(j + 1), 1)
    if plate is not None:
        zb = float(plate[2])
        if curve == "bottom":
            z = zb if glue and on_plate(plate, cur[i][0]) else max(z, zb)
        else:
            z = max(z, zb + ZTOP_MIN)
    cur[i][1] = round(z, 1)
    if glue:
        d["glue_plate"] = [round(float(v), 2) for v in plate]
        for q in cur:                                 # body, které posun dostal nad desku, na ni lehnou
            if on_plate(plate, q[0]):
                q[1] = round(float(plate[2]), 1)


def on_plate(plate, x):
    """Leží x nad deskou podvozku (ne v přesahu před / za ní)?"""
    return plate[0] - 1e-6 <= float(x) <= plate[1] + 1e-6


def glued_at(design, plat, curve, x):
    """Leží místo x křivky na přilepeném spodku nad deskou podvozku? Bod tam jde posouvat jen podélně."""
    plate = side_bounds(plat).get("plate")
    return bool(curve == "bottom" and plate and design.data["side"].get("glue_bottom") and on_plate(plate, x))


def glue_bottom(d, on, lim=None, plate=None):
    """Zapnutí / vypnutí přilepeného spodku (d = data etapy "side"). Zapnutí položí spodní body nad deskou na její
    spodní plochu (v přesahu zůstanou, jen ne pod ní) a krajní spodní body posune aspoň na hrany desky (nejvýš na mez
    přesahu)."""
    d["glue_bottom"] = bool(on)
    if not on or plate is None:
        return
    d["glue_plate"] = [round(float(v), 2) for v in plate]
    b = d["bottom"]
    lo, hi = (float(lim[0]), float(lim[1])) if lim else (-np.inf, np.inf)
    b[0][0] = round(max(min(b[0][0], plate[0]), lo), 1)
    b[-1][0] = round(min(max(b[-1][0], plate[1]), hi), 1)
    for q in b:
        q[1] = round(float(plate[2]) if on_plate(plate, q[0]) else max(q[1], float(plate[2])), 1)


def plan_limit(plat):
    """Největší pološířka půdorysu [mm]: bok podvozku. Karoserie s ním má lícovat a nesmí přes něj přečnívat."""
    return float(plat.half_width) if plat is not None else np.inf


def move_plan_point(d, i, u, y, half=np.inf):
    """Posun bodu půdorysu (d = data etapy "plan"). Bod se zastaví na mezi half (plan_limit) a body, které jsou za ní
    (starší projekt), se k ní s úpravou stáhnou."""
    pts = d["pts"]
    n = len(pts)
    if 0 < i < n - 1:
        pts[i][0] = round(min(max(u, pts[i - 1][0] + 0.004), pts[i + 1][0] - 0.004), 4)
    pts[i][1] = float(y)
    for q in pts:
        q[1] = round(min(max(float(q[1]), 1.0), half), 1)


def trim_plan(d, half):
    """Body půdorysu, které leží za mezí half (starší projekt), srovná na ni."""
    for q in d["pts"]:
        q[1] = min(float(q[1]), half)


def _sorted_stations(d):
    d["stations"] = sorted(d["stations"], key=lambda s: s["u"])
    return d["stations"]


def set_section_point(d, i, j, eta, zeta):
    s = _sorted_stations(d)[i]
    pts = s["pts"]
    if j == 0 or j == len(pts) - 1:
        return
    if j == s["iw"]:
        eta = 1.0
    pts[j] = [round(float(min(max(eta, 0.0), ETA_MAX)), 4), round(float(min(max(zeta, 0.0), ZETA_MAX)), 4)]


def set_station_u(d, i, u):
    """Posun průřezu po délce; koncové průřezy (příď, záď) leží vždy na konci karoserie. Vrací nové pořadí průřezu."""
    st = _sorted_stations(d)
    obj = st[i]
    if is_end(obj):
        return i
    obj["u"] = round(min(max(float(u), INNER_U), 1.0 - INNER_U), 4)
    st.sort(key=lambda s: s["u"])
    return next(k for k, s in enumerate(st) if s is obj)


INNER_U = 0.01        # vnitřní průřez nejblíž ke konci karoserie (podíl délky)


# --- ostré hrany a ostrá spojení v průřezech (geometry: "sharp", "line")
def link_range(design, i, j):
    """(jde spojit bod j průřezu i s bodem níž, s bodem výš) – u přilepeného spodku tvar pod napojením na půdorys
    určuje hrana podvozku."""
    st = design.stations[i]
    n = len(st["pts"])
    return 0 < j < n and not (design.low_locked(i) and j <= st["iw"]), 0 <= j < n - 1


def set_sharp(d, i, j, on):
    """Ostrá hrana v bodě j průřezu i (křivky k sousedním bodům zůstanou)."""
    s = _sorted_stations(d)[i]
    sharp, line = section_flags(s)
    sharp[j] = bool(on)
    store_flags(s, sharp, line)


def set_link(d, i, j, on):
    """Ostré (rovné) spojení bodů j a j + 1 průřezu i, nebo zase plynulé."""
    s = _sorted_stations(d)[i]
    sharp, line = section_flags(s)
    line[j] = bool(on)
    store_flags(s, sharp, line)


def set_all_sharp(d, i, on):
    """Celý průřez i z rovných úseček, nebo celý plynulý."""
    s = _sorted_stations(d)[i]
    n = len(s["pts"])
    store_flags(s, [False] * n, [bool(on)] * (n - 1))


def sharp_everywhere(d, i, j):
    """Hranu a spojení bodu j průřezu i dostane stejný bod všech průřezů, které mají stejný počet bodů – vznikne jedna
    ostrá čára podél auta (automatické koncové průřezy ji převezmou od sousedů). Vrací počet upravených průřezů."""
    st = _sorted_stations(d)
    src = st[i]
    sharp, line = section_flags(src)
    n = 0
    for s in st:
        if s is src or s.get("auto") or len(s["pts"]) != len(src["pts"]) or s["iw"] != src["iw"]:
            continue
        a, b = section_flags(s)
        a[j] = sharp[j]
        for k in (j - 1, j):
            if 0 <= k < len(b):
                b[k] = line[k]
        store_flags(s, a, b)
        n += 1
    return n


# ---------------------------------------------------------------- úpravy kanálů
def _ch_secs(d, ci):
    c = d["items"][ci]
    c["secs"] = sorted(c["secs"], key=lambda q: q["t"])
    return c["secs"]


def move_channel_knot(d, ci, src, mode, a, b):
    c = d["items"][ci]
    if src[0] in ("a", "b"):
        if c[src[0]].get("port"):
            return
        P = c[src[0]]["p"]
    elif src[0] == "p" and src[1] < len(c["path"]):
        P = c["path"][src[1]]
    else:
        return
    if mode == "side":
        P[0], P[2] = round(float(a), 2), round(float(b), 2)
    elif mode == "plan":
        P[0], P[1] = round(float(a), 2), round(float(b), 2)
    else:
        P[1], P[2] = round(float(a), 2), round(float(b), 2)


def set_channel_knot(d, ci, src, xyz):
    c = d["items"][ci]
    if src[0] in ("a", "b"):
        c[src[0]]["p"] = [round(float(v), 2) for v in xyz]
    elif src[0] == "p" and src[1] < len(c["path"]):
        c["path"][src[1]] = [round(float(v), 2) for v in xyz]


def set_channel_sec_t(d, ci, k, t):
    secs = _ch_secs(d, ci)
    if not 0 < k < len(secs) - 1:
        return k
    lo, hi = secs[k - 1]["t"] + 0.01, secs[k + 1]["t"] - 0.01
    secs[k]["t"] = round(float(min(max(t, lo), hi)), 4)
    return k


def set_channel_sec_pt(d, ci, k, j, u, v):
    secs = _ch_secs(d, ci)
    sec = secs[k]
    pts = sec["pts"]
    if j < len(pts):
        if sec.get("sym"):
            ax = float(sec.get("axis", 0.0))
            u = ax if j in (0, len(pts) - 1) else max(float(u), ax)
        pts[j] = [round(float(u), 3), round(float(v), 3)]


def section_target(design, ci, k):
    """Uživatelský průřez, který se upravuje při výběru průřezu k kanálu ci: (index kanálu, index průřezu).
    Začátek větve z konce jiného kanálu sdílí průřez s mateřským kanálem (upravuje se jeho koncový průřez).
    None = automatický průřez (kolem heatboxu, odbočka uprostřed kanálu)."""
    ch = design.channels[ci]
    if ch is None or not ch.secs:
        return None
    t, R, src = ch.secs[min(max(k, 0), len(ch.secs) - 1)]
    if src[0] == "u":
        return ci, src[1]
    if src[0] == "j" and src[1] == "a":
        name, tj = ch.linked("a")
        if tj >= 0.999:
            for pi, par in enumerate(design.channels):
                if par is not None and par.name == name and par.end_kind("b") != "join":
                    return pi, len(par.user_sections()) - 1
    return None
