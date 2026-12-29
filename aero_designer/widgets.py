"""Widgety hlavního okna: horní lišta, historie, vrstvy, pás průřezů, panely vlastností."""
import time

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QSlider,
                               QToolButton, QVBoxLayout, QWidget)

from . import channels as CH
from .editor2d import (fmt, glue_bottom, glued_at, link_range, move_plan_point, plan_limit, put_line_point,
                       put_side_point, section_target, set_all_sharp, set_channel_sec_t, set_link, set_section_point,
                       set_sharp, set_station_u, side_bounds, trim_plan)
from .fairing import TIP
from .geometry import (FACE_MIN, LINE_DU, SIDE_MAX, TAIL_MAX, Design, deep, gentle_tail, insert_point, is_end,
                       line_col, line_free, make_profile, section_corners, section_flags)
from .model import STAGES
from .nose import SHARP, SOFT, edges, obstacle, size
from .nose import TIP as NOSE_TIP
from .platform_step import CATEGORY_LABELS
from .theme import FONT, K, MONO, icon, qcolor

FUTURE = ("final",)


def hline():
    f = QFrame()
    f.setObjectName("Sep")
    f.setFixedHeight(1)
    return f


def vsep(h=22):
    f = QFrame()
    f.setObjectName("Sep")
    f.setFixedSize(1, h)
    return f


def icon_button(name, tip, size=32):
    b = QToolButton()
    b.setIcon(icon(name, K["muted"], 15))
    b.setIconSize(QSize(15, 15))
    b.setStyleSheet("padding: 0;")                  # odsazení pro text by ikonu ve čtvercovém tlačítku zmenšilo
    b.setFixedSize(size, size)
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    return b


def text_button(text, icon_name=None, primary=False):
    b = QPushButton(text)
    if icon_name:
        b.setIcon(icon(icon_name, "#06120A" if primary else K["text"], 14))
    if primary:
        b.setProperty("primary", True)
    b.setCursor(Qt.PointingHandCursor)
    return b


def segment(items, slot, font):
    """Skupina přepínacích tlačítek [(klíč, popisek, nápověda)]; vrací (widget, {klíč: tlačítko}). slot dostane klíč."""
    seg = QWidget()
    seg.setObjectName("SegGroup")
    seg.setAttribute(Qt.WA_StyledBackground, True)
    seg.setFixedHeight(34)
    seg.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    lay = QHBoxLayout(seg)
    lay.setContentsMargins(3, 3, 3, 3)
    lay.setSpacing(2)
    group, btns = QButtonGroup(seg), {}
    bold = QFont(font)
    bold.setBold(True)
    fm = QFontMetrics(bold)
    for key, label, tip in items:
        b = QPushButton(label)
        b.setProperty("seg", True)
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        b.setMinimumWidth(fm.horizontalAdvance(label) + 26)           # zvýrazněný popisek se nesmí oříznout
        b.setToolTip(tip)
        b.clicked.connect(lambda _=False, k=key: slot(k))
        group.addButton(b)
        lay.addWidget(b)
        btns[key] = b
    btns[items[0][0]].setChecked(True)
    return seg, btns


class _WheelGuard(QObject):
    """Kolečko nad polem, do kterého se nekliklo, patří posuvnému panelu – hodnotu nezmění."""

    def eventFilter(self, w, e):
        if e.type() == QEvent.Wheel and not w.hasFocus():
            e.ignore()
            return True
        return False


_GUARD = []


def guard_wheel(*widgets):
    """Pole, posuvníky a nabídky v panelu, který se posouvá kolečkem: bez kliknutí do pole ho kolečko nepřepíše."""
    if not _GUARD:
        _GUARD.append(_WheelGuard())
    for w in widgets:
        if w.focusPolicy() == Qt.WheelFocus:
            w.setFocusPolicy(Qt.StrongFocus)
        w.installEventFilter(_GUARD[0])


def _font(names):
    """Písmo podle seznamu jmen: použije se první nainstalované (jen první jméno by Windows nahradil Tahomou)."""
    f = QFont()
    f.setFamilies([n.strip() for n in names.split(",")])
    return f


def mono_font(size=8.5, weight=QFont.Medium):
    f = _font(MONO)
    f.setStyleHint(QFont.Monospace)
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


def ui_font(size=9, weight=QFont.Medium):
    f = _font(FONT)
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


