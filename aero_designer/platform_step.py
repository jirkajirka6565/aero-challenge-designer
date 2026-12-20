"""Načtení platformy ze STEP souboru (gmsh/OpenCascade) a odvození rozměrů a hranic pravidel.

Souřadnice: mm, x podélně (přední část = -x), y příčně, z nahoru.
"""
import hashlib
import os
import re
from dataclasses import dataclass, field

import numpy as np

MESHER_VERSION = "2"

CATEGORIES = [
    ("podvozek", r"PLATFORM|CHASSIS|PODVOZ|DESKA"),
    ("interier", r"KOPYTO|INTERI"),
    ("heatbox", r"HEAT"),
    ("kola", r"KOLO|WHEEL"),
    ("drzaky", r"DRZAK|HOLDER|MOUNT|NAPRAV"),
]
CATEGORY_LABELS = {"podvozek": "Podvozek", "interier": "Interiér", "heatbox": "Heatbox",
                   "kola": "Kola", "drzaky": "Držáky", "ostatni": "Ostatní"}

# Heatbox: vždy podrobný model (stěny s otvory, hotend, dráty, šroub) místo heatboxu z platformy.
# Model je z Inventoru: dno se šroubem = −y, vršek = +y. Do auta: x → x, y → z (nahoru), z → −y;
# krychle se postaví na místo krychle původního heatboxu (střed v x, y, stejné dno).
HEATBOX_STEP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "heatbox_full.stp")
HB_ROT = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])

# Interiér: vždy aktuální model (KOPYTO_FINAL, 20. 12. 2026) místo interiéru z platformy. Model je z Inventoru
# už v osách auta (z nahoru); postaví se na místo původního interiéru (střed v x a y, stejné dno), předek
# (delší šikmá plocha) na stejnou stranu jako u platformy.
INTERIOR_STEP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "interier.stp")

OVERHANG = 20.0       # povolený přesah karoserie dopředu a dozadu [mm]
WHEEL_GAP = 2.0       # minimální mezera kolo-karoserie [mm]


def categorize(name):
    up = name.upper()
    for cat, pattern in CATEGORIES:
        if re.search(pattern, up):
            return cat
    return "ostatni"


@dataclass
class Part:
    name: str
    category: str
    points: np.ndarray   # (N,3)
    tris: np.ndarray     # (M,3) int
    inner: bool = False  # vnitřek heatboxu (hotend, dráty, šroub) – ne stěny; do obalu ani otvorů se nepočítá
    role: str = ""       # vnitřek heatboxu: "hotend" (blok 60 °C), "wires" (dráty, trubičky), "bolt" (šroub)

    @property
    def bbox(self):
        return self.points.min(axis=0), self.points.max(axis=0)


@dataclass
class Wheel:
    cx: float
    cz: float
    r: float
    y_min: float
    y_max: float
    y_in: float = 0.0     # vnitřní bok pneumatiky (|y|)


@dataclass
class Platform:
    path: str
    parts: list
    flipped: bool = False
    # odvozené hodnoty
    x_min: float = 0.0
    x_max: float = 0.0
    half_width: float = 0.0
    z_bottom: float = 0.0     # spodní plocha podvozku (nic nesmí být níž)
    z_top: float = 0.0        # horní plocha podvozku
    z_ground: float = 0.0     # nejnižší bod kol
    wheels: list = field(default_factory=list)

    @property
    def name(self):
        return os.path.splitext(os.path.basename(self.path))[0]

    @property
    def x_lim(self):
        return self.x_min - OVERHANG, self.x_max + OVERHANG

    def parts_of(self, cat):
        return [p for p in self.parts if p.category == cat]

    def bbox_of(self, cat):
        ps = [p for p in self.parts_of(cat) if not p.inner]
        if not ps:
            return None
        lo = np.min([p.bbox[0] for p in ps], axis=0)
        hi = np.max([p.bbox[1] for p in ps], axis=0)
        return lo, hi

    def derive(self):
        allp = np.vstack([p.points for p in self.parts])
        bb = self.bbox_of("podvozek") or (allp.min(axis=0), allp.max(axis=0))
        lo, hi = bb
        self.x_min, self.x_max = float(lo[0]), float(hi[0])
        self.half_width = float(max(abs(lo[1]), abs(hi[1])))
        self.z_bottom, self.z_top = float(lo[2]), float(hi[2])
        self.z_ground = float(allp[:, 2].min())
        self.wheels = []
        for p in self.parts_of("kola"):
            (x0, y0, z0), (x1, y1, z1) = p.bbox
            cx, cz, r = (x0 + x1) / 2, (z0 + z1) / 2, (z1 - z0) / 2
            rad = np.hypot(p.points[:, 0] - cx, p.points[:, 2] - cz)
            tire = p.points[rad > 0.6 * r]
            y_in = float(np.abs(tire[:, 1]).min()) if len(tire) else float(max(abs(y0), abs(y1)) - 20)
            self.wheels.append(Wheel(cx, cz, r, float(y0), float(y1), y_in))

    def top_of_payload(self):
        """Nejvyšší bod interiéru a heatboxu (karoserie je musí obepnout)."""
        zs = [self.z_top]
        for cat in ("interier", "heatbox"):
            b = self.bbox_of(cat)
            if b is not None:
                zs.append(float(b[1][2]))
        return max(zs)


