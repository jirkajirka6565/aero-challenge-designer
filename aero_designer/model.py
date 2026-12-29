"""Projekt, modely a jejich historie (strom uložených kroků s odbočkami), rozpracované změny, undo/redo.

Úpravy křivek se nezapisují do historie hned. Mění se „rozpracovaný stav“ (draft) nad vybraným krokem
a do historie se dostane až tlačítkem Uložit krok (nový krok, případně odbočka) nebo Přepsat krok
(změna se promítne do všech navazujících kroků).
"""
import copy
import json
import os
import time
import uuid

from PySide6.QtCore import QObject, Signal

from .geometry import Design, default_design, end_sections, firm_lines, fresh_defaults, migrate_sections

DRAG_KEYS = ("drag", "point", "rot")      # klíče tažení myší v editor2d a viewport3d, každé tažení má vlastní číslo
STAGES = [
    ("side", "Boční obrys"),
    ("plan", "Půdorys"),
    ("sections", "Průřezy"),
    ("channels", "Kanály"),
    ("experiments", "Experimenty"),
    ("cfd", "CFD"),
    ("final", "Finální analýza"),
]
STAGE_LABEL = dict(STAGES)
STAGE_LABEL["layout"] = "Rozmístění"
STAGE_LABEL["arches"] = "Podběhy"
EDITABLE = ("side", "plan", "sections", "channels", "experiments")
DATA_KEYS = ("side", "plan", "sections", "layout", "arches", "channels", "experiments")
FILE_VERSION = 2
CENTERED = ("interier",)      # díly, které drží ve středu auta (y = 0) a posouvají se jen podélně a na výšku


def new_model(name):
    return {
        "id": uuid.uuid4().hex[:8],
        "name": name,
        "nodes": {"1": {"id": 1, "parent": None, "type": "platform", "title": "Platforma", "data": {},
                        "created": time.time(), "changed": False}},
        "next_id": 2,
        "current": 1,
        "draft": None,
    }


def migrate_model(m):
    """Starší projekty: krok měl data jedné etapy přímo v 'data'."""
    for n in m["nodes"].values():
        if n["type"] in EDITABLE:
            n["data"] = {n["type"]: n["data"]}
            n["type"] = "step"
    m.setdefault("draft", None)
    for data in [n["data"] for n in m["nodes"].values()] + [(m["draft"] or {}).get("data") or {}]:
        if "sections" in data:
            data["sections"] = firm_lines(migrate_sections(data["sections"]))
    return m


