"""Výsledky CFD auta ve 3D okně: pole na povrchu, řezy proudem a sítí výpočtu a proudnice místo auta z projektu.

CarScene kreslí do pohledu viewport3d.Viewport3D to, co je zvolené v car_results.Results (auto, rychlost, view). Data
se čtou a počítají na pozadí. Stupnice jsou pevné podle rychlosti: stejná barva znamená u všech aut totéž, takže se
auta dají porovnat přepínáním v seznamu.
"""
import numpy as np
from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame

from . import car_batch as cbt
from . import car_eval as ce
from . import car_flow as cf
from . import car_sep as cs
from . import cfd_results as cr
from .car_charts import field_values, heat_map, load_npz, plane_proj, slice_file
from .car_results import cut_place
from .theme import K
from .widgets import mono_font, ui_font

# díly, kterých se týká průhlednost; hotend, kola a podvozek zůstanou vždy plné
SKIN = ("car_body", "car_vg", "car_payload", "heatbox")
NO_FLOW = ("Tyto výsledky nemají uložený proud v okolí auta: proudnice nejdou nakreslit a řezy mají barvy jen "
           "ve výchozí poloze.")
NO_MESH = "Síť výpočtu v řezech ve výsledcích není."
ONE_MESH = "Síť je uložená jen ve výchozí poloze řezu. Bez sítě jde řez posunout kamkoli."
LIGHT_NET = ("cp0", "temperature")       # veličiny, u kterých má volný proud tmavou barvu: síť se kreslí světle
NO_SEP = "Odtržení z těchto výsledků poznat nejde, nemají uložený proud v okolí auta."
NEAR_SEP = "Směr proudu je 2 mm od povrchu; bubliny tenčí než 2 mm tu nejsou vidět."
NO_DUCTS = "Auto nemá kanály s heatboxem, proto tu není proud v nich ani teplota."
_NEAR, _SHELL = {}, {}


def nice(x):
    """Konec stupnice zaokrouhlený na 1, 1,5, 2, 2,5, 3, 4, 5, 6 nebo 8 krát mocnina deseti."""
    e = 10.0 ** np.floor(np.log10(x))
    return float(e * min((1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10), key=lambda m: abs(m - x / e)))


def scale(field, row, t_inf):
    """(název, jednotka, od, do, barevná mapa) veličiny; pevné podle rychlosti v∞ a dynamického tlaku q."""
    v, q = row["v"], row["q"]
    return {"sep": ("Proud u povrchu", "", -cs.HOLD, 2.0 * cs.HOLD, cs.color_map()),
            "cp": ("Součinitel tlaku Cp", "", -1.0, 1.0, "coolwarm"),
            "cp0": ("Součinitel celkového tlaku", "", 0.0, 1.0, "viridis_r"),
            "velocity-magnitude": ("Rychlost", "m/s", 0.0, nice(1.4 * v), "viridis"),
            "temperature": ("Teplota", "°C", t_inf, t_inf + 6.0, heat_map()),
            "wall-shear": ("Smykové napětí", "Pa", 0.0, nice(0.008 * q), "viridis"),
            "y-plus": ("y+ první buňky", "", 0.0, 5.0, "viridis")}[field]


# ====================================================================== data na pozadí
def _locator(mesh):
    from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator
    loc = vtkStaticCellLocator()
    loc.SetDataSet(mesh)
    loc.BuildLocator()
    return loc


def shell(item):
    """Povrch auta v síti: {"mesh", "skin", "inside" (PolyData), "loc", "walls"} nebo None, když geometrie chybí.
    Pamatuje se."""
    import pyvista as pv
    surf = ce.car_surface(item)
    if surf is None:
        return None
    key = id(surf[0])                                    # car_surface vrací pro stejný soubor stejné pole
    if key not in _SHELL or _SHELL[key]["points"] is not surf[0]:
        P, F, zone, names = surf
        skin = np.isin(zone, [i for i, n in enumerate(names) if n in SKIN or n.startswith("wall_")])

        def poly(tris):
            return pv.PolyData(P, np.column_stack([np.full(len(tris), 3), tris]).ravel()) if len(tris) else None
        whole = poly(F)
        while len(_SHELL) > 2:
            _SHELL.pop(next(iter(_SHELL)))
        loc = _locator(whole)
        _SHELL[key] = {"points": P, "mesh": whole, "skin": poly(F[skin]), "inside": poly(F[~skin]), "loc": loc,
                       "walls": cf.Walls(loc, P, F)}
    return _SHELL[key]