def _file_hash(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    h.update(MESHER_VERSION.encode())
    return h.hexdigest()[:16]


def _mesh_step(path, faces=False):
    """Načte STEP přes gmsh a vrátí [(název, body, trojúhelníky)] pro každé těleso.
    faces=True: navíc pro každé těleso číslo plochy B-rep u každého trojúhelníku a popis ploch
    {číslo: (typ, plocha mm², bbox)} – [(název, body, trojúhelníky, plocha_trojúhelníku, popis)]."""
    import gmsh
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        gmsh.model.add("platform")
        gmsh.model.occ.importShapes(path)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 36)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 8)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.5)
        gmsh.model.mesh.generate(2)
        out = []
        for dim, tag in gmsh.model.getEntities(3):
            name = gmsh.model.getEntityName(dim, tag) or "Těleso %d" % tag
            name = name.split("/")[-1].split(":")[0]
            tags, coords, tris, ftag, meta = [], [], [], [], {}
            for _, s in gmsh.model.getBoundary([(dim, tag)], oriented=False):
                nt, xyz, _ = gmsh.model.mesh.getNodes(2, abs(s), includeBoundary=True)
                tags.append(nt)
                coords.append(xyz.reshape(-1, 3))
                etypes, _, enodes = gmsh.model.mesh.getElements(2, abs(s))
                for et, en in zip(etypes, enodes):
                    if et == 2:
                        tris.append(en.reshape(-1, 3))
                        ftag.append(np.full(len(tris[-1]), abs(s), np.int32))
                if faces:
                    try:
                        meta[abs(s)] = (gmsh.model.getType(2, abs(s)), float(gmsh.model.occ.getMass(2, abs(s))),
                                        tuple(gmsh.model.getBoundingBox(2, abs(s))))
                    except Exception:
                        meta[abs(s)] = ("?", 0.0, (0, 0, 0, 0, 0, 0))
            if not tris:
                continue
            tags = np.concatenate(tags)
            coords = np.vstack(coords)
            uniq, idx = np.unique(tags, return_index=True)
            pts = coords[idx]
            local = np.searchsorted(uniq, np.vstack(tris))
            if faces:
                out.append((name, pts.astype(np.float32), local.astype(np.int32), np.concatenate(ftag), meta))
            else:
                out.append((name, pts.astype(np.float32), local.astype(np.int32)))
        return out
    finally:
        gmsh.finalize()


def _detect_front_is_plus_x(parts):
    """Interiér má delší šikmou plochu směrem dopředu. Vrací True, pokud je předek na +x."""
    inter = [p for p in parts if p.category == "interier"]
    if not inter:
        return False
    P = np.vstack([p.points for p in inter])
    z0, z1 = P[:, 2].min(), P[:, 2].max()
    h = z1 - z0
    top = P[P[:, 2] > z1 - 0.08 * h]
    low = P[np.abs(P[:, 2] - (z0 + 0.3 * h)) < 0.06 * h]
    if len(top) == 0 or len(low) == 0:
        return False
    slope_minus = top[:, 0].min() - low[:, 0].min()
    slope_plus = low[:, 0].max() - top[:, 0].max()
    return slope_plus > slope_minus


