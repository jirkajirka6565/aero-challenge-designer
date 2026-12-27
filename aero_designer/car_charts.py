"""Stránky záložky Vyhodnocení výsledků, které se ukazují místo 3D pohledu: srovnání zaškrtnutých aut (tabulka a
grafy), průběh výpočtu, řezy na buňkách sítě a průtok kanály.

Čísla počítá car_eval, tady se jen ukazují. Která auta a jaká rychlost, drží car_results.Results.
"""
import html
import os
import traceback

import numpy as np
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QSplitter, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget)

from . import car_cfd as cc
from . import car_eval as ce
from . import cfd_results as cr
from .cooling_dialog import _table
from .theme import K, icon
from .widgets import segment

LEVEL = {"ok": K["acc"], "run": K["chan"], "warn": K["amber"], "fail": K["red"], "none": None}
# Barvy řad: pevné pořadí ověřené pro barvoslepost na tmavém podkladu. Stejná veličina má všude stejnou barvu.
COL = {"body": "#338ced", "chassis": "#e76624", "wheels": "#00a888", "cooling": "#d28e05", "Q": "#e24d8b",
       "Lf": "#0aac23", "Lr": "#9887ef", "total": K["secc"]}


def panel(name="Panel"):
    w = QWidget()
    w.setObjectName(name)
    return w


def tinted(ico, color):
    """Ikona přebarvená na jednu barvu (ikony matplotlibu jsou podle palety bílé)."""
    pm = ico.pixmap(48, 48)
    p = QPainter(pm)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(pm.rect(), QColor(color))
    p.end()
    return QIcon(pm)


def colored(item, level):
    if LEVEL.get(level):
        item.setForeground(QColor(LEVEL[level]))
    return item


# ====================================================================== pomůcky grafů
class Hover:
    """Bublina s hodnotou nad prvky grafu, které mají atribut tip."""

    def __init__(self, plot):
        self.canvas, self.marks, self.on = plot.canvas, [], None
        plot.canvas.mpl_connect("motion_notify_event", self.move)
        plot.canvas.mpl_connect("figure_leave_event", lambda _e: self._set(None))

    def clear(self):
        self.marks, self.on = [], None

    def add(self, mark, tip):
        mark.tip = tip
        self.marks.append(mark)

    def move(self, ev):
        self._set(next((m for m in reversed(self.marks) if m.axes is ev.inaxes and m.contains(ev)[0]), None))

    def _set(self, m):
        if m is not self.on:
            if self.on is not None:
                self.on.set_alpha(None)
            if m is not None:
                m.set_alpha(0.75)
            self.on = m
            self.canvas.draw_idle()
        if m is not None:
            QToolTip.showText(QCursor.pos(), m.tip, self.canvas)
        else:
            QToolTip.hideText()


class Crosshair:
    """Svislá čára u kurzoru ve všech grafech sloupce a bublina s hodnotami všech řad v dané iteraci."""

    def __init__(self, plot):
        self.canvas, self.cols, self.bg, self.last = plot.canvas, [], None, None
        plot.canvas.mpl_connect("draw_event", self._drawn)
        plot.canvas.mpl_connect("motion_notify_event", self.move)
        plot.canvas.mpl_connect("figure_leave_event", lambda _e: self._show(None))

    def clear(self):
        self.cols, self.bg, self.last = [], None, None

    def add(self, axes, it, text):
        """axes: grafy pod sebou, it: iterace vzorků, text(i): obsah bubliny."""
        lines = [ax.axvline(it[0], color=K["muted"], linewidth=1.0, animated=True, visible=False) for ax in axes]
        self.cols.append((axes, np.asarray(it, float), lines, text))

    def _drawn(self, _ev):
        self.bg = self.canvas.copy_from_bbox(self.canvas.figure.bbox)
        self.last = None

    def move(self, ev):
        for c, (axes, it, _l, _t) in enumerate(self.cols):
            if ev.inaxes in axes:
                self._show((c, int(np.argmin(np.abs(it - ev.xdata)))))
                return
        self._show(None)

    def _show(self, pos):
        if pos != self.last and self.bg is not None:
            self.last = pos
            self.canvas.restore_region(self.bg)
            if pos is not None:
                axes, it, lines, _t = self.cols[pos[0]]
                for ax, ln in zip(axes, lines):
                    ln.set_xdata([it[pos[1]]] * 2)
                    ln.set_visible(True)
                    ax.draw_artist(ln)
            self.canvas.blit(self.canvas.figure.bbox)
        if pos is not None:
            QToolTip.showText(QCursor.pos(), self.cols[pos[0]][3](pos[1]), self.canvas)
        else:
            QToolTip.hideText()


def message(plot, text):
    """Místo grafu jedna věta."""
    plot.fig.clear()
    plot.fig.text(0.5, 0.5, text, color=K["muted"], ha="center", va="center", fontsize=10)
    plot.canvas.draw_idle()
    plot.reset_nav()


def czech_ticks(*axis):
    """Čísla na osách s desetinnou čárkou."""
    from matplotlib.ticker import ScalarFormatter

    class Comma(ScalarFormatter):
        def __call__(self, x, pos=None):
            return super().__call__(x, pos).replace(".", ",")
    for a in axis:
        a.set_major_formatter(Comma(useOffset=False))


def axes_px(fig, W, H, x, y, w, h):
    """Osy s polohou v pixelech od levého horního rohu."""
    ax = fig.add_axes([x / W, 1.0 - (y + h) / H, max(w, 10) / W, max(h, 10) / H])
    cr.style_axes(ax)
    czech_ticks(ax.xaxis, ax.yaxis)
    return ax


def fit_labels(fig, texts, size, width):
    """(popisky zkrácené na šířku [px], šířka nejdelšího) – měří se písmem grafu, to je jiné než písmo aplikace."""
    probe, rend, out, wide = fig.text(0, 0, "", fontsize=size), fig.canvas.get_renderer(), [], 0.0

    def px(t):
        probe.set_text(t)
        return probe.get_window_extent(rend).width
    for t in texts:
        while px(t) > width and len(t) > 4:
            t = t.rstrip("…")[:-1].rstrip(" ·") + "…"
        out.append(t)
        wide = max(wide, px(t))
    probe.remove()
    return out, wide


def fit_text(art, texts, width):
    """Text v grafu: první z variant (od nejdelší), která se vejde na šířku [px]."""
    canvas = art.figure.canvas
    for t in texts:
        art.set_text(t)
        if art.get_window_extent(canvas.get_renderer()).width <= width * canvas.device_pixel_ratio:
            break


def fit_title(ax, texts, width):
    fit_text(ax.set_title("", color=K["text"], fontsize=9.5, loc="left", pad=22), texts, width)


def legend(ax, items):
    """Legenda nad grafem: [(barva, text)]."""
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(facecolor=c, label=t) for c, t in items], loc="lower left", bbox_to_anchor=(0.0, 1.0),
              ncols=len(items), frameon=False, fontsize=8, labelcolor=K["muted"], handlelength=0.9, handleheight=0.9,
              borderaxespad=0.15, borderpad=0.1, columnspacing=1.4, handletextpad=0.5)