def surface_values(item, row, field, P):
    """Hodnoty na povrchu auta v bodech P (NaN = místo, které vzduch neobtéká), nebo None. Bere se nejbližší uzel sítě
    výpočtu; přiřazení bodů se pro každý soubor pamatuje."""
    raw = ce.surface_field(item, row["name"], "pressure" if field == "cp" else field)
    if raw is None:
        return None
    key = (item["dir"], row["name"], len(P), len(raw[0]))
    if key not in _NEAR:
        _NEAR[key] = ce.nearest_points(P, raw[0])
        while len(_NEAR) > 6:
            _NEAR.pop(next(iter(_NEAR)))
    k, d = _NEAR[key]
    val = raw[1][k]
    if field == "cp":
        val = (val - ce.reference_pressure(row)) / row["q"]
    val[d > max(3.0, 0.9 * cbt.mesh_preset(cbt.item_mesh(item["batch"], item["slug"]))["body"][1])] = np.nan
    return val


def load_surface(item, row, field):
    """{"skin", "inside", "mesh": PolyData, "loc", "val": hodnoty v bodech | None, "sep": odtržení (car_sep.state),
    "arrows", "border": čáry k němu} nebo None (geometrie chybí)."""
    sh = shell(item)
    if sh is None:
        return None
    sep = cs.state(item, row) if field == "sep" and row else None
    val = surface_values(item, row, field, sh["points"]) if field and row and field != "sep" else sep and sep["val"]
    out = {"mesh": sh["mesh"], "loc": sh["loc"], "val": val, "sep": sep}
    if sep:
        out.update(arrows=cs.arrows(sep), border=cs.border(sep))
    for k in ("skin", "inside"):
        m = sh[k].copy(deep=False) if sh[k] is not None else None
        if m is not None and val is not None:
            m["v"] = val
        out[k] = m
    return out


def node_values(item, plane, row, field, P):
    """Hodnoty, které výpočet uložil v uzlech P [mm] sítě řezu plane, nebo None (pro tuto rychlost je neuložil)."""
    d = load_npz(slice_file(item, plane, row["name"]))
    val = None if d is None else field_values(d, field, row)
    if val is None:
        return None
    proj = plane_proj(item, plane)[:3]
    XY = cr._project(cr._xyz(d), proj)
    return cr.mesh_values(XY[:, 0], XY[:, 1], val, cr._project(P, proj))


def load_cut(item, row, axis, pos, field, mesh, t_inf):
    """Řez kolmý na osu axis v poloze pos [mm]; field "" = jen síť výpočtu, mesh = ukázat ji i s veličinou. Vrací
    {"mesh": PolyData nebo mřížka, "field", "net": jsou to buňky sítě, "edges": kreslit jejich hrany, "val": hodnoty
    v bodech | None, "loc"}, nebo None, když řez není z čeho nakreslit. Ve výchozí rovině jsou hodnoty přímo z uzlů
    výpočtu, jinde z uloženého proudu."""
    import pyvista as pv
    src = next((s for p, s in cf.cuts(item)[axis] if abs(p - pos) < 0.05), None)
    home, mesh = isinstance(src, str), mesh or not field
    flow = cf.load(item, row["name"]) if field else None
    if flow is not None and field == "temperature" and not flow.heated:
        flow = None
    net = None if src is None or not (home or mesh) else cr.slice_mesh(item, src) if home else cf.cut(item, src)
    if net is not None:
        P, cnt, conn = net
        val = node_values(item, src, row, field, P) if home and field else None
        if val is None and mesh and flow is not None:
            val = cf.at_points(flow, P, field, row, t_inf, 0.02)
        if val is not None or mesh:
            good = cnt >= 3
            n = cnt[good]
            m = pv.PolyData(P, np.insert(conn[np.repeat(good, cnt)], np.cumsum(n) - n, n))
            if val is not None:
                m["v"] = val
            return {"mesh": m, "field": field, "net": True, "edges": mesh, "val": val,
                    "loc": None if val is None else _locator(m)}
    if flow is None:
        return None
    m = cf.plane(flow, axis, pos, field, row, t_inf)
    return {"mesh": m, "field": field, "net": False, "edges": False, "val": np.asarray(m["v"]), "loc": _locator(m)}


