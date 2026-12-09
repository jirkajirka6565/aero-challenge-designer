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
        ps = self.parts_of(cat)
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


def _mesh_step(path):
    """Načte STEP přes gmsh a vrátí [(název, body, trojúhelníky)] pro každé těleso."""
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
            tags, coords, tris = [], [], []
            for _, s in gmsh.model.getBoundary([(dim, tag)], oriented=False):
                nt, xyz, _ = gmsh.model.mesh.getNodes(2, abs(s), includeBoundary=True)
                tags.append(nt)
                coords.append(xyz.reshape(-1, 3))
                etypes, _, enodes = gmsh.model.mesh.getElements(2, abs(s))
                for et, en in zip(etypes, enodes):
                    if et == 2:
                        tris.append(en.reshape(-1, 3))
            if not tris:
                continue
            tags = np.concatenate(tags)
            coords = np.vstack(coords)
            uniq, idx = np.unique(tags, return_index=True)
            pts = coords[idx]
            local = np.searchsorted(uniq, np.vstack(tris))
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


def load_platform(path, cache_dir):
    os.makedirs(cache_dir, exist_ok=True)
    key = _file_hash(path)
    cache = os.path.join(cache_dir, "platform_%s.npz" % key)
    raw = None
    if os.path.exists(cache):
        try:
            data = np.load(cache, allow_pickle=False)
            names = [str(n) for n in data["names"]]
            raw = [(n, data["p%d" % i], data["t%d" % i]) for i, n in enumerate(names)]
        except Exception:
            raw = None
    if raw is None:
        raw = _mesh_step(path)
        arrays = {"names": np.array([r[0] for r in raw])}
        for i, (_, pts, tris) in enumerate(raw):
            arrays["p%d" % i] = pts
            arrays["t%d" % i] = tris
        np.savez_compressed(cache, **arrays)
    parts = [Part(n, categorize(n), np.asarray(p, dtype=float), np.asarray(t, dtype=np.int64)) for n, p, t in raw]
    if not parts:
        raise ValueError("Ve STEP souboru nebyla nalezena žádná tělesa.")
    flipped = _detect_front_is_plus_x(parts)
    if flipped:  # otočení o 180° kolem z, aby byl předek na -x
        for p in parts:
            p.points = p.points * np.array([-1.0, -1.0, 1.0])
    plat = Platform(path=path, parts=parts, flipped=flipped)
    plat.derive()
    return plat