def _cached_mesh(path, cache_dir):
    """Síť STEP souboru [(název, body, trojúhelníky)] – z cache podle obsahu souboru, jinak přes gmsh."""
    os.makedirs(cache_dir, exist_ok=True)
    key = _file_hash(path)
    cache = os.path.join(cache_dir, "platform_%s.npz" % key)
    if os.path.exists(cache):
        try:
            data = np.load(cache, allow_pickle=False)
            names = [str(n) for n in data["names"]]
            return [(n, data["p%d" % i], data["t%d" % i]) for i, n in enumerate(names)]
        except Exception:
            pass
    raw = _mesh_step(path)
    arrays = {"names": np.array([r[0] for r in raw])}
    for i, (_, pts, tris) in enumerate(raw):
        arrays["p%d" % i] = pts
        arrays["t%d" % i] = tris
    np.savez_compressed(cache, **arrays)
    return raw


def _cube_center(parts):
    """Střed krychle heatboxu: obalový kvádr, krychle je jeho horní část (pod ní může být podstavec)."""
    lo = np.min([p.points.min(axis=0) for p in parts], axis=0)
    hi = np.max([p.points.max(axis=0) for p in parts], axis=0)
    size = min(hi[0] - lo[0], hi[1] - lo[1])
    return np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, hi[2] - size / 2])


HB_ROLE_CODE = {"": 0, "hotend": 1, "wires": 2, "bolt": 3}
HEATBOX_MESH_VERSION = "1"


def _block_face_roles(meta):
    """Plochy tělesa bloku hotendu (blok spojený s dráty do jednoho tělesa) -> {plocha: "hotend"|"wires"}.
    Blok = jádro z velkých rovinných ploch (vč. děr a drobností na něm), z něj vyčnívající topná patrona a snímač
    (válce r ≥ 1,9 mm a jejich čela); dráty = tažené plochy (anuloid, B-spline) a tenké válce mimo jádro."""
    big = [bb for t, a, bb in meta.values() if t == "Plane" and a >= 50.0]
    if not big:
        return {f: "hotend" for f in meta}
    lo = np.min([bb[:3] for bb in big], axis=0) - 0.3
    hi = np.max([bb[3:] for bb in big], axis=0) + 0.3
    roles = {}
    for f, (t, a, bb) in meta.items():
        c = (np.asarray(bb[:3]) + np.asarray(bb[3:])) / 2
        dims = np.sort(np.asarray(bb[3:]) - np.asarray(bb[:3]))
        if t in ("Torus", "BSpline surface", "SurfaceOfExtrusion", "SurfaceOfRevolution"):
            roles[f] = "wires"
        elif np.all(c >= lo) and np.all(c <= hi):
            roles[f] = "hotend"
        elif t == "Cylinder" and (dims[0] + dims[1]) / 4.0 >= 1.9:
            roles[f] = "hotend"                # topná patrona, snímač teploty
        elif t == "Plane" and a >= 10.0:
            roles[f] = "hotend"                # čelo patrony
        else:
            roles[f] = "wires"
    return roles


def _inner_role(name):
    up = name.upper()
    if re.search(r"ISO|SROUB|ŠROUB|BOLT|SCREW|M\d", up):
        return "bolt"
    if re.search(r"TRUB|DRAT|DRÁT|WIRE|TUBE|KABEL|CABLE", up):
        return "wires"
    return "block"


def _heatbox_mesh(cache_dir):
    """Síť modelu heatboxu s rolemi trojúhelníků: [(název, body, trojúhelníky, role (n,))] – z cache."""
    os.makedirs(cache_dir, exist_ok=True)
    key = _file_hash(HEATBOX_STEP) + HEATBOX_MESH_VERSION
    cache = os.path.join(cache_dir, "heatbox_%s.npz" % key)
    if os.path.exists(cache):
        try:
            data = np.load(cache, allow_pickle=False)
            names = [str(n) for n in data["names"]]
            return [(n, data["p%d" % i], data["t%d" % i], data["r%d" % i]) for i, n in enumerate(names)]
        except Exception:
            pass
    out = []
    for name, pts, tris, ftag, meta in _mesh_step(HEATBOX_STEP, faces=True):
        if categorize(name) == "heatbox":
            role = np.zeros(len(tris), np.int8)
        else:
            r = _inner_role(name)
            if r == "block":
                fr = _block_face_roles(meta)
                role = np.array([HB_ROLE_CODE[fr.get(int(f), "hotend")] for f in ftag], np.int8)
            else:
                role = np.full(len(tris), HB_ROLE_CODE[r], np.int8)
        out.append((name, pts, tris, role))
    arrays = {"names": np.array([r[0] for r in out])}
    for i, (_, p, t, r) in enumerate(out):
        arrays["p%d" % i], arrays["t%d" % i], arrays["r%d" % i] = p, t, r
    np.savez_compressed(cache, **arrays)
    return out