# ====================================================================== horní lišta
class StepButton(QAbstractButton):
    def __init__(self, num, text, parent=None):
        super().__init__(parent)
        self.num, self.label, self.state = num, text, "pending"
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(30)
        fm = QFontMetrics(ui_font(9, QFont.DemiBold))
        self.setFixedWidth(fm.horizontalAdvance(text) + 18 + 7 + 18)

    def set_state(self, st):
        self.state = st
        self.setEnabled(st != "future")
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cur, done = self.state == "current", self.state == "done"
        if cur:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(K["sel"]))
            p.drawRoundedRect(self.rect(), 4, 4)
        elif self.underMouse() and self.isEnabled():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(K["panel2"]))
            p.drawRoundedRect(self.rect(), 4, 4)
        c = QPointF(8 + 9, self.height() / 2)
        if done or cur:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(K["acc"]))
            p.drawEllipse(c, 9, 9)
            if done:
                p.setPen(QPen(QColor("#06120A"), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPolyline(QPolygonF([c + QPointF(-4, 0), c + QPointF(-1, 3), c + QPointF(4, -3)]))
            else:
                p.setPen(QColor("#06120A"))
                p.setFont(ui_font(8, QFont.Bold))
                p.drawText(QRectF(c.x() - 9, c.y() - 9, 18, 18), Qt.AlignCenter, str(self.num))
        else:
            p.setPen(QPen(QColor("#4A564B"), 1))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, 8, 8)
            p.setPen(QColor(K["dim"] if self.state != "future" else K["disabled"]))
            p.setFont(ui_font(7.5, QFont.DemiBold))
            p.drawText(QRectF(c.x() - 9, c.y() - 9, 18, 18), Qt.AlignCenter, str(self.num))
        col = K["text"] if (cur or done) else (K["dim"] if self.state != "future" else K["disabled"])
        p.setPen(QColor(col))
        p.setFont(ui_font(9, QFont.DemiBold if cur else QFont.Medium))
        p.drawText(QRectF(c.x() + 16, 0, self.width(), self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.label)

    def enterEvent(self, e):
        self.update()

    def leaveEvent(self, e):
        self.update()


class ModelPicker(QFrame):
    """Rozbalovací seznam modelů s hledáním (pro hodně modelů – záložky by se nevešly)."""
    picked = Signal(int)
    context = Signal(int, object)
    added = Signal()

    def __init__(self, names, active, parent=None):
        super().__init__(parent, Qt.Popup)
        from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setObjectName("ModelPicker")
        self.setStyleSheet("#ModelPicker { background: %s; border: 1px solid %s; border-radius: 5px; }"
                           "QListWidget { background: transparent; border: none; outline: none; }"
                           "QListWidget::item { padding: 2px 6px; min-height: 22px; border-radius: 3px; color: %s; }"
                           "QListWidget::item:selected { background: %s; color: %s; }"
                           "QListWidget::item:hover { background: %s; }"
                           % (K["panel"], K["line"], K["muted"], K["sel"], K["text"], K["panel2"]))
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(6)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Hledat model…  (%d)" % len(names))
        self.filter.setClearButtonEnabled(True)
        v.addWidget(self.filter)
        self.list = QListWidget()
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for i, n in enumerate(names):
            it = QListWidgetItem(("●  " if i == active else "     ") + n)
            it.setData(Qt.UserRole, i)
            it.setToolTip(n)
            if i == active:
                f = it.font()
                f.setBold(True)
                it.setFont(f)
            self.list.addItem(it)
        self.list.setCurrentRow(active)
        v.addWidget(self.list, 1)
        add = QPushButton("Nový model")
        add.setIcon(icon("plus", K["muted"], 14))
        add.clicked.connect(lambda: (self.close(), self.added.emit()))
        v.addWidget(add)
        fm = QFontMetrics(self.list.font())
        w = max([fm.horizontalAdvance(n) for n in names] + [160]) + 70
        self.setFixedWidth(min(w, 420))
        rh = max(self.list.sizeHintForRow(0), 24) if len(names) else 24
        self.list.setFixedHeight(min(rh * len(names) + 6, 380))
        self.adjustSize()
        self.filter.textChanged.connect(self._filter)
        self.filter.returnPressed.connect(self._choose_current)
        self.list.itemClicked.connect(lambda it: self._choose(it))
        self.list.itemActivated.connect(lambda it: self._choose(it))
        self.list.customContextMenuRequested.connect(self._ctx)
        self.filter.installEventFilter(self)

    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        if obj is self.filter and e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Down, Qt.Key_Up):
            rows = [r for r in range(self.list.count()) if not self.list.item(r).isHidden()]
            if rows:
                cur = self.list.currentRow()
                k = rows.index(cur) if cur in rows else -1
                k = min(k + 1, len(rows) - 1) if e.key() == Qt.Key_Down else max(k - 1, 0)
                self.list.setCurrentRow(rows[k])
            return True
        return super().eventFilter(obj, e)

    def popup_below(self, w):
        p = w.mapToGlobal(w.rect().bottomLeft())
        self.move(p.x(), p.y() + 4)
        self.show()
        self.filter.setFocus()

    def _filter(self, text):
        t = text.strip().lower()
        first = None
        for r in range(self.list.count()):
            it = self.list.item(r)
            hide = bool(t) and t not in it.toolTip().lower()
            it.setHidden(hide)
            if not hide and first is None:
                first = r
        if first is not None:
            self.list.setCurrentRow(first)

    def _choose_current(self):
        it = self.list.currentItem()
        if it is not None and not it.isHidden():
            self._choose(it)

    def _choose(self, it):
        self.close()
        self.picked.emit(int(it.data(Qt.UserRole)))

    def _ctx(self, pos):
        it = self.list.itemAt(pos)
        if it is not None:
            g = self.list.viewport().mapToGlobal(pos)
            self.close()
            self.context.emit(int(it.data(Qt.UserRole)), g)


class Toolbar(QWidget):
    stageClicked = Signal(str)
    modelClicked = Signal(int)
    modelContext = Signal(int, object)
    addModel = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Toolbar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(52)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(6)
        self.models_box = QWidget()
        self.models_box.setObjectName("SegGroup")
        self.models_box.setAttribute(Qt.WA_StyledBackground, True)
        self.models_box.setFixedHeight(36)
        self.models_lay = QHBoxLayout(self.models_box)
        self.models_lay.setContentsMargins(3, 3, 3, 3)
        self.models_lay.setSpacing(2)
        self.model_names, self.model_active = [], 0
        self.prev_btn = self._nav_btn("‹", "Předchozí model (Ctrl+PgUp)", -1)
        self.model_btn = QPushButton()
        self.model_btn.setProperty("seg", True)
        self.model_btn.setCursor(Qt.PointingHandCursor)
        self.model_btn.setIcon(icon("chev", K["muted"], 13))
        self.model_btn.setLayoutDirection(Qt.RightToLeft)       # šipka vpravo od názvu
        self.model_btn.setMinimumWidth(110)
        self.model_btn.setToolTip("Přepnout model – seznam s hledáním. Pravým tlačítkem: přejmenovat, duplikovat, smazat")
        self.model_btn.clicked.connect(self.open_picker)
        self.model_btn.setContextMenuPolicy(Qt.CustomContextMenu)
        self.model_btn.customContextMenuRequested.connect(
            lambda pos: self.modelContext.emit(self.model_active, self.model_btn.mapToGlobal(pos)))
        self.next_btn = self._nav_btn("›", "Další model (Ctrl+PgDown)", 1)
        self.add_btn = QToolButton()
        self.add_btn.setIcon(icon("plus", K["muted"], 15))
        self.add_btn.setProperty("flat", True)
        self.add_btn.setFixedSize(30, 28)
        self.add_btn.setToolTip("Nový model (Ctrl+M)")
        self.add_btn.clicked.connect(self.addModel)
        for w in (self.prev_btn, self.model_btn, self.next_btn, self.add_btn):
            self.models_lay.addWidget(w)
        lay.addWidget(self.models_box)
        lay.addStretch(1)
        self.steps, self.dashes = {}, []
        for i, (key, label) in enumerate(STAGES):
            b = StepButton(i + 1, label)
            b.clicked.connect(lambda _=False, k=key: self.stageClicked.emit(k))
            if key in FUTURE:
                b.setToolTip("Připravujeme")
            self.steps[key] = b
            lay.addWidget(b)
            if i < len(STAGES) - 1:
                c = QFrame()
                c.setFixedSize(6, 1)
                c.setStyleSheet("background: #2E382F;")
                lay.addWidget(c)
                self.dashes.append(c)
        lay.addStretch(1)
        self.rules_btn = QPushButton("Pravidla")
        self.rules_btn.setIcon(icon("shield", K["dim"], 15))
        self.rules_btn.setCursor(Qt.PointingHandCursor)
        self.rules_btn.setToolTip("Kontrola pravidel (Ctrl+R)")
        self.opt_btn = QPushButton("Optimalizace")
        self.opt_btn.setIcon(icon("flow", K["disabled"], 15))
        self.opt_btn.setEnabled(False)
        self.opt_btn.setToolTip("Optimalizace pomocí CFD – připravujeme")
        self.cfd_btn = QPushButton("CFD chlazení")
        self.cfd_btn.setIcon(icon("flow", K["chan"], 15))
        self.cfd_btn.setCursor(Qt.PointingHandCursor)
        self.cfd_btn.setToolTip("CFD samotné chladicí soustavy: průtok a teplo bez vnějšího obtékání")
        self.cfd_btn.hide()
        lay.addWidget(self.rules_btn)
        lay.addWidget(self.opt_btn)
        lay.addWidget(self.cfd_btn)
        lay.addWidget(vsep())
        self.undo_btn = icon_button("undo", "Zpět (Ctrl+Z)")
        self.redo_btn = icon_button("redo", "Znovu (Ctrl+Y)")
        lay.addWidget(self.undo_btn)
        lay.addWidget(self.redo_btn)

    def set_rules_state(self, status, nf, nw):
        col = {"ok": K["acc"], "warn": K["amber"], "fail": K["red"]}.get(status, K["dim"])
        self.rules_btn.setIcon(icon("shield", col, 15))
        n = nf if nf else nw
        self.rules_btn.setText("Pravidla" + ("  %d" % n if n else ""))
        tip = "Všechna pravidla splněna" if status == "ok" else (
            "Porušená pravidla: %d, varování: %d" % (nf, nw))
        self.rules_btn.setToolTip(tip + " (Ctrl+R)")
        self.fit()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit()

    def fit(self):
        """V úzkém okně se schová nehotová Optimalizace, zkrátí název modelu a nakonec zmizí čárky mezi kroky, ať se
        nic nepřekrývá."""
        name = self.model_names[self.model_active] if 0 <= self.model_active < len(self.model_names) else ""
        fm = QFontMetrics(self.model_btn.font())
        for opt, dashes, room in ((True, True, 220), (False, True, 220), (False, True, 110), (False, False, 110),
                                  (False, False, 60)):
            self.opt_btn.setVisible(opt)
            for d in self.dashes:
                d.setVisible(dashes)
            self.model_btn.setText(fm.elidedText(name, Qt.ElideMiddle, room))
            self.model_btn.setMinimumWidth(max(110 if dashes else 80, self.model_btn.sizeHint().width()))
            self.models_box.updateGeometry()
            if self.layout().minimumSize().width() <= self.width():
                break

    def _nav_btn(self, text, tip, step):
        b = QPushButton(text)
        b.setProperty("seg", True)
        b.setFixedWidth(26)
        b.setStyleSheet("font-size: 17px; padding: 0 0 2px 0; color: %s;" % K["muted"])
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.clicked.connect(lambda: self.step_model(step))
        return b

    def step_model(self, step):
        n = len(self.model_names)
        if n > 1:
            self.modelClicked.emit((self.model_active + step) % n)

    def set_models(self, names, active):
        self.model_names, self.model_active = list(names), active
        name = names[active] if 0 <= active < len(names) else ""
        self.fit()
        self.model_btn.setToolTip("Model %s (%d/%d) – klikni pro seznam s hledáním. Pravým tlačítkem: přejmenovat, "
                                  "duplikovat, smazat" % (name, active + 1, len(names)))
        for b in (self.prev_btn, self.next_btn):
            b.setEnabled(len(names) > 1)

    def open_picker(self):
        pk = ModelPicker(self.model_names, self.model_active, self)
        pk.picked.connect(self.modelClicked)
        pk.context.connect(self.modelContext)
        pk.added.connect(self.addModel)
        pk.popup_below(self.model_btn)

    def set_stages(self, active, done):
        for key, b in self.steps.items():
            if key in FUTURE:
                b.set_state("future")
            elif key == active:
                b.set_state("current")
            elif key in done:
                b.set_state("done")
            else:
                b.set_state("pending")


# ====================================================================== historie
LANE_COLORS = [K["acc"], K["teal"], K["lime"], "#7FB7A8", "#C6D67A"]


class HistoryView(QWidget):
    nodeClicked = Signal(int)
    nodeContext = Signal(int, object)
    nodeDoubleClicked = Signal(int)
    RH = 40

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.rows, self.lane = [], {}
        self.setMouseTracking(True)
        self._hover = -1
        self._warn = icon("warn", K["amber"], 13, 2).pixmap(13, 13)
        ctrl.historyChanged.connect(self.rebuild)
        ctrl.modelsChanged.connect(self.rebuild)
        ctrl.platformChanged.connect(self.rebuild)

    def rebuild(self):
        nodes = sorted(self.ctrl.model["nodes"].values(), key=lambda n: n["id"])
        self.lane = {}
        max_lane = 0
        for n in nodes:
            par = n["parent"]
            if par is None:
                self.lane[n["id"]] = 0
                continue
            first = self.ctrl.children(par)[0]["id"]
            if first == n["id"] and par in self.lane:
                self.lane[n["id"]] = self.lane[par]
            else:
                max_lane += 1
                self.lane[n["id"]] = max_lane
        dr = self.ctrl.draft
        if dr is not None:
            base = dr["base"]
            row = {"id": -1, "parent": base, "type": "draft", "title": "Neuloženo", "changed": False, "data": dr["data"]}
            if self.ctrl.children(base):
                max_lane += 1
                self.lane[-1] = max_lane
            else:
                self.lane[-1] = self.lane.get(base, 0)
            nodes = nodes + [row]
        self.rows = nodes
        self.max_lane = max_lane
        self.setMinimumHeight(self.RH * len(nodes) + 4)
        self.updateGeometry()
        self.update()

    def lane_x(self, lane):
        return 16 + 16 * lane

    def text_x(self):
        return self.lane_x(min(self.max_lane, 6)) + 22

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(K["panel"]))
        if not self.rows:
            return
        row_of = {n["id"]: i for i, n in enumerate(self.rows)}
        cur = self.ctrl.model["current"]
        cy = lambda i: self.RH * i + self.RH / 2
        for i, n in enumerate(self.rows):
            r = QRectF(6, self.RH * i, self.width() - 12, self.RH)
            if n["id"] == cur:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(K["sel"]))
                p.drawRoundedRect(r, 4, 4)
            elif i == self._hover:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(K["panel2"]))
                p.drawRoundedRect(r, 4, 4)
        # hrany
        for n in self.rows:
            if n["parent"] is None or n["parent"] not in row_of:
                continue
            lp, lc = self.lane[n["parent"]], self.lane[n["id"]]
            ip, ic = row_of[n["parent"]], row_of[n["id"]]
            col = QColor(LANE_COLORS[lc % len(LANE_COLORS)])
            pen = QPen(col, 1.6)
            if n["id"] == -1:
                pen.setDashPattern([3, 3])
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            xp, xc = self.lane_x(min(lp, 6)), self.lane_x(min(lc, 6))
            path = QPainterPath(QPointF(xp, cy(ip)))
            if lp == lc:
                path.lineTo(xc, cy(ic))
            else:
                yb = cy(ip) + self.RH * 0.75
                path.cubicTo(QPointF(xp, cy(ip) + self.RH * 0.45), QPointF(xc, cy(ip) + self.RH * 0.35), QPointF(xc, yb))
                path.lineTo(xc, cy(ic))
            p.drawPath(path)
        tx = self.text_x()
        for i, n in enumerate(self.rows):
            lane = self.lane[n["id"]]
            col = QColor(LANE_COLORS[lane % len(LANE_COLORS)])
            c = QPointF(self.lane_x(min(lane, 6)), cy(i))
            if n["id"] == -1:
                r = QRectF(6, self.RH * i + 1, self.width() - 12, self.RH - 2)
                pen = QPen(QColor("#344035"), 1)
                pen.setDashPattern([3, 3])
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r, 4, 4)
                p.setPen(QPen(col, 1.8))
                p.setBrush(QColor(K["panel"]))
                p.drawEllipse(c, 5, 5)
            elif n["id"] == cur:
                p.setPen(QPen(QColor(K["sel"]), 3))
                p.setBrush(col)
                p.drawEllipse(c, 6, 6)
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(c, 4.5, 4.5)
            meta = self._meta(n)
            p.setFont(mono_font(8))
            fm = p.fontMetrics()
            mw = fm.horizontalAdvance(meta)
            p.setPen(QColor(K["dim"]))
            p.drawText(QRectF(self.width() - 14 - mw, self.RH * i, mw, self.RH), Qt.AlignVCenter, meta)
            right = self.width() - 14 - mw - 6
            if n.get("changed"):
                p.drawPixmap(int(right - 13), int(cy(i) - 6.5), self._warn)
                right -= 19
            f = ui_font(9.2, QFont.DemiBold if n["id"] == cur else QFont.Medium)
            f.setItalic(n["id"] == -1)
            p.setFont(f)
            p.setPen(QColor(K["muted"] if n["id"] == -1 else K["text"]))
            title = p.fontMetrics().elidedText(n["title"], Qt.ElideRight, int(right - tx))
            p.drawText(QRectF(tx, self.RH * i, right - tx, self.RH), Qt.AlignVCenter, title)

    def _meta(self, n):
        if n["type"] == "platform":
            return "STEP"
        if n["type"] == "draft":
            return "rozpracováno"
        short = {"side": "bok", "plan": "půd", "sections": "průř", "channels": "kan", "layout": "díly", "arches": "podb",
                 "experiments": "exp"}
        return " · ".join(short[k] for k in short if k in n.get("data", {}))

    def _row_at(self, pos):
        i = int(pos.y() // self.RH)
        return i if 0 <= i < len(self.rows) else -1

    def mouseMoveEvent(self, e):
        i = self._row_at(e.position())
        if i != self._hover:
            self._hover = i
            self.update()
        if 0 <= i < len(self.rows) and self.rows[i].get("changed"):
            self.setToolTip("Změněno v předchozím kroku – geometrie je přepočítaná")
        else:
            self.setToolTip("")

    def leaveEvent(self, e):
        self._hover = -1
        self.update()

    def mousePressEvent(self, e):
        i = self._row_at(e.position())
        if i < 0:
            return
        nid = self.rows[i]["id"]
        if nid == -1:
            return
        if e.button() == Qt.LeftButton:
            self.nodeClicked.emit(nid)
        elif e.button() == Qt.RightButton:
            self.nodeClicked.emit(nid)
            self.nodeContext.emit(nid, e.globalPosition().toPoint())

    def mouseDoubleClickEvent(self, e):
        i = self._row_at(e.position())
        if i >= 0 and e.button() == Qt.LeftButton and self.rows[i]["id"] != -1:
            self.nodeDoubleClicked.emit(self.rows[i]["id"])


# ====================================================================== vrstvy
DESIGN_LAYERS = [("body", "Karoserie", K["secc"]), ("side", "Boční obrys", K["acc"]), ("plan", "Půdorys", K["teal"]),
                 ("sections", "Průřezy", K["amber"]), ("channels", "Kanály", K["chan"])]
PART_LAYERS = [("podvozek", K["wood"]), ("kola", K["wheel"]), ("interier", K["inter"]), ("heatbox", K["heat"]),
               ("drzaky", K["holder"]), ("ostatni", K["holder"])]


class LayersPanel(QWidget):
    toggled = Signal(str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 6)
        self.lay.setSpacing(0)
        self._on, self._off = icon("eye", K["dim"], 15), icon("eyeoff", "#4A564B", 15)

    def set_visible(self, key, on):
        """Nastaví oko vrstvy (jako klik na něj – vyšle toggled)."""
        eye = getattr(self, "eyes", {}).get(key)
        if eye is not None and eye.isChecked() != bool(on):
            eye.setChecked(bool(on))

    def build(self, platform):
        self.eyes = {}
        while self.lay.count():
            w = self.lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        cats = {p.category for p in platform.parts} if platform else set()
        items = [(k, n, c) for k, n, c in DESIGN_LAYERS]
        items += [(k, CATEGORY_LABELS[k], c) for k, c in PART_LAYERS if k in cats]
        items.append(("limits", "Hranice pravidel", K["red"]))
        for key, name, col in items:
            row = QWidget()
            row.setFixedHeight(30)
            h = QHBoxLayout(row)
            h.setContentsMargins(14, 0, 8, 0)
            h.setSpacing(10)
            sw = QFrame()
            sw.setFixedSize(9, 9)
            sw.setStyleSheet("background: %s; border-radius: 2px;" % col)
            lab = QLabel(name)
            eye = QToolButton()
            eye.setCheckable(True)
            eye.setChecked(True)
            eye.setProperty("flat", True)
            eye.setStyleSheet("QToolButton{border:none;background:transparent;min-height:0;padding:0}")
            eye.setIcon(self._on)
            eye.setFixedSize(24, 24)
            eye.setToolTip("Zobrazit / skrýt")
            eye.toggled.connect(lambda on, k=key, b=eye, l=lab: self._toggle(k, on, b, l))
            self.eyes[key] = eye
            h.addWidget(sw)
            h.addWidget(lab, 1)
            h.addWidget(eye)
            self.lay.addWidget(row)

    def _toggle(self, key, on, btn, lab):
        btn.setIcon(self._on if on else self._off)
        lab.setStyleSheet("color: %s;" % (K["text"] if on else K["dim"]))
        self.toggled.emit(key, on)


# ====================================================================== pás průřezů
class SectionStrip(QWidget):
    selected = Signal(int)
    addRequested = Signal()
    removeRequested = Signal(int)
    TW, TH = 72, 70

    def __init__(self, ctrl, vs, parent=None):
        super().__init__(parent)
        self.ctrl, self.vs = ctrl, vs
        self.setFixedHeight(96)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName("Panel")
        self.setMouseTracking(True)
        self.design = None
        ctrl.designChanged.connect(self._refresh)
        vs.changed.connect(self.update)

    def _refresh(self):
        if self.ctrl.platform is not None:
            self.design = self.ctrl.design()
        self.update()

    def _rects(self):
        n = 0 if self.design is None else len(self.design.st_u)
        w = min(self.TW, max((self.width() - 14 - 40 - 8) / max(n, 1) - 6, 30.0))      # víc průřezů = užší karty
        rects = [QRectF(14 + i * (w + 6), 13, w, self.TH) for i in range(n)]
        add = QRectF(14 + n * (w + 6), 13, 40, self.TH)
        return rects, add

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(K["panel"]))
        p.setPen(QColor(K["line"]))
        p.drawLine(0, 0, self.width(), 0)
        if self.design is None:
            return
        d = self.design
        rects, add = self._rects()
        secs = [d.ring(d.station_half(i)) for i in range(len(rects))]
        if secs:
            allp = np.vstack(secs)
            wmax = max(np.abs(allp[:, 0]).max() * 2, 1)
            z0, z1 = allp[:, 1].min(), allp[:, 1].max()
            sc = min((rects[0].width() - 16) / wmax, (self.TH - 26) / max(z1 - z0, 1))
        for i, r in enumerate(rects):
            sel = i == self.vs.station
            p.setPen(QPen(QColor(K["amber"] if sel else K["line"]), 1))
            p.setBrush(QColor("#1C1A10") if sel else Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
            cx, by = r.center().x(), r.top() + 6 + (z1 - z0) * sc
            poly = QPolygonF([QPointF(cx + y * sc, by - (z - z0) * sc) for y, z in secs[i]])
            auto = bool(d.stations[i].get("auto"))              # koncový průřez zatím jen přebírá tvar souseda
            p.setPen(QPen(qcolor(K["amber"] if sel else K["secc"], 1 if sel else 0.7), 1.5,
                          Qt.DashLine if auto else Qt.SolidLine))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(poly)
            p.setFont(mono_font(7.8, QFont.DemiBold))
            p.setPen(QColor(K["amber"] if sel else K["dim"]))
            p.drawText(QRectF(r.left(), r.bottom() - 18, r.width(), 14), Qt.AlignCenter, d.station_name(i))
        pen = QPen(QColor("#344035"), 1)
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(add.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        p.setPen(QPen(QColor(K["muted"]), 1.6))
        c = add.center()
        p.drawLine(c + QPointF(-6, 0), c + QPointF(6, 0))
        p.drawLine(c + QPointF(0, -6), c + QPointF(0, 6))

    def mousePressEvent(self, e):
        rects, add = self._rects()
        pos = e.position()
        if add.contains(pos) and e.button() == Qt.LeftButton:
            self.addRequested.emit()
            return
        for i, r in enumerate(rects):
            if r.contains(pos):
                self.selected.emit(i)
                if e.button() == Qt.RightButton:
                    from PySide6.QtWidgets import QMenu
                    m = QMenu(self)
                    act = m.addAction(remove_text(self.design, i), lambda i=i: self.removeRequested.emit(i))
                    act.setEnabled(can_remove(self.design, i))
                    m.exec(e.globalPosition().toPoint())
                return

    def mouseMoveEvent(self, e):
        rects, add = self._rects()
        hit = add.contains(e.position()) or any(r.contains(e.position()) for r in rects)
        self.setCursor(Qt.PointingHandCursor if hit else Qt.ArrowCursor)


def can_remove(d, i):
    """Smazat jde každý vlastní průřez, když v návrhu ještě nějaký zůstane; automatický koncový smazat nejde."""
    return not d.stations[i].get("auto") and len(d.real) > 1


def remove_text(d, i):
    return "Zrušit vlastní tvar" if is_end(d.stations[i]) else "Smazat průřez"


# ====================================================================== panel vlastností
class Field(QWidget):
    edited = Signal(float)

    def __init__(self, label, unit="", lo=-9999, hi=9999, step=1.0, decimals=1, slider=False, locked=False, scale=1.0):
        super().__init__()
        self.scale = scale
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 0, 14, 0)
        v.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.lab = QLabel(label)
        self.lab.setStyleSheet("color: %s;" % K["muted"])
        row.addWidget(self.lab, 1)
        if locked:
            lk = QLabel()
            lk.setPixmap(icon("lock", K["dim"], 13).pixmap(13, 13))
            lk.setToolTip("Odvozeno z obrysů")
            row.addWidget(lk)
        self.spin = QDoubleSpinBox()
        self.spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.spin.setRange(lo, hi)
        self.spin.setDecimals(decimals)
        self.spin.setSingleStep(step)
        self.spin.setAlignment(Qt.AlignRight)
        self.spin.setFixedWidth(78)
        self.spin.setKeyboardTracking(False)
        if locked:
            self.spin.setReadOnly(True)
            self.spin.setProperty("locked", True)
            self.spin.setFocusPolicy(Qt.NoFocus)
        guard_wheel(self.spin)
        self.spin.valueChanged.connect(self._spin)
        row.addWidget(self.spin)
        u = self.unit = QLabel(unit)
        u.setFixedWidth(24)
        u.setStyleSheet("color: %s; font-size: 11px;" % K["dim"])
        row.addWidget(u)
        rw = QWidget()
        rw.setFixedHeight(38)
        rw.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        v.addWidget(rw)
        self.slider = None
        if slider:
            self.slider = QSlider(Qt.Horizontal)
            self.slider.setRange(int(lo * 100), int(hi * 100))
            guard_wheel(self.slider)
            self.slider.valueChanged.connect(lambda val: self._slider(val / 100.0))
            v.addWidget(self.slider)
            v.addSpacing(6)
        self._block = False

    def _spin(self, val):
        if self._block:
            return
        if self.slider:
            self._block = True
            self.slider.setValue(int(round(val * 100)))
            self._block = False
        self.edited.emit(val / self.scale)

    def _slider(self, val):
        if self._block:
            return
        self._block = True
        self.spin.setValue(val)
        self._block = False
        self.edited.emit(val / self.scale)

    def set_value(self, val):
        self._block = True
        self.spin.setValue(val * self.scale)
        if self.slider:
            self.slider.setValue(int(round(val * self.scale * 100)))
        self._block = False

    def set_active(self, on):
        self.spin.setEnabled(on)
        if self.slider:
            self.slider.setEnabled(on)


class PanelPage(QWidget):
    def __init__(self, title, scroll=False):
        """scroll: obsah pod hlavičkou v posuvné oblasti (self.v je pak rozvržení obsahu). Bez ní se vyšší obsah než
        okno stlačí a pole se překryjí (Boční obrys po přidání přilepeného spodku a lemu blatníku, 21. 12. 2026)."""
        super().__init__()
        self.setObjectName("Panel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.v = outer
        head = QWidget()
        head.setFixedHeight(48)
        h = QHBoxLayout(head)
        h.setContentsMargins(14, 0, 14, 0)
        self.title = QLabel(title)
        self.title.setStyleSheet("font-size: 14px; font-weight: 600; color: %s;" % K["text"])
        self.right = QLabel("")
        self.right.setStyleSheet("font-family: %s; font-size: 11px; color: %s;" % (MONO, K["dim"]))
        h.addWidget(self.title)
        h.addStretch(1)
        h.addWidget(self.right)
        outer.addWidget(head)
        outer.addWidget(hline())
        if scroll:
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            body = QWidget()
            body.setObjectName("Panel")
            body.setAttribute(Qt.WA_StyledBackground, True)
            self.v = QVBoxLayout(body)
            self.v.setContentsMargins(0, 0, 0, 0)
            self.v.setSpacing(0)
            sa.setWidget(body)
            outer.addWidget(sa, 1)
        self.v.addSpacing(8)

    def buttons(self, *btns):
        w = button_row(*btns)
        self.v.addWidget(w)
        return w


def plain_background(page):
    """Jednolité pozadí panelu i pod poli, řádky tlačítek a bloky."""
    for w in page.findChildren(QWidget):
        if type(w) is QWidget or isinstance(w, (Field, TailBlock, NoseBlock, LineBlock, OutlineBlock, ArchesBlock,
                                                LayoutBlock)):
            w.setObjectName("Panel")
            w.setAttribute(Qt.WA_StyledBackground, True)


def button_row(*btns):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(14, 10, 14, 10)
    h.setSpacing(6)
    for b in btns:
        h.addWidget(b)
    h.addStretch(1)
    return w


def value_rows(v, names):
    """Řádky jméno – hodnota do rozložení v: {klíč: QLabel hodnoty}."""
    out = {}
    for key, name in names:
        row = QHBoxLayout()
        row.setContentsMargins(14, 4, 14, 4)
        lab, val = QLabel(name), QLabel("")
        lab.setStyleSheet("color: %s;" % K["muted"])
        row.addWidget(lab, 1)
        row.addWidget(val)
        v.addLayout(row)
        out[key] = val
    return out


def show_value(lab, text, bad):
    lab.setText(text)
    lab.setStyleSheet("color: %s; font-family: %s;" % (K["amber"] if bad else K["acc"], MONO))


def sub_header(text):
    lab = QLabel(text)
    lab.setStyleSheet("color: %s; font-weight: 600; padding: 12px 14px 2px 14px;" % K["muted"])
    lab.setIndent(0)
    return lab


class LayoutBlock(QWidget):
    """Posun interiéru a heatboxu (v ose dané pohledem)."""
    fitClicked = Signal()          # tlačítko automatické opravy (interiér do karoserie)

    def __init__(self, ctrl, axes):
        super().__init__()
        self.ctrl, self.axes = ctrl, axes
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(hline())
        v.addWidget(sub_header("Rozmístění dílů"))
        self.fields = {}
        names = {"interier": "Interiér", "heatbox": "Heatbox"}
        for cat, ax in axes:
            f = Field("%s · posun %s" % (names[cat], "xyz"[ax]), "mm", -500, 500)
            if cat == "interier" and ax == 2:
                f.setToolTip("Zvednutí interiéru nad desku podvozku (0 = stojí na desce, níž ho nepustí kolize). "
                             "Zvednutý interiér musí být pevně spojený s karoserií.")
            f.edited.connect(lambda val, c=cat, a=ax: self._set(c, a, val))
            self.fields[(cat, ax)] = f
            v.addWidget(f)
        self.rot_fields = {}
        if any(cat == "heatbox" for cat, _ in axes):
            for ax in range(3):
                f = Field("Heatbox · otočení %s" % "xyz"[ax], "°", -180, 180, step=1.0)
                f.setToolTip("Otočení kolem osy %s auta středem heatboxu. Otáčet jde i kroužky ve 3D "
                             "(Otočit heatbox, R) nebo pravým tlačítkem na heatboxu." % "xyz"[ax])
                f.edited.connect(lambda val, a=ax: self._set_rot(a, val))
                self.rot_fields[ax] = f
                v.addWidget(f)
        # interiér drží ve středu auta; mimo něj může být jen ve starším projektu
        self.mid_lab = _hint("")
        self.mid_btn = text_button("Vystředit interiér")
        self.mid_btn.clicked.connect(lambda: self.ctrl.center_part("interier"))
        mw = QWidget()
        ml = QHBoxLayout(mw)
        ml.setContentsMargins(14, 0, 14, 8)
        ml.addWidget(self.mid_btn)
        ml.addStretch(1)
        self.mid_row = mw
        v.addWidget(self.mid_lab)
        v.addWidget(mw)
        self.lock = QCheckBox("Kanály zamčené k heatboxu")
        self.lock.setToolTip("Při posunu a otočení heatboxu jde s ním celá chladicí soustava – volné konce i body "
                             "trasy kanálů.")
        self.lock.setStyleSheet("padding: 6px 14px;")
        self.lock.toggled.connect(lambda val: self.ctrl.set_hb_lock(val))
        v.addWidget(self.lock)
        hint = QLabel("Díly lze posouvat i tažením v pohledu (v Boku a Čele i nahoru – interiér jde zvednout nad "
                      "desku). Interiér drží ve středu auta. Heatbox, interiér a podvozek se nesmí protínat – díl se "
                      "zastaví v dotyku.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: %s; font-size: 11px; padding: 6px 14px;" % K["dim"])
        v.addWidget(hint)
        # interiér se nevejde do karoserie: automatická oprava a její výsledek
        self.fit_lab = QLabel()
        self.fit_lab.setWordWrap(True)
        self.fit_btn = text_button("Opravit")
        self.fit_btn.setToolTip(TIP)
        self.fit_btn.clicked.connect(self.fitClicked)
        fw = QWidget()
        fl = QHBoxLayout(fw)
        fl.setContentsMargins(14, 0, 14, 8)
        fl.addWidget(self.fit_btn)
        fl.addStretch(1)
        self.fit_row = fw
        v.addWidget(self.fit_lab)
        v.addWidget(fw)
        self.set_fit("")
        # kolize ve starším projektu / po změně platformy (z kontroly pravidel)
        self.col_lab = QLabel()
        self.col_lab.setWordWrap(True)
        self.col_lab.setStyleSheet("color: %s; font-size: 11px; padding: 2px 14px 4px 14px;" % K["red"])
        self.col_btn = text_button("Odsunout díly z kolize", "warn")
        self.col_btn.setToolTip("Posune interiér a heatbox nejmenším posunem tak, aby se díly neprotínaly.")
        self.col_btn.clicked.connect(self._resolve)
        cw = QWidget()
        cl = QHBoxLayout(cw)
        cl.setContentsMargins(14, 0, 14, 8)
        cl.addWidget(self.col_btn)
        cl.addStretch(1)
        self.col_row = cw
        v.addWidget(self.col_lab)
        v.addWidget(cw)
        self.set_collisions([])

    def set_fit(self, text, button="", color="red"):
        """Vejde se interiér do karoserie? Text (prázdný = ano, nic neukazovat) a tlačítko opravy."""
        self.fit_lab.setText(text)
        self.fit_lab.setStyleSheet("color: %s; font-size: 11px; padding: 2px 14px 4px 14px;" % K[color])
        self.fit_lab.setVisible(bool(text))
        self.fit_btn.setText(button)
        self.fit_row.setVisible(bool(button))

    def set_collisions(self, items):
        """Kolize v návrhu [(díl, druhý díl, hloubka)] – upozornění a tlačítko k odsunutí."""
        from .collision import BAND, LABEL_GEN, LABELS
        if not items:
            self.col_lab.hide()
            self.col_row.hide()
            return
        txt = []
        for a, b, depth in items:
            how = ("o %.1f mm" % depth) if depth <= BAND else ("o víc než %.1f mm" % BAND)
            txt.append("%s zasahuje do %s %s." % (LABELS[a].capitalize(), LABEL_GEN.get(b, b), how.replace(".", ",")))
        self.col_lab.setText(" ".join(txt))
        self.col_lab.show()
        self.col_row.show()

    def _resolve(self):
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)           # hledání volné polohy trvá až pár sekund
        try:
            msg = self.ctrl.resolve_collisions()
        finally:
            QApplication.restoreOverrideCursor()
        if msg:
            self.ctrl.notice.emit(msg)

    def refresh(self, d):
        for (cat, ax), f in self.fields.items():
            f.set_value(float(d.layout.get(cat, np.zeros(3))[ax]))
        for ax, f in self.rot_fields.items():
            f.set_value(float(d.hb_rot[ax]))
        off = self.ctrl.off_center("interier", d)
        self.mid_lab.setText("Interiér je v tomto projektu %s mm mimo střed auta." % fmt(abs(off)))
        self.mid_lab.setVisible(abs(off) > 0.05)
        self.mid_row.setVisible(abs(off) > 0.05)
        self.lock.blockSignals(True)
        self.lock.setChecked(bool((d.data.get("layout") or {}).get("hb_lock")))
        self.lock.blockSignals(False)

    def _set_rot(self, ax, val):
        rot = [float(v) for v in self.ctrl.design().hb_rot]
        rot[ax] = round(val, 2)
        self.ctrl.rotate_part(rot, key="layout-rot-%d" % ax)

    def _set(self, cat, ax, val):
        lay = self.ctrl.design().layout
        off = [float(v) for v in lay.get(cat, np.zeros(3))]
        off[ax] = round(val, 1)
        self.ctrl.move_part(cat, off, key="layout-%s-%d" % (cat, ax))


class ArchesBlock(QWidget):
    """Podběhy kol: vtlačení boku karoserie kolem kol (kola musí být z boku vidět, mezera min. 2 mm)."""

    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(hline())
        v.addWidget(sub_header("Podběhy kol"))
        self.on = QCheckBox("Zapnuto")
        self.on.setStyleSheet("padding: 6px 14px;")
        self.on.toggled.connect(lambda val: self._set("enabled", bool(val)))
        v.addWidget(self.on)
        self.f_extra = Field("Rozšíření oblouku", "mm", 0, 60, step=0.5)
        self.f_gap = Field("Mezera u kola", "mm", 2, 30, step=0.5)
        self.f_lip = Field("Zaoblení hrany", "mm", 0.5, 30, step=0.5)
        self.f_fender = Field("Lem blatníku", "mm", 0, 40, step=0.5)
        self.f_fender.setToolTip("Pás kolem oblouku podběhu, ve kterém zůstane karoserie v plné šířce z půdorysu – kolo "
                                 "je pak zakryté i shora a zepředu. Dál od oblouku přejde tvar plynule do průřezů. "
                                 "0 = karoserie jen podle průřezů (bok nad kolem bývá užší než kolo).")
        for key, f in (("extra", self.f_extra), ("gap", self.f_gap), ("lip", self.f_lip), ("fender", self.f_fender)):
            f.edited.connect(lambda val, k=key: self._set(k, round(val, 1)))
            v.addWidget(f)

    def refresh(self, d):
        a = d.arches
        self.on.blockSignals(True)
        self.on.setChecked(bool(a.get("enabled", True)))
        self.on.blockSignals(False)
        self.f_extra.set_value(a["extra"])
        self.f_gap.set_value(a["gap"])
        self.f_lip.set_value(a["lip"])
        self.f_fender.set_value(float(a.get("fender", 0.0) or 0.0))
        for f in (self.f_extra, self.f_gap, self.f_lip, self.f_fender):
            f.set_active(bool(a.get("enabled", True)))

    def _set(self, k, val):
        self.ctrl.edit("arches", lambda data: data.__setitem__(k, val), key="arch-" + k)


class OutlineBlock(QWidget):
    """Vybraný bod bočního obrysu: poloha, přidání a smazání. V panelu Průřez (back) je místo průřezu."""

    def __init__(self, ctrl, vs, editor, back=False):
        super().__init__()
        self.ctrl, self.vs, self.editor = ctrl, vs, editor
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.fx = Field("x", "mm", -2000, 2000)
        self.fz = Field("z", "mm", -2000, 2000)
        self.add = text_button("Přidat bod", "plus")
        self.rem = text_button("Smazat bod", "trash")
        for w in (self.fx, self.fz, button_row(self.add, self.rem)):
            v.addWidget(w)
        if back:
            v.addWidget(_hint("Boční obrys určuje výšku všech průřezů, ty se mění s ním. Dvojklik na obrysu přidá bod."))
            v.addWidget(hline())
            self.back = text_button("Zpět na průřez")
            self.back.clicked.connect(lambda: vs.set(side_sel=None))
            v.addWidget(button_row(self.back))
        self.fx.edited.connect(lambda x: self._set(x=x))
        self.fz.edited.connect(lambda z: self._set(z=z))
        self.add.clicked.connect(self._add)
        self.rem.clicked.connect(lambda: editor.delete_selected("side"))

    def refresh(self, d):
        """Vyplní pole a vrátí jméno vybraného bodu do záhlaví panelu."""
        curve, i = self.vs.side_sel or ("top", None)
        pts = d.top if curve == "top" else d.bottom
        on = i is not None and i < len(pts)
        locked = on and glued_at(d, self.ctrl.platform, curve, pts[i][0])
        self.fx.set_active(on)
        self.fz.set_active(on and not locked)
        self.fz.setToolTip("Nad deskou leží přilepený spodek na spodní ploše podvozku; zvednout jde jen v přesahu "
                           "před a za deskou." if locked else "")
        self.rem.setEnabled(bool(on and 0 < i < len(pts) - 1))
        if not on:
            return ""
        self.fx.set_value(pts[i][0])
        self.fz.set_value(pts[i][1])
        return "%s · P%d" % ("horní" if curve == "top" else "spodní", i + 1)

    def _set(self, x=None, z=None):
        if self.vs.side_sel:
            curve, i = self.vs.side_sel
            d = self.ctrl.design()
            cx, cz = (d.top if curve == "top" else d.bottom)[i]
            put_side_point(self.ctrl, curve, i, cx if x is None else x, cz if z is None else z,
                           key="side-field-%s-%d" % (curve, i))     # bod na mezi: pole ukáže skutečnou hodnotu

    def _add(self):
        """Nový bod doprostřed za vybraný bod."""
        d = self.ctrl.design()
        curve, i = self.vs.side_sel or ("top", 0)
        x = (d.top if curve == "top" else d.bottom)[:, 0]
        i = min(i, len(x) - 2)
        self.editor.add_side_point(curve, float(x[i] + x[i + 1]) / 2)


class SidePanel(PanelPage):
    def __init__(self, ctrl, vs, editor):
        super().__init__("Boční obrys", scroll=True)
        self.ctrl, self.vs, self.editor = ctrl, vs, editor
        self.point = OutlineBlock(ctrl, vs, editor)
        self.v.addWidget(self.point)
        self.glue = QCheckBox("Spodek přilepený k podvozku")
        self.glue.setToolTip("Nad deskou leží spodek na spodní ploše podvozku a spodní body se posouvají jen podélně "
                             "(v x). V přesahu před a za deskou jdou spodní body zvednout (náběh, difuzor) – křivka "
                             "u hrany desky naváže vodorovně. Krajní spodní body jdou jen ven za hranu desky, nejvýš "
                             "na mez přesahu – spodek kryje celou desku a nejde pod ni.")
        self.glue.setStyleSheet("padding: 2px 14px 8px 14px;")
        self.glue.toggled.connect(self._set_glue)
        self.v.addWidget(self.glue)
        hint = QLabel("Body se zastaví na mezích: přesah nejvýš 20 mm před a za hranu podvozku, nic pod spodní plochu "
                      "podvozku. Krajní body horní a spodní křivky jsou nezávislé – čelo i záď mohou být šikmé. "
                      "Přilepený spodek jde zvednout jen v přesahu před a za deskou.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: %s; font-size: 11px; padding: 0 14px 6px 14px;" % K["dim"])
        self.v.addWidget(hint)
        self.v.addWidget(hline())
        self.v.addWidget(sub_header("Zaoblení konců"))
        self.f_rf = Field("Čelo nahoře", "mm", 0, 60, step=0.5)
        self.f_rl = Field("Čelo dole", "mm", 0, 60, step=0.5)
        self.f_rl.setToolTip("Dokud se nezmění, je stejné jako nahoře.")
        self.f_rr = Field("Záď", "mm", 0, 60, step=0.5)
        self.f_rf.edited.connect(lambda v: self.ctrl.edit("side", lambda d: d.__setitem__("round_front", round(v, 1)), key="side-rf"))
        self.f_rl.edited.connect(self._set_low)
        self.f_rr.edited.connect(lambda v: self.ctrl.edit("side", lambda d: d.__setitem__("round_rear", round(v, 1)), key="side-rr"))
        self.v.addWidget(self.f_rf)
        self.v.addWidget(self.f_rl)
        self.v.addWidget(self.f_rr)
        self.nose = text_button("Zaoblit a zjemnit příď")
        self.nose.setToolTip(NOSE_TIP)
        self.buttons(self.nose)
        self.nose_hint = _hint("")
        self.v.addWidget(self.nose_hint)
        self.arches = ArchesBlock(ctrl)
        self.v.addWidget(self.arches)
        self.layout_block = LayoutBlock(ctrl, [("interier", 0), ("interier", 2), ("heatbox", 0), ("heatbox", 2)])
        self.v.addWidget(self.layout_block)
        self.v.addStretch(1)
        plain_background(self)

    def refresh(self, d):
        self.layout_block.refresh(d)
        self.arches.refresh(d)
        self.f_rf.set_value(d.round_front)
        self.f_rl.set_value(d.round_front if d.round_low is None else d.round_low)
        self.f_rr.set_value(d.round_rear)
        e = edges(d)
        self.nose_hint.setText("Hrany přídě: nahoře %s, dole %s, boky %s." % tuple(
            size(e[k], True) for k in ("top", "low", "side")))
        self.glue.blockSignals(True)
        self.glue.setChecked(bool(d.data["side"].get("glue_bottom")))
        self.glue.blockSignals(False)
        self.right.setText(self.point.refresh(d))

    def _set_low(self, v):
        """Poloměr spodní hrany čela. Stejný jako horní = zase se mění s ní."""
        def put(d):
            if abs(v - float(d.get("round_front", 0.0))) < 0.05:
                d.pop("round_front_low", None)
            else:
                d["round_front_low"] = round(v, 1)
        self.ctrl.edit("side", put, key="side-rl")

    def _set_glue(self, on):
        bd = side_bounds(self.ctrl.platform)
        self.ctrl.edit("side", lambda data: glue_bottom(data, on, **bd))


class PlanPanel(PanelPage):
    def __init__(self, ctrl, vs, editor):
        super().__init__("Půdorys", scroll=True)
        self.ctrl, self.vs, self.editor = ctrl, vs, editor
        self.fx = Field("x", "mm", -2000, 2000)
        self.fy = Field("Pološířka", "mm", 0, 2000)
        self.v.addWidget(self.fx)
        self.v.addWidget(self.fy)
        self.add = text_button("Přidat bod", "plus")
        self.rem = text_button("Smazat bod", "trash")
        self.buttons(self.add, self.rem)
        self.over = _hint("")
        self.trim = text_button("Srovnat na bok podvozku")
        self.trim.clicked.connect(self._trim)
        self.v.addWidget(self.over)
        self.over_row = self.buttons(self.trim)
        self.layout_block = LayoutBlock(ctrl, [("interier", 0), ("heatbox", 0), ("heatbox", 1)])
        self.v.addWidget(self.layout_block)
        self.v.addStretch(1)
        plain_background(self)
        self.fx.edited.connect(lambda v: self._set(x=v))
        self.fy.edited.connect(lambda v: self._set(y=v))
        self.add.clicked.connect(self._add)
        self.rem.clicked.connect(lambda: editor.delete_selected("plan"))

    def refresh(self, d):
        self.layout_block.refresh(d)
        over = float(d.plan[:, 1].max()) - plan_limit(self.ctrl.platform)      # jen projekty z dřívějška
        self.over.setText("Půdorys přesahuje bok podvozku o %s mm." % fmt(over))
        self.over.setVisible(over > 0.05)
        self.over_row.setVisible(over > 0.05)
        i = self.vs.plan_sel
        on = i is not None and i < len(d.plan)
        self.fx.set_active(bool(on and 0 < i < len(d.plan) - 1))
        self.fy.set_active(on)
        self.rem.setEnabled(bool(on and 0 < i < len(d.plan) - 1))
        if on:
            u, y = d.plan[i]
            self.fx.set_value(float(d.x_of(u)))
            self.fy.set_value(y)
            self.right.setText("P%d" % (i + 1))
        else:
            self.right.setText("")

    def _set(self, x=None, y=None):
        i = self.vs.plan_sel
        if i is None:
            return
        d = self.ctrl.design()
        u0, y0 = d.plan[i]
        u = u0 if x is None else float(d.u_of(x))
        half = plan_limit(self.ctrl.platform)
        self.ctrl.edit("plan", lambda data: move_plan_point(data, i, u, y0 if y is None else y, half),
                       key="plan-field-%d" % i)

    def _trim(self):
        half = plan_limit(self.ctrl.platform)
        self.ctrl.edit("plan", lambda data: trim_plan(data, half))

    def _add(self):
        d = self.ctrl.design()
        i = self.vs.plan_sel if self.vs.plan_sel is not None else 0
        i = min(i, len(d.plan) - 2)
        u = (d.plan[i][0] + d.plan[i + 1][0]) / 2
        y, half = float(d.bhalf(d.x_of(u))), plan_limit(self.ctrl.platform)

        def fn(data):
            data["pts"].insert(i + 1, [round(u, 4), 1.0])
            move_plan_point(data, i + 1, u, y, half)
        self.ctrl.edit("plan", fn)
        self.vs.set(plan_sel=i + 1)


class NoseBlock(QWidget):
    """Zaoblení hran přídě (u průřezu přídě): poloměry měří nose.edges, tlačítko příď zaoblí (nose.soft_nose)."""

    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 6)
        v.setSpacing(0)
        v.addWidget(hline())
        v.addWidget(sub_header("Zaoblení přídě"))
        self.rows = value_rows(v, (("top", "Horní hrana"), ("low", "Spodní hrana"), ("side", "Boky v půdorysu")))
        self.fix = text_button("Zaoblit a zjemnit příď")
        self.fix.setToolTip(NOSE_TIP)
        v.addWidget(button_row(self.fix))
        self.note = _hint("")
        v.addWidget(self.note)

    def refresh(self, d):
        e = edges(d)
        for k, lab in self.rows.items():
            show_value(lab, size(e[k], k == "side"), e[k] < SOFT)
        note = obstacle(d, self.ctrl.platform, e["low"])
        if min(e["top"], e["side"]) < SOFT or (e["low"] < SOFT and not note):
            note = "Za %s hranou se proud snadno odtrhne. Čím větší poloměr, tím spíš zůstane přilnutý." % (
                "ostrou" if min(e.values()) < SHARP else "málo zaoblenou")
        self.note.setText(note or "Hrany jsou zaoblené, proud má zůstat přilnutý.")


