"""Barvy, styly a ikony aplikace (zeleno-černý vzhled podle návrhu)."""
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

K = dict(
    bg="#0B0D0B", vp="#080A08", panel="#111511", panel2="#171C17", line="#232B24", sel="#12261A",
    text="#E3E9E3", muted="#A2AEA2", dim="#8A968A", acc="#5CD88E", teal="#2FB3A0", lime="#A8C66C",
    amber="#E2B14A", red="#E2574C", wood="#5E5844", inter="#8FA08F", heat="#D68A4A",
    grid="#121812", grid2="#1A221B", wire="#3F5546", secc="#C8D8CC", wheel="#6A766A", holder="#4A554B",
    disabled="#56625A", menubar="#070907", chan="#5AB4E6", guide="#C58BEA",
)

FONT = "Inter, Segoe UI"
MONO = "JetBrains Mono, Consolas"

# barvy vrstev (3D i 2D)
LAYER_COLORS = {
    "body": K["secc"], "side": K["acc"], "plan": K["teal"], "sections": K["amber"],
    "podvozek": K["wood"], "kola": K["wheel"], "interier": K["inter"], "heatbox": K["heat"],
    "drzaky": K["holder"], "ostatni": K["holder"], "limits": K["red"], "channels": K["chan"],
}


def qcolor(name_or_hex, alpha=None):
    c = QColor(K.get(name_or_hex, name_or_hex))
    if alpha is not None:
        c.setAlphaF(alpha)
    return c


ICONS = {
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H10a6 6 0 0 0 0 12h3"/>',
    "branch": '<path d="M6 3v12"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M18 9a9 9 0 0 1-9 9"/>',
    "check": '<path d="M20 6L9 17l-5-5"/>',
    "warn": '<path d="M12 3l10 18H2z"/><path d="M12 10v4"/><path d="M12 17.5v.5"/>',
    "eye": '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="3"/>',
    "eyeoff": '<path d="M3 3l18 18"/><path d="M10.6 5.1A10 10 0 0 1 12 5c6 0 10 7 10 7a17 17 0 0 1-3.2 3.9"/><path d="M6.6 6.6A17 17 0 0 0 2 12s4 7 10 7a9.7 9.7 0 0 0 5.4-1.6"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "chev": '<path d="M6 9l6 6 6-6"/>',
    "reset": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
    "shield": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
    "flow": '<path d="M3 8h11a3 3 0 1 0-3-3"/><path d="M3 12h15a3 3 0 1 1-3 3"/><path d="M3 16h7"/>',
    "trash": '<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/>',
    "fit": '<path d="M4 9V4h5"/><path d="M20 9V4h-5"/><path d="M4 15v5h5"/><path d="M20 15v5h-5"/>',
    "ghost": '<path d="M5 20V10a7 7 0 0 1 14 0v10l-3-2-2 2-2-2-2 2-2-2z"/>',
    "split": '<rect x="3" y="4" width="18" height="16" rx="1"/><path d="M12 4v16"/>',
}


