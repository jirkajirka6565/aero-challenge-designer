"""Paretova fronta: výpočet a graf, společné pro srovnání aut (car_charts) i chladicích soustav (cfd_results).

Vodorovně je odpor (menší je lepší), svisle chlazení (větší je lepší). Na frontě leží návrh, ke kterému není žádný jiný
aspoň stejně dobrý v obojím a v jednom lepší. Auto mimo frontu nezíská za odpor a chlazení dohromady nikdy víc bodů než
to, které ho předčí, ať mají ostatní týmy výsledky jakékoli (body obou kategorií rostou s každým zlepšením).
"""
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QToolTip

from . import car_charts as ch
from .theme import K

FEW = "Na frontu jsou potřeba aspoň dva návrhy s odporem i chlazením."


def front(cost, gain):
    """Indexy návrhů na frontě od nejmenšího odporu (cost menší = lepší, gain větší = lepší). Návrhy bez hodnoty (None,
    NaN) se vynechají, úplně stejné návrhy jsou na frontě všechny."""
    pts = [(float(c), -float(g), i) for i, (c, g) in enumerate(zip(cost, gain))
           if c is not None and g is not None and np.isfinite(c) and np.isfinite(g)]
    out, last = [], None
    for c, g, i in sorted(pts):
        if last is None or g < last[1] or (c, g) == last:
            out.append(i)
            last = (c, g)
    return out


def beaten_by(i, cost, gain, on):
    """Návrh z fronty, který předčí návrh i nejvíc (součet poměrných rozdílů odporu a chlazení). None = i je na
    frontě."""
    if i in on:
        return None

    def lead(j):
        return (cost[i] - cost[j]) / (abs(cost[i]) or 1.0) + (gain[j] - gain[i]) / (abs(gain[i]) or 1.0)
    return max((j for j in on if cost[j] <= cost[i] and gain[j] >= gain[i]), key=lead)