# ====================================================================== konvergence
class ConvergenceChart:
    """Convergence study: malý graf pro každou veličinu. Vodorovně je velikost buněk (vpravo nekonečně jemná síť),
    svisle výsledek; pás je chyba sítě, která při porovnávání aut ještě nevadí. Bublina patří bodu nejblíž myši."""
    REACH = 18.0                 # [px] nejvzdálenější bod, ke kterému se myš ještě přichytí
    HEAD, HIGH = 28, 178         # [px] výška legendy a jednoho grafu i s popisky
    WIDE = {3: 190, 4: 215}      # [px] podle počtu sítí: užší grafy se rozdělí do dvou řad

    def __init__(self, plot):
        self.plot, self.marks, self.over, self.halo = plot, [], None, None        # marks: [(osy, x, y, bublina)]
        plot.canvas.wheelEvent = lambda e: e.ignore()              # kolečko posouvá stránku, na které graf je
        plot.canvas.mpl_connect("motion_notify_event", self._move)
        plot.canvas.mpl_connect("figure_leave_event", lambda _e: self._hover(None))

    def draw(self, data):
        """data: veličiny z vyhodnocení studie (car_study._chart)."""
        fig, W, n = self.plot.fig, self.plot.canvas.width(), len(data)
        fig.clear()
        self.marks, self.over, self.halo = [], None, None
        wide = self.WIDE[4 if max(len(d["h"]) for d in data) > 3 else 3]
        cols = n if W >= n * wide else (n + 1) // 2
        H = self.HEAD + self.HIGH * -(-n // cols)
        self.plot.setFixedHeight(H)
        for i, d in enumerate(data):
            w = W / cols - 40 - 18
            self._one(axes_px(fig, W, H, i % cols * W / cols + 40, self.HEAD + i // cols * self.HIGH + 38, w,
                              self.HIGH - 38 - 38), d, w)
        self._legend(fig, any(d["kind"] == "good" for d in data))
        self.plot.canvas.draw_idle()

    def _one(self, ax, d, w):
        from matplotlib.ticker import MaxNLocator
        h, v, u = [np.array(d[k], float) for k in ("h", "v", "u")]
        best, tol, name, unit, dec, good = d["best"], d["tol"], d["name"], d["unit"], d["dec"], d["kind"] == "good"
        base = " odporu" if name.startswith("Vztlak") else ""

        def err(x):
            e = 100.0 * (x - best) / d["ref"]
            return "%s%s %%%s" % ("+" if e >= 0.05 else "", ce.num(e), base)
        # --- osy: body mají po stranách 13 px místa, pás přijatelné chyby je vidět vždycky celý
        k = float(h.max()) / max(w - 26.0, 40.0)
        ys = np.concatenate([v - u, v + u, [best - tol, best + tol]])
        ax.set_xlim(h.max() + 13.0 * k, -13.0 * k)
        ax.set_ylim(ys.min() - 0.08 * np.ptp(ys), ys.max() + 0.08 * np.ptp(ys))
        ax.set_xticks(list(h) + [0.0], [ce.num(c / 1e6, 1 if c < 1e7 else 0) for c in d["cells"]] + ["∞"], fontsize=7.6)
        ax.set_xlabel("počet buněk [mil.]", fontsize=8, labelpad=2)
        ax.yaxis.set_major_locator(MaxNLocator(4))
        ax.grid(False, axis="x")
        ax.tick_params(length=0)
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        ax.set_title("%s [%s]" % (name, unit), color=K["text"], fontsize=9.2, loc="left", pad=20)
        may = "smí ±%s %%" % ce.num(100.0 * tol / d["ref"], 0)
        std, mesh = (None, "") if d.get("std") is None else (err(v[d["std"]]), d["label"][d["std"]].lower())
        fit_text(ax.annotate("", (0, 1), xycoords="axes fraction", xytext=(0, 7), textcoords="offset points",
                             color=K["muted"], fontsize=7.8),
                 ["%s síť %s, %s" % (mesh, std, may), "%s síť %s" % (mesh, std), std] if std else [may], w + 14)
        # --- pás, průběh (tečkovaně podle zjištěného řádu konvergence) a body
        ax.axhspan(best - tol, best + tol, color=K["acc"], alpha=0.10, linewidth=0, zorder=1)
        x = np.linspace(0.0, h.max(), 60) if good else h
        ax.plot(x, best + (v[0] - best) * (x / h[0]) ** d["p"] if good else v, color=K["muted"], linewidth=1.1,
                dashes=(4, 3) if good else (None, None), zorder=2)
        ax.vlines(h, v - u, v + u, color=K["acc"], linewidth=1.4, zorder=3)
        dot = dict(linestyle="none", marker="o", clip_on=False)
        ax.plot(h, v, markersize=8.4, color=K["acc"], markeredgecolor=K["bg"], markeredgewidth=1.4, zorder=5, **dot)
        for a, y, s, lab, c in zip(h, v, u, d["label"], d["cells"]):
            self.marks.append((ax, a, y, "%s síť, %s mil. buněk\n%s %s%s %s\nChyba sítě %s" % (
                lab, ce.num(c / 1e6, 2), name, ce.num(y, dec), " ± " + ce.num(s, dec) if round(s, dec) else "", unit,
                err(y))))
        if good:
            ax.plot([0.0], [best], markersize=7.0, markerfacecolor=K["bg"], markeredgecolor=K["acc"],
                    markeredgewidth=1.6, zorder=5, **dot)
            self.marks.append((ax, 0.0, best, "Odhad bez chyby sítě\n%s %s %s\nŘád konvergence %s" % (
                name, ce.num(best, dec), unit, ce.num(d["p"]))))

    @staticmethod
    def _legend(fig, good):
        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch
        items = [Line2D([], [], linestyle="none", marker="o", color=K["acc"], markersize=6.4, label="sítě studie")]
        if good:
            items.append(Line2D([], [], linestyle="none", marker="o", markerfacecolor="none", markeredgewidth=1.3,
                                markeredgecolor=K["acc"], markersize=5.6, label="odhad bez chyby sítě"))
        items.append(Patch(facecolor=K["acc"], alpha=0.22, label="přijatelná chyba"))
        fig.legend(handles=items, loc="upper left", bbox_to_anchor=(0.0, 1.0), ncols=len(items), frameon=False,
                   fontsize=8, labelcolor=K["muted"], handlelength=1.2, borderaxespad=0.0, borderpad=0.2,
                   columnspacing=1.5, handletextpad=0.5)

    def _move(self, ev):
        """Bod nejblíž myši; polohy se počítají až teď, okno mohlo od kreslení změnit velikost."""
        at = [np.hypot(*(ax.transData.transform((x, y)) - (ev.x, ev.y))) for ax, x, y, _tip in self.marks]
        i = int(np.argmin(at)) if at else 0
        self._hover(i if at and at[i] <= self.REACH * self.plot.canvas.device_pixel_ratio else None)

    def _hover(self, i):
        if i != self.over:
            self.over = i
            if self.halo is not None:
                self.halo.remove()
                self.halo = None
            if i is not None:
                ax, x, y, _tip = self.marks[i]
                self.halo = ax.plot([x], [y], linestyle="none", marker="o", markersize=13.0, markerfacecolor="none",
                                    markeredgecolor=K["muted"], markeredgewidth=1.0, zorder=7, clip_on=False)[0]
            self.plot.canvas.draw_idle()
        if i is None:
            QToolTip.hideText()
        else:
            QToolTip.showText(QCursor.pos(), self.marks[i][3], self.plot.canvas)


# ====================================================================== řez
_NPZ = {}

FIELDS = [("velocity-magnitude", "Rychlost", "m/s"), ("cp", "Součinitel tlaku Cp", ""),
          ("cp0", "Součinitel celkového tlaku Cp0", ""), ("temperature", "Teplota", "°C")]
PLANES = [("auto", "Středem auta"), ("shora", "Shora (výška heatboxu)"), ("uplav", "Úplav za autem"),
          ("hb", "Heatbox (tři řezy)")]


def load_npz(path):
    """Obsah .npz jako slovník (posledních pár souborů se pamatuje), nebo None."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    if key not in _NPZ:
        with np.load(path) as z:
            _NPZ[key] = {k: np.asarray(z[k], float) for k in z.files}
        while len(_NPZ) > 8:
            _NPZ.pop(next(iter(_NPZ)))
    return _NPZ[key]


def slice_file(item, plane, case):
    return os.path.join(item["dir"], "slice_%s_%s.npz" % (plane, case))


def field_values(d, field, row):
    """Hodnoty veličiny v bodech řezu; tlaky jako součinitele proti tlaku a dynamickému tlaku před autem. None =
    veličina v řezu není (teplota u auta bez kanálů)."""
    F = d.get({"cp": "pressure", "cp0": "total-pressure"}.get(field, field))
    if F is None:
        return None
    if field in ("cp", "cp0"):
        return (F - ce.reference_pressure(row)) / row["q"]
    return F - 273.15 if field == "temperature" else F


def heat_map():
    """Barevná mapa teploty. Nezačíná černou jako inferno: na tmavém pozadí je vidět i vzduch s teplotou okolí."""
    from matplotlib import colormaps
    from matplotlib.colors import LinearSegmentedColormap
    name = "aero_teplo"
    if name not in colormaps:
        colormaps.register(LinearSegmentedColormap.from_list(
            name, ["#35506b", "#6d5a8c", "#b9577f", "#ea8052", "#ffd37a"]))
    return name


def color_scale(field, values, t_inf):
    """(vmin, vmax, barevná mapa, norma) společné pro všechny panely."""
    from matplotlib.colors import TwoSlopeNorm
    lo, hi = np.nanpercentile(values, 0.3), np.nanpercentile(values, 99.7)
    if field == "cp":
        lo, hi = float(np.clip(np.floor(lo * 5) / 5, -3.0, -0.2)), 1.0
        return lo, hi, "coolwarm", TwoSlopeNorm(0.0, lo, hi)
    if field == "cp0":
        return float(np.clip(np.floor(lo * 5) / 5, -1.0, 0.0)), 1.0, "viridis_r", None
    if field == "temperature":
        return t_inf, max(float(hi), t_inf + 2.0), heat_map(), None
    return 0.0, max(float(hi), 1e-3), "viridis", None


def plane_proj(item, plane):
    """(počátek, osa u, osa v, normála, popis osy u, popis osy v) roviny řezu; panel má souřadnice auta, u otočeného
    heatboxu osy heatboxu od jeho středu."""
    e = np.eye(3)
    if plane in ("x", "y", "z"):
        k = "xyz".index(plane)
        a, b = [i for i in range(3) if i != k]
        fr = cr.hb_frame(item)
        if fr["rotated"]:
            A = fr["A"]
            return fr["c"], A[:, a], A[:, b], A[:, k], "%s′ [mm]" % "xyz"[a], "%s′ [mm]" % "xyz"[b]
        return fr["c"] * e[k], e[a], e[b], e[k], "%s [mm]" % "xyz"[a], "%s [mm]" % "xyz"[b]
    p = next(p for p in item["info"]["planes"] if p["name"] == plane)
    k = "xyz".index(p["field"][0])
    a, b = {0: (1, 2), 1: (0, 2), 2: (0, 1)}[k]
    return e[k] * p["value"] * 1000.0, e[a], e[b], e[k], "%s [mm]" % "xyz"[a], "%s [mm]" % "xyz"[b]


def outline(T, origin, normal, eu, ev):
    """Průsečnice trojúhelníků T (n, 3, 3) s rovinou (bod, normála) jako úsečky (m, 2, 2) v souřadnicích panelu.
    Stěny kanálů jsou v místě otvorů heatboxu otevřené, proto úsečky, ne uzavřené smyčky (cr.section_paths)."""
    d = (T - origin) @ normal
    up = d > 0
    cut = up.any(axis=1) & ~up.all(axis=1)
    T, d, up = T[cut], d[cut], up[cut]
    alone = np.argmax(up == (up.sum(axis=1) == 1)[:, None], axis=1)       # vrchol, který je na své straně sám
    i, S = np.arange(len(T)), []
    for k in (1, 2):
        j = (alone + k) % 3
        t = d[i, alone] / (d[i, alone] - d[i, j])
        S.append(T[i, alone] + t[:, None] * (T[i, j] - T[i, alone]))
    S = np.stack(S, axis=1) - origin
    return np.stack([S @ eu, S @ ev], axis=-1)


def draw_slice(ax, item, plane, row, field, scale, box=None, mesh_on=False, arrows=False):
    """Pole v řezu na buňkách sítě výpočtu s obrysy dílů. Vrací (mappable, poznámka), mappable None = řez chybí."""
    import matplotlib.tri as mtri
    from matplotlib.collections import LineCollection
    from matplotlib.patches import PathPatch
    d = load_npz(slice_file(item, plane, row["name"]))
    F = None if d is None else field_values(d, field, row)
    if F is None:
        return None, ""
    o, eu, ev, en, xl, yl = plane_proj(item, plane)
    XY = cr._project(cr._xyz(d), (o, eu, ev))
    vmin, vmax, cmap, norm = scale
    if box is None:
        box = (XY[:, 0].min(), XY[:, 0].max(), XY[:, 1].min(), XY[:, 1].max())
    mesh, note, m = cr.slice_mesh(item, plane), "", None
    kw = dict(levels=np.linspace(vmin, vmax, 31), cmap=cmap, extend="both")
    if norm is not None:
        kw["norm"] = norm
    if mesh is not None:
        Q, tris, _l = cr.mesh_triangles(mesh, (o, eu, ev), box)
        fm = cr.mesh_values(XY[:, 0], XY[:, 1], F, Q)
        tris = tris[np.isfinite(fm)[tris].all(axis=1)]
        if len(tris) > 10:
            m = ax.tricontourf(mtri.Triangulation(Q[:, 0], Q[:, 1], tris), np.nan_to_num(fm), **kw)
    if m is None:                                      # bez sítě řezu: trojúhelníky mezi body, díly zakryjí jen obrysy
        s = (XY[:, 0] >= box[0]) & (XY[:, 0] <= box[1]) & (XY[:, 1] >= box[2]) & (XY[:, 1] <= box[3])
        tri = mtri.Triangulation(XY[s, 0], XY[s, 1])
        tri.set_mask(cr._gap_triangles(tri, XY[s, 0], XY[s, 1], 12.0))
        m = ax.tricontourf(tri, F[s], **kw)
        note = "Síť v řezu ve výsledcích není, pole je proto dokreslené i přes díly auta."
    if mesh_on and mesh is not None:
        mp, n = cr.mesh_path(mesh, (o, eu, ev), box)
        ax.add_artist(PathPatch(mp, facecolor="none", edgecolor=(1, 1, 1, 0.42), linewidth=0.3))
        note = "Síť: {:,} buněk v řezu.".format(n).replace(",", " ")
    surf = ce.car_surface(item)
    if surf is not None:
        ax.add_artist(LineCollection(outline(surf[0][surf[1]], o, en, eu, ev), colors=K["secc"], linewidths=0.8,
                                     capstyle="round"))
    if arrows:
        V = np.column_stack([d[k + "-velocity"] for k in "xyz"])
        h = (box[1] - box[0]) / 46.0                   # v každém čtverci mřížky bod řezu nejblíž jeho středu
        G = np.floor((XY - [box[0], box[2]]) / h)
        off = np.abs((XY - [box[0], box[2]]) / h - G - 0.5).max(axis=1)
        ok = (XY[:, 0] >= box[0]) & (XY[:, 0] <= box[1]) & (XY[:, 1] >= box[2]) & (XY[:, 1] <= box[3])
        idx = np.flatnonzero(ok)[np.argsort(off[ok], kind="stable")]
        _u, first = np.unique(G[idx, 0] * 1e5 + G[idx, 1], return_index=True)
        idx = idx[first]
        U = np.column_stack([V[idx] @ eu, V[idx] @ ev])
        ax.quiver(XY[idx, 0], XY[idx, 1], U[:, 0], U[:, 1], color="white", alpha=0.8, scale_units="xy", angles="xy",
                  scale=max(float(np.hypot(*U.T).max()), 1e-6) / (1.4 * h), width=0.0011, headwidth=4.0)
    ax.set_xlim(box[0], box[1])
    ax.set_ylim(box[2], box[3])
    ax.set_aspect("equal")
    ax.grid(False)
    ax.set_xlabel(xl, fontsize=8)
    ax.set_ylabel(yl, fontsize=8)
    return m, note


# ====================================================================== stránky
PICK = "Vyber auto v seznamu vlevo."


def table(headers, stretch=0):
    t = _table(headers, stretch)
    t.horizontalHeader().setHighlightSections(False)      # vybraný řádek by jinak ztučnil celou hlavičku
    t.setStyleSheet(t.styleSheet() + "QTableWidget::item { padding: 0 6px; }")
    return t


def fit_rows(t):
    """Tabulka vysoká podle počtu řádků, ať pod ní nezůstává prázdný rám."""
    t.setFixedHeight(t.horizontalHeader().sizeHint().height() + t.rowCount() * t.verticalHeader().defaultSectionSize()
                     + 2 * t.frameWidth())


class Page(QWidget):
    """Stránka místo 3D pohledu. Kreslí se, jen když je vidět a od posledního kreslení se něco změnilo."""

    def __init__(self, res):
        super().__init__()
        self.setObjectName("Panel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.res, self.plot = res, None
        self._dirty, self._size = True, None
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(0)
        self._timer = QTimer(self, singleShot=True, interval=0, timeout=self.refresh)

    def draw(self):
        raise NotImplementedError

    def invalidate(self, *_):
        self._dirty = True
        if self.isVisible():
            self._timer.start(0)

    def showEvent(self, e):
        super().showEvent(e)
        self._timer.start(0)

    def refresh(self):
        size = (self.plot.canvas.width(), self.plot.canvas.height()) if self.plot is not None else None
        if not self.isVisible() or not self._dirty and size == self._size:
            return
        self._dirty, self._size = False, size
        try:
            self.draw()
        except Exception as e:  # noqa: BLE001 – chyba jedné stránky nesmí shodit aplikaci
            traceback.print_exc()
            self.res.step.say("Zobrazení výsledků se nepovedlo: %s" % e)

    # ------------------------------------------------------------ stavba
    def new_plot(self, toolbar=False):
        """Graf; písmo a sloupce má v pixelech, proto se po změně velikosti okna kreslí znovu."""
        self.plot = cr.Plot(toolbar=toolbar)
        self.plot.canvas.mpl_connect("resize_event", lambda _e: self._timer.start(120))
        return self.plot

    def combo(self, items, width=150):
        c = QComboBox()
        for data, text in items:
            c.addItem(text, data)
        c.setMinimumWidth(width)
        c.currentIndexChanged.connect(self.invalidate)
        return c

    def bar(self, *widgets):
        """Řádek ovládání nad grafem."""
        w = panel()
        h = QHBoxLayout(w)
        h.setContentsMargins(14, 8, 14, 6)
        h.setSpacing(8)
        for x in widgets:
            if isinstance(x, str):
                x = QLabel(x)
                x.setStyleSheet("color: %s;" % K["muted"])
            h.addWidget(x)
        h.addStretch(1)
        return w


# ---------------------------------------------------------------------- srovnání
def _at(v, key):
    """Hodnota key při rychlosti v (None = tahle rychlost ve výsledcích není)."""
    return lambda m, _p: next((r[key] for r in m["good"] if r["v"] == v), None)


_LIFT = "Svislá síla v místě %s snímače při %g m/s. Kladná zvedá, záporná je přítlak."
# Sloupce tabulky za jménem auta: (záhlaví, vysvětlení, desetinná místa, lepší je -1 menší / 1 větší, hodnota(m, body))
COLS = [
    ("Odpor\nΣ D [N]", "Součet odporu při 25, 35 a 45 m/s – tak ho měří pravidla.", 2, -1, lambda m, p: m["D_sum"]),
    ("Chlazení\nP [W]", "Výkon topení potřebný k udržení teploty bloku při %g m/s. Šroub se počítá jako žebro."
     % ce.REF_SPEED, 1, 1, lambda m, p: m["Q"]),
    ("Stabilita\n[%²]", "Rozptyl poměru přední / zadní vztlak mezi rychlostmi. Když je vztlak některé nápravy "
     "blízko nuly, je velmi nejistý.", 1, -1,
     lambda m, p: m["stab"]["variance"] if m["stab"] and m["complete"] else None),
    ("Body\nodpor", "50 · nejmenší Σ D / Σ D auta", 1, 0, lambda m, p: p["D"]),
    ("Body\nchlazení", "50 · P auta / největší P", 1, 0, lambda m, p: p["Q"]),
    ("Body\nD + P", "Body za odpor a chlazení dohromady, nejvýš 100. Stabilita se nepřičítá – rozptyl poměru vztlaků "
     "je z CFD jen orientační.", 1, 1, lambda m, p: p["sum"]),
    ("Body\nstabilita", "50 · nejmenší rozptyl / rozptyl auta (jen orientačně)", 1, 0, lambda m, p: p["N"]),
] + [("D [N]\n%g m/s" % v, "", 2, -1, _at(v, "D")) for v in cc.SPEEDS] + [
    ("Vztlak př. [N]\n%g m/s" % ce.REF_SPEED, _LIFT % ("předního", ce.REF_SPEED), 2, 0, _at(ce.REF_SPEED, "Lf")),
    ("Vztlak zad. [N]\n%g m/s" % ce.REF_SPEED, _LIFT % ("zadního", ce.REF_SPEED), 2, 0, _at(ce.REF_SPEED, "Lr")),
] + [("Poměr %%\n%g m/s" % v, "Vztlak přední nápravy v procentech zadního", 0, 0, _at(v, "ratio")) for v in cc.SPEEDS]
SORT_FIRST = next(i for i, c in enumerate(COLS) if "D + P" in c[0]) + 1


def _error(head, m):
    """Nejistota průměru (z kolísání výpočtu) hodnoty ve sloupci se záhlavím head, nebo None."""
    if "Σ D" in head:
        return m["D_err"]
    key, v = next(((k, v) for t, k in (("D [N]", "D"), ("Vztlak př.", "Lf"), ("Vztlak zad.", "Lr"), ("P [W]", "Q"))
                   if t in head for v in cc.SPEEDS if "%g m/s" % v in head or k == "Q" and v == m["v_q"]), (None, 0))
    return next((r["err"].get(key) for r in m["good"] if r["v"] == v), None) if key else None


class ComparePage(Page):
    """Zaškrtnutá auta: tabulka a pod ní sloupce ve stejném pořadí nebo Paretova fronta. Klik na řádek nebo na bod
    fronty vybere auto pro ostatní stránky."""

    def __init__(self, res):
        from .pareto import FrontChart
        super().__init__(res)
        self.mode = "bars"               # nebo "front"
        self.ents = []                   # zaškrtnutá auta v pořadí tabulky
        self.sort = (SORT_FIRST, True)   # (sloupec tabulky, sestupně)
        self._filling, self._moved = False, False
        self.split = QSplitter(Qt.Vertical)
        self.split.setHandleWidth(1)
        self.split.setChildrenCollapsible(False)
        self.v.addWidget(self.split)
        self.top = panel()
        v = QVBoxLayout(self.top)
        v.setContentsMargins(14, 12, 14, 8)
        v.setSpacing(6)
        self.table = table(["Auto"] + [c[0] for c in COLS] + [""], stretch=len(COLS) + 1)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setFocusPolicy(Qt.ClickFocus)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.horizontalHeader().setMinimumSectionSize(8)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._sort_by)
        for i, c in enumerate(COLS):
            self.table.horizontalHeaderItem(i + 1).setToolTip(c[1])
        v.addWidget(self.table, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: %s; font-size: 11px;" % K["dim"])
        v.addWidget(self.note)
        self.split.addWidget(self.top)
        low = panel()
        v = QVBoxLayout(low)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.which = self.combo([("sum", "součet 25 + 35 + 45 m/s")] + [(s, "%g m/s" % s) for s in cc.SPEEDS], 180)
        seg, self.modes = segment((
            ("bars", "Sloupce", "Odpor po dílech, chladicí výkon a vztlak náprav každého auta"),
            ("front", "Paretova fronta", "Chladicí výkon proti odporu: která auta nejde zlepšit v jednom, aniž by "
                                         "se zhoršilo druhé")), self._set_mode, self.font())
        self.row = self.bar(seg, "Odpor", self.which)
        v.addWidget(self.row)
        v.addWidget(self.new_plot(), 1)
        self.hover, self.front = Hover(self.plot), FrontChart(self.plot, res.show)
        self.split.addWidget(low)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self.split.splitterMoved.connect(lambda *_: setattr(self, "_moved", True))
        self.table.currentCellChanged.connect(lambda r, *_: self._row(r))
        res.carsChanged.connect(self.invalidate)
        res.shownChanged.connect(self._select)

    def draw(self):
        self.ents = list(self.res.ents)
        for e in self.ents:
            e["val"] = [f(e["m"], e["points"]) for _h, _t, _d, _b, f in COLS]
        self._fill_table()
        self._select()
        warn = ['<span style="color:%s">%s: %s.</span>' % (K["amber"], html.escape(e["label"]), html.escape(
            "; ".join(e["m"]["warn"]))) for e in self.ents if e["m"]["warn"]]
        pts, miss = self.front_points() if self.mode == "front" else (None, [])
        note = ["Body jsou vůči nejlepšímu ze zaškrtnutých aut, u stability jen orientačně. Tučná je nejlepší hodnota."]
        why = ce.mixed(self.ents)
        if why:
            note.insert(0, '<span style="color:%s">%s</span>' % (K["amber"], html.escape(why)))
        if miss:
            note.append("Ve frontě chybí: %s." % html.escape(", ".join(miss)))
        self.note.setText("<br>".join(note + warn[:3]))
        for w in (self.top, self.row):
            w.setVisible(bool(self.ents))
        if self.ents and not self._moved:          # tabulka jen tak vysoká, jak potřebuje; zbytek mají grafy
            H = self.split.height()
            need = self.table.horizontalHeader().sizeHint().height() + 26 * len(self.ents) + 24
            need += self.note.heightForWidth(max(self.note.width(), 300)) + 30
            most = int((0.5 if pts is None else 0.42) * H)             # fronta potřebuje víc výšky než sloupce
            self.split.setSizes([min(need, most), max(H - need, H - most)])
        self.hover.clear()
        self.front.clear()
        if not self.ents:
            message(self.plot, self.res.empty_text())
        elif pts is None:
            self.draw_bars()
        else:
            self.draw_front(pts)

    def _set_mode(self, mode):
        self.mode = mode
        self.invalidate()

    # ------------------------------------------------------------ tabulka
    def _fill_table(self):
        """Seřadí auta podle zvoleného sloupce (prázdné hodnoty na konec) a vypíše je."""
        c, down = self.sort
        key = (lambda e: e["label"].lower()) if c == 0 else (lambda e: e["val"][c - 1])
        self.ents = sorted((e for e in self.ents if key(e) is not None), key=key, reverse=down) + [
            e for e in self.ents if key(e) is None]
        t = self.table
        for i, h in enumerate(["Auto"] + [x[0] for x in COLS]):
            t.horizontalHeaderItem(i).setText(h + (" ▾" if down else " ▴") if i == c else h)
        best = []
        for i, (_h, _t, _d, better, _f) in enumerate(COLS):
            vals = [e["val"][i] for e in self.ents if e["val"][i] is not None]
            best.append(None if not better or len(vals) < 2 else max(vals) if better > 0 else min(vals))
        bold = QFont(t.font())
        bold.setBold(True)
        self._filling = True
        t.setRowCount(len(self.ents))
        for r, e in enumerate(self.ents):
            it = QTableWidgetItem(e["label"])
            it.setToolTip("\n".join([e["entry"]["label"], e["title"]] + e["m"]["warn"]))
            if e["m"]["warn"]:
                it.setIcon(icon("warn", K["amber"], 13))
            t.setItem(r, 0, it)
            for i, v in enumerate(e["val"]):
                it = QTableWidgetItem("–" if v is None else ce.num(v, COLS[i][2]))
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                err = _error(COLS[i][0], e["m"])
                if v is not None and err is not None:
                    it.setToolTip("%s, nejistota z kolísání výpočtu ±%s" % (ce.num(v, COLS[i][2]), ce.num(
                        err, COLS[i][2] + 1)))
                if v is not None and v == best[i]:
                    it.setFont(bold)
                t.setItem(r, i + 1, it)
            t.setItem(r, len(COLS) + 1, QTableWidgetItem(""))
        self._filling = False

    def _select(self):
        """Vyznačí v tabulce a na frontě zobrazené auto."""
        self.table.blockSignals(True)
        self.table.setCurrentCell(-1, -1)
        for r, e in enumerate(self.ents):
            if e["key"] == self.res.cur:
                self.table.setCurrentCell(r, 0)
        self.table.blockSignals(False)
        self.front.select(self.res.cur)

    def _sort_by(self, c):
        if c <= len(COLS):
            self.sort = (c, not self.sort[1] if c == self.sort[0] else c > 0 and COLS[c - 1][3] >= 0)
            self.invalidate()

    def _row(self, r):
        if not self._filling and 0 <= r < len(self.ents):
            self.res.show(self.ents[r]["key"])

    # ------------------------------------------------------------ fronta
    def front_points(self):
        """(auta s odporem i chladicím výkonem při zvolené rychlosti jako body fronty, jména ostatních s důvodem)."""
        which, pts, miss = self.which.currentData(), [], []
        for e in self.ents:
            m, p = e["m"], e["points"]
            r = next((r for r in m["good"] if r["v"] == (ce.REF_SPEED if which == "sum" else which)), None)
            D = m["D_sum"] if which == "sum" else r and r["D"]
            if D is None or not r["heat"]:
                miss.append("%s (%s)" % (e["label"], "nemá všechny tři rychlosti" if D is None and which == "sum" else
                                         "nemá tuhle rychlost" if D is None else "nemá chladicí výkon"))
                continue
            Q = r["heat"]["Q"]
            tip = "Odpor %s N, chladicí výkon %s W" % (
                ce.with_error(D, m["D_err"] if which == "sum" else r["err"].get("D"), 2),
                ce.with_error(Q, r["err"].get("Q"), 1))
            if which == "sum":
                tip += "\nBody: odpor %s + chlazení %s = %s" % tuple(ce.num(p[k]) for k in ("D", "Q", "sum"))
            sure = all(x["converged"] for x in (m["good"] if which == "sum" else [r]))
            if not sure:
                tip += "\nPrůměr se úplně neustálil, čísla jsou méně jistá."
            pts.append({"key": e["key"], "label": e["label"], "x": D, "y": Q, "tip": tip, "sum": p["sum"],
                        "sure": sure})
        return pts, miss

    def draw_front(self, pts):
        """Chladicí výkon proti odporu. U součtu odporu i čára se stejným součtem bodů, jaký má nejlepší auto."""
        which, same = self.which.currentData(), None
        if which == "sum" and len(pts) > 1:
            best = max(pts, key=lambda p: p["sum"])
            d0 = min(e["m"]["D_sum"] for e in self.ents if e["m"]["D_sum"])
            q1 = max(e["m"]["Q"] for e in self.ents if e["m"]["Q"])
            s = d0 / best["x"] + best["y"] / q1
            same = (lambda x: q1 * (s - d0 / np.maximum(x, 1e-6)),
                    "stejně bodů D + P jako %s (%s)" % (best["label"], ce.num(best["sum"])))
        speed = "součet při 25, 35 a 45 m/s" if which == "sum" else "%g m/s" % which
        self.front.draw(pts, ["Paretova fronta: chladicí výkon proti odporu", "Paretova fronta"],
                        ["Odpor [N], %s – menší je lepší" % speed, "Odpor [N], %s" % speed, "Odpor [N]"],
                        ["Chladicí výkon [W], %g m/s – větší je lepší" % (ce.REF_SPEED if which == "sum" else which),
                         "Chladicí výkon [W]"], cur=self.res.cur, same=same,
                        few="Na frontu jsou potřeba aspoň dvě auta s odporem i chladicím výkonem.")

    # ------------------------------------------------------------ sloupce
    def draw_bars(self):
        plot, ents = self.plot, self.ents                      # pořadí stejné jako v tabulce
        fig, which, n = plot.fig, self.which.currentData(), len(ents)
        fig.clear()
        W, H = plot.canvas.width(), plot.canvas.height()
        v_ref = ce.REF_SPEED if which == "sum" else which
        labels, wide = fit_labels(fig, [e["label"] for e in ents], 8.6, 0.24 * W)
        left = int(wide) + 22
        top, bottom, gap = 54, 32, 34
        room = W - left - 2 * gap - 16
        ws = [room * f for f in (0.46, 0.24, 0.30)]
        pitch = min(42.0, (H - top - bottom) / n)
        thick, half = min(20.0, 0.62 * pitch) / pitch, min(9.0, 0.3 * pitch) / pitch
        axs = []
        speed = "součet při 25, 35 a 45 m/s" if which == "sum" else "%g m/s" % which
        for x, w, titles in zip((left, left + ws[0] + gap, left + ws[0] + ws[1] + 2 * gap), ws, (
                ("Odpor po dílech [N], " + speed, "Odpor [N], " + speed.replace("při ", ""), "Odpor [N]"),
                ("Chladicí výkon [W], %g m/s" % v_ref, "Chlazení [W], %g m/s" % v_ref, "Chlazení [W]"),
                ("Vztlak náprav [N], %g m/s (záporný = přítlak)" % v_ref, "Vztlak náprav [N], %g m/s" % v_ref,
                 "Vztlak [N], %g m/s" % v_ref))):
            ax = axes_px(fig, W, H, x, top, w, pitch * n)
            ax.set_ylim(n - 0.5, -0.5)
            ax.grid(False, axis="y")
            ax.set_yticks([])
            ax.tick_params(length=0)
            for sp in ("top", "right", "left"):
                ax.spines[sp].set_visible(False)
            ax.axvline(0, color=K["muted"], linewidth=1.0, zorder=3)
            fit_title(ax, titles, w + gap - 14)
            axs.append(ax)
        axs[0].set_yticks(range(n), labels, color=K["text"], fontsize=8.6)
        legend(axs[0], [(COL[g], lab) for g, lab in cc.GROUPS])
        legend(axs[2], [(COL["Lf"], "Přední"), (COL["Lr"], "Zadní")])

        drag, heat, lift = [], [], []
        for i, e in enumerate(ents):
            good = {r["v"]: r for r in e["m"]["good"]}
            use = list(cc.SPEEDS) if which == "sum" else [which]
            if all(v in good for v in use):                                      # odpor po dílech
                D = {g: sum(good[v]["groups"].get(g, {"D": 0.0})["D"] for v in use) for g, _l in cc.GROUPS}
                total, ends = sum(D.values()), {True: 0.0, False: 0.0}
                for g, lab in cc.GROUPS:
                    if D[g]:
                        bar = axs[0].barh(i, D[g], left=ends[D[g] > 0], height=thick, color=COL[g], edgecolor=K["bg"],
                                          linewidth=2.0)[0]
                        self.hover.add(bar, "%s\n%s: %s N (%s %%)" % (
                            e["label"], lab, ce.num(D[g], 2), ce.num(100 * D[g] / total, 0)))
                        ends[D[g] > 0] += D[g]
                self._tip_label(axs[0], ends[True], i, ce.num(total, 2))
                drag += list(ends.values())
            else:
                self._missing(axs[0], i)
            r = good.get(v_ref)
            if r and r["heat"]:
                q = r["heat"]
                self.hover.add(axs[1].barh(i, q["Q"], height=thick, color=COL["Q"])[0],
                               "%s\nChladicí výkon %s W\nhotend %s W, šroub %s W" % (
                                   e["label"], ce.num(q["Q"], 1), ce.num(q["Q_hotend"], 1), ce.num(q["Q_bolt"], 1)))
                self._tip_label(axs[1], q["Q"], i, ce.num(q["Q"], 1))
                heat.append(q["Q"])
            else:
                self._missing(axs[1], i)
            if r is None:
                self._missing(axs[2], i)
                continue
            for key, lab, side in (("Lf", "Přední náprava", -1), ("Lr", "Zadní náprava", 1)):
                y = i + side * (half / 2 + 1.0 / pitch)
                self.hover.add(axs[2].barh(y, r[key], height=half, color=COL[key])[0], "%s\n%s: %s N (%s)" % (
                    e["label"], lab, ce.num(r[key], 2), "zvedá" if r[key] > 0 else "přítlak"))
                self._tip_label(axs[2], r[key], y, ce.num(r[key], 2), 7.4)
                lift.append(r[key])
        for ax, w, vals in zip(axs, ws, (drag, heat, lift)):
            self._x_room(ax, w, vals)
        plot.canvas.draw_idle()

    @staticmethod
    def _missing(ax, y):
        ax.annotate("chybí", (0, y), xytext=(6, 0), textcoords="offset points", va="center", color=K["dim"], fontsize=8)

    @staticmethod
    def _tip_label(ax, x, y, text, size=8.2):
        ax.annotate(text, (x, y), xytext=(5 if x >= 0 else -5, 0), textcoords="offset points", va="center",
                    ha="left" if x >= 0 else "right", color=K["text"], fontsize=size)

    @staticmethod
    def _x_room(ax, w, vals):
        """Meze osy x tak, aby se vedle nejdelšího sloupce vešlo číslo (46 px)."""
        if not vals:
            ax.set_xlim(0, 1)
            ax.set_xticks([])
            return
        hi, lo = max([0.0] + vals), min([0.0] + vals)
        px = max(w - (46 if hi > 0 else 0) - (46 if lo < 0 else 0), 20)
        k = (hi - lo or 1.0) / px
        ax.set_xlim(lo - (46 * k if lo < 0 else 0), hi + (46 * k if hi > 0 else 0))


# ---------------------------------------------------------------------- průběh výpočtu
class HistoryPage(Page):
    """Odpor, vztlak a teplo po iteracích, sloupec pro každou rychlost."""

    def __init__(self, res):
        super().__init__(res)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: %s; font-size: 11px; padding: 10px 14px 4px 14px;" % K["dim"])
        self.v.addWidget(self.note)
        self.v.addWidget(self.new_plot(), 1)
        self.cross = Crosshair(self.plot)
        res.shownChanged.connect(self.invalidate)

    def draw(self):
        plot, e = self.plot, self.res.ent()
        self.cross.clear()
        his = ce.history(e["item"]) if e else {}
        rows = [r for r in e["m"]["rows"] if r["name"] in his] if e else []
        self.note.setVisible(bool(rows))
        if not rows:
            message(plot, "Průběh výpočtu ve výsledcích není." if e else PICK)
            return
        fig = plot.fig
        fig.clear()
        W, H = plot.canvas.width(), plot.canvas.height()
        hot = any(his[r["name"]]["Q"] is not None for r in rows)
        self.note.setText("Čárkovaně je výsledek, tedy průměr vyznačeného úseku." + (
            " Teplo je z celého povrchu bloku i šroubu; chladicí výkon auta počítá šroub jako žebro, proto je nižší."
            if hot else ""))
        kinds = [("Odpor [N]", [("D", "odpor", COL["total"])]),
                 ("Vztlak [N]", [("Lf", "vztlak přední", COL["Lf"]), ("Lr", "vztlak zadní", COL["Lr"])])] + (
            [("Teplo [W]", [("Q", "teplo", COL["Q"])])] if hot else [])
        left, right, top, bottom, gx, gy = 62, 58, 30, 38, 92, 26
        w = (W - left - right - gx * (len(rows) - 1)) / len(rows)
        h = (H - top - bottom - gy * (len(kinds) - 1)) / len(kinds)
        for c, r in enumerate(rows):
            d, axes = his[r["name"]], []
            n = min(int(r["case"].get("avg_samples") or 0), len(d["it"]))
            for k, (ylab, series) in enumerate(kinds):
                ax = axes_px(fig, W, H, left + c * (w + gx), top + k * (h + gy), w, h)
                axes.append(ax)
                late = slice(int(0.4 * len(d["it"])), None)          # první iterace ulétnou daleko mimo výsledek
                tail = [d[s][late] for s, _l, _c in series if d[s] is not None]
                for s, _lab, col in series:
                    if d[s] is None:
                        continue
                    ax.plot(d["it"], d[s], color=col, linewidth=2.0, solid_capstyle="round", solid_joinstyle="round")
                    if n > 1 and not r["bad"]:
                        mean = float(np.mean(d[s][-n:]))
                        ax.axhline(mean, color=K["muted"], linewidth=1.2, linestyle=(0, (6, 4)), zorder=1)
                        ax.annotate(ce.num(mean, 2 if s != "Q" else 1), (1.0, mean), xycoords=("axes fraction", "data"),
                                    xytext=(6, 0), textcoords="offset points", va="center", color=K["text"], fontsize=8)
                if tail and len(tail[0]):
                    lo, hi = min(float(np.nanmin(x)) for x in tail), max(float(np.nanmax(x)) for x in tail)
                    pad = max(0.35 * (hi - lo), 0.02 * max(abs(lo), abs(hi)), 1e-3)
                    ax.set_ylim(lo - pad, hi + pad)
                if n > 1 and not r["bad"]:
                    ax.axvspan(d["it"][-n], d["it"][-1], color=K["text"], alpha=0.07, linewidth=0)
                ax.set_xlim(d["it"][0], d["it"][-1])
                if c == 0:
                    ax.set_ylabel(ylab, fontsize=8)
                    ax.yaxis.set_label_coords(-48.0 / w, 0.5)
                if k < len(kinds) - 1:
                    ax.tick_params(labelbottom=False)
                else:
                    ax.set_xlabel("iterace", fontsize=8)
            state = "divergoval" if r["bad"] else "ustálený" if r["converged"] else "průměr se úplně neustálil"
            axes[0].set_title("%g m/s · %s" % (r["v"], state), color=K["text"], fontsize=9.5, loc="left", pad=8)
            if c == len(rows) - 1:
                axes[1].legend(handles=[self._line(COL["Lf"], "přední"), self._line(COL["Lr"], "zadní")], ncols=2,
                               loc="lower right", bbox_to_anchor=(1.0, 1.0), frameon=False, fontsize=8,
                               labelcolor=K["muted"], borderaxespad=0.1, handlelength=1.4, columnspacing=1.2)

            def text(i, d=d, r=r):
                out = ["%g m/s · iterace %d" % (r["v"], d["it"][i])]
                for _y, series in kinds:
                    out += ["%s  %s" % (ce.num(d[s][i], 1 if s == "Q" else 3) + (" W" if s == "Q" else " N"), lab)
                            for s, lab, _c in series if d[s] is not None]
                return "\n".join(out)
            self.cross.add(axes, d["it"], text)
        plot.canvas.draw_idle()

    @staticmethod
    def _line(color, label):
        from matplotlib.lines import Line2D
        return Line2D([], [], color=color, linewidth=2.0, label=label)


# ---------------------------------------------------------------------- řezy
class SlicePage(Page):
    """Řez na buňkách sítě výpočtu – přesnější pohled než ve 3D, i se sítí a šipkami."""

    def __init__(self, res):
        super().__init__(res)
        self.plane = self.combo(PLANES, 150)
        self.field = self.combo([(f, n) for f, n, _u in FIELDS], 130)
        self.mesh = QCheckBox("Síť")
        self.mesh.setToolTip("Buňky sítě výpočtu v rovině řezu")
        self.arrows = QCheckBox("Šipky")
        self.arrows.setToolTip("Směr proudu v rovině řezu")
        for c in (self.mesh, self.arrows):
            c.toggled.connect(self.invalidate)
        self.note = QLabel()
        self.note.setStyleSheet("color: %s; font-size: 11px;" % K["dim"])
        bar = self.bar(self.plane, self.field, self.mesh, self.arrows, self.note)
        self.v.addWidget(bar)
        self.v.addWidget(self.new_plot(toolbar=True), 1)
        self.nav = self.plot.toolbar                # lupa a posun patří do řádku s výběrem řezu
        bar.layout().addWidget(self.nav)
        self.nav.setIconSize(QSize(16, 16))
        self.nav.setStyleSheet(
            "QToolBar { background: transparent; border: none; spacing: 0; }"
            "QToolBar::separator { background: transparent; width: 6px; }"
            "QToolButton { background: transparent; border: none; padding: 0 5px; min-height: 26px; }"
            "QToolButton:hover { background: %s; } QToolButton:checked { background: %s; }" % (K["panel2"], K["sel"]))
        for act in self.nav.actions():
            if isinstance(self.nav.widgetForAction(act), QLabel) or act.text() in ("Back", "Forward"):
                act.setVisible(False)                                   # souřadnice kurzoru, kroky zpět a vpřed
            elif not act.icon().isNull():
                act.setIcon(tinted(act.icon(), K["muted"]))
        self.nav.setFixedWidth(self.nav.sizeHint().width())
        res.shownChanged.connect(self.invalidate)

    def draw(self):
        plot, e = self.plot, self.res.ent()
        self.note.setText("")
        plane, field = self.plane.currentData(), self.field.currentData()
        if e is None:
            message(plot, PICK)
            return
        item = e["item"]
        names = ["x", "y", "z"] if plane == "hb" else [plane]
        rows = [r for r in e["m"]["good"] if any(os.path.isfile(slice_file(item, n, r["name"])) for n in names)]
        row, only = self.res.pick(rows)
        if row is None:
            cool = (item["info"] or {}).get("cooling")
            message(plot, "Auto nemá heatbox s kanály." if plane == "hb" and not cool else
                    "Tento řez ve výsledcích není. Ukládá se po dokončení první rychlosti.")
            return
        data = {n: load_npz(slice_file(item, n, row["name"])) for n in names}
        F = {n: field_values(d, field, row) for n, d in data.items() if d is not None}
        F = {n: f for n, f in F.items() if f is not None}
        if not F:
            message(plot, "Teplota se u auta bez kanálů nepočítá." if field == "temperature" else
                    "Tato veličina ve výsledcích není.")
            return
        fig = plot.fig
        fig.clear()
        W, H = plot.canvas.width(), plot.canvas.height()
        t_inf = float(((item["info"] or {}).get("thermal") or {}).get("t_inf_C") or 25.0)
        boxes, vals = {}, []
        for n, f in F.items():
            if plane == "hb":                       # panel = dutina heatboxu a kousek kanálů kolem ní
                o, eu, ev, _n, _x, _y = plane_proj(item, n)
                fr = cr.hb_frame(item)
                c = [float((fr["c"] - o) @ a) for a in (eu, ev)]
                s = float(max(fr["half"])) + 6.0
                boxes[n] = (c[0] - s, c[0] + s, c[1] - s, c[1] + s)
                q = cr._project(cr._xyz(data[n]), (o, eu, ev))
                f = f[(np.abs(q - c) <= s).all(axis=1)]
            vals.append(f)
        scale = color_scale(field, np.concatenate(vals), t_inf)
        left, right, top, bottom = 58, 108, 28, 40
        w = (W - left - right - 56 * (len(names) - 1)) / len(names)
        m, notes = None, []
        for i, n in enumerate(names):
            ax = axes_px(fig, W, H, left + i * (w + 56), top, w, H - top - bottom)
            got, note = draw_slice(ax, item, n, row, field, scale, boxes.get(n), self.mesh.isChecked(),
                                   self.arrows.isChecked())
            m = got or m
            if note and note not in notes:
                notes.append(note)
            if plane == "hb":
                ax.set_title({"x": "zepředu", "y": "z boku", "z": "shora"}[n], color=K["text"], fontsize=9.5,
                             loc="left")
        name, unit = next((x[1], x[2]) for x in FIELDS if x[0] == field)
        if m is not None:
            ax.apply_aspect()                       # stupnice je stejně vysoká jako řez (poměr stran je pevný)
            box = ax.get_position()
            tall = max(box.height, 150 / H)
            cax = fig.add_axes([(W - right + 24) / W, box.y0 + (box.height - tall) / 2, 12 / W, tall])
            cb_ = fig.colorbar(m, cax=cax)
            czech_ticks(cb_.ax.yaxis)
            cb_.set_label(name + (" [%s]" % unit if unit else ""), color=K["muted"], fontsize=8)
            cb_.ax.tick_params(colors=K["muted"], labelsize=7.5)
            cb_.outline.set_edgecolor(K["line"])
            lo, hi = scale[:2]
            step = next(s for s in (0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 20, 50, 100) if (hi - lo) / s <= 8)
            cb_.set_ticks(np.arange(np.ceil(lo / step - 1e-9), np.floor(hi / step + 1e-9) + 1) * step)
        self.note.setText(" ".join(([only] if only else []) + notes[:1]))
        plot.canvas.draw_idle()
        plot.reset_nav()


# ---------------------------------------------------------------------- kanály
class DuctPage(Page):
    """Průtok a tlaky v ústí kanálů a v otvorech heatboxu."""

    def __init__(self, res):
        super().__init__(res)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setStyleSheet("padding: 12px 14px 10px 14px;")
        self.v.addWidget(self.text)
        self.table = table(["Místo", "Směr", "Průtok\n[g/s]", "Rychlost\n[m/s]", "Cp0", "Cp", "Teplota\n[°C]",
                             "Průřez\n[mm²]"], stretch=0)
        for i, tip in ((4, "Součinitel celkového tlaku (průměr vážený průtokem). 1 = vzduch bez ztrát."),
                       (5, "Součinitel statického tlaku proti tlaku před autem. CFD chlazení ho jen odhaduje.")):
            self.table.horizontalHeaderItem(i).setToolTip(tip)
        self.table.setMaximumWidth(860)
        w = panel()
        h = QHBoxLayout(w)
        h.setContentsMargins(14, 0, 14, 14)
        h.addWidget(self.table, 1)
        h.addStretch(0)
        self.v.addWidget(w)
        self.v.addStretch(1)
        res.shownChanged.connect(self.invalidate)

    def draw(self):
        e, t = self.res.ent(), self.table
        rows = [r for r in e["m"]["good"] if os.path.isfile(os.path.join(e["item"]["dir"], "probes_%s.npz" % r["name"]))
                ] if e else []
        row, only = self.res.pick(rows)
        t.setRowCount(0)
        t.setVisible(row is not None)
        if row is None:
            cool = e is None or (e["item"]["info"] or {}).get("probes")
            self.text.setText(PICK if e is None else "Průtok kanály ve výsledcích není."
                                 if cool else "Auto nemá kanály, počítaly se jen síly.")
            return
        fs, h = ce.flow_summary(e["item"], row["name"]) or {"probes": {}, "mdot": None, "balance": None}, row["heat"]
        parts = []
        if fs["mdot"]:
            parts.append("Heatboxem proudí %s g/s" % ce.num(1000 * fs["mdot"], 2))
            if h:
                cp = float(((e["item"]["info"] or {}).get("thermal") or {}).get("cp") or 1006.43)
                parts[-1] += ", vzduch se v něm ohřeje o %s K" % ce.num(h["Q_cfd"] / (fs["mdot"] * cp), 1)
        if h:
            parts.append("Hotend odvede %s W a šroub %s W%s" % (
                ce.num(h["Q_hotend"], 1), ce.num(h["Q_bolt"], 1),
                ", střední součinitel přestupu tepla %s W/m²K" % ce.num(h["h"], 0) if h["h"] else ""))
        self.text.setText(". ".join(parts) + ("." if parts else ""))
        p_ref, way = ce.reference_pressure(row), {
            "hole": ("z heatboxu", "do heatboxu"), "inlet": ("dovnitř", "ven, proti směru"),
            "outlet": ("ven", "dovnitř, proti směru")}
        order = {"inlet": 0, "hole": 1, "outlet": 2}
        ps = sorted(fs["probes"].values(), key=lambda p: order.get(p["kind"], 3))
        t.setRowCount(len(ps))
        for r, p in enumerate(ps):
            back = p["mdot"] < 0
            cells = [p["label"][0].upper() + p["label"][1:], way.get(p["kind"], ("", ""))[back],
                     ce.num(1000 * abs(p["mdot"]), 2), ce.num(abs(p["u"]), 1), ce.num((p["p0"] - p_ref) / row["q"], 2),
                     ce.num((p["p"] - p_ref) / row["q"], 2), "–" if p["T"] is None else ce.num(p["T"], 1),
                     ce.num(p["area"] * 1e6, 0)]
            for c, x in enumerate(cells):
                it = QTableWidgetItem(x)
                if c == 1 and back and p["kind"] != "hole":
                    colored(it, "warn")
                if c > 1:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(r, c, it)
        self._fit()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        """Název místa vyplní volnou šířku; když by se v úzkém okně zkrátil, posouvá se tabulka do strany."""
        t = self.table
        h = t.horizontalHeader()
        need = sum(max(t.sizeHintForColumn(c), h.sectionSizeHint(c)) for c in range(t.columnCount()))
        fits = need + 2 * t.frameWidth() <= min(self.width() - 28, t.maximumWidth())
        h.setSectionResizeMode(0, QHeaderView.Stretch if fits else QHeaderView.ResizeToContents)
        t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff if fits else Qt.ScrollBarAlwaysOn)
        fit_rows(t)
        if not fits:
            t.setFixedHeight(t.maximumHeight() + t.horizontalScrollBar().sizeHint().height())