# ====================================================================== stupnice
class Legend(QFrame):
    """Stupnice barev v levém horním rohu 3D okna; u veličiny pod kurzorem ukáže hodnotu."""
    W, ROW = 214, 47

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ResLegend")
        self.setAttribute(Qt.WA_NativeWindow, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.items, self.busy = [], ""            # [(název, jednotka, od, do, mapa)], co se právě počítá
        self.probe = None                         # (index stupnice, hodnota pod kurzorem)
        self.hide()

    def show_items(self, items, busy=""):
        self.items, self.busy, self.probe = items, busy, None
        h = 10 + self.ROW * len(items) + (18 if busy else 0)
        self.setFixedSize(self.W, max(h, 28))
        self.setVisible(bool(items or busy))
        self.update()

    def set_probe(self, probe):
        if probe != self.probe:
            self.probe = probe
            self.update()

    def paintEvent(self, e):
        from matplotlib import colormaps
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(K["vp"]))
        p.setPen(QPen(QColor(K["line"]), 1))
        p.setBrush(QColor(K["panel"]))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 6, 6)
        x0, x1, y = 12.0, self.width() - 12.0, 7.0
        for i, (name, unit, lo, hi, cmap) in enumerate(self.items):
            p.setFont(ui_font(8.2))
            p.setPen(QColor(K["muted"]))
            p.drawText(QRectF(x0, y, x1 - x0, 15), Qt.AlignVCenter, name)
            val = self.probe[1] if self.probe is not None and self.probe[0] == i else None
            named = cmap == cs.color_map()                  # tři barvy se jmény místo čísel
            p.setFont(ui_font(8.2) if named else mono_font(8))
            p.setPen(QColor(K["text"] if val is not None else K["dim"]))
            dec = 2 if hi - lo <= 5 else 1 if hi - lo <= 50 else 0
            p.drawText(QRectF(x0, y, x1 - x0, 15), Qt.AlignVCenter | Qt.AlignRight,
                       unit if val is None else cs.category(val) if named else
                       ("%s %s" % (ce.num(val, dec), unit)).strip())
            if named:
                w = (x1 - x0) / 3.0
                for k, (name, color) in enumerate(zip(cs.NAMES, cs.COLORS)):
                    on = val is not None and cs.category(val) == name
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(color))
                    p.drawRoundedRect(QRectF(x0 + k * w + 1, y + 18, w - 2, 7), 2, 2)
                    p.setFont(ui_font(7.6))
                    p.setPen(QColor(K["text"] if on else K["muted"]))
                    p.drawText(QRectF(x0 + k * w, y + 27, w, 13), Qt.AlignCenter, name)
                y += self.ROW
                continue
            g = QLinearGradient(x0, 0, x1, 0)
            cm = colormaps[cmap]
            for k in range(17):
                r, gg, b, _a = cm(k / 16.0)
                g.setColorAt(k / 16.0, QColor.fromRgbF(r, gg, b))
            p.setPen(Qt.NoPen)
            p.setBrush(g)
            p.drawRoundedRect(QRectF(x0, y + 18, x1 - x0, 7), 2, 2)
            if val is not None:                             # značka hodnoty pod kurzorem
                x = x0 + (x1 - x0) * float(np.clip((val - lo) / (hi - lo), 0.0, 1.0))
                p.setBrush(QColor(K["panel"]))
                p.drawRect(QRectF(x - 2.5, y + 15.5, 5, 12))
                p.setBrush(QColor(K["text"]))
                p.drawRect(QRectF(x - 1, y + 15.5, 2, 12))
            p.setFont(mono_font(7.2))
            p.setPen(QColor(K["dim"]))
            mid = 0.5 * (lo + hi)
            for t, al in ((lo, Qt.AlignLeft), (mid, Qt.AlignHCenter), (hi, Qt.AlignRight)):
                p.drawText(QRectF(x0, y + 27, x1 - x0, 13), al | Qt.AlignVCenter,
                           ce.num(t, 0 if abs(t - round(t)) < 1e-6 else 1 if abs(10 * t - round(10 * t)) < 1e-6 else 2))
            y += self.ROW
        if self.busy:
            p.setFont(ui_font(8.2))
            p.setPen(QColor(K["dim"]))
            p.drawText(QRectF(x0, y - 1, x1 - x0, 18), Qt.AlignVCenter, self.busy)


