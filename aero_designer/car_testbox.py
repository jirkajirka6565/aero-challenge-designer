"""Box s testy v záložce Nová simulace (krok CFD), hned nad připojením na Chronos.

Test simulací krátce ověří, že nastavení ve Fluentu odpovídá zadání, Convergence study spočítá stejné auto na třech
sítích. Každý má tlačítko na spuštění, stažení a zobrazení vyhodnocení; pod nimi je malá tabulka s průběhem posledního
spuštění obou. Spouští a stahuje CarStep (car_panel), vyhodnocují car_test a car_study, podrobnosti ukáže stránka Dávka
v záložce Vyhodnocení výsledků.
"""
import time

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from . import car_batch as cbt
from . import car_cfd as cc
from . import car_eval as ce
from . import car_test
from . import cfd_test as ct
from .car_panel import LEVEL_COLOR
from .cfd_send import connection
from .theme import K
from .widgets import icon_button, mono_font, text_button, ui_font

KINDS = ("test", "study")


# ====================================================================== řádky tabulky
def span(h):
    """Doba výpočtu: 40 min, 2 h 51, 15 h."""
    m = int(round(60.0 * h))
    return "%d min" % m if m < 60 else "%d h %02d" % divmod(m, 60) if m < 600 else "%d h" % round(h)


def about(h):
    """Odhad doby: ~40 min, ~2,4 h. Těsně před koncem nic."""
    return "" if h is None or h < 0.08 else "~" + ce.hours_text(h)


def run_state(b, it, rep):
    """(stav, úroveň z LEVEL_COLOR, čas) jednoho výpočtu testu nebo studie. Čas s vlnovkou je odhad, kolik ještě
    zbývá, bez ní skutečná doba výpočtu. rep = vyhodnocení, které patří k tomuhle běhu, nebo None."""
    st = ce.item_state(b, it["slug"])
    stage, on = st["stage"], " · %s" % st["on"] if st["on"] else ""
    if not b.get("nodes"):
        return "neodesláno", "none", ""
    if stage not in ct.DONE_STAGES:
        p = ce.progress(b, it["slug"])
        if st["dead"]:
            return "uzel %s přestal běžet" % st["node"], "fail", ""
        if st["wait"]:
            return st["wait"] + on, "run", ""
        if stage == "meshing":
            return "tvoří síť" + on, "run", about(p["left"])
        if stage == "solving":
            return "počítá %d %%%s" % (100 * (p["part"] or 0), on), "run", about(p["left"])
        if stage == "nodes":
            return "zkouší víc uzlů", "run", ""
        if stage == "packing":
            return "balí výsledky" + on, "run", ""
        if st["claimed"] or not b.get("last_status"):
            return "spouští se" + on, "run", ""
        return ("čeká na uzel", "none", about(p["hours"])) if cbt.running(b) else ("nedopočítáno", "warn", "")
    took = span((st["end"] - st["start"]) / 3600.0) if st["start"] and st["end"] else ""
    if stage != "done":
        text, level = ("chyba", "fail") if stage == "failed" else ("zastaveno", "warn")
        return text if rep else "%s, stáhni logy" % text, level, took
    if rep is None:
        return "hotovo, stáhni", "ok", took
    if b.get("study"):
        return ce.run_text(ce.item_run(b, it["slug"]), 2) + (took,)
    n = sum(level == "POZOR" for level, _t in rep["lines"])
    if rep["verdict"] == "CHYBA":
        return "nastavení nesedí" if rep["short"].startswith("Nesedí") else "chyba", "fail", took
    return ("sedí, %d upozornění" % n, "warn", took) if n else ("vše sedí", "ok", took)