class Controller(QObject):
    """Jediné místo, kde se mění data projektu. Widgety jen poslouchají signály."""

    designChanged = Signal()
    notice = Signal(str)               # krátká zpráva do stavového řádku (např. díl se zastavil o jiný díl)
    collisionBlocked = Signal()        # posun / otočení dílu omezila kolize (pole v panelech vrátit)
    colliderReady = Signal()           # kolize dílů platformy jsou připravené (staví se na pozadí)
    _colliderBuilt = Signal(object)
    historyChanged = Signal()
    modelsChanged = Signal()
    platformChanged = Signal()
    undoStateChanged = Signal()
    blueprintsChanged = Signal()
    dirtyChanged = Signal(bool)

    def __init__(self):
        super().__init__()
        self.platform = None
        self.models = [new_model("Model A")]
        self._fresh = {self.models[0]["id"]}      # nové modely: výchozí rozmístění bez kolizí, až bude platforma
        self.active = 0
        self.file_path = None
        self._undo, self._redo = [], []
        self._last_key, self._last_t = None, 0.0
        self._dirty = False
        self.blueprints = {}       # pohled -> podklad (obrázek), uloženo v projektu
        self.cooling_cfd = {}      # nastavení dávky CFD chladicích soustav (celý projekt), uloženo v projektu
        self.car_cfd = {}          # nastavení CFD celého auta v tunelu (krok CFD), uloženo v projektu
        self._cache = {}
        # cache musí být zneplatněna dřív, než změnu zpracují ostatní posluchači
        self._draft_only = False
        self.designChanged.connect(self._design_changed)
        self._colliderBuilt.connect(self._on_collider)
        self.platformChanged.connect(self._cache.clear)
        self.modelsChanged.connect(self._cache.clear)
        self.historyChanged.connect(self._cache.clear)

    def _design_changed(self):
        # úprava rozpracovaného stavu nemění uložené kroky – jejich návrhy (předchozí krok) zůstávají v cache
        if self._draft_only:
            for k in [k for k in self._cache if k[1]]:
                del self._cache[k]
        else:
            self._cache.clear()

    # ------------------------------------------------------------ základ
    @property
    def model(self):
        return self.models[self.active]

    def node(self, nid):
        return self.model["nodes"].get(str(nid))

    @property
    def current(self):
        return self.node(self.model["current"])

    @property
    def draft(self):
        d = self.model.get("draft")
        if d and d["base"] == self.model["current"] and d["data"]:
            return d
        return None

    def has_draft(self):
        return self.draft is not None

    def children(self, nid):
        return sorted((n for n in self.model["nodes"].values() if n["parent"] == nid), key=lambda n: n["id"])

    def path(self, nid=None):
        nid = self.model["current"] if nid is None else nid
        out = []
        n = self.node(nid)
        while n is not None:
            out.append(n)
            n = self.node(n["parent"]) if n["parent"] is not None else None
        return out[::-1]

    def descendants(self, nid):
        out, stack = [], [nid]
        while stack:
            for c in self.children(stack.pop()):
                out.append(c)
                stack.append(c["id"])
        return out

    def stages_in_path(self, nid=None, with_draft=True):
        s = set()
        for n in self.path(nid):
            s |= set(n["data"].keys())
        if with_draft and nid is None and self.draft:
            s |= set(self.draft["data"].keys())
        return s

    def design_data(self, nid=None, with_draft=True):
        data = default_design(self.platform)
        for n in self.path(nid):
            for k, v in n["data"].items():
                data[k] = copy.deepcopy(v)
        if with_draft and nid is None and self.draft:
            for k, v in self.draft["data"].items():
                data[k] = copy.deepcopy(v)
        side = data.get("side") or {}
        if side.get("glue_bottom") and len(side.get("glue_plate") or []) == 3:     # přilepeno verzí bez horní plochy
            side["glue_plate"] = list(side["glue_plate"]) + [round(self.platform.z_top, 2)]
        from .channels import heatbox_ports
        data["_platform"] = {"wheels": [(w.cx, w.cz, w.r, w.y_in) for w in self.platform.wheels],
                             "ports": heatbox_ports(self.platform), "hb_box": self.platform.bbox_of("heatbox"),
                             "plate_top": float(self.platform.z_top)}
        return data

    def design(self, nid=None, with_draft=True):
        key = (nid, with_draft)
        d = self._cache.get(key)
        if d is None:
            d = self._cache[key] = Design(self.design_data(nid, with_draft))
        return d

    def previous_design(self):
        """Pro porovnání: uložený stav kroku (je-li rozpracováno), jinak předchozí krok."""
        if self.draft:
            return self.design(with_draft=False)
        parent = self.current["parent"]
        return self.design(parent) if parent is not None else None

    # ------------------------------------------------------------ undo
    def _snapshot(self):
        return json.dumps({"models": self.models, "active": self.active})

    def checkpoint(self, key=None):
        """Uloží krok zpět. Úpravy se stejným klíčem krátce po sobě a celé jedno tažení myší jsou jeden krok."""
        now = time.time()
        if key is not None and key == self._last_key and (now - self._last_t < 1.2 or key.startswith(DRAG_KEYS)):
            self._last_t = now
            return
        self._last_key, self._last_t = key, now
        self._undo.append(self._snapshot())
        if len(self._undo) > 300:
            self._undo.pop(0)
        self._redo.clear()
        self._set_dirty(True)
        self.undoStateChanged.emit()

    def _restore(self, snap):
        d = json.loads(snap)
        self.models, self.active = d["models"], d["active"]
        self._last_key = None
        self.modelsChanged.emit()
        self.historyChanged.emit()
        self.designChanged.emit()
        self.undoStateChanged.emit()

    def undo(self):
        if self._undo:
            self._redo.append(self._snapshot())
            self._restore(self._undo.pop())
            self._set_dirty(True)

    def redo(self):
        if self._redo:
            self._undo.append(self._snapshot())
            self._restore(self._redo.pop())
            self._set_dirty(True)

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def _set_dirty(self, v):
        if v != self._dirty:
            self._dirty = v
            self.dirtyChanged.emit(v)

    @property
    def dirty(self):
        return self._dirty

    # ------------------------------------------------------------ úpravy (rozpracovaný stav)
    def edit(self, stage, fn, key=None):
        """Úprava dat etapy v rozpracovaném stavu nad vybraným krokem (historie se nemění)."""
        if stage not in DATA_KEYS:
            return
        dd, new_draft = self._open_draft(key)
        if stage not in dd:
            dd[stage] = self.design_data(with_draft=False)[stage]
        obj = dd[stage]
        if stage == "sections":                   # průřezy se číslují i s automatickými koncovými (Design.stations)
            obj["stations"] = end_sections(obj["stations"])
            ends = [(s, copy.deepcopy(s)) for s in obj["stations"] if s.get("auto")]
        fn(obj)
        if stage == "sections":                   # upravený koncový průřez platí, nedotčený se do projektu neukládá
            for s, old in ends:
                if s != old:
                    s.pop("auto", None)
            obj["stations"] = [s for s in obj["stations"] if not s.get("auto")]
        self._draft_edited(new_draft)

    def set_stages(self, new):
        """Nahradí data několika etap {jméno: data} najednou: jeden krok zpět a jedno překreslení (automatické úpravy)."""
        new = {k: copy.deepcopy(v) for k, v in new.items() if k in DATA_KEYS}
        if new:
            dd, new_draft = self._open_draft(None)
            dd.update(new)
            self._draft_edited(new_draft)

    def _open_draft(self, key):
        """Data rozpracovaného stavu (založí ho, když není) a jestli je nový. Před úpravou uloží krok zpět."""
        self.checkpoint(key)
        m = self.model
        new_draft = self.draft is None
        if m.get("draft") is None or m["draft"]["base"] != m["current"]:
            m["draft"] = {"base": m["current"], "data": {}}
        return m["draft"]["data"], new_draft

    def _draft_edited(self, new_draft):
        if new_draft:
            self.historyChanged.emit()
        self._draft_only = True
        try:
            self.designChanged.emit()
        finally:
            self._draft_only = False

    # ------------------------------------------------------------ kolize dílů (heatbox, interiér, podvozek)
    def collider(self):
        """Kolize dílů platformy (collision.Collider), nebo None bez platformy."""
        from . import collision
        return collision.get(self.platform)

    def _prepare_collider(self):
        """Postavit kolize dílů nové platformy na pozadí (pár sekund); pak dostanou nové modely rozmístění."""
        import threading
        import traceback
        from . import collision
        plat = self.platform
        if plat is None:
            return
        if collision.get(plat, build=False) is not None:
            self._on_collider(plat)
            return

        def work():
            try:
                collision.get(plat)
            except Exception:  # noqa: BLE001 – bez kolizí aplikace funguje dál
                traceback.print_exc()
                return
            self._colliderBuilt.emit(plat)
        threading.Thread(target=work, daemon=True).start()

    def _on_collider(self, plat):
        if plat is not self.platform:
            return
        if self._place_fresh():
            self.designChanged.emit()
        self.colliderReady.emit()

    def default_layout(self):
        """Výchozí rozmístění interiéru a heatboxu bez kolizí pro tuto platformu (nebo None bez platformy)."""
        from . import collision
        col = collision.get(self.platform) if self.platform is not None else None
        return collision.default_layout(col) if col is not None else None

    def _is_fresh(self, m):
        """Nový, ještě neupravený model (v kořenovém uzlu nanejvýš výchozí etapy nového modelu)."""
        root = m["nodes"].get("1") or {}
        return (m["id"] in self._fresh and len(m["nodes"]) == 1 and set(root.get("data") or {}) <= {"side", "arches"}
                and not (m.get("draft") or {}).get("data"))

    def _seed_fresh(self):
        """Nové modely dostanou výchozí etapy nového modelu (přilepený spodek, podběhy) – jen s platformou."""
        if self.platform is None:
            return
        for m in self.models:
            root = m["nodes"].get("1") or {}
            if self._is_fresh(m) and not root.get("data"):
                root["data"] = fresh_defaults(self.platform)
                self._cache.clear()

    def _place_fresh(self):
        """Nové, ještě neupravené modely dostanou výchozí rozmístění bez kolizí a střechu zvednutou stejně jako
        interiér, takže se do karoserie vejde. Vrací, zda se něco změnilo."""
        from . import collision
        col = collision.get(self.platform, build=False) if self.platform is not None else None
        if col is None or not self._fresh:
            return False
        lay = collision.default_layout(col)
        changed = False
        for m in self.models:
            if self._is_fresh(m):
                m["nodes"]["1"]["data"] = dict(fresh_defaults(self.platform, lay["interier"][2]),
                                               layout=copy.deepcopy(lay))
                changed = True
        self._fresh.clear()
        if changed:
            self._cache.clear()
        return changed

    def collisions(self, d=None, points=False):
        """Kolize v návrhu: [(díl, druhý díl, hloubka[, body])] (collision.summary)."""
        from . import collision
        col = self.collider()
        if col is None:
            return []
        return collision.summary(col, collision.poses_of(d or self.design()), points=points)

    def resolve_collisions(self):
        """Odsune díly z kolize nejmenším posunem: interiér od podvozku, pak heatbox od všeho. Vrací zprávu."""
        import numpy as np
        from . import collision
        from .collision import LABELS
        col = self.collider()
        if col is None:
            return None
        key = "resolve-%.3f" % time.time()
        moved, failed = [], []
        for cat, others in (("interier", [("interier", "podvozek")]), ("heatbox", None)):
            if not self.platform.parts_of(cat):
                continue
            d = self.design()
            off, _ = collision.resolve(col, collision.poses_of(d), cat, others)
            if off is None:
                failed.append(LABELS[cat])
                continue
            dv = np.asarray(off, float) - np.round(np.asarray(d.layout.get(cat, np.zeros(3)), float), 1)
            if np.abs(dv).max() > 1e-9:
                # interiér se odsouvá jen od podvozku – s heatboxem se může srazit, ten se odsune hned potom
                self.move_part(cat, off, key=key, guard=False)
                moved.append("%s o %s" % (LABELS[cat], ", ".join(
                    "%s %+.1f mm" % ("xyz"[a], dv[a]) for a in range(3) if abs(dv[a]) > 1e-9).replace(".", ",")))
        if failed:
            return ("Nepodařilo se odsunout: %s – do 150 mm není volná poloha, posuňte díl ručně."
                    % ", ".join(failed))
        if moved:
            txt = "; ".join(moved)
            return "Posunuto: %s – díly se už neprotínají." % (txt[0].upper() + txt[1:])
        return "Díly se neprotínají."

    def _blocked(self, cat, hit):
        from .collision import LABEL_ACC, LABELS
        self.notice.emit("%s se zastavil o %s – heatbox, interiér a podvozek se nesmí protínat."
                         % (LABELS[cat].capitalize(), LABEL_ACC.get(hit, "jiný díl")))
        self.collisionBlocked.emit()

    def move_part(self, cat, off, key=None, drag=False, guard=True):
        """Posun dílu (Rozmístění). Je-li zapnutý zámek, jdou s heatboxem i kanály (volné konce a body trasy).
        Díl nesmí protnout jiný díl (collision.move_limit): zastaví se v dotyku, při tažení (drag) po ploše
        klouže; zadaná hodnota skočí na nejbližší volnou polohu směrem k ní. guard=False: bez hlídání
        (odsunutí z kolize, kde je volná poloha už spočítaná). Interiér z osy auta vyosit nejde (CENTERED)."""
        import numpy as np
        from .channels import shift_free
        off = [round(float(v), 1) for v in off]
        if cat in CENTERED:
            off[1] = 0.0
        d = self.design()
        old = np.asarray(d.layout.get(cat, np.zeros(3)), float)
        col = self.collider() if guard and self.platform is not None and self.platform.parts_of(cat) else None
        if col is not None:
            from . import collision
            new, hit = collision.move_limit(col, collision.poses_of(d), cat, off, drag=drag)
            if hit is not None:
                self._blocked(cat, hit)
            off = [round(float(v), 1) for v in new]
            if np.abs(np.asarray(off) - old).max() < 1e-9:
                return
        lock = cat == "heatbox" and bool((d.data.get("layout") or {}).get("hb_lock"))
        key = key or "move-%s-%.3f" % (cat, time.time())
        self.edit("layout", lambda data: data.__setitem__(cat, off), key=key)
        delta = np.asarray(off, float) - old
        if lock and np.abs(delta).max() > 1e-9:
            self.edit("channels", lambda data: shift_free(data.get("items", []), delta), key=key)

    def off_center(self, cat="interier", d=None):
        """O kolik mm leží díl mimo střed auta (nenulové jen v projektech z doby, kdy šel posunout i do strany)."""
        return float((d or self.design()).layout.get(cat, (0.0, 0.0, 0.0))[1]) if cat in CENTERED else 0.0

    def center_part(self, cat="interier"):
        """Vrátí díl ze staršího projektu do středu auta."""
        off = self.design().layout[cat]
        self.move_part(cat, [off[0], 0.0, off[2]])

    def rotate_start(self, cat="heatbox"):
        """Stav před tažením otočného kroužku (otočení a kanály) – rotate_part pak počítá od něj, takže se
        zaokrouhlení bodů trasy během tažení nesčítá."""
        d = self.design()
        return {"rot": list(d.part_pose(cat).rot),
                "items": copy.deepcopy((d.data.get("channels") or {}).get("items", []))}

    def rotate_part(self, rot, key=None, cat="heatbox", start=None, drag=False):
        """Otočení heatboxu [rx, ry, rz] ve stupních (kolem středu heatboxu, pevné osy auta). Se zámkem se
        kanály (volné konce a body trasy) otočí s ním; konce v otvorech jdou s otvory samy.
        start: stav z rotate_start (při tažení). Heatbox se při otáčení zastaví o jiný díl (kolize).
        Vrací použité úhly."""
        import numpy as np
        from .channels import rotate_free
        from .pose import euler_deg, rot_matrix
        rot = euler_deg(rot_matrix(rot))           # jednoznačný zápis úhlů (−180..180)
        d = self.design()
        old = d.part_pose(cat)
        col = self.collider() if self.platform is not None and self.platform.parts_of(cat) else None
        if col is not None:
            from . import collision
            rot, hit = collision.rotate_limit(col, collision.poses_of(d), cat, rot, drag=drag)
            if hit is not None:
                self._blocked(cat, hit)
            if np.abs(rot_matrix(rot) - old.R).max() < 1e-9:
                return list(old.rot)
        lock = bool((d.data.get("layout") or {}).get("hb_lock"))
        key = key or "rot-%s-%.3f" % (cat, time.time())
        self.edit("layout", lambda data: data.__setitem__(cat + "_rot", [round(float(v), 3) for v in rot]), key=key)
        if not lock:
            return rot
        if start is not None:
            M = rot_matrix(rot) @ rot_matrix(start["rot"]).T

            def fn(data):
                data["items"] = copy.deepcopy(start["items"])
                rotate_free(data["items"], M, old.center())
            self.edit("channels", fn, key=key)
            return rot
        M = rot_matrix(rot) @ old.R.T                 # změna otočení oproti dosavadnímu
        if np.abs(M - np.eye(3)).max() > 1e-9:
            self.edit("channels", lambda data: rotate_free(data.get("items", []), M, old.center()), key=key)
        return rot

    def set_hb_lock(self, on):
        self.edit("layout", lambda data: data.__setitem__("hb_lock", bool(on)))

    def _default_title(self, stages):
        names = [STAGE_LABEL[s] for s in ("side", "plan", "sections", "channels", "layout", "arches", "experiments")
                 if s in stages]
        base = " + ".join(names) if names else "Krok"
        titles = {n["title"] for n in self.model["nodes"].values()}
        if base not in titles:
            return base
        i = 2
        while "%s %d" % (base, i) in titles:
            i += 1
        return "%s %d" % (base, i)

    def save_step(self, title=None):
        """Uloží rozpracované změny jako nový krok (z kroku, který už má pokračování, vznikne odbočka)."""
        d = self.draft
        if d is None:
            return None
        self.checkpoint()
        m = self.model
        nid = m["next_id"]
        m["next_id"] += 1
        m["nodes"][str(nid)] = {"id": nid, "parent": d["base"], "type": "step",
                                "title": title or self._default_title(d["data"].keys()),
                                "data": copy.deepcopy(d["data"]), "created": time.time(), "changed": False}
        m["current"] = nid
        m["draft"] = None
        self.historyChanged.emit()
        self.designChanged.emit()
        return nid

    def overwrite_step(self):
        """Zapíše rozpracované změny do vybraného kroku; promítnou se do všech navazujících kroků."""
        d = self.draft
        cur = self.current
        if d is None or cur["parent"] is None:
            return False
        self.checkpoint()
        for k, v in d["data"].items():
            cur["data"][k] = copy.deepcopy(v)
        for n in self.descendants(cur["id"]):
            n["changed"] = True
        self.model["draft"] = None
        self.historyChanged.emit()
        self.designChanged.emit()
        return True

    def discard_draft(self):
        if self.model.get("draft") is None:
            return
        self.checkpoint()
        self.model["draft"] = None
        self.historyChanged.emit()
        self.designChanged.emit()

    def select(self, nid):
        n = self.node(nid)
        if n is None or nid == self.model["current"]:
            return
        if self.model.get("draft") and self.model["draft"]["base"] != nid and self.model["draft"].get("data"):
            self.checkpoint()               # zahozené rozpracované změny jdou vrátit (Zpět)
        self.model["current"] = nid
        if self.model.get("draft") and self.model["draft"]["base"] != nid:
            self.model["draft"] = None
        n["changed"] = False
        self.historyChanged.emit()
        self.designChanged.emit()

    def delete_node(self, nid):
        n = self.node(nid)
        if n is None or n["parent"] is None:
            return False
        self.checkpoint()
        gone = {d["id"] for d in self.descendants(nid)} | {nid}
        for g in gone:
            self.model["nodes"].pop(str(g), None)
        if self.model["current"] in gone:
            self.model["current"] = n["parent"]
            self.model["draft"] = None
        self.historyChanged.emit()
        self.designChanged.emit()
        return True

    def rename_node(self, nid, title):
        n = self.node(nid)
        if n and title.strip():
            self.checkpoint()
            n["title"] = title.strip()
            self.historyChanged.emit()

    # ------------------------------------------------------------ modely
    def set_active(self, i):
        if 0 <= i < len(self.models) and i != self.active:
            self.active = i
            self._last_key = None
            self.modelsChanged.emit()
            self.historyChanged.emit()
            self.designChanged.emit()

    def _unique_name(self, base):
        names = {m["name"] for m in self.models}
        if base not in names:
            return base
        i = 2
        while "%s (%d)" % (base, i) in names:
            i += 1
        return "%s (%d)" % (base, i)

    def add_model(self, name=None, model=None):
        self.checkpoint()
        if name is None:
            letter = chr(ord("A") + len(self.models)) if len(self.models) < 26 else str(len(self.models) + 1)
            name = "Model " + letter
        m = model or new_model(name)
        m["name"] = self._unique_name(name)
        self.models.append(m)
        if model is None:
            self._fresh.add(m["id"])
            self._seed_fresh()
            self._place_fresh()
        self.active = len(self.models) - 1
        self.modelsChanged.emit()
        self.historyChanged.emit()
        self.designChanged.emit()

    def duplicate_model(self, i):
        self.checkpoint()
        m = copy.deepcopy(self.models[i])
        m["id"] = uuid.uuid4().hex[:8]
        m["name"] = self._unique_name(m["name"] + " kopie")
        self.models.insert(i + 1, m)
        self.active = i + 1
        self.modelsChanged.emit()
        self.historyChanged.emit()
        self.designChanged.emit()

    def rename_model(self, i, name):
        name = name.strip()
        if name and name != self.models[i]["name"]:
            self.checkpoint()
            # jména modelů musí být jedinečná (podle nich se párují návrhy v dávkách CFD a jejich nastavení)
            others = {m["name"] for j, m in enumerate(self.models) if j != i}
            k, base = 2, name
            while name in others:
                name = "%s (%d)" % (base, k)
                k += 1
            self.models[i]["name"] = name
            self.modelsChanged.emit()

    def delete_model(self, i):
        if len(self.models) <= 1:
            return False
        self.checkpoint()
        self.models.pop(i)
        self.active = min(self.active, len(self.models) - 1)
        self.modelsChanged.emit()
        self.historyChanged.emit()
        self.designChanged.emit()
        return True

    # ------------------------------------------------------------ platforma a soubory
    def set_platform(self, plat):
        self.platform = plat
        self._seed_fresh()
        self.platformChanged.emit()
        self.historyChanged.emit()
        self.designChanged.emit()
        self._prepare_collider()

    def blueprints_changed(self):
        self._set_dirty(True)
        self.blueprintsChanged.emit()

    def new_project(self):
        self.blueprints = {}
        self.cooling_cfd = {}
        self.car_cfd = {}
        self.blueprintsChanged.emit()
        self.models = [new_model("Model A")]
        self._fresh = {self.models[0]["id"]}
        self._seed_fresh()
        self._place_fresh()
        self.active = 0
        self.file_path = None
        self._undo.clear()
        self._redo.clear()
        self._set_dirty(False)
        self.modelsChanged.emit()
        self.historyChanged.emit()
        self.designChanged.emit()
        self.undoStateChanged.emit()

    def save(self, path):
        plat_path = self.platform.path if self.platform else None
        if plat_path:
            try:
                plat_path = os.path.relpath(plat_path, os.path.dirname(os.path.abspath(path)))
            except ValueError:
                pass
        base = os.path.dirname(os.path.abspath(path))
        bps = {}
        for k, bp in self.blueprints.items():
            bp = dict(bp)
            try:
                bp["path"] = os.path.relpath(bp["path"], base)
            except ValueError:
                pass
            bps[k] = bp
        # server a jméno na Chronosu patří jen do nastavení počítače (cfd_send.account), starší projekty je mají v sobě
        cooling = {k: v for k, v in self.cooling_cfd.items() if k != "cluster"}
        # nejdřív celý text (chyba serializace nesmí poškodit soubor), pak zápis do dočasného souboru a záměna –
        # výpadek během zápisu nechá původní projekt celý
        text = json.dumps({"app": "Aero Challenge Designer", "version": FILE_VERSION, "platform": plat_path,
                           "blueprints": bps, "models": self.models, "active": self.active,
                           "cooling_cfd": cooling, "car_cfd": self.car_cfd}, ensure_ascii=False, indent=1)
        tmp = path + ".ukladani"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        self.file_path = path
        self._set_dirty(False)

    @staticmethod
    def read_project(path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        plat = d.get("platform")
        if plat and not os.path.isabs(plat):
            plat = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), plat))
        d["models"] = [migrate_model(m) for m in d["models"]]
        base = os.path.dirname(os.path.abspath(path))
        for bp in (d.get("blueprints") or {}).values():
            if not os.path.isabs(bp["path"]):
                bp["path"] = os.path.normpath(os.path.join(base, bp["path"]))
        return d, plat

    def apply_project(self, d, path):
        self.blueprints = d.get("blueprints") or {}
        self.cooling_cfd = d.get("cooling_cfd") or {}
        self.car_cfd = d.get("car_cfd") or {}
        self.blueprintsChanged.emit()
        self.models = d["models"]
        self._fresh.clear()
        self.active = min(d.get("active", 0), len(self.models) - 1)
        self.file_path = path
        self._undo.clear()
        self._redo.clear()
        self._set_dirty(False)
        self.modelsChanged.emit()
        self.historyChanged.emit()
        self.designChanged.emit()
        self.undoStateChanged.emit()