# Kam se zkouší dát jméno (strana od bodu): na frontě nahoru doleva, kde podle definice žádný návrh není.
_SIDES_ON = [(-1, 1), (-1, 0), (0, 1), (1, 1), (1, -1), (0, -1), (-1, -1), (1, 0)]
_SIDES_OFF = [(1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (0, 1), (1, 1), (-1, 1)]


class FrontChart:
    """Graf fronty na plátně plot (cr.Plot). Bublina patří návrhu, který je nejblíž myši, klik zavolá pick(klíč)."""
    REACH = 18.0                 # [px] nejvzdálenější bod, ke kterému se myš ještě přichytí

    def __init__(self, plot, pick=None, comma=True):
        self.plot, self.pick, self.comma = plot, pick, comma
        self.clear()
        c = plot.canvas
        c.mpl_connect("motion_notify_event", self._move)
        c.mpl_connect("figure_leave_event", lambda _e: self._hover(None))
        c.mpl_connect("button_press_event", self._click)

    def clear(self):
        """Na plátně bude jiný graf."""
        self.pts, self.on, self.at = [], [], np.zeros((0, 2))
        self.ax = self.ring = self.halo = self.over = None
        self.plot.canvas.unsetCursor()

    # ------------------------------------------------------------ kreslení
    def draw(self, pts, titles, xlab, ylab, cur=None, same=None, few=FEW):
        """pts: návrhy [{"key", "label", "x", "y", "tip", "sure" (False = výsledek se neustálil, prázdný bod), "name"
        (celé jméno do bubliny)}];
        titles, xlab, ylab: varianty textu od nejdelší; cur: klíč vybraného návrhu; same: (funkce y(x), popis) čárkované
        čáry stejných bodů; few: věta místo grafu, když je návrhů málo."""
        self.clear()
        plot, fig = self.plot, self.plot.fig
        if len(pts) < 2:
            ch.message(plot, few)
            return
        fig.clear()
        W, H = plot.canvas.width(), plot.canvas.height()
        w, h = W - 64 - 18, H - 54 - 44
        self.ax = ax = ch.axes_px(fig, W, H, 64, 54, w, h)
        if not self.comma:
            from matplotlib.ticker import ScalarFormatter
            for a in (ax.xaxis, ax.yaxis):
                a.set_major_formatter(ScalarFormatter(useOffset=False))
        self.pts = pts
        X, Y = np.array([p["x"] for p in pts], float), np.array([p["y"] for p in pts], float)
        side = min(90.0, 0.13 * w)
        (x0, x1), (y0, y1) = self._span(X, w, side, side), self._span(Y, h, 24.0, 28.0)
        ax.set_xlim(x0, x1)
        ax.set_ylim(y0, y1)
        self._fit(lambda t: ax.set_xlabel(t, fontsize=8.5), xlab, "width", w)
        self._fit(lambda t: ax.set_ylabel(t, fontsize=8.5), ylab, "height", h)
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        ch.fit_title(ax, titles, w)

        self.on = front(X, Y)
        off = [i for i in range(len(pts)) if i not in self.on]
        sx, sy = [X[self.on[0]]], [Y[self.on[0]]]              # schody: mezi dvěma návrhy platí ten s menším odporem
        for i in self.on[1:]:
            sx += [X[i], X[i]]
            sy += [sy[-1], Y[i]]
        ax.fill([sx[0]] + sx + [x1, x1], [y0] + sy + [sy[-1], y0], color=K["acc"], alpha=0.07, linewidth=0, zorder=1)
        ax.plot(sx, sy, color=K["acc"], linewidth=1.5, solid_joinstyle="miter", zorder=3)
        lines = [(sx, sy)]
        if same is not None:
            xs = np.linspace(x0, x1, 200)
            lines.append((xs, same[0](xs)))
            ax.plot(*lines[1], color=K["muted"], linewidth=1.1, dashes=(5, 4), zorder=2)
        for idx, color, size, z in ((off, K["dim"], 7.2, 4), (self.on, K["acc"], 8.6, 5)):
            for sure in (True, False):
                s = [i for i in idx if bool(pts[i].get("sure", True)) is sure]
                ax.plot(X[s], Y[s], linestyle="none", marker="o", markerfacecolor=color if sure else K["bg"],
                        markeredgecolor=K["bg"] if sure else color, markersize=size if sure else size - 1.4,
                        markeredgewidth=1.4, zorder=z)
        kw = dict(linestyle="none", marker="o", markerfacecolor="none", markersize=12.5, visible=False)
        self.ring = ax.plot([X[0]], [Y[0]], markeredgecolor=K["text"], markeredgewidth=1.4, zorder=6, **kw)[0]
        self.halo = ax.plot([X[0]], [Y[0]], markeredgecolor=K["muted"], markeredgewidth=1.0, zorder=6, **kw)[0]
        self._legend(ax, bool(off), not all(p.get("sure", True) for p in pts), same)
        self.at = ax.transData.transform(np.column_stack([X, Y]))
        self._names(ax, off, lines)
        self.select(cur)

    def select(self, key):
        """Kroužek kolem vybraného návrhu."""
        if self.ring is not None:
            self._put(self.ring, next((i for i, p in enumerate(self.pts) if p["key"] == key), None))
            self.plot.canvas.draw_idle()

    def _put(self, ring, i):
        ring.set_visible(i is not None)
        if i is not None:
            ring.set_data([self.pts[i]["x"]], [self.pts[i]["y"]])

    @staticmethod
    def _span(v, px, a, b):
        """Meze osy: a, b = místo v pixelech před prvním a za posledním bodem. Rozsah nejméně 5 % hodnoty, ať
        nepatrné rozdíly nevypadají velké."""
        lo, hi = float(v.min()), float(v.max())
        need = 0.05 * max(abs(lo), abs(hi)) or 1.0
        if hi - lo < need:
            lo, hi = 0.5 * (lo + hi - need), 0.5 * (lo + hi + need)
        k = (hi - lo) / max(px - a - b, 40.0)
        return (max(lo - a * k, 0.0) if lo >= 0 else lo - a * k), hi + b * k

    def _fit(self, put, texts, side, room):
        """Popis osy: první varianta, která se vejde na délku osy [px]."""
        for t in texts:
            box = put(t).get_window_extent(self.plot.canvas.get_renderer())
            if getattr(box, side) <= room * self.plot.canvas.device_pixel_ratio:
                break

    def _legend(self, ax, off, unsure, same):
        from matplotlib.lines import Line2D
        dot = dict(marker="o", linestyle="none", markeredgecolor="none")
        items = [Line2D([], [], color=K["acc"], markersize=6.2, label="na frontě", **dot)]
        if off:
            items.append(Line2D([], [], color=K["dim"], markersize=5.6, label="mimo frontu", **dot))
        if unsure:
            items.append(Line2D([], [], markerfacecolor="none", markersize=5.0, label="neustálený výsledek",
                                **dict(dot, markeredgecolor=K["muted"])))
        if same is not None:
            items.append(Line2D([], [], color=K["muted"], linewidth=1.1, dashes=(4, 3), label=same[1]))
        ax.legend(handles=items, loc="lower left", bbox_to_anchor=(0.0, 1.0), ncols=len(items), frameon=False,
                  fontsize=8, labelcolor=K["muted"], handlelength=1.6, borderaxespad=0.15, borderpad=0.1,
                  columnspacing=1.4, handletextpad=0.4)

    def _names(self, ax, off, lines):
        """Jména u bodů: každé na první volnou stranu, fronta má přednost. Co se nevejde, zůstane jen v bublině."""
        rend, inv = ax.figure.canvas.get_renderer(), ax.transData.inverted()
        s = self.plot.canvas.device_pixel_ratio
        frame = ax.get_window_extent(rend)
        busy = [(x - 14 * s, y - 8 * s, x + 14 * s, y + 8 * s) for x, y in self.at]    # jméno u cizího bodu by mátlo
        for xy in lines:
            line = ax.transData.transform(np.column_stack(xy))
            for (xa, ya), (xb, yb) in zip(line[:-1], line[1:]):
                busy.append((min(xa, xb) - 2 * s, min(ya, yb) - 2 * s, max(xa, xb) + 2 * s, max(ya, yb) + 2 * s))
        tip = ax.annotate("↖ lepší", (0, 1), xycoords="axes fraction", xytext=(5, -5), textcoords="offset points",
                          ha="left", va="top", color=K["dim"], fontsize=8.5)
        busy.append(tuple(tip.get_window_extent(rend).extents))
        names = [(i, _SIDES_ON, K["text"], 8.6) for i in reversed(self.on)] + [
            (i, _SIDES_OFF, K["dim"], 7.8) for i in sorted(off, key=lambda i: -self.at[i][1])]
        for i, sides, color, size in names:
            t = ax.text(0, 0, self.pts[i]["label"], color=color, fontsize=size, ha="left", va="bottom", zorder=7)
            box = t.get_window_extent(rend)
            for ux, uy in sides:
                g = (7.0 if ux and uy else 11.0) * s
                x = self.at[i][0] + ux * g - {1: 0.0, 0: 0.5, -1: 1.0}[ux] * box.width
                y = self.at[i][1] + uy * g - {1: 0.0, 0: 0.5, -1: 1.0}[uy] * box.height
                b = (x, y, x + box.width, y + box.height)
                if b[0] >= frame.x0 and b[2] <= frame.x1 and b[1] >= frame.y0 and b[3] <= frame.y1 and not any(
                        b[0] < q[2] and q[0] < b[2] and b[1] < q[3] and q[1] < b[3]
                        for k, q in enumerate(busy) if k != i):
                    t.set_position(inv.transform((x, y)))
                    busy.append(b)
                    break
            else:
                t.remove()

    # ------------------------------------------------------------ myš
    def _near(self, ev):
        """Návrh nejblíž myši (index), nebo None."""
        if self.ax is None or ev.x is None or not len(self.at):
            return None
        d = np.hypot(*(self.at - (ev.x, ev.y)).T)
        i = int(np.argmin(d))
        return i if d[i] <= self.REACH * self.plot.canvas.device_pixel_ratio else None

    def _move(self, ev):
        if self.ax is not None:
            self._hover(self._near(ev))

    def _hover(self, i):
        if self.ax is None:
            return
        canvas = self.plot.canvas
        if i != self.over:
            self.over = i
            self._put(self.halo, i)
            if i is not None and self.pick is not None:
                canvas.setCursor(Qt.PointingHandCursor)
            else:
                canvas.unsetCursor()
            canvas.draw_idle()
        if i is None:
            QToolTip.hideText()
        else:
            QToolTip.showText(QCursor.pos(), self.tip(i), canvas)

    def _click(self, ev):
        i = self._near(ev) if ev.button == 1 else None
        if i is not None and self.pick is not None:
            self.pick(self.pts[i]["key"])

    def tip(self, i):
        """Bublina: jméno, čísla návrhu a proč na frontě (ne)je."""
        p = self.pts[i]
        return "%s\n%s\n%s" % (p.get("name") or p["label"], p["tip"], self.why(i))

    def why(self, i):
        """Mimo frontu: který návrh ho předčí a o kolik. Na frontě: co stojí a přináší proti předchozímu."""
        j, k = beaten_by(i, [p["x"] for p in self.pts], [p["y"] for p in self.pts], self.on), 0
        if j is None:
            k = self.on.index(i)
            if not k:
                return "Na frontě, má nejmenší odpor."
            j = self.on[k - 1]
        p, q = self.pts[i], self.pts[j]
        a, b, drag = (p, q, "větší odpor") if k else (q, p, "menší odpor")             # a proti b
        diff = [(100 * abs(a["x"] - b["x"]) / (abs(b["x"]) or 1.0), drag),
                (100 * (a["y"] - b["y"]) / (abs(b["y"]) or 1.0), "větší chlazení")]
        text = " a ".join("o %s %% %s" % (("%.*f" % (d < 1, d)).replace(".", "," if self.comma else "."), t)
                          for d, t in diff if d >= 0.05) or "skoro stejné hodnoty"
        return ("Na frontě. Proti %s má %s." if k else "Mimo frontu: %s má %s.") % (q["label"], text)
