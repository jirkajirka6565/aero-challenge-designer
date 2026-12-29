"""Panel kroku Experimenty: řady vířičů, vzduchové clony a vyhlazení sání (tvary počítá experiments.py a cowl.py)."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import experiments as ex
from .car_panel import plural
from .cowl import MIN_UP
from .editor2d import fmt
from .theme import K
from .widgets import Field, PanelPage, _hint, hline, icon_button, sub_header, text_button

FIELDS = (("x", "Poloha x", -2000, 2000, "Střed řady podélně (příď = záporné x)."),
          ("s", "Od osy auta", 0, 400, "Vzdálenost středu řady od osy auta po povrchu karoserie. 0 = jedna řada přes "
                                       "střed, jinak vznikne stejná řada na obou stranách."),
          ("w", "Šířka řady", *ex.WIDTH_LIM, "Kolik povrchu napříč řada pokryje."))


def _note(color):
    lab = QLabel("")
    lab.setWordWrap(True)
    lab.setStyleSheet("color: %s; padding: 4px 14px 6px 14px;" % color)
    return lab


def _mm(text):
    """Míry se na konci řádku nezalomí (pevné mezery)."""
    return text.replace(" ", "\u00a0")


class _Item(QWidget):
    """Řada v seznamu: klik ji vybere, koš smaže."""

    def __init__(self, i, panel):
        super().__init__()
        self.setObjectName("Panel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 0, 14, 4)
        h.setSpacing(4)
        self.btn = QPushButton("")
        self.btn.setCheckable(True)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setStyleSheet("text-align: left;")
        self.btn.clicked.connect(lambda: panel.vs.set(vg=i))
        self.rem = icon_button("trash", "Smazat řadu (Delete)", 30)
        self.rem.clicked.connect(lambda: panel.remove(i))
        h.addWidget(self.btn, 1)
        h.addWidget(self.rem)


class ExperimentsPanel(PanelPage):
    pickRequested = Signal()
    pickCancelled = Signal()

    def __init__(self, ctrl, vs):
        super().__init__("Experimenty", scroll=True)
        self.ctrl, self.vs = ctrl, vs
        v = self.v
        v.addWidget(sub_header("Vířiče"))
        self.empty = _hint("Malé lamely, které přimíchají do pomalého vzduchu u povrchu rychlý vzduch zvenku. Proud pak "
                           "vydrží i na strmější zádi a odtrhne se až na jejím konci.")
        v.addWidget(self.empty)
        self.items = []
        self.list = QVBoxLayout()
        self.list.setContentsMargins(0, 6, 0, 0)
        self.list.setSpacing(0)
        v.addLayout(self.list)
        self.add = text_button("Přidat řadu", "plus", primary=True)
        self.add.setToolTip("Klik ve 3D kamkoli na karoserii")
        self.sug = text_button("Navrhnout")
        self.sug.setToolTip("Řada na střeše kousek před místem, kde se záď začne prudce svažovat")
        self.buttons(self.add, self.sug)
        self.pick_box = QWidget()
        h = QHBoxLayout(self.pick_box)
        h.setContentsMargins(14, 0, 14, 8)
        lab = QLabel("Klikněte ve 3D na místo, kam řada přijde.")
        lab.setWordWrap(True)
        lab.setStyleSheet("color: %s;" % K["amber"])
        self.pick_cancel = text_button("Zrušit")
        h.addWidget(lab, 1)
        h.addWidget(self.pick_cancel)
        self.pick_box.hide()
        v.addWidget(self.pick_box)
        self.none = _note(K["muted"])                # proč záď vířiče nepotřebuje (odpověď na Navrhnout)
        self.none.hide()
        v.addWidget(self.none)
        self.detail = QWidget()
        dv = QVBoxLayout(self.detail)
        dv.setContentsMargins(0, 0, 0, 0)
        dv.setSpacing(0)
        self.fields = {}
        for key, label, lo, hi, tip in FIELDS:
            f = Field(label, "mm", lo, hi)
            f.setToolTip(tip)
            f.edited.connect(lambda val, k=key: self._set(k, val))
            self.fields[key] = f
            dv.addWidget(f)
        self.info, self.warn = _note(K["muted"]), _note(K["amber"])
        dv.addWidget(self.info)
        dv.addWidget(self.warn)
        v.addWidget(self.detail)
        v.addSpacing(8)
        v.addWidget(hline())
        v.addWidget(sub_header("Vzduchové clony"))
        self.cur = QCheckBox("Clona před předními koly")
        self.cur.setStyleSheet("padding: 6px 14px;")
        self.cur.toggled.connect(self._set_curtain)
        v.addWidget(self.cur)
        self.cur_info, self.cur_warn = _note(K["muted"]), _note(K["amber"])
        v.addWidget(self.cur_info)
        v.addWidget(self.cur_warn)
        v.addSpacing(8)
        v.addWidget(hline())
        v.addWidget(sub_header("Sání"))
        self.cowl = QCheckBox("Vyhladit sání do konce")
        self.cowl.setStyleSheet("padding: 6px 14px;")
        self.cowl.toggled.connect(self._set_cowl)
        v.addWidget(self.cowl)
        self.cowl_info, self.cowl_warn = _note(K["muted"]), _note(K["amber"])
        v.addWidget(self.cowl_info)
        v.addWidget(self.cowl_warn)
        v.addSpacing(8)
        v.addWidget(hline())
        v.addSpacing(4)
        v.addWidget(_hint("Všechno je pevná součást karoserie, takže se to objeví v pravidlech, v exportu STL i v CFD. "
                          "Jestli to pomůže, ukáže CFD: model duplikujte, v kopii to vypněte a obě auta odešlete "
                          "v jedné dávce."))
        v.addStretch(1)
        for w in self.findChildren(QWidget):          # jednolité pozadí panelu i pod poli a tlačítky
            if type(w) in (QWidget, Field):
                w.setObjectName("Panel")
                w.setAttribute(Qt.WA_StyledBackground, True)
        self.add.clicked.connect(self.pickRequested)
        self.pick_cancel.clicked.connect(self.pickCancelled)
        self.sug.clicked.connect(self.suggest)

    # ------------------------------------------------------------ stav
    def set_picking(self, on):
        self.pick_box.setVisible(bool(on))
        self.add.setEnabled(not on)
        self.sug.setEnabled(not on)

    def _rows(self):
        return ex.data_of(self.ctrl.design().data.get("experiments"))["vg"]

    def index(self, rows):
        return min(max(self.vs.vg, 0), len(rows) - 1)

    def refresh(self, d):
        """Ukáže data návrhu d; spočítané velikosti hned, jak je má vlákno 3D pohledu hotové."""
        data = ex.data_of(d.data.get("experiments"))
        rows, res = data["vg"], ex.ready(d)
        i = self.index(rows)
        self.empty.setVisible(not rows)
        if len(self.items) != len(rows):
            for w in self.items:
                self.list.removeWidget(w)
                w.hide()
                w.deleteLater()
            self.items = [_Item(k, self) for k in range(len(rows))]
            for w in self.items:
                self.list.addWidget(w)
        for k, w in enumerate(self.items):
            w.btn.setChecked(k == i)
            r = res[0][k] if res else None
            if r is not None:
                w.btn.setText("Řada %d  ·  %s" % (k + 1, "nejde umístit" if r.problem else
                                                  plural(len(r.vanes), "lamela", "lamely", "lamel")))
            elif not w.btn.text():
                w.btn.setText("Řada %d" % (k + 1))
        self.detail.setVisible(bool(rows))
        if rows:
            self.none.hide()
            r = res[0][i] if res else None
            for key, f in self.fields.items():
                f.set_value(getattr(r, key) if r is not None else rows[i][key])      # za spodní hranu boku řada nejde
            self._row_text(r)
        self.cur.blockSignals(True)
        self.cur.setChecked(data["curtain"]["on"])
        self.cur.blockSignals(False)
        self._curtain_text(data["curtain"]["on"], res[1] if res else None)
        self.cowl.blockSignals(True)
        self.cowl.setChecked(data["cowl"]["on"])
        self.cowl.blockSignals(False)
        self._cowl_text(data["cowl"]["on"], res[2] if res else None)

    def _row_text(self, r):
        if r is None:                              # počítá se: předchozí text zůstane, jen zešedne
            self.info.setEnabled(False)
            if not self.info.text():
                self.info.setText("Počítám velikost…")
            return
        self.info.setEnabled(True)
        sz, warn = r.size, r.problem or ""
        self.info.setText("" if r.problem else
                          "Mezní vrstva tu má %s, lamely jsou proto %s vysoké, %s dlouhé a %s silné." % tuple(
                              _mm(fmt(v) + " mm") for v in (r.delta, sz["h"], sz["len"], sz["t"])))
        if not r.problem and r.dropped:
            warn = "%s: v místě je podběh, otvor kanálu, vyhlazené sání, ostrá hrana nebo jiná řada." % plural(
                r.dropped, "lamela se nevejde", "lamely se nevejdou", "lamel se nevejde")
        elif not r.problem and sz["h"] > 0.6 * r.delta:
            warn = "Mezní vrstva je tu tenčí než nejmenší lamela, jakou jde vytisknout. Dál od přídě vyjde líp."
        self.info.setVisible(not r.problem)
        self.warn.setText(warn)
        self.warn.setVisible(bool(warn))

    def _curtain_text(self, on, c):
        if not on:
            self.cur_info.setEnabled(True)
            self.cur_info.setText("Vzduch z rohu přídě vyfoukne úzkou štěrbinou podél předního kola, takže proud kolem "
                                  "něj je klidnější.")
            self.cur_info.show()
            self.cur_warn.hide()
            return
        if c is None:
            self.cur_info.setEnabled(False)
            return
        self.cur_info.setEnabled(True)
        warn = c.problem or c.note or ""
        if c.clash:
            warn = "Clona zasahuje do kanálu %s. Posuňte vstup kanálu dál od rohu přídě." % ", ".join(c.clash)
        self.cur_info.setText("" if c.channel is None else
                              "Sání v rohu přídě %s, štěrbina před kolem %s." % (
                                  _mm("%.0f × %.0f mm" % c.inlet), _mm("%s × %.0f mm" % (fmt(c.slot[0]), c.slot[1]))))
        self.cur_info.setVisible(c.channel is not None)
        self.cur_warn.setText(warn)
        self.cur_warn.setVisible(bool(warn))

    def _cowl_text(self, on, cowls):
        self.cowl_info.setEnabled(not on or cowls is not None)
        if not on:
            self.cowl_info.setText("Vstup, který vyčnívá ze střechy nebo z boku, dostane oblé hrany a za ním povede "
                                   "hladký hřbet až na konec zádě. Proud se pak za vstupem hned neodtrhne.")
            self.cowl_info.show()
            self.cowl_warn.hide()
            return
        if cowls is None:                          # počítá se
            return
        text = []
        for c in cowls:
            if c.problem is None:
                end = "splyne s karoserií" if not c.whole else "končí %s %s" % (
                    _mm("%.0f mm" % c.step), "nad zádí" if c.roof else "vedle hrany zádě")
                text.append("%s: hrana vstupu je zaoblená o %s, hřbet %s nejvýš o %.0f° a %s." % (
                    c.name, _mm(fmt(c.lip) + " mm"), "klesá" if c.roof else "se sbíhá k ose auta", c.slope, end))
                if c.steep:
                    text.append("%s a proud by se na něm mohl odtrhnout. Čím méně vstup vyčnívá, tím %s konec bude." % (
                        ("Níž by musel klesat strměji", "níž") if c.roof else ("Blíž by se musel sbíhat víc", "blíž")))
        warn = [c.problem for c in cowls if c.problem]
        if not cowls:
            warn = ["Žádné sací hrdlo nevyčnívá z karoserie aspoň o %s." % _mm(fmt(MIN_UP) + " mm")]
        for lab, lines in ((self.cowl_info, text), (self.cowl_warn, warn)):
            lab.setText(" ".join(dict.fromkeys(lines)))
            lab.setVisible(bool(lines))

    # ------------------------------------------------------------ úpravy
    def _edit(self, fn, key=None):
        def run(data):
            data.update(ex.data_of(data))          # doplnit klíče, které ve starším projektu chybí
            fn(data)
        self.ctrl.edit("experiments", run, key=key)

    def _set(self, key, val):
        rows = self._rows()
        if rows:
            i = self.index(rows)
            self._edit(lambda data: data["vg"][i].__setitem__(key, round(float(val), 1)), key="vg-%d-%s" % (i, key))

    def _set_curtain(self, on):
        self._edit(lambda data: data["curtain"].__setitem__("on", bool(on)))

    def _set_cowl(self, on):
        self._edit(lambda data: data["cowl"].__setitem__("on", bool(on)))

    def _append(self, row):
        self.vs.vg = len(self._rows())
        self._edit(lambda data: data["vg"].append(row))

    def add_at(self, p):
        """Nová řada v bodě p na povrchu karoserie; šířka podle toho, jak daleko je povrch napříč rovný."""
        d = self.ctrl.design()
        r = ex.closest(d, p)
        if r is not None:
            self._append(dict(r, w=ex.free_width(d, r["x"], r["s"])))

    def move_to(self, i, r):
        """Přetažení řady i na jiné místo r = {"x", "s"}."""
        if 0 <= i < len(self._rows()):
            self._edit(lambda data: data["vg"][i].update(x=r["x"], s=r["s"]))

    def remove(self, i=None):
        rows = self._rows()
        if rows:
            i = self.index(rows) if i is None else i
            self.vs.vg = max(min(self.vs.vg, len(rows) - 2), 0)
            self._edit(lambda data: data["vg"].pop(i))

    def suggest(self):
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            row, x0, slope = ex.suggest(self.ctrl.design())
        finally:
            QApplication.restoreOverrideCursor()
        from .geometry import TAIL_MAX
        if row is None:
            self.none.setText("Střecha klesá k zádi nejvýš o %.0f°, takže na ní proud drží sám a vířiče by jen přidaly "
                              "odpor. Smysl mají, když záď klesá víc než o %.0f°." % (slope, TAIL_MAX))
            self.none.show()
            return
        same = [k for k, r in enumerate(self._rows()) if abs(r["x"] - row["x"]) < 3 and r["s"] < 1.0]
        if same:
            self.vs.set(vg=same[0])
        else:
            self._append(row)
        self.ctrl.notice.emit("Od x %.0f mm záď klesá víc než o %.0f°, řada je %.0f mm před tímto místem." % (
            x0, TAIL_MAX, x0 - row["x"]))