def icon(name, color=None, size=16, stroke=1.8):
    col = K.get(color, color) if color else K["muted"]
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="%s" '
           'stroke-width="%s" stroke-linecap="round" stroke-linejoin="round">%s</svg>') % (col, stroke, ICONS[name])
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    renderer.render(p, QRectF(0, 0, size * 2, size * 2))
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def stylesheet():
    k = K
    return f"""
* {{ font-family: {FONT}; font-size: 12px; }}
QWidget {{ background: {k['bg']}; color: {k['text']}; }}
QMenuBar {{ background: {k['menubar']}; border-bottom: 1px solid {k['line']}; padding: 2px 4px; }}
QMenuBar::item {{ background: transparent; color: {k['muted']}; padding: 6px 10px; border-radius: 3px; }}
QMenuBar::item:selected {{ background: {k['panel2']}; color: {k['text']}; }}
QMenu {{ background: {k['panel2']}; border: 1px solid #2C362D; padding: 4px; }}
QMenu::item {{ padding: 6px 28px 6px 14px; border-radius: 3px; color: {k['text']}; }}
QMenu::item:selected {{ background: {k['sel']}; }}
QMenu::item:disabled {{ color: {k['disabled']}; }}
QMenu::separator {{ height: 1px; background: {k['line']}; margin: 4px 6px; }}
QToolTip {{ background: {k['panel2']}; color: {k['text']}; border: 1px solid #2C362D; padding: 4px 6px; }}
#Panel {{ background: {k['panel']}; }}
#PanelHeader {{ background: {k['panel']}; color: {k['muted']}; font-weight: 600; }}
#Toolbar {{ background: {k['panel']}; border-bottom: 1px solid {k['line']}; }}
#ViewHeader {{ background: {k['panel']}; border-bottom: 1px solid {k['line']}; }}
#StatusBar {{ background: {k['menubar']}; border-top: 1px solid {k['line']}; }}
#StatusBar QLabel {{ background: transparent; color: {k['dim']}; font-family: {MONO}; font-size: 11px; }}
#Sep {{ background: {k['line']}; }}
QLabel {{ background: transparent; }}
QPushButton, QToolButton {{ background: transparent; border: 1px solid {k['line']}; border-radius: 4px; padding: 0 10px; min-height: 28px; color: {k['text']}; }}
QPushButton:hover, QToolButton:hover {{ background: {k['panel2']}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {k['sel']}; }}
QPushButton:checked, QToolButton:checked {{ background: {k['sel']}; border-color: {k['acc']}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {k['disabled']}; border-color: #1C231D; }}
QPushButton[flat="true"], QToolButton[flat="true"] {{ border: none; }}
QPushButton[seg="true"] {{ border: none; border-radius: 3px; min-height: 26px; color: {k['muted']}; padding: 0 10px; }}
QPushButton[seg="true"]:checked {{ background: {k['panel2']}; color: {k['text']}; font-weight: 600; }}
QPushButton[primary="true"] {{ background: {k['acc']}; color: #06120A; border-color: {k['acc']}; font-weight: 600; }}
QPushButton[primary="true"]:disabled {{ background: transparent; color: {k['disabled']}; border-color: #1C231D; }}
#SegGroup {{ border: 1px solid {k['line']}; border-radius: 5px; background: {k['panel']}; }}
QDoubleSpinBox, QLineEdit {{ background: {k['bg']}; border: 1px solid {k['line']}; border-radius: 3px; padding: 2px 6px; min-height: 22px;
    color: {k['text']}; font-family: {MONO}; selection-background-color: {k['sel']}; }}
QDoubleSpinBox:focus, QLineEdit:focus {{ border-color: {k['acc']}; }}
QDoubleSpinBox:disabled {{ color: {k['dim']}; background: transparent; }}
QDoubleSpinBox[locked="true"] {{ color: {k['dim']}; background: transparent; }}
QSlider::groove:horizontal {{ height: 3px; background: #243026; border: none; }}
QSlider::sub-page:horizontal {{ background: {k['acc']}; }}
QSlider::handle:horizontal {{ background: {k['text']}; width: 10px; height: 10px; margin: -4px 0; border-radius: 5px; }}
QSlider::handle:horizontal:disabled {{ background: {k['disabled']}; }}
QSlider::sub-page:horizontal:disabled {{ background: {k['disabled']}; }}
QCheckBox {{ background: transparent; color: {k['text']}; spacing: 8px; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid #4A564B; border-radius: 3px; background: {k['bg']}; }}
QCheckBox::indicator:checked {{ background: {k['acc']}; border-color: {k['acc']}; }}
QComboBox {{ background: {k['bg']}; border: 1px solid {k['line']}; border-radius: 3px; padding: 2px 8px; min-height: 22px; color: {k['text']}; }}
QComboBox:hover {{ border-color: #344035; }}
QComboBox:disabled {{ color: {k['dim']}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{ background: {k['panel2']}; border: 1px solid #2C362D; selection-background-color: {k['sel']}; color: {k['text']}; outline: 0; }}
QSplitter::handle {{ background: {k['line']}; }}
QScrollArea {{ border: none; background: {k['panel']}; }}
QScrollBar:vertical {{ background: {k['panel']}; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #2C362D; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: {k['panel']}; height: 8px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: #2C362D; border-radius: 4px; min-width: 24px; }}
QMessageBox, QInputDialog, QFileDialog, QDialog {{ background: {k['panel']}; }}
"""