class TailBlock(QWidget):
    """Odtržení proudu na zádi (u průřezu zádě): je hrana ostrá a zužuje se karoserie tak pozvolna, že proud vydrží až
    k ní? Sklony počítá Design.tail."""

    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 6)
        v.setSpacing(0)
        v.addWidget(hline())
        v.addWidget(sub_header("Odtržení proudu"))
        self.rows = value_rows(v, (("edge", "Hrana zádě"), ("roof", "Sklon střechy"), ("side", "Sklon boků"),
                                   ("bottom", "Sklon spodku")))
        self.fix = text_button("Pozvolný ostrý konec")
        self.fix.setToolTip("Zvedne obrys a rozšíří půdorys u zádě tak, aby se karoserie zužovala nejvýš o %.0f°\n"
                            "(boky za kolem o %.0f°), a zruší zaoblení hrany. Délka, příď ani největší výška\n"
                            "se nezmění." % (TAIL_MAX, SIDE_MAX))
        self.fix.clicked.connect(self._gentle)
        box = QHBoxLayout()
        box.setContentsMargins(14, 6, 14, 4)
        box.addWidget(self.fix)
        box.addStretch(1)
        v.addLayout(box)
        self.note = _hint("")
        v.addWidget(self.note)

    def refresh(self, d):
        r = d.round_rear_eff
        t = d.tail()
        most = {k: float(d.tail_max(k, t[k][1])) for k in ("roof", "side", "bottom")}
        steep = [k for k in most if t[k][0] > most[k] + 0.5]
        flat = t["face"][0] < FACE_MIN
        texts = {"edge": ("zaoblená R %s" % fmt(r) if r > 0 else ("stěna %.0f°" % t["face"][0] if flat else "ostrá"),
                          r > 0 or flat)}
        for k in most:
            texts[k] = ("%.0f / %.0f°" % (t[k][0], most[k]), k in steep)
            self.rows[k].setToolTip("Nejstrmější místo je na x %s mm. Proud spolehlivě drží do %.0f°, na bocích\n"
                                    "za zadním kolem do %.0f°." % (fmt(t[k][1]), TAIL_MAX, SIDE_MAX))
        for k, (text, bad) in texts.items():
            show_value(self.rows[k], text, bad)
        side, plan = d.tail_guide("top") or d.tail_guide("bottom"), d.tail_guide("plan")
        self.fix.setVisible(bool(r > 0 or side or plan))
        if steep:
            note = "Nad mezí se proud může odtrhnout už před hranou a místo odtržení se mění s rychlostí."
            if not (side or plan):
                note += " Příčinou jsou rozdíly mezi posledními průřezy."
            if "roof" in steep:
                note += " Strmější střechu můžou udržet vířiče (krok Experimenty)."
        elif r > 0:
            note = "Na zaoblené hraně se místo odtržení mění s rychlostí."
        elif flat:
            note = ("Zadní stěna je skoro vodorovná a proud na ní může chvílemi držet. Od %.0f° se odtrhne vždy na "
                    "její hraně." % FACE_MIN)
        else:
            note = "Proud má vydržet až k hraně a tam se čistě odtrhnout."
        self.note.setText(note)

    def _gentle(self):
        """Obrys, půdorys a hrana zádě podle geometry.gentle_tail; vrátí se jedním krokem zpět."""
        d, half, key = self.ctrl.design(), plan_limit(self.ctrl.platform), "tail-%.3f" % time.time()
        new = gentle_tail(d)
        if "plan" in new and max(float(q[1]) for q in new["plan"]["pts"]) > half:       # starší půdorys za mezí
            plan = deep(d.data["plan"])
            trim_plan(plan, half)
            new = dict({"plan": plan}, **gentle_tail(Design(dict(d.data, plan=plan))))
        for stage, data in new.items():
            self.ctrl.edit(stage, lambda d, data=data: (d.clear(), d.update(data)), key=key)