# ====================================================================== scéna
class Layer:
    """Jedna vrstva scény. Zadání = klíč (první tři položky určují auto a rychlost), podle kterého se pozná změna,
    funkce, která data připraví na pozadí, a stupnice barev; hotová data nakreslí draw(data) v hlavním vlákně (None =
    nic). Během výpočtu se pamatuje jen poslední zadání."""

    def __init__(self, scene, text, draw):
        self.scene, self.text, self.draw = scene, text, draw
        self.key, self.fn, self.want, self.busy = None, None, None, False
        self.data, self.scale = None, None              # nakreslená data a stupnice jejich barev

    def ask(self, key, fn=None, sc=None):
        if key == self.key:
            return
        self.key, self.fn, self.want = key, fn, sc
        if key is None:
            self._show(None)
        elif not self.busy:
            self._start()

    def _start(self):
        key, fn, sc = self.key, self.fn, self.want
        self.busy = True

        def done(data, err):
            self.busy = False
            now = self.key
            if now is not None and key != now:               # zadání se mezitím změnilo
                self._start()
            if now is not None and key[:3] == now[:3]:       # při tažení posuvníku se ukážou i mezistavy
                if err is not None:
                    self.scene.res.step.say("Zobrazení výsledků ve 3D se nepovedlo: %s" % err)
                self._show(data if err is None else None, sc)
            self.scene.ready()
        self.scene.res.step.run_job(lambda _p: fn(), done)

    def _show(self, data, sc=None):
        self.data, self.scale = data, sc if data is not None else None
        self.draw(data)

    @property
    def waiting(self):
        return self.busy and self.key is not None