def group(b, rep, error=""):
    """Poslední test nebo studie do tabulky: {"id", "rows": [{"slug", "name", "text", "level", "time", "tip"}], "note":
    (věta pod řádky, barva) nebo None}. error = proč se nepovedlo stažení."""
    done, out = car_test.evaluated(b, rep), []
    meshes = {i["slug"]: cbt.mesh_preset(cbt.item_mesh(b, i["slug"])) for i in b["items"]}
    for it in sorted(b["items"], key=lambda i: meshes[i["slug"]]["cells"]):
        st, mesh = ce.item_state(b, it["slug"]), meshes[it["slug"]]
        text, level, took = run_state(b, it, rep if it["slug"] in done else None)
        tip = ["%s, %s" % (cbt.KIND_NAME[cbt.kind(b)], it["label"]),
               "%s síť, asi %s mil. buněk%s" % (mesh["label"], ce.num(it.get("cells") or mesh["cells"]), ", %s %s" % (
                   "uzly" if len(st["nodes"]) > 1 else "uzel", " + ".join(st["nodes"])) if st["node"] else "")]
        if st["stage"] == "solving" and st["phase"] and not st["wait"]:
            tip.append("Počítá se %s, iterace %s." % (st["phase"], st["iter"] or 0))
        elif (st["wait"] or st["stage"] in ("failed", "stopped")) and st["message"]:
            tip.append("%s%s." % (st["message"][0].upper(), st["message"][1:].rstrip(".")))
        if took:
            tip.append("%s %s." % ("Trvalo to" if took[0] != "~" else "Zbývá asi" if level == "run" else "Potrvá asi",
                                   took.lstrip("~")))
        out.append({"slug": it["slug"], "name": "Test" if b.get("test") else mesh["label"], "text": text,
                    "level": level, "time": took, "tip": "\n".join(tip + ["Klik ukáže podrobnosti."])})
    return {"id": b["id"], "rows": out, "note": _note(b, rep if done else None, error)}


def stale_note(b):
    """Bez připojení se stav neobnovuje – z kdy je ten poslední."""
    t = b.get("last_status_time")
    if not t:
        return "Stav výpočtu se načte po připojení na Chronos.", K["dim"]
    day = "" if t[:10] == time.strftime("%Y-%m-%d") else "%s.%s. " % (t[8:10], t[5:7])
    return "Stav z %s%s, nový se načte po připojení." % (day, t[11:16]), K["dim"]


def _note(b, rep, error):
    """Co se nepovedlo, k čemu studie došla nebo proč ji po testu zatím nespouštět."""
    if error:
        return error, K["red"]
    left = ce.left_over(b)
    if left:
        return left, K["amber"]
    if rep and b.get("test") and rep["verdict"] != "CHYBA" and car_test.old_meshes(b):
        return "Od tohoto testu se změnily sítě. Než pošleš další auta, pusť nový.", K["muted"]
    if rep and rep["short"] and (b.get("study") or rep["verdict"] == "CHYBA" or rep.get("no_study")):
        level = next((lv for lv, text in rep["lines"] if text == rep["short"]), rep["verdict"])
        return rep["short"].replace(" %", "\u00a0%"), {"CHYBA": K["red"], "POZOR": K["amber"]}.get(level, K["muted"])
    if rep and rep.get("pair") and not rep["pair"]["ok"]:
        return "Výpočet přes víc uzlů nefunguje: %s" % rep["pair"]["text"], K["amber"]
    return None