class LineBlock(QWidget):
    """Vybraná podélná čára: kudy po boku vede a poloha vybraného bodu. V panelu je místo průřezu."""

    def __init__(self, ctrl, vs, editor):
        super().__init__()
        self.ctrl, self.vs, self.editor = ctrl, vs, editor
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.f_q = Field("Místo na boku", "%", 0, 100, step=1, decimals=0, slider=True, scale=100.0)
        self.f_q.setToolTip("Kudy čára vede: 0 % = napojení na půdorys, 100 % = osa auta nahoře.")
        v.addWidget(self.f_q)
        v.addWidget(hline())
        self.head = sub_header("Bod")
        v.addWidget(self.head)
        self.fx = Field("Poloha x", "mm", -2000, 2000)
        self.fy = Field("Od osy auta", "mm", 0, 1000)
        self.fz = Field("Výška z", "mm", -1000, 2000)
        for f in (self.fx, self.fy, self.fz):
            v.addWidget(f)
        self.padd = text_button("Přidat bod", "plus")
        self.prem = text_button("Smazat bod", "trash")
        v.addWidget(button_row(self.padd, self.prem))
        v.addWidget(_hint("Bod táhněte myší nebo ve 3D za šipku osy, oba boky se mění stejně. Dvojklik na čáře přidá bod. "
                          "Plný bod drží svou polohu, i když se průřezy změní. Prázdný je volný a řídí se jimi."))
        v.addWidget(hline())
        self.back = text_button("Zpět na průřez")
        self.rem = text_button("Smazat čáru", "trash")
        self.rem.setToolTip("Karoserie se vrátí k tvaru podle samotných průřezů.")
        v.addWidget(button_row(self.back, self.rem))
        self.f_q.edited.connect(self._set_q)
        self.fx.edited.connect(lambda val: self._set(x=val))
        self.fy.edited.connect(lambda val: self._set(y=val))
        self.fz.edited.connect(lambda val: self._set(z=val))
        self.padd.clicked.connect(self._add)
        self.prem.clicked.connect(lambda: editor.delete_line())
        self.rem.clicked.connect(lambda: editor.delete_line(whole=True))
        self.back.clicked.connect(lambda: vs.set(line=None))

    def refresh(self, d):
        i, j = self.vs.line, self.vs.line_pt
        pts = d.lines[i]["knots"]
        self.f_q.set_value(d.lines[i]["q"])
        self.head.setText("Bod – klikněte na bod čáry" if j is None else "Bod %d z %d%s" % (
            j + 1, len(pts), " (volný)" if len(pts[j]) == 1 else ""))
        inner = j is not None and 0 < j < len(pts) - 1
        self.fx.set_active(inner)
        self.fx.setToolTip("" if j is None or inner else "Krajní bod leží na konci karoserie.")
        self.fy.set_active(j is not None)
        self.fz.set_active(j is not None)
        self.prem.setText("Smazat bod" if j is None or inner else "Uvolnit bod")
        self.prem.setEnabled(j is not None and (inner or len(pts[j]) > 1))
        if j is not None:
            for f, val in zip((self.fx, self.fy, self.fz), d.line_place(i, j)):
                f.set_value(float(val))

    def _set_q(self, q):
        i, d = self.vs.line, self.ctrl.design()
        line = d.moved_line(i, line_free(d.lines, line_col(q), skip=i))
        self.ctrl.edit("sections", lambda data: data["lines"].__setitem__(i, line), key="line-q-%d" % i)

    def _set(self, **to):
        """Bod do zadané polohy v jednom směru (x, y od osy auta, z), v ostatních zůstane."""
        i, j = self.vs.line, self.vs.line_pt
        if j is None:
            return
        P = self.ctrl.design().line_place(i, j)
        for k, val in to.items():
            P["xyz".index(k)] = val
        put_line_point(self.ctrl, i, j, P, key="line-pt-%d-%d" % (i, j), along="x" in to)

    def _add(self):
        """Nový bod doprostřed za vybraný bod; bez výběru, nebo když se tam nevejde, do nejdelší mezery."""
        i, j = self.vs.line, self.vs.line_pt
        u = [p[0] for p in self.ctrl.design().lines[i]["knots"]]
        gap = np.diff(u)
        k = len(gap) - 1 if j is None else min(j, len(gap) - 1)
        if j is None or gap[k] < 2 * LINE_DU:
            k = int(np.argmax(gap))
        if gap[k] < 2 * LINE_DU:
            self.editor.message.emit("Příliš blízko existujícímu bodu.")
            return
        self.editor.add_line_point(i, (u[k] + u[k + 1]) / 2)