class CarScene(QObject):
    def __init__(self, view, res, panel, parent=None):
        super().__init__(parent)
        self.view, self.res, self.panel = view, res, panel
        self.tab = self.on = False         # záložka s výsledky je zobrazená / je v ní vidět 3D
        self.actors = {}
        self._base = self._row = None
        self._cold = False                           # auto bez kanálů: teplota ani proud v kanálech není
        self.legend = view.legend = Legend(view)
        self.surface = Layer(self, "Načítám povrch auta…", self._draw_surface)
        self.cuts = {a: Layer(self, "Počítám řez…", lambda data, x=a: self._draw_cut(x, data)) for a in "yzx"}
        self.lines = Layer(self, "Počítám proudnice…", self._draw_lines)
        self.back = Layer(self, "Hledám zpětný proud…", self._draw_back)
        self.where = Layer(self, "Hledám místa odtržení…", panel.set_separation)
        self.layers = (self.surface, *self.cuts.values(), self.lines, self.back, self.where)
        self._timer = QTimer(self, singleShot=True, interval=25, timeout=self.update)
        self._probe_timer = QTimer(self, singleShot=True, interval=40, timeout=self._probe)
        res.shownChanged.connect(self._soon)
        res.viewChanged.connect(self._soon)
        view.plotter.iren.interactor.AddObserver("MouseMoveEvent", lambda *_: self._moved())

    # ------------------------------------------------------------ zapnutí a změny
    def _soon(self):
        """Víc změn najednou se nakreslí jednou; běžící časovač se nenatahuje, ať se 3D mění i při tažení posuvníku."""
        if not self._timer.isActive():
            self._timer.start()

    def set_shown(self, tab, page):
        """tab = záložka s výsledky, page = je v ní vidět 3D okno (ne grafy)."""
        self.on = bool(page)
        if self.tab != bool(tab):
            self.tab = bool(tab)
            if not self.tab:
                self._timer.stop()
                for a in self.actors.values():
                    a.SetVisibility(False)
                self.legend.hide()
                self.view.set_results_mode(False)
            else:
                for a in self.actors.values():
                    a.SetVisibility(True)
        if self.on:
            self.update()

    def rebuild(self):
        """Změna platformy smazala ze 3D všechno; výsledky se nakreslí znovu."""
        self.actors, self._base = {}, None
        for lay in self.layers:
            lay.key = lay.data = None
        if self.on:
            self.update()

    def update(self):
        """Porovná, co je nakreslené, s tím, co má být, a co chybí, připraví na pozadí."""
        if not self.on:
            return
        res, w = self.res, self.res.view
        e = res.ent()
        info = e["item"]["info"] if e else None
        if info is None:                                 # není co ukázat: ve 3D zůstane auto z projektu
            for lay in self.layers:
                lay.ask(None)
            self.view.set_results_mode(False)
            self.legend.show_items([])
            self.panel.set_scene_note("")
            self.view.plotter.render()
            return
        item, row = e["item"], res.row()
        b, box = info["bounds"], info["box"]
        self.view.set_results_mode(True, (b[0][0], b[1][0], b[0][1], b[1][1], box["z0"], b[1][2]))
        self.view.set_tunnel(box, [], self.view.ctrl.platform.z_bottom)
        t_inf = float((info.get("thermal") or {}).get("t_inf_C") or 25.0)
        base = (e["key"], e["rev"], row and row["name"])
        if base != self._base:                           # jiné auto nebo rychlost: řezy a proudnice starého hned pryč
            self._base = base
            for lay in self.layers[1:]:
                lay.ask(None)
        self._row, self._cold = row, not info.get("cooling")
        surf = w["surf"] if row else ""
        self.surface.ask(base + (surf,), lambda: load_surface(item, row, surf),
                         surf and scale(surf, row, t_inf) or None)
        sep = surf == "sep"
        self.back.ask(base + ("back",) if sep and w["back"] else None, lambda: cs.back_flow(item, row))
        good = e["m"]["good"]                               # místa odtržení při všech rychlostech
        self.where.ask(base + ("where",) if sep else None, lambda: {
            r["v"]: st["where"] for r in good for st in [cs.state(item, r)] if st})
        for a, lay in self.cuts.items():
            if row is None or a not in w["cuts"]:
                lay.ask(None)
                continue
            what = (a, cut_place(item, w, a)[0], w["field"], w["mesh"])
            lay.ask(base + what, lambda x=what: load_cut(item, row, *x, t_inf),
                    scale(w["field"], row, t_inf) if w["field"] else None)
        kind, color, n = w["lines"], "velocity-magnitude" if w["color"] == "speed" else w["color"], int(w["n"])
        self.lines.ask(base + (kind, color, n) if row and kind else None,
                       lambda: self._load_lines(item, row, kind, n, color, t_inf), row and scale(color, row, t_inf))
        self._style()
        self.ready()

    @staticmethod
    def _load_lines(item, row, kind, n, color, t_inf):
        sh = shell(item)
        return cf.streamlines(item, row, kind, n, color, t_inf, sh and sh["walls"])

    def ready(self):
        """Stupnice, poznámka v panelu a překreslení; volá se po každé hotové vrstvě. Posun řezu trvá chvilku, u něj se
        čekání neoznamuje."""
        if not self.on:
            return
        items = []
        for lay in self.layers:
            if lay.scale is not None and lay.scale not in items:
                items.append(lay.scale)
        moved = [lay for lay in self.cuts.values() if lay.data is not None]
        self.legend.show_items(items, next((lay.text for lay in self.layers if lay.waiting and lay not in moved), ""))
        self.view._place_corner()
        self.panel.set_scene_note(self._note())
        self.view.plotter.render()

    def _note(self):
        w, notes = self.res.view, []
        if self._row is None:
            return ""
        cuts = [self.cuts[a].data for a in w["cuts"] if not self.cuts[a].waiting]
        no_color = bool(w["field"]) and any(d is None or d["val"] is None for d in cuts)
        no_lines = w["lines"] and self.lines.data is None and not self.lines.waiting
        if self._cold and (no_color and w["field"] == "temperature"
                           or no_lines and (w["lines"] == "duct" or w["color"] == "temperature")):
            notes.append(NO_DUCTS)
        elif no_color or no_lines:
            notes.append(NO_FLOW)
        if any(d is None and not w["field"] or d is not None and w["mesh"] and not d["net"] for d in cuts):
            notes.append(NO_MESH)
        elif any(at and len(at) == 1 for at in (cut_place(self.res.ent()["item"], w, a)[1] for a in w["cuts"])):
            notes.append(ONE_MESH)
        if self.surface.data is not None and w["surf"]:
            if self.surface.data["val"] is None:
                notes.append(NO_SEP if w["surf"] == "sep" else "Pole na povrchu ve výsledcích chybí.")
            elif self.surface.data["sep"]:
                notes.append("Šedé plochy se nehodnotí: za zadní stěnou je proud odtržený vždycky.")
                if not self.surface.data["sep"]["exact"]:
                    notes.append(NEAR_SEP)
            elif not np.isfinite(self.surface.data["val"]).all():
                notes.append("Šedé plochy vzduch neobtéká.")
        return " ".join(notes)

    # ------------------------------------------------------------ kreslení
    def _put(self, name, mesh, **kw):
        if mesh is None or not mesh.n_cells:
            return self._drop(name)
        a = self.view.plotter.add_mesh(mesh, name="res_" + name, render=False, reset_camera=False, pickable=False,
                                       show_scalar_bar=False, **kw)
        a.SetVisibility(self.tab)
        self.actors[name] = a

    def _drop(self, name):
        if self.actors.pop(name, None) is not None:
            self.view.plotter.remove_actor("res_" + name, reset_camera=False, render=False)

    @staticmethod
    def _colors(sc):
        return dict(scalars="v", cmap=sc[4], clim=sc[2:4])

    def _draw_surface(self, data):
        for name, color, width in (("arrows", "#101510", 1.5), ("border", "#FFFFFF", 3.0)):
            self._put(name, data and data.get(name), color=color, line_width=width, lighting=False)
        if data is None:
            self._drop("skin")
            return self._drop("inside")
        if data["val"] is None:
            self.surface.scale = None
        kw = (dict(self._colors(self.surface.scale), nan_color=K["holder"], ambient=0.35, diffuse=0.7, specular=0.0)
              if self.surface.scale else dict(color="#8FA396", ambient=0.15, diffuse=0.85, specular=0.1))
        for name in ("skin", "inside"):
            self._put(name, data[name], smooth_shading=False, **kw)
        self._style()

    def _draw_back(self, data):
        self._put("back", data, color=cs.COLORS[0], opacity=0.28, ambient=0.35, diffuse=0.65, specular=0.0)

    def _draw_cut(self, axis, data):
        lay = self.cuts[axis]
        if data is None:
            return self._drop("cut_" + axis)
        if data["val"] is None:
            lay.scale = None
        if lay.scale:
            kw = dict(self._colors(lay.scale), nan_opacity=0.0)
            if data["edges"]:
                light = data["field"] in LIGHT_NET
                kw.update(show_edges=True, edge_color="#FFFFFF" if light else "#101510",
                          edge_opacity=0.35 if light else 0.5)
        else:                                                        # jen čáry sítě, auto je přes ně vidět
            kw = dict(style="wireframe", color=K["dim"], opacity=0.6)
        self._put("cut_" + axis, data["mesh"], lighting=False, line_width=1.0, **kw)

    def _draw_lines(self, data):
        if data is None:
            return self._drop("lines")
        self._put("lines", data.mesh, line_width=2.2, render_lines_as_tubes=True, ambient=0.45, diffuse=0.65,
                  specular=0.0, **self._colors(self.lines.scale))
        self._style()

    def _style(self):
        """Průhlednost pláště a délka proudnic – nic se znovu nepočítá."""
        w = self.res.view
        if "skin" in self.actors:
            self.actors["skin"].GetProperty().SetOpacity(w["alpha"] / 100.0)
        if "lines" in self.actors:
            self.lines.data.show(w["reach"] / 100.0)

    # ------------------------------------------------------------ hodnota pod kurzorem
    def _moved(self):
        if self.on and self.legend.items and not self._probe_timer.isActive():
            self._probe_timer.start()

    def _probe(self):
        if not self.on or QApplication.mouseButtons() != Qt.NoButton:
            return
        from vtkmodules.vtkCommonCore import mutable
        o, d = self.view._ray()
        cuts = [lay for lay in self.cuts.values() if lay.data is not None and lay.data["val"] is not None]
        best = None                                         # (vzdálenost, vrstva, bod, buňka) nejblíž k pozorovateli
        for lay in (self.surface, *cuts):
            if lay.data is None or lay is self.surface and cuts and self.res.view["alpha"] < 50:
                continue                                    # skrz průhledné auto se čte řez
            t, sub, cell = mutable(0.0), mutable(0), mutable(-1)
            x, pc = [0.0] * 3, [0.0] * 3
            if lay.data["loc"].IntersectWithLine(o, o + d, 1e-4, t, x, pc, sub, cell) and (
                    best is None or float(t) < best[0]):
                best = (float(t), lay, x, int(cell))
        probe = None
        if best is not None and best[1].scale in self.legend.items:
            _t, lay, x, cell = best
            ids = lay.data["mesh"].get_cell(cell).point_ids
            w = 1.0 / (np.linalg.norm(np.asarray(lay.data["mesh"].points)[ids] - x, axis=1) + 1e-3)
            val = float((lay.data["val"][ids] * w).sum() / w.sum())
            probe = (self.legend.items.index(lay.scale), val) if np.isfinite(val) else None
        self.legend.set_probe(probe)