class RunTable(QWidget):
    """Malá tabulka bez záhlaví: jméno, stav s tečkou a čas. Klik na řádek otevře podrobnosti."""
    clicked = Signal(str, str)    # id testu nebo studie, výpočet na řádku
    RH, PAD, EDGE = 20, 8, 4      # výška řádku, okraj vlevo a vpravo, okraj nad a pod řádky skupiny

    def __init__(self, parent=None):
        super().__init__(parent)
        self.groups, self._at, self._hover = [], [], None      # _at: [(y, výška, skupina)], _hover: (skupina, řádek)
        self.f_name, self.f_text, self.f_note = ui_font(8.6), mono_font(7.8), ui_font(8.2)
        self.setMouseTracking(True)
        self.setAccessibleName("Průběh testů")
        self.setVisible(False)

    def set_groups(self, groups):
        self.groups = groups
        self.setVisible(bool(groups))
        self._place()

    def _place(self):
        """Polohy skupin a výška tabulky; věta pod řádky se zalamuje podle šířky."""
        y, self._at = 1, []
        fm, w = QFontMetrics(self.f_note), max(self.width() - 2 * self.PAD, 60)
        for g in self.groups:
            g["note_h"] = fm.boundingRect(QRect(0, 0, w, 999), Qt.TextWordWrap, g["note"][0]).height() + 3 if (
                g["note"]) else 0
            h = 2 * self.EDGE + self.RH * len(g["rows"]) + g["note_h"]
            self._at.append((y, h, g))
            y += h + 1
        if self.height() != y:
            self.setFixedHeight(y)
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(K["line"]), 1))
        p.setBrush(QColor(K["bg"]))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        fm_t, right = QFontMetrics(self.f_text), self.width() - self.PAD
        x_dot = self.PAD + 9 + max((QFontMetrics(self.f_name).horizontalAdvance(r["name"]) for g in self.groups
                                    for r in g["rows"]), default=0)
        for i, (y, h, g) in enumerate(self._at):
            if i:
                p.setPen(QPen(QColor(K["line"]), 1))
                p.drawLine(QPointF(1, y - 0.5), QPointF(self.width() - 1, y - 0.5))
            for j, r in enumerate(g["rows"]):
                top = y + self.EDGE + self.RH * j
                if self._hover == (i, j):
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(K["panel2"]))
                    p.drawRoundedRect(QRectF(3, top, self.width() - 6, self.RH), 3, 3)
                p.setFont(self.f_name)
                p.setPen(QColor(K["muted"]))
                p.drawText(QRectF(self.PAD, top, x_dot, self.RH), Qt.AlignVCenter, r["name"])
                color = LEVEL_COLOR[r["level"]]
                p.setPen(Qt.NoPen if color else QPen(QColor(K["dim"]), 1.1))
                p.setBrush(QColor(color) if color else Qt.NoBrush)
                p.drawEllipse(QPointF(x_dot + 3, top + self.RH / 2), 3.0 if color else 2.6, 3.0 if color else 2.6)
                p.setFont(self.f_text)
                w = fm_t.horizontalAdvance(r["time"])
                p.setPen(QColor(K["dim"]))
                p.drawText(QRectF(right - w - 1, top, w + 2, self.RH), Qt.AlignVCenter, r["time"])
                room = right - x_dot - 12 - (w + 8 if w else 0)
                p.setPen(QColor(K["text"] if color else K["muted"]))
                p.drawText(QRectF(x_dot + 12, top, room, self.RH), Qt.AlignVCenter,
                           fm_t.elidedText(r["text"], Qt.ElideRight, int(room)))
            if g["note"]:
                p.setFont(self.f_note)
                p.setPen(QColor(g["note"][1]))
                p.drawText(QRectF(self.PAD, y + self.EDGE + self.RH * len(g["rows"]), right - self.PAD, g["note_h"]),
                           Qt.TextWordWrap, g["note"][0])

    # ------------------------------------------------------------ myš
    def _row(self, pos):
        """(skupina, řádek) pod myší; věta pod řádky patří k poslednímu z nich."""
        for i, (y, h, g) in enumerate(self._at):
            if y <= pos.y() < y + h:
                return i, min(max(int((pos.y() - y - self.EDGE) // self.RH), 0), len(g["rows"]) - 1)
        return None

    def mouseMoveEvent(self, e):
        at = self._row(e.position())
        if at != self._hover:
            self._hover = at
            self.setToolTip(self.groups[at[0]]["rows"][at[1]]["tip"] if at else "")
            self.setCursor(Qt.PointingHandCursor if at else Qt.ArrowCursor)
            self.update()

    def leaveEvent(self, _e):
        self._hover = None
        self.update()

    def mousePressEvent(self, e):
        at = self._row(e.position()) if e.button() == Qt.LeftButton else None
        if at and self.groups[at[0]]["id"]:
            self.clicked.emit(self.groups[at[0]]["id"], self.groups[at[0]]["rows"][at[1]]["slug"])


# ====================================================================== box
class TestBox(QWidget):
    opened = Signal(str, str)     # ukázat podrobnosti testu nebo studie (id, výpočet nebo "")

    def __init__(self, step, parent=None):
        super().__init__(parent)
        self.step = step
        self.runs = {}            # {"test" | "study": (dávka, její vyhodnocení)}, jen když nějaká je
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(6)
        self.btns = {}
        for kind, start in zip(KINDS, (step.send_test, step.send_study)):
            go, dl, see = text_button(cbt.KIND_NAME[kind]), text_button("Stáhnout"), icon_button("eye", "", 30)
            dl.setFixedWidth(76)
            for b in (go, dl):
                b.setStyleSheet("padding: 0 6px;")
            h = QHBoxLayout()
            h.setSpacing(6)
            h.addWidget(go, 1)
            h.addWidget(dl)
            h.addWidget(see)
            v.addLayout(h)
            go.clicked.connect(lambda _=False, f=start: f(self.window()))
            dl.clicked.connect(lambda _=False, k=kind: self.step.fetch(self.runs[k][0]))
            see.clicked.connect(lambda _=False, k=kind: self.opened.emit(self.runs[k][0]["id"], ""))
            self.btns[kind] = (go, dl, see)
        self.table = RunTable()
        v.addSpacing(2)
        v.addWidget(self.table)
        self.table.clicked.connect(self.opened)
        step.batchesChanged.connect(self.reload)
        step.busyChanged.connect(self._busy)
        for sig in (step.connChanged, step.carsChanged, step.setupChanged):
            sig.connect(self.refresh)
        step.fetchChanged.connect(self._buttons)
        self._sent = None                                # dávka, která se právě nahrává
        self._buttons()

    def showEvent(self, e):
        super().showEvent(e)
        self.reload()

    def _busy(self):
        bid = (self.step.busy or {}).get("id")
        if bid != self._sent:
            self._sent = bid
            self.reload()
        else:
            self.refresh()

    # ------------------------------------------------------------ obsah
    def reload(self):
        """Poslední test a studie z disku; když box není vidět, načtou se, až se ukáže."""
        if not self.isVisible():
            return
        self.runs = {}
        for b in cbt.list_tests():                       # od nejnovějšího
            if cbt.kind(b) not in self.runs:
                self.runs[cbt.kind(b)] = (b, car_test.report(b))
        self.refresh()
        for b, rep in list(self.runs.values()):
            if car_test.old_report(rep):
                self.step.renew(b)

    def refresh(self):
        if self.isVisible():
            self._rows()
            self._buttons()

    def _rows(self):
        st, groups, old = self.step, [], None
        for kind in KINDS:
            busy = st.busy is not None and st.busy["kind"] == kind
            if busy and not st.busy["id"]:               # připravuje se nový, výsledky minulého už nejsou podstatné
                names = ["Test"] if kind == "test" else [
                    m["label"] for k, m in cbt.MESH_PRESETS.items() if k in st.sending]
                groups.append({"id": "", "note": None, "rows": [{
                    "name": n, "text": "připravuje se", "level": "run", "time": "", "tip": ""} for n in names]})
            elif kind in self.runs:
                b, rep = self.runs[kind]
                g = group(b, rep, st.fetch_error[1] if st.fetch_error and st.fetch_error[0] == b["id"] else "")
                if busy:
                    for r in g["rows"]:
                        r.update(text="nahrává se", level="run", time="")
                elif cbt.running(b) and connection() is None and g["note"] is None:
                    old = g, b
                groups.append(g)
        if old:
            old[0]["note"] = stale_note(old[1])
        self.table.set_groups(groups)

    def _buttons(self):
        st = self.step
        on, why = connection() is not None, st.blocker_test()
        if st.busy is not None:
            why = "Počkej, až skončí to, co se teď připravuje."
        elif not why and st.car() is None:
            why = "V projektu není žádné auto s karoserií."
        for kind, (go, dl, see) in self.btns.items():
            b, rep = self.runs.get(kind) or (None, None)
            busy = st.busy is not None and st.busy["kind"] == kind
            go.setText(cbt.KIND_NAME[kind] if not busy else "Nahrávám…" if st.busy["id"] else "Připravuji…")
            go.setEnabled(not why)
            go.setToolTip("\n".join(self._about(kind) + ([why] if why else [])))
            now = st.fetching if b and st.fetching and st.fetching["id"] == b["id"] else None
            wait, final = b is not None and bool(car_test.waiting(b, rep)), b is not None and car_test.current(b, rep)
            dl.setText("Stáhnout" if now is None else "Stahuji…" if now["frac"] < 0 else "%d %%" % (100 * now["frac"]))
            dl.setEnabled(on and st.fetching is None and b is not None and bool(b.get("nodes")) and not final)
            dl.setToolTip("Zatím není co stahovat." if b is None or not b.get("nodes") else
                          "Výsledky už jsou stažené." if final else
                          "Stažení potřebuje připojení na Chronos." if not on else
                          "Stáhnout hotové výsledky a vyhodnotit je" if wait else "Stáhnout, co je zatím spočítané")
            if bool(dl.property("primary")) != wait:     # zelené, jen když je co stáhnout
                dl.setProperty("primary", wait)
                dl.style().unpolish(dl)
                dl.style().polish(dl)
            see.setEnabled(b is not None)
            see.setToolTip("Zobrazit vyhodnocení" if rep else "Zobrazit podrobnosti")

    def _about(self, kind):
        """Co test dělá, s kterým autem a jak dlouho trvá (řádky bubliny)."""
        c, s = self.step.car(), self.step.setup()
        name = " (%s)" % c["model"] if c else ""
        if kind == "test":
            n = len(self.step.checked_nodes())
            return ["Krátký výpočet vybraného auta%s na hrubé síti." % name,
                    "Ověří, že je ve Fluentu nastavené to, co je zadané tady.",
                    "Asi %s na jednom uzlu%s." % (ce.hours_text(self.step.test_hours(1)), ", %s na %d zaškrtnutých" % (
                        ce.hours_text(self.step.test_hours()), n) if n > 1 else ""),
                    "Na víc uzlech ověří i jejich společný výpočet."]
        cells, took, top, more = self.step.cells(c, alone=True), [], None, ""
        for n, word in ((2, "dvou"), (3, ""), (4, "čtyřech"), (6, ""), (8, "osmi"), (12, "dvanácti")):
            nodes = "abcdefghijkl"[:n]
            jobs = cbt.study_jobs(s, nodes, cells=cells)
            finest = cbt.MESH_PRESETS[jobs[0]["slug"]]["label"] if jobs else top
            if top and finest != top:                       # na víc uzlech se do studie vejde jemnější síť
                more = ", od %s uzlů i na %sé" % ({3: "tří", 4: "čtyř"}.get(n, n), finest.lower()[:-1])
            top = finest
            if word and len(jobs) > 2:
                took.append(word + " " + "uzlech asi " * (not took) + ce.hours_text(cbt.plan(jobs, nodes)["hours"]))
        return ["Vybrané auto%s na třech sítích při %g m/s%s." % (name, cc.FIRST_SPEED, more),
                "Ukáže, jak moc výsledky závisí na síti a která síť stačí."] + [
                    "Na %s." % ", na ".join(took)] * bool(took)