SHAPE_KEYS = ("pts", "iw", "sharp", "line")       # co tvoří tvar průřezu (kopírování a vložení)


def _shape(s):
    return {k: [list(p) for p in s[k]] if k == "pts" else (list(s[k]) if k != "iw" else s[k])
            for k in SHAPE_KEYS if k in s}


class SectionsPanel(PanelPage):
    clipboard = None
    lineRequested = Signal()              # nová podélná čára (místo se vybere ve 3D)

    def __init__(self, ctrl, vs, editor):
        super().__init__("Průřez", scroll=True)
        self.ctrl, self.vs, self.editor = ctrl, vs, editor
        self.line, self.outline = LineBlock(ctrl, vs, editor), OutlineBlock(ctrl, vs, editor, back=True)
        self.sec = QWidget()                  # všechno o průřezu; s vybranou čárou nebo bodem obrysu je schované
        for w in (self.line, self.outline, self.sec):
            self.v.addWidget(w)
        self.v.addStretch(1)
        self.v = QVBoxLayout(self.sec)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(0)
        self.auto = _hint("")
        self.v.addWidget(self.auto)
        self.fx = Field("Poloha x", "mm", -2000, 2000)
        self.v.addWidget(self.fx)
        self.fh = Field("Výška v ose", "mm", 0, 2000, locked=True)
        self.fw = Field("Šířka", "mm", 0, 2000, locked=True)
        self.v.addWidget(self.fh)
        self.v.addWidget(self.fw)
        self.nose, self.tail = NoseBlock(ctrl), TailBlock(ctrl)
        self.v.addWidget(self.nose)
        self.v.addWidget(self.tail)
        self.v.addWidget(hline())
        self.pt_head = sub_header("Bod")
        self.v.addWidget(self.pt_head)
        self.fe = Field("Šířka (k půdorysu)", "%", 0, 100, step=1, decimals=1, scale=100.0)
        self.fz = Field("Výška (k obrysu)", "%", 0, 200, step=1, decimals=1, scale=100.0)
        self.v.addWidget(self.fe)
        self.v.addWidget(self.fz)
        self.c_edge = QCheckBox("Ostrá hrana v bodě")
        self.c_low = QCheckBox("Ostré spojení s bodem níž")
        self.c_up = QCheckBox("Ostré spojení s bodem výš")
        self.c_edge.setToolTip("Roh v tomto bodě, křivky k sousedním bodům zůstanou.")
        for c in (self.c_low, self.c_up):
            c.setToolTip("Rovná úsečka mezi body s rohy na obou koncích.")
        box = QVBoxLayout()
        box.setContentsMargins(14, 6, 14, 2)
        box.setSpacing(8)
        for c in (self.c_edge, self.c_low, self.c_up):
            box.addWidget(c)
        self.v.addLayout(box)
        self.padd = text_button("Přidat bod", "plus")
        self.prem = text_button("Smazat bod", "trash")
        self.buttons(self.padd, self.prem)
        self.same = text_button("Ostrost ve všech průřezech")
        self.same.setToolTip("Stejný bod všech průřezů se stejným počtem bodů dostane stejnou hranu a spojení –\n"
                             "podél auta vznikne jedna ostrá čára.")
        self.buttons(self.same)
        self.v.addWidget(hline())
        self.v.addWidget(sub_header("Celý průřez"))
        self.all_sharp = text_button("Vše ostře")
        self.all_smooth = text_button("Vše plynule")
        self.buttons(self.all_sharp, self.all_smooth)
        self.v.addWidget(hline())
        self.v.addWidget(sub_header("Průřezy"))
        self.add = text_button("Přidat průřez", "plus")
        self.rem = text_button("Smazat", "trash")
        self.buttons(self.add, self.rem)
        self.copy = text_button("Kopírovat tvar")
        self.paste = text_button("Vložit tvar")
        self.buttons(self.copy, self.paste)
        self.v.addWidget(hline())
        self.v.addWidget(sub_header("Podélné čáry"))
        self.line_list = QVBoxLayout()
        self.line_list.setContentsMargins(14, 6, 14, 0)
        self.line_list.setSpacing(4)
        self.v.addLayout(self.line_list)
        self.line_btns = []
        self.line_add = text_button("Přidat čáru", "plus")
        self.line_add.setToolTip("Čára podél celého auta, její body tvarují karoserii po délce. Kudy povede, vyberete ve 3D.")
        self.buttons(self.line_add)
        self.line_add.clicked.connect(self.lineRequested)
        self.v.addWidget(hline())
        self.v.addWidget(sub_header("Zjemnění"))
        self.f_blend = Field("Přechod do dalšího", "%", 0, 100, step=5, decimals=0, slider=True, scale=100.0)
        self.f_smooth = Field("Celý povrch", "%", 0, 100, step=5, decimals=0, slider=True, scale=100.0)
        self.v.addWidget(self.f_blend)
        self.v.addWidget(self.f_smooth)
        plain_background(self)
        self.f_blend.edited.connect(self._set_blend)
        self.f_smooth.edited.connect(self._set_smooth)
        self.fx.edited.connect(self._set_x)
        self.fe.edited.connect(lambda v: self._set_pt(eta=v))
        self.fz.edited.connect(lambda v: self._set_pt(zeta=v))
        self.c_edge.clicked.connect(lambda on: self._sharp(set_sharp, 0, on))
        self.c_low.clicked.connect(lambda on: self._sharp(set_link, -1, on))
        self.c_up.clicked.connect(lambda on: self._sharp(set_link, 0, on))
        self.same.clicked.connect(editor.sharp_same)
        self.all_sharp.clicked.connect(lambda: self._all(True))
        self.all_smooth.clicked.connect(lambda: self._all(False))
        self.padd.clicked.connect(self._add_point)
        self.prem.clicked.connect(lambda: editor.delete_selected("sections"))
        self.add.clicked.connect(self.add_station)
        self.rem.clicked.connect(lambda: self.remove_station(self.vs.station))
        self.copy.clicked.connect(self.copy_shape)
        self.paste.clicked.connect(self.paste_shape)

    def refresh(self, d):
        n = len(d.st_u)
        i = min(self.vs.station, n - 1)
        self.fx.set_active(n > 0)
        self.paste.setEnabled(SectionsPanel.clipboard is not None)
        k, side = self.vs.line, self.vs.line is None and self.vs.side_sel is not None
        self.line.setVisible(k is not None)
        self.outline.setVisible(side)
        self.sec.setVisible(k is None and not side)
        if k is not None:
            self.title.setText("Podélná čára %d" % (k + 1))
            self.right.setText("")
            self.line.refresh(d)
            return
        if side:
            self.title.setText("Boční obrys")
            self.right.setText(self.outline.refresh(d))
            return
        self._line_buttons(len(d.lines))
        if n == 0:
            return
        x = d.station_x(i)
        st = d.stations[i]
        end, auto = is_end(st), bool(st.get("auto"))
        self.title.setText({-1: "Průřez přídě", 1: "Průřez zádě"}.get(end) or "Průřez %s" % d.station_name(i))
        self.right.setText("x %s" % fmt(x))
        self.auto.setVisible(auto)
        if auto:
            self.auto.setText("Zatím má tvar průřezu %s. Úpravou dostane vlastní."
                              % d.station_name(1 if end < 0 else n - 2))
        self.fx.set_value(x)
        self.fx.set_active(not end)
        self.fx.setToolTip("Koncový průřez leží na konci karoserie. Ten se posouvá krajními body v Bočním obrysu."
                           if end else "")
        self.rem.setText(remove_text(d, i))
        self.rem.setEnabled(can_remove(d, i))
        self.f_smooth.set_value(d.smooth)
        self.f_blend.set_value(float(d.st_blend[i]))
        more = i < n - 1
        self.f_blend.set_active(more and not auto and not d.stations[i + 1].get("auto"))
        self.f_blend.lab.setText("Přechod %s → %s" % (d.station_name(i), d.station_name(i + 1)) if more
                                 else "Přechod do dalšího")
        _xt, zt, _xb, zb = d.ring_frame(x)
        self.fh.set_value(float(zt - zb))
        self.fw.set_value(float(2 * np.abs(d.station_envelope(i)[:, 0]).max()))
        for block, on in ((self.nose, end < 0), (self.tail, end > 0)):
            block.setVisible(on)
            if on:
                block.refresh(d)
        j = self.vs.sec_pt
        if j is not None and j >= len(st["pts"]):
            j = None
        fixed = j is None or j in (0, len(st["pts"]) - 1)
        self.fe.set_active(not fixed and j != st["iw"])
        self.fz.set_active(not fixed)
        self.prem.setEnabled(not fixed and j != st["iw"] and len(st["pts"]) > 4)
        low, up = link_range(d, i, j) if j is not None else (False, False)
        _sharp, line = section_flags(st)
        lines = (bool(low and line[j - 1]), bool(up and line[j]))
        for c, on, ok in ((self.c_edge, j is not None and bool(section_corners(st)[j]), not fixed and not any(lines)),
                          (self.c_low, lines[0], low), (self.c_up, lines[1], up)):
            c.setChecked(on)
            c.setEnabled(bool(ok))
        self.same.setEnabled(not fixed)
        flags = any(st.get(k) for k in ("sharp", "line"))
        self.all_sharp.setEnabled(not line.all())
        self.all_smooth.setEnabled(flags)
        if j is None:
            self.pt_head.setText("Bod – klikněte na bod v pohledu Čelo")
        else:
            kind = " (napojení na půdorys)" if j == st["iw"] else (" (napojení na obrys)" if fixed else "")
            self.pt_head.setText("Bod B%d%s" % (j + 1, kind))
            self.fe.set_value(st["pts"][j][0])
            self.fz.set_value(st["pts"][j][1])

    def _line_buttons(self, n):
        """Seznam podélných čar: klik čáru vybere."""
        while len(self.line_btns) > n:
            b = self.line_btns.pop()
            self.line_list.removeWidget(b)
            b.hide()
            b.deleteLater()
        while len(self.line_btns) < n:
            k = len(self.line_btns)
            b = QPushButton("Čára %d" % (k + 1))
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet("text-align: left;")
            b.clicked.connect(lambda _=False, k=k: self.vs.set(line=k))
            self.line_list.addWidget(b)
            self.line_btns.append(b)

    def _set_blend(self, val):
        i = self.vs.station

        def fn(data):
            st = sorted(data["stations"], key=lambda s: s["u"])
            data["stations"] = st
            st[i]["blend"] = round(float(val), 3)
        self.ctrl.edit("sections", fn, key="sec-blend-%d" % i)

    def _set_smooth(self, val):
        self.ctrl.edit("sections", lambda data: data.__setitem__("smooth", round(float(val), 3)), key="sec-smooth")

    def _set_x(self, x):
        d = self.ctrl.design()
        u = float(np.clip(d.u_of(x), 0.0, 1.0))
        i = self.vs.station
        box = {}
        self.ctrl.edit("sections", lambda data: box.__setitem__("i", set_station_u(data, i, u)), key="sec-u-%d" % i)
        if box.get("i", i) != i:
            self.vs.set(station=box["i"])

    def _set_pt(self, eta=None, zeta=None):
        d = self.ctrl.design()
        i, j = self.vs.station, self.vs.sec_pt
        if j is None:
            return
        e0, z0 = d.stations[i]["pts"][j]
        self.ctrl.edit("sections", lambda data: set_section_point(data, i, j, e0 if eta is None else eta,
                                                                    z0 if zeta is None else zeta), key="sec-pt-%d-%d" % (i, j))

    def _sharp(self, fn, shift, on):
        """Hrana v bodě (set_sharp) nebo spojení (set_link; shift −1 = s bodem níž)."""
        i, j = self.vs.station, self.vs.sec_pt
        if j is not None:
            self.ctrl.edit("sections", lambda data: fn(data, i, j + shift, on))

    def _all(self, on):
        i = self.vs.station
        self.ctrl.edit("sections", lambda data: set_all_sharp(data, i, on))

    def _add_point(self):
        d = self.ctrl.design()
        i = self.vs.station
        pts = d.stations[i]["pts"]
        j = self.vs.sec_pt if self.vs.sec_pt is not None else 0
        j = min(j, len(pts) - 2)
        mid = [(pts[j][0] + pts[j + 1][0]) / 2, (pts[j][1] + pts[j + 1][1]) / 2]

        def fn(data):
            data["stations"].sort(key=lambda s: s["u"])
            insert_point(data["stations"][i], j + 1, mid)
        self.ctrl.edit("sections", fn)
        self.vs.set(sec_pt=j + 1)

    def add_station(self):
        d = self.ctrl.design()
        n = len(d.st_u)
        i = min(self.vs.station, n - 1)
        if n == 0:
            u, src = 0.5, None
        elif i < n - 1:
            u, src = (d.st_u[i] + d.st_u[i + 1]) / 2, d.stations[i]
        else:
            u, src = (d.st_u[i] + (d.st_u[i - 1] if i > 0 else 0.0)) / 2, d.stations[i]
        import copy as _copy
        obj = _copy.deepcopy(src) if src else make_profile()
        obj.pop("auto", None)
        obj["u"] = round(float(u), 4)
        box = {}

        def fn(data):
            st = data["stations"]
            st.append(obj)
            st.sort(key=lambda s: s["u"])
            box["i"] = next(k for k, s in enumerate(st) if s is obj)

        self.ctrl.edit("sections", fn)
        self.vs.set(station=box["i"], sec_pt=None)

    def remove_station(self, i):
        d = self.ctrl.design()
        if not can_remove(d, i):
            return

        def fn(data):
            st = sorted(data["stations"], key=lambda s: s["u"])
            st.pop(i)
            data["stations"] = st

        self.ctrl.edit("sections", fn)
        self.vs.set(station=max(0, min(i, len(self.ctrl.design().st_u) - 1)), sec_pt=None)

    def copy_shape(self):
        d = self.ctrl.design()
        if len(d.stations):
            s = d.stations[min(self.vs.station, len(d.stations) - 1)]
            SectionsPanel.clipboard = _shape(s)
            self.paste.setEnabled(True)

    def paste_shape(self):
        cb = SectionsPanel.clipboard
        if cb is None:
            return
        i = self.vs.station

        def fn(data):
            st = sorted(data["stations"], key=lambda s: s["u"])
            data["stations"] = st
            for k in SHAPE_KEYS:
                st[i].pop(k, None)
            st[i].update(_shape(cb))
        self.ctrl.edit("sections", fn)
        self.vs.set(sec_pt=None)