def _sub_part(name, cat, P, T, inner, role):
    """Díl z podmnožiny trojúhelníků (body přečíslované)."""
    used, inv = np.unique(T.ravel(), return_inverse=True)
    return Part(name, cat, P[used], inv.reshape(-1, 3).astype(np.int64), inner=inner, role=role)


ROLE_LABELS = {"hotend": "hotend (blok 60 °C)", "wires": "dráty", "bolt": "šroub"}


def _replace_heatbox(parts, cache_dir):
    """Heatbox z platformy nahradí podrobným modelem HEATBOX_STEP na stejném místě (stejný střed krychle).
    Bez heatboxu v platformě nebo bez souboru modelu nechá díly beze změny."""
    old = [p for p in parts if p.category == "heatbox"]
    if not old or not os.path.isfile(HEATBOX_STEP):
        return parts
    raw = _heatbox_mesh(cache_dir)
    shells = [r for r in raw if categorize(r[0]) == "heatbox"]
    if not shells:
        return parts
    S = np.vstack([np.asarray(r[1], float) for r in shells])
    c_new = (S.min(axis=0) + S.max(axis=0)) / 2         # střed krychle modelu (stěny bez šroubu)
    c_old = _cube_center(old)
    new = []
    codes = {v: k for k, v in HB_ROLE_CODE.items()}
    for n, p, t, r in raw:
        Q = (np.asarray(p, float) - c_new) @ HB_ROT.T + c_old
        T = np.asarray(t, dtype=np.int64)
        if categorize(n) == "heatbox":
            new.append(Part(n, "heatbox", Q, T))
            continue
        for code in np.unique(r):
            role = codes[int(code)]
            sel = np.asarray(r) == code
            new.append(_sub_part("Heatbox – %s (%s)" % (n, ROLE_LABELS.get(role, role)), "heatbox", Q, T[sel],
                                 True, role))
    return [p for p in parts if p.category != "heatbox"] + new


def _replace_interior(parts, cache_dir):
    """Interiér z platformy nahradí modelem INTERIOR_STEP na stejném místě (střed obalového kvádru v x a y,
    stejné dno). Bez interiéru v platformě nebo bez souboru modelu nechá díly beze změny."""
    old = [p for p in parts if p.category == "interier"]
    if not old or not os.path.isfile(INTERIOR_STEP):
        return parts
    raw = _cached_mesh(INTERIOR_STEP, cache_dir)
    if not raw:
        return parts
    new = [Part(n, "interier", np.asarray(p, dtype=float), np.asarray(t, dtype=np.int64)) for n, p, t in raw]
    if _detect_front_is_plus_x(new):            # předek modelu na +x → otočit o 180° kolem z
        for p in new:
            p.points = p.points * np.array([-1.0, -1.0, 1.0])
    O = np.vstack([p.points for p in old])
    N = np.vstack([p.points for p in new])
    lo_o, hi_o, lo_n, hi_n = O.min(axis=0), O.max(axis=0), N.min(axis=0), N.max(axis=0)
    shift = np.array([(lo_o[0] + hi_o[0] - lo_n[0] - hi_n[0]) / 2, (lo_o[1] + hi_o[1] - lo_n[1] - hi_n[1]) / 2,
                      lo_o[2] - lo_n[2]])
    for p in new:
        p.points = p.points + shift
    return [p for p in parts if p.category != "interier"] + new


def load_platform(path, cache_dir):
    raw = _cached_mesh(path, cache_dir)
    parts = [Part(n, categorize(n), np.asarray(p, dtype=float), np.asarray(t, dtype=np.int64)) for n, p, t in raw]
    if not parts:
        raise ValueError("Ve STEP souboru nebyla nalezena žádná tělesa.")
    flipped = _detect_front_is_plus_x(parts)
    if flipped:  # otočení o 180° kolem z, aby byl předek na -x
        for p in parts:
            p.points = p.points * np.array([-1.0, -1.0, 1.0])
    parts = _replace_interior(parts, cache_dir)
    parts = _replace_heatbox(parts, cache_dir)
    plat = Platform(path=path, parts=parts, flipped=flipped)
    plat.derive()
    return plat