# ====================================================================== kanály
def _sec_label(ch, k):
    t, _, src = ch.secs[k]
    if src[0] == "w":
        return "HB"
    if t <= 1e-6:
        return "Vstup"
    if t >= 1 - 1e-6:
        return "Výstup"
    return "P%d" % src[1]


class ChannelStrip(QWidget):
    """Průřezy vybraného kanálu po délce (vstup, vnitřní průřezy, výstup)."""
    selected = Signal(int)
    addRequested = Signal()
    removeRequested = Signal(int)
    TW, TH = 72, 70

    def __init__(self, ctrl, vs, parent=None):
        super().__init__(parent)
        self.ctrl, self.vs = ctrl, vs
        self.setFixedHeight(96)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName("Panel")
        self.setMouseTracking(True)
        self.ch = None
        ctrl.designChanged.connect(self._refresh)
        vs.changed.connect(self._refresh)

    def _refresh(self):
        self.ch = None
        if self.ctrl.platform is not None and self.isVisible():
            chs = self.ctrl.design().channels
            if chs:
                self.ch = chs[min(max(self.vs.ch, 0), len(chs) - 1)]
        self.update()

    def showEvent(self, e):
        self._refresh()
        super().showEvent(e)

    def _rects(self):
        n = 0 if self.ch is None else len(self.ch.secs)
        rects = [QRectF(14 + i * (self.TW + 6), 13, self.TW, self.TH) for i in range(n)]
        add = QRectF(14 + n * (self.TW + 6), 13, 40, self.TH)
        return rects, add

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(K["panel"]))
        p.setPen(QColor(K["line"]))
        p.drawLine(0, 0, self.width(), 0)
        ch = self.ch
        if ch is None:
            p.setPen(QColor(K["dim"]))
            p.drawText(self.rect().adjusted(16, 0, 0, 0), Qt.AlignVCenter,
                       "Zatím žádný kanál – v panelu vpravo zvolte Nový kanál a ve 3D klikněte na vstup a výstup.")
            return
        rects, add = self._rects()
        allp = np.vstack([q[1] for q in ch.secs])
        span = max(np.abs(allp).max() * 2, 1)
        sc = min((self.TW - 16) / span, (self.TH - 26) / span)
        cur = min(max(self.vs.ch_sec, 0), len(ch.secs) - 1)
        for i, r in enumerate(rects):
            sel = i == cur
            auto = ch.secs[i][2][0] == "w"
            p.setPen(QPen(QColor(K["amber"] if sel else K["line"]), 1))
            p.setBrush(QColor("#1C1A10") if sel else Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
            c = QPointF(r.center().x(), r.top() + 6 + span * sc / 2)
            poly = QPolygonF([c + QPointF(u * sc, -v * sc) for u, v in ch.secs[i][1]])
            col = K["amber"] if sel else (K["heat"] if auto else K["chan"])
            p.setPen(QPen(qcolor(col, 1 if sel else 0.75), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(poly)
            p.setFont(mono_font(7.8, QFont.DemiBold))
            p.setPen(QColor(K["amber"] if sel else K["dim"]))
            p.drawText(QRectF(r.left(), r.bottom() - 18, r.width(), 14), Qt.AlignCenter, _sec_label(ch, i))
        pen = QPen(QColor("#344035"), 1)
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(add.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        p.setPen(QPen(QColor(K["muted"]), 1.6))
        c = add.center()
        p.drawLine(c + QPointF(-6, 0), c + QPointF(6, 0))
        p.drawLine(c + QPointF(0, -6), c + QPointF(0, 6))

    def mousePressEvent(self, e):
        rects, add = self._rects()
        pos = e.position()
        if self.ch is not None and add.contains(pos) and e.button() == Qt.LeftButton:
            self.addRequested.emit()
            return
        for i, r in enumerate(rects):
            if r.contains(pos):
                self.selected.emit(i)
                src = self.ch.secs[i][2]
                if e.button() == Qt.RightButton and src[0] == "u" and 0 < self.ch.secs[i][0] < 1:
                    from PySide6.QtWidgets import QMenu
                    m = QMenu(self)
                    m.addAction("Smazat průřez", lambda i=i: self.removeRequested.emit(i))
                    m.exec(e.globalPosition().toPoint())
                return

    def mouseMoveEvent(self, e):
        rects, add = self._rects()
        hit = add.contains(e.position()) or any(r.contains(e.position()) for r in rects)
        self.setCursor(Qt.PointingHandCursor if hit else Qt.ArrowCursor)


def _hint(text):
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setStyleSheet("color: %s; font-size: 11px; padding: 4px 14px 6px 14px;" % K["dim"])
    return lab


class EndBlock(QWidget):
    """Vstup nebo výstup kanálu: připojení (volný bod / otvor heatboxu) a poloha."""
    portChosen = Signal(str, object)     # which, klíč otvoru nebo None
    coordEdited = Signal(str, int, float)
    pickRequested = Signal(str)
    modeChosen = Signal(str, str)         # which, "cut" | "scoop" | "naca"
    paramEdited = Signal(str, str, float)  # which, klíč, hodnota
    straightToggled = Signal(str, bool)    # which, narovnat kolmo ke stěně heatboxu

    def __init__(self, which, title):
        super().__init__()
        self.which = which
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(hline())
        v.addWidget(sub_header(title))
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(14, 4, 14, 4)
        h.setSpacing(6)
        lab = QLabel("Napojení")
        lab.setStyleSheet("color: %s;" % K["muted"])
        self.combo = QComboBox()
        guard_wheel(self.combo)
        self.combo.setMinimumWidth(170)
        self.combo.activated.connect(lambda i: self.portChosen.emit(self.which, self.combo.itemData(i)))
        h.addWidget(lab)
        h.addStretch(1)
        h.addWidget(self.combo)
        v.addWidget(row)
        self.f = []
        for ax in range(3):
            f = Field("xyz"[ax], "mm", -2000, 2000)
            f.edited.connect(lambda val, a=ax: self.coordEdited.emit(self.which, a, val))
            self.f.append(f)
            v.addWidget(f)
        self.pick = text_button("Určit ve 3D")
        self.pick.setToolTip("Klikněte ve 3D na karoserii nebo na otvor heatboxu (oranžový kroužek)")
        self.pick.clicked.connect(lambda: self.pickRequested.emit(self.which))
        w = QWidget()
        hb = QHBoxLayout(w)
        hb.setContentsMargins(14, 6, 14, 6)
        hb.addWidget(self.pick)
        hb.addStretch(1)
        v.addWidget(w)
        # typ otvoru v karoserii
        self.mode_row = QWidget()
        mh = QHBoxLayout(self.mode_row)
        mh.setContentsMargins(14, 4, 14, 4)
        mh.setSpacing(6)
        ml = QLabel("Otvor")
        ml.setStyleSheet("color: %s;" % K["muted"])
        self.mode = QComboBox()
        guard_wheel(self.mode)
        self.mode.setMinimumWidth(170)
        self.mode.addItem("Výřez v karoserii", "cut")
        self.mode.addItem("Sací hrdlo se stěnou", "scoop")
        if which == "a":
            self.mode.addItem("NACA – zapuštěné sání", "naca")
        self.mode.setToolTip("Výřez: kanál se jen vyřízne. Hrdlo: část kanálu nad karoserií dostane stěnu a stane se "
                             "součástí karoserie (sání jako u F-16). NACA: zapuštěná rampa v povrchu, z jejíhož hrdla vede kanál.")
        self.mode.activated.connect(lambda i: self.modeChosen.emit(self.which, self.mode.itemData(i)))
        mh.addWidget(ml)
        mh.addStretch(1)
        mh.addWidget(self.mode)
        v.addWidget(self.mode_row)
        self.f_wall = Field("Tloušťka stěny", "mm", 0.3, 10, step=0.1)
        self.f_wall.edited.connect(lambda val: self.paramEdited.emit(self.which, "wall", round(val, 2)))
        v.addWidget(self.f_wall)
        self.f_ang = Field("Úhel rampy", "°", 2, 25, step=0.5)
        self.f_ang.edited.connect(lambda val: self.paramEdited.emit(self.which, "naca_angle", round(val, 1)))
        v.addWidget(self.f_ang)
        self.mode_hint = _hint("")
        v.addWidget(self.mode_hint)
        # konec v otvoru heatboxu: rovný kus kolmo ze stěny, pak se kanál stáčí do své trasy
        self.straight_row = QWidget()
        sh = QHBoxLayout(self.straight_row)
        sh.setContentsMargins(14, 4, 14, 4)
        self.straight = QCheckBox("Narovnat kolmo ke stěně")
        self.straight.setToolTip("Zapnuto: kanál vede z otvoru nejdřív rovně kolmo ke stěně heatboxu, pak se stáčí "
                                 "do trasy.\nVypnuto: kanál jde do otvoru přímo šikmo (třeba z otvoru do otvoru "
                                 "sousední stěny u otočeného heatboxu). Průřez u stěny se zúží tak, aby šikmá "
                                 "trubka protnula stěnu přesně v kruhu otvoru.")
        self.straight.clicked.connect(lambda on: self.straightToggled.emit(self.which, bool(on)))
        sh.addWidget(self.straight)
        sh.addStretch(1)
        v.addWidget(self.straight_row)
        self.f_stub = Field("Rovný kus z otvoru", "mm", 0.5, 60, step=0.5)
        self.f_stub.setToolTip("Délka, o kterou kanál vede kolmo ze stěny heatboxu, než se stočí do trasy. "
                               "Výchozí 1,4 × poloměr otvoru (aspoň 6 mm). Krátký kus = kanál jde šikmo hned od otvoru; "
                               "u samotné stěny zůstává kolmý, aby průřez seděl na otvor.")
        self.f_stub.edited.connect(lambda val: self.paramEdited.emit(self.which, "stub", round(val, 2)))
        v.addWidget(self.f_stub)
        self.straight_hint = _hint("")
        v.addWidget(self.straight_hint)

    def refresh(self, ch, ports):
        keys = [None] + [p["key"] for p in ports]
        labels = ["Volný bod"] + ["Otvor heatboxu – %s" % p["label"] for p in ports]
        kind = ch.end_kind(self.which) if ch is not None else "free"
        if kind == "join":
            keys.append("__join__")
            labels.append("Větev z kanálu %s" % ch.join_parent(self.which))
        if [self.combo.itemData(i) for i in range(self.combo.count())] != keys or \
                [self.combo.itemText(i) for i in range(self.combo.count())] != labels:
            self.combo.blockSignals(True)
            self.combo.clear()
            for k, lab in zip(keys, labels):
                self.combo.addItem(lab, k)
            self.combo.blockSignals(False)
        port = ch.data[self.which].get("port") if ch is not None else None
        locked = ch is not None and ch.is_locked(self.which)
        self.combo.blockSignals(True)
        self.combo.setCurrentIndex(len(keys) - 1 if kind == "join" else (keys.index(port) if locked else 0))
        self.combo.blockSignals(False)
        self.combo.setEnabled(ch is not None)
        self.pick.setEnabled(ch is not None)
        if ch is None:
            for f in self.f:
                f.set_active(False)
            self.f_stub.setVisible(False)
            self.straight_row.setVisible(False)
            self.straight_hint.setVisible(False)
            return
        straight = ch.straight(self.which)
        if kind == "port":
            r = ch.end(self.which)[2]
            self.f_stub.set_value(ch.stub(self.which, r))
        self.straight_row.setVisible(kind == "port")
        self.straight.setChecked(straight)
        self.f_stub.setVisible(kind == "port" and straight)
        ang = ch.oblique(self.which)
        self.straight_hint.setText("" if ang is None else
                                   "Kanál vstupuje do otvoru pod úhlem %.0f° od kolmice. Průřez u stěny je zúžený na "
                                   "%.0f %% plochy otvoru, aby šikmá trubka seděla přesně na otvor." % (
                                       ang, 100 * np.cos(np.radians(ang))))
        self.straight_hint.setVisible(ang is not None)
        P = ch.end(self.which)[0]
        for ax, f in enumerate(self.f):
            f.set_value(float(P[ax]))
            f.set_active(not locked)
        free = kind == "free"
        mode = ch.end_mode(self.which)
        self.mode_row.setVisible(free)
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))
        self.mode.blockSignals(False)
        self.f_wall.setVisible(free and mode in ("scoop", "naca"))
        self.f_wall.lab.setText("Obruba nad hrdlem" if mode == "naca" else "Tloušťka stěny")
        self.f_wall.set_value(ch.wall(self.which))
        self.f_ang.setVisible(free and mode == "naca")
        self.f_ang.set_value(float(ch.data[self.which].get("naca_angle", 7.0)))
        if free and mode == "naca" and ch.naca is not None:
            self.mode_hint.setText("Rampa %s × %s mm, délka %s mm. Hrdlo má tvar průřezu Vstup – šířku a výšku "
                                   "upravíte v Půdorysu a Boku." % (fmt(ch.naca["W"]), fmt(ch.naca["H"]), fmt(ch.naca["L"])))
        elif free and mode == "scoop":
            self.mode_hint.setText("Vstup posuňte nad povrch (Bok) – část kanálu nad karoserií dostane stěnu a obrubu.")
        else:
            self.mode_hint.setText("")
        self.mode_hint.setVisible(bool(self.mode_hint.text()))


class ChannelsPanel(PanelPage):
    pickRequested = Signal(str)       # "new" | "a" | "b"
    pickCancelled = Signal()

    def __init__(self, ctrl, vs, editor):
        super().__init__("Kanály")
        self.ctrl, self.vs, self.editor = ctrl, vs, editor
        self.ch = None
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("Panel")
        body.setAttribute(Qt.WA_StyledBackground, True)
        self.b = QVBoxLayout(body)
        self.b.setContentsMargins(0, 0, 0, 0)
        self.b.setSpacing(0)
        sa.setWidget(body)
        self.v.addWidget(sa, 1)
        b = self.b
        # --- seznam kanálů
        self.list_box = QWidget()
        self.list_box.setObjectName("SegGroup")
        self.list_box.setAttribute(Qt.WA_StyledBackground, True)
        self.list_lay = QHBoxLayout(self.list_box)
        self.list_lay.setContentsMargins(3, 3, 3, 3)
        self.list_lay.setSpacing(2)
        self.list_btns, self._names = [], None
        lw = QWidget()
        lh = QHBoxLayout(lw)
        lh.setContentsMargins(14, 4, 14, 4)
        lh.addWidget(self.list_box)
        lh.addStretch(1)
        b.addWidget(lw)
        self.new_btn = text_button("Nový kanál", "plus", primary=True)
        self.new_btn.setToolTip("Ve 3D klikněte na místo vstupu vzduchu a potom na místo výstupu")
        self.del_btn = text_button("Smazat", "trash")
        self._row(self.new_btn, self.del_btn)
        self.pick_box = QWidget()
        pl = QHBoxLayout(self.pick_box)
        pl.setContentsMargins(14, 4, 14, 8)
        self.pick_label = QLabel("")
        self.pick_label.setWordWrap(True)
        self.pick_label.setStyleSheet("color: %s;" % K["amber"])
        self.pick_cancel = text_button("Zrušit")
        pl.addWidget(self.pick_label, 1)
        pl.addWidget(self.pick_cancel)
        self.pick_box.hide()
        b.addWidget(self.pick_box)
        self.empty = _hint("Kanál vede vzduch od vstupu k výstupu. Zvolte Nový kanál a ve 3D klikněte na karoserii "
                           "(nebo na oranžový otvor heatboxu) – nejdřív vstup, pak výstup. Vznikne rovná trubka "
                           "s kulatým průřezem, kterou pak tvarujete v pohledech Bok, Půdorys a Čelo.")
        b.addWidget(self.empty)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setStyleSheet("font-family: %s; font-size: 11px; color: %s; padding: 2px 14px 8px 14px;" % (MONO, K["dim"]))
        b.addWidget(self.info)
        outer = b
        self.detail_box = QWidget()
        b = self.b = QVBoxLayout(self.detail_box)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(0)
        outer.addWidget(self.detail_box)
        # --- symetrie a větvení
        b.addWidget(hline())
        b.addWidget(sub_header("Symetrie a větvení"))
        self.mirror = QCheckBox("Symetricky na obou stranách auta")
        self.mirror.setStyleSheet("padding: 6px 14px;")
        self.mirror.setToolTip("Kanál se zrcadlí podle osy auta (y → −y). Vypnutím vznikne samostatná kopie "
                               "na druhé straně, kterou lze tvarovat jinak.")
        self.mirror.toggled.connect(self._set_mirror)
        b.addWidget(self.mirror)
        self.br_y = text_button("Rozvětvit")
        self.br_y.setToolTip("Kanál končí ve vybraném bodě a dál pokračuje větev, zrcadlená na druhou stranu auta")
        self.br_t = text_button("Odbočka")
        self.br_t.setToolTip("Z vybraného bodu vyjde nová samostatná větev, kanál pokračuje beze změny")
        self.br_y.clicked.connect(lambda: self.branch(True))
        self.br_t.clicked.connect(lambda: self.branch(False))
        self._row(self.br_y, self.br_t)
        b.addWidget(_hint("Místo rozvětvení: vybraný bod trasy nebo průřez (jinak střed kanálu). "
                          "Vstup na ose auta se při výběru ve 3D přichytí na střed."))
        # --- konce
        self.end_a = EndBlock("a", "Vstup vzduchu")
        self.end_b = EndBlock("b", "Výstup vzduchu")
        for e in (self.end_a, self.end_b):
            e.portChosen.connect(self._set_port)
            e.modeChosen.connect(self._set_mode)
            e.paramEdited.connect(self._set_end_param)
            e.straightToggled.connect(self._set_straight)
            e.coordEdited.connect(self._set_end_coord)
            e.pickRequested.connect(self.pickRequested)
            b.addWidget(e)
        # --- trasa
        b.addWidget(hline())
        self.path_head = sub_header("Trasa")
        b.addWidget(self.path_head)
        b.addWidget(_hint("Tvar trubice z boku a z půdorysu: táhněte body trasy v pohledu Bok a Půdorys, "
                          "dvojklik přidá bod."))
        self.fp = []
        for ax in range(3):
            f = Field("xyz"[ax], "mm", -2000, 2000)
            f.edited.connect(lambda val, a=ax: self._set_path_coord(a, val))
            self.fp.append(f)
            b.addWidget(f)
        self.padd = text_button("Přidat bod", "plus")
        self.prem = text_button("Smazat bod", "trash")
        self._row(self.padd, self.prem)
        # --- průřez
        b.addWidget(hline())
        self.sec_head = sub_header("Průřez")
        b.addWidget(self.sec_head)
        self.f_t = Field("Poloha po délce", "%", 0, 100, step=1, decimals=1, scale=100.0)
        self.f_w = Field("Šířka", "mm", 0.5, 400, step=0.5)
        self.f_h = Field("Výška", "mm", 0.5, 400, step=0.5)
        self.f_area = Field("Plocha", "mm²", 0, 1e6, decimals=0, locked=True)
        for f in (self.f_t, self.f_w, self.f_h, self.f_area):
            b.addWidget(f)
        self.s_circle = text_button("Kruh")
        self.s_oval = text_button("Ovál")
        self.s_rect = text_button("Obdélník")
        for btn, kind in ((self.s_circle, "circle"), (self.s_oval, "oval"), (self.s_rect, "rect")):
            btn.clicked.connect(lambda _=False, k=kind: self._preset(k))
        self._row(self.s_circle, self.s_oval, self.s_rect)
        self.sec_sym = QCheckBox("Symetrický průřez (svislá osa)")
        self.sec_sym.setStyleSheet("padding: 4px 14px;")
        self.sec_sym.setToolTip("Upravuje se jen pravá polovina průřezu, levá se zrcadlí podle svislé osy středem průřezu")
        self.sec_sym.toggled.connect(self._set_sec_sym)
        b.addWidget(self.sec_sym)
        self.sadd = text_button("Přidat průřez", "plus")
        self.srem = text_button("Smazat", "trash")
        self._row(self.sadd, self.srem)
        b.addWidget(_hint("Tvar průřezu upravujte v pohledu Čelo (táhnout body, dvojklik přidá bod)."))
        # --- heatbox
        b.addWidget(hline())
        b.addWidget(sub_header("Obtékání heatboxu"))
        self.wrap = QCheckBox("Kanál obepíná celý heatbox")
        self.wrap.setStyleSheet("padding: 6px 14px;")
        self.wrap.setToolTip("Trubice vede kolem celé krychle heatboxu – v jejím místě vznikne průřez "
                             "kolem krychle s danou mezerou")
        self.wrap.toggled.connect(lambda on: self._set_wrap("on", bool(on)))
        b.addWidget(self.wrap)
        self.f_gap = Field("Mezera kolem krychle", "mm", 0.5, 60, step=0.5)
        self.f_wr = Field("Zaoblení rohů", "mm", 0, 40, step=0.5)
        self.f_gap.edited.connect(lambda val: self._set_wrap("gap", round(val, 1)))
        self.f_wr.edited.connect(lambda val: self._set_wrap("r", round(val, 1)))
        b.addWidget(self.f_gap)
        b.addWidget(self.f_wr)
        # poloha heatboxu a zámek soustavy (polohování importované soustavy přímo z Kanálů)
        self.hb_block = LayoutBlock(ctrl, [("heatbox", 0), ("heatbox", 1), ("heatbox", 2)])
        outer.addWidget(self.hb_block)
        outer.addStretch(1)
        self.new_btn.clicked.connect(lambda: self.pickRequested.emit("new"))
        self.del_btn.clicked.connect(self.delete_channel)
        self.pick_cancel.clicked.connect(self.pickCancelled)
        self.padd.clicked.connect(self._add_path_point)
        self.prem.clicked.connect(lambda: self._remove_path_point())
        self.sadd.clicked.connect(self.add_section)
        self.srem.clicked.connect(lambda: self.remove_section(self.vs.ch_sec))
        self.f_t.edited.connect(self._set_t)
        self.f_w.edited.connect(lambda val: self._set_size(w=val))
        self.f_h.edited.connect(lambda val: self._set_size(h=val))

    def _row(self, *btns):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(14, 6, 14, 6)
        h.setSpacing(6)
        for x in btns:
            h.addWidget(x)
        h.addStretch(1)
        self.b.addWidget(w)

    # ------------------------------------------------------------ stav
    def set_picking(self, text):
        self.pick_box.setVisible(bool(text))
        self.pick_label.setText(text or "")
        self.new_btn.setEnabled(not text)

    def _index(self, d):
        chs = d.channels
        if not chs:
            return None, None
        i = min(max(self.vs.ch, 0), len(chs) - 1)
        return i, chs[i]

    def _rebuild_list(self, names, cur):
        if names != self._names:
            for x in self.list_btns:
                x.setParent(None)
                x.deleteLater()
            self.list_btns = []
            for i, n in enumerate(names):
                btn = QPushButton(n)
                btn.setProperty("seg", True)
                btn.setCheckable(True)
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(lambda _=False, i=i: self.vs.set(ch=i, ch_item=None, ch_sec=0, ch_pt=None))
                self.list_lay.addWidget(btn)
                self.list_btns.append(btn)
            self._names = names
        for i, btn in enumerate(self.list_btns):
            btn.setChecked(i == cur)
        self.list_box.setVisible(bool(names))

    def refresh(self, d):
        self.hb_block.refresh(d)
        items = d.channel_data.get("items", [])
        ci, ch = self._index(d)
        self.ch = ch
        self._rebuild_list([c.get("name", "K") for c in items], ci)
        has = ch is not None
        self.empty.setVisible(not items)
        self.detail_box.setVisible(has)
        self.del_btn.setEnabled(bool(items))
        ports = (d.data.get("_platform") or {}).get("ports", [])
        self.end_a.refresh(ch, ports)
        self.end_b.refresh(ch, ports)
        for w in (self.padd, self.sadd, self.wrap, self.s_circle, self.s_oval, self.s_rect, self.mirror,
                  self.br_y, self.br_t):
            w.setEnabled(has)
        if not has:
            self.title.setText("Kanály")
            self.right.setText("")
            self.info.setText("")
            for f in self.fp + [self.f_t, self.f_w, self.f_h, self.f_area, self.f_gap, self.f_wr]:
                f.set_active(False)
            self.prem.setEnabled(False)
            self.srem.setEnabled(False)
            return
        self.title.setText("Kanál %s" % ch.name)
        self.mirror.blockSignals(True)
        self.mirror.setChecked(ch.mirror)
        self.mirror.blockSignals(False)
        self.right.setText("délka %s mm" % fmt(ch.length))
        A = ch.areas()
        self.info.setText("průřez vstup %d · výstup %d mm²\nnejužší místo %d mm²" % (A[0], A[-1], A.min()))
        # trasa
        it = self.vs.ch_item
        path = ch.data.get("path", [])
        on = bool(it and it[0] == "p" and it[1] < len(path))
        self.path_head.setText("Trasa – bod T%d" % (it[1] + 1) if on else "Trasa")
        for ax, f in enumerate(self.fp):
            f.set_active(on)
            if on:
                f.set_value(float(path[it[1]][ax]))
        self.prem.setEnabled(on)
        # průřez
        k = min(max(self.vs.ch_sec, 0), len(ch.secs) - 1)
        t, R, src = ch.secs[k]
        tg = section_target(d, ci, k)
        user = tg is not None
        tsec = d.channels[tg[0]].user_sections()[tg[1]] if user else None
        name = {"Vstup": "vstup", "Výstup": "výstup", "HB": "kolem heatboxu"}.get(_sec_label(ch, k), _sec_label(ch, k))
        if src[0] == "j":
            name += " (společný s %s)" % ch.linked(src[1])[0]
        self.sec_head.setText("Průřez – %s" % name)
        internal = src[0] == "u" and 0 < t < 1
        self.f_t.set_active(internal)
        self.f_t.set_value(t)
        self.sec_sym.blockSignals(True)
        self.sec_sym.setChecked(bool(user and tsec.get("sym")))
        self.sec_sym.blockSignals(False)
        self.sec_sym.setEnabled(user)
        w, h = (CH.shape_size(CH.sec_full(tsec)) if user else
                (float(R[:, 0].max() - R[:, 0].min()), float(R[:, 1].max() - R[:, 1].min())))
        self.f_w.set_value(w)
        self.f_h.set_value(h)
        self.f_w.set_active(user)
        self.f_h.set_active(user)
        self.f_area.set_value(abs(CH.poly_area(R)))
        for btn in (self.s_circle, self.s_oval, self.s_rect):
            btn.setEnabled(user)
        self.srem.setEnabled(internal)
        wr = ch.data.get("wrap") or {}
        hb = (d.data.get("_platform") or {}).get("hb_box") is not None
        self.wrap.blockSignals(True)
        self.wrap.setChecked(bool(wr.get("on")))
        self.wrap.blockSignals(False)
        self.wrap.setEnabled(hb)
        self.f_gap.set_value(float(wr.get("gap", 4.0)))
        self.f_wr.set_value(float(wr.get("r", 6.0)))
        self.f_gap.set_active(bool(wr.get("on")))
        self.f_wr.set_active(bool(wr.get("on")))

    # ------------------------------------------------------------ úpravy
    def _edit(self, fn, key=None):
        ci = min(max(self.vs.ch, 0), len(self.ctrl.design().channels) - 1)
        self.ctrl.edit("channels", lambda data: fn(data["items"][ci], data), key=key)

    def delete_channel(self):
        d = self.ctrl.design()
        if not d.channels:
            return
        ci = min(max(self.vs.ch, 0), len(d.channels) - 1)
        self.ctrl.edit("channels", lambda data: data["items"].pop(ci))
        self.vs.set(ch=max(0, ci - 1), ch_item=None, ch_sec=0, ch_pt=None)

    def _set_port(self, which, key):
        ch = self.ch
        if ch is None or key == "__join__":
            return
        P = [float(v) for v in ch.end(which)[0]]
        ports = {p["key"]: p for p in (self.ctrl.design().data.get("_platform") or {}).get("ports", [])}

        def fn(c, data):
            c[which]["p"] = [round(v, 2) for v in P]
            c[which]["port"] = key
            c[which].pop("join", None)
            if key in ports:
                secs = sorted(c["secs"], key=lambda q: q["t"])
                c["secs"] = secs
                sec = secs[0 if which == "a" else -1]
                sec["pts"] = CH.circle_pts(round(ports[key]["r"], 2))
                sec.pop("sym", None)
                sec.pop("axis", None)
        self._edit(fn)

    def _set_mode(self, which, mode):
        ch = self.ch
        if ch is None:
            return

        def fn(c, data):
            c[which]["mode"] = mode
            if mode == "naca":                # hrdlo NACA: zaoblený obdélník v rozměrech vstupu
                secs = sorted(c["secs"], key=lambda q: q["t"])
                c["secs"] = secs
                w, h = CH.shape_size(CH.sec_full(secs[0]))
                secs[0]["pts"] = CH.rect_pts(max(w, 6.0), max(min(h, 0.6 * w), 3.0), min(2.0, 0.3 * min(w, h)))
                secs[0].pop("sym", None)
                secs[0].pop("axis", None)
        self._edit(fn)

    def _set_end_param(self, which, key, val):
        self._edit(lambda c, data: c[which].__setitem__(key, float(val)), key="ch-%s-%s" % (which, key))

    def _set_straight(self, which, on):
        def fn(c, data):
            if on:
                c[which].pop("straight", None)
            else:
                c[which]["straight"] = False
        self._edit(fn)

    def _set_end_coord(self, which, ax, val):
        def fn(c, data):
            if not c[which].get("port"):
                c[which]["p"][ax] = round(float(val), 2)
        self._edit(fn, key="ch-end-%s-%d" % (which, ax))

    def _set_path_coord(self, ax, val):
        it = self.vs.ch_item
        if not it or it[0] != "p":
            return

        def fn(c, data):
            if it[1] < len(c["path"]):
                c["path"][it[1]][ax] = round(float(val), 2)
        self._edit(fn, key="ch-path-%d-%d" % (it[1], ax))

    def _add_path_point(self):
        ch = self.ch
        if ch is None:
            return
        it = self.vs.ch_item
        t0 = ch.t_of_knot(it) if it else None
        if t0 is None:
            t0 = 0.0
        later = [tk for tk in ch.knot_t if tk > t0 + 1e-6]
        t = (t0 + (later[0] if later else 1.0)) / 2
        P = [round(float(v), 2) for v in ch.frame_at(t)[0]]
        j = ch.path_insert_index(t)
        self._edit(lambda c, data: c["path"].insert(j, P))
        self.vs.set(ch_item=("p", j))

    def _remove_path_point(self):
        it = self.vs.ch_item
        if it and it[0] == "p":
            self._edit(lambda c, data: c["path"].pop(it[1]) if it[1] < len(c["path"]) else None)
            self.vs.set(ch_item=None)

    def _user_index(self):
        ch = self.ch
        if ch is None:
            return None
        k = min(max(self.vs.ch_sec, 0), len(ch.secs) - 1)
        src = ch.secs[k][2]
        return src[1] if src[0] == "u" else None

    def _target(self):
        d = self.ctrl.design()
        if not d.channels:
            return None
        ci = min(max(self.vs.ch, 0), len(d.channels) - 1)
        if d.channels[ci] is None:
            return None
        return section_target(d, ci, min(max(self.vs.ch_sec, 0), len(d.channels[ci].secs) - 1))

    def _edit_ci(self, ci, fn, key=None):
        self.ctrl.edit("channels", lambda data: fn(data["items"][ci], data), key=key)

    def _set_t(self, val):
        ku = self._user_index()
        if ku is None:
            return
        ci = min(max(self.vs.ch, 0), len(self.ctrl.design().channels) - 1)
        self.ctrl.edit("channels", lambda data: set_channel_sec_t(data, ci, ku, val), key="ch-t-%d" % ku)

    def _set_size(self, w=None, h=None):
        tg = self._target()
        if tg is None:
            return
        tci, ku = tg

        def fn(c, data):
            secs = sorted(c["secs"], key=lambda q: q["t"])
            c["secs"] = secs
            P = np.asarray(secs[ku]["pts"], float)
            F = np.asarray(CH.sec_full(secs[ku]), float)
            w0, h0 = CH.shape_size(F)
            cx = (F[:, 0].max() + F[:, 0].min()) / 2
            cy = (F[:, 1].max() + F[:, 1].min()) / 2
            fx = (w / w0) if (w is not None and w0 > 1e-6) else 1.0
            fy = (h / h0) if (h is not None and h0 > 1e-6) else 1.0
            secs[ku]["pts"] = [[round(cx + (x - cx) * fx, 3), round(cy + (y - cy) * fy, 3)] for x, y in P]
            if secs[ku].get("sym"):
                secs[ku]["axis"] = round(cx, 3)
        self._edit_ci(tci, fn, key="ch-size-%d-%d" % (tci, ku))

    def _preset(self, kind):
        tg = self._target()
        if tg is None:
            return
        tci, ku = tg

        def fn(c, data):
            secs = sorted(c["secs"], key=lambda q: q["t"])
            c["secs"] = secs
            P = np.asarray(CH.sec_full(secs[ku]), float)
            w, h = CH.shape_size(P)
            cx = (P[:, 0].max() + P[:, 0].min()) / 2
            cy = (P[:, 1].max() + P[:, 1].min()) / 2
            if kind == "circle":
                new = CH.circle_pts((w + h) / 4)
            elif kind == "oval":
                new = CH.ellipse_pts(w, h)
            else:
                new = CH.rect_pts(w, h)
            full = [[round(x + cx, 3), round(y + cy, 3)] for x, y in new]
            if secs[ku].get("sym"):
                secs[ku]["pts"], secs[ku]["axis"] = CH.make_sym(full)
            else:
                secs[ku]["pts"] = full
        self._edit_ci(tci, fn)
        self.vs.set(ch_pt=None)

    def add_section(self):
        ch = self.ch
        if ch is None:
            return
        k = min(max(self.vs.ch_sec, 0), len(ch.secs) - 1)
        if k >= len(ch.secs) - 1:
            k -= 1
        t = (ch.secs[k][0] + ch.secs[k + 1][0]) / 2
        if ch.wrap_t and ch.wrap_t[0] - 1e-6 <= t <= ch.wrap_t[1] + 1e-6:
            t = (ch.secs[k][0] + ch.wrap_t[0]) / 2 if k == 0 or ch.secs[k][0] < ch.wrap_t[0] else (ch.wrap_t[1] + ch.secs[k + 1][0]) / 2
        R = ch.section_curves([t])[0]
        pts = [[round(float(u), 3), round(float(v), 3)] for u, v in R[::4]]
        obj = {"t": round(float(t), 4), "pts": pts}

        def fn(c, data):
            c["secs"].append(obj)
            c["secs"].sort(key=lambda q: q["t"])
        self._edit(fn)
        d = self.ctrl.design()
        ch2 = d.channels[min(max(self.vs.ch, 0), len(d.channels) - 1)]
        idx = next((i for i, q in enumerate(ch2.secs) if abs(q[0] - obj["t"]) < 1e-6 and q[2][0] == "u"), 0)
        self.vs.set(ch_sec=idx, ch_pt=None, ch_item=None)

    def remove_section(self, k):
        ch = self.ch
        if ch is None or not 0 <= k < len(ch.secs):
            return
        t, _, src = ch.secs[k]
        if src[0] != "u" or not 0 < t < 1:
            return
        self._edit(lambda c, data: (c.__setitem__("secs", sorted(c["secs"], key=lambda q: q["t"])), c["secs"].pop(src[1])))
        self.vs.set(ch_sec=max(0, k - 1), ch_pt=None)

    def _set_sec_sym(self, on):
        tg = self._target()
        if tg is None:
            return
        tci, ku = tg

        def fn(c, data):
            c["secs"] = sorted(c["secs"], key=lambda q: q["t"])
            CH.set_sym(c["secs"][ku], bool(on))
        self._edit_ci(tci, fn)
        self.vs.set(ch_pt=None)

    def _set_mirror(self, on):
        ch = self.ch
        if ch is None:
            return
        ci = min(max(self.vs.ch, 0), len(self.ctrl.design().channels) - 1)

        def fn(data):
            c = data["items"][ci]
            if on:
                c["mirror"] = True
            elif c.get("mirror"):
                c["mirror"] = False
                data["items"].append(CH.mirrored_copy(c, CH.next_name(data["items"])))
        self.ctrl.edit("channels", fn)
        if not on:
            self.vs.changed.emit()

    def _fork_t(self):
        ch = self.ch
        it = self.vs.ch_item
        if it and it[0] == "p":
            t = ch.t_of_knot(it)
            if t is not None:
                return t
        k = min(max(self.vs.ch_sec, 0), len(ch.secs) - 1)
        t = ch.secs[k][0]
        return t if 0.02 < t < 0.98 else 0.5

    def branch(self, symmetric):
        ch = self.ch
        if ch is None:
            return
        ci = min(max(self.vs.ch, 0), len(self.ctrl.design().channels) - 1)
        t = self._fork_t()
        box = {}

        def fn(data):
            if symmetric:
                box["i"] = CH.branch_y(data["items"], ci, ch, t, True)
            else:
                box["i"] = CH.branch_t(data["items"], ci, ch, t)
        self.ctrl.edit("channels", fn)
        self.vs.set(ch=box["i"], ch_item=None, ch_sec=0, ch_pt=None)

    def _set_wrap(self, k, val):
        def fn(c, data):
            w = c.setdefault("wrap", {"on": False, "gap": 4.0, "r": 6.0})
            w[k] = val
        self._edit(fn, key="ch-wrap-" + k)


class PlaceholderPage(PanelPage):
    def __init__(self, title):
        super().__init__(title)
        lab = QLabel("Připravujeme")
        lab.setAlignment(Qt.AlignCenter)
        lab.setStyleSheet("color: %s; padding: 40px;" % K["dim"])
        self.v.addWidget(lab)
        self.v.addStretch(1)


# ====================================================================== kontrola pravidel
STATUS_COLORS = {"ok": K["acc"], "warn": K["amber"], "fail": K["red"]}


class RuleRow(QAbstractButton):
    def __init__(self, res, selected, parent=None):
        super().__init__(parent)
        self.res, self.selected = res, selected
        self.setFixedHeight(30)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(res.detail)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.selected:
            p.fillRect(self.rect(), QColor(K["sel"]))
        elif self.underMouse():
            p.fillRect(self.rect(), QColor(K["panel2"]))
        st = self.res.status
        col = QColor(STATUS_COLORS[st])
        c = QPointF(18, self.height() / 2)
        if st == "ok":
            p.setPen(QPen(col, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline(QPolygonF([c + QPointF(-4, 0), c + QPointF(-1, 3), c + QPointF(4, -3)]))
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(c, 4, 4)
        p.setPen(QColor(K["text"] if st != "ok" else K["muted"]))
        p.setFont(ui_font(9, QFont.DemiBold if st != "ok" else QFont.Medium))
        p.drawText(QRectF(34, 0, 150, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.res.title)
        p.setPen(QColor(STATUS_COLORS[st] if st != "ok" else K["dim"]))
        p.setFont(mono_font(8.5))
        p.drawText(QRectF(150, 0, self.width() - 164, self.height()), Qt.AlignVCenter | Qt.AlignRight, self.res.value)

    def enterEvent(self, e):
        self.update()

    def leaveEvent(self, e):
        self.update()


class RulesPopup(QFrame):
    """Výsledky kontroly pravidel: řádek na pravidlo, klik = zvýraznit porušení ve 3D/2D."""
    ruleClicked = Signal(str)
    highlightToggled = Signal(bool)
    fitClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Popup)
        self.setObjectName("RulesPopup")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#RulesPopup { background: %s; border: 1px solid #2C362D; }" % K["panel"])
        self.setFixedWidth(360)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(14, 10, 14, 8)
        t = QLabel("Kontrola pravidel")
        t.setFont(ui_font(9.5, QFont.DemiBold))
        hl.addWidget(t)
        hl.addStretch(1)
        self.sum_label = QLabel("")
        self.sum_label.setFont(mono_font(8.5))
        hl.addWidget(self.sum_label)
        v.addWidget(head)
        v.addWidget(hline())
        self.rows_box = QWidget()
        self.rows = QVBoxLayout(self.rows_box)
        self.rows.setContentsMargins(0, 4, 0, 4)
        self.rows.setSpacing(0)
        v.addWidget(self.rows_box)
        v.addWidget(hline())
        foot = QWidget()
        fl = QVBoxLayout(foot)
        fl.setContentsMargins(14, 8, 14, 10)
        fl.setSpacing(8)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setStyleSheet("color: %s;" % K["muted"])
        fl.addWidget(self.detail)
        self.fit_btn = text_button("Opravit")
        self.fit_btn.setToolTip(TIP)
        self.fit_btn.clicked.connect(self.fitClicked)
        fl.addWidget(self.fit_btn, 0, Qt.AlignLeft)
        self.hl_box = QCheckBox("Zvýraznit porušení v pohledech")
        self.hl_box.toggled.connect(self.highlightToggled)
        fl.addWidget(self.hl_box)
        v.addWidget(foot)
        self.results, self.focus = [], None

    def set_results(self, results, focus, highlight):
        self.results, self.focus = results, focus
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for r in results:
            row = RuleRow(r, r.key == focus)
            row.clicked.connect(lambda _=False, k=r.key: self.ruleClicked.emit(k))
            self.rows.addWidget(row)
        nf = sum(r.status == "fail" for r in results)
        nw = sum(r.status == "warn" for r in results)
        if nf or nw:
            parts = []
            if nf:
                parts.append("<span style='color:%s'>%d chyb%s</span>" % (K["red"], nf, "a" if nf == 1 else "y" if nf < 5 else ""))
            if nw:
                parts.append("<span style='color:%s'>%d varování</span>" % (K["amber"], nw))
            self.sum_label.setText(" · ".join(parts))
        else:
            self.sum_label.setText("<span style='color:%s'>vše v pořádku</span>" % K["acc"])
        sel = next((r for r in results if r.key == focus), None)
        if sel is None:
            bad = [r for r in results if r.status != "ok"]
            txt = ("Klikněte na pravidlo pro zvýraznění místa porušení." if bad
                   else "Model splňuje rozměrová pravidla ŠAC V (bod 5).")
        else:
            txt = sel.detail
        self.detail.setText(txt)
        self.fit_btn.setVisible(sel is not None and sel.key == "interier" and sel.status != "ok")
        self.hl_box.blockSignals(True)
        self.hl_box.setChecked(bool(highlight))
        self.hl_box.blockSignals(False)
        self.adjustSize()
