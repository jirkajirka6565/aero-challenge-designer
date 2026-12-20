"""Přepočet starších výsledků s novým heatboxem (tepelný výpočet, fáze 1).

Z dávky se staženými výsledky se vezme uložená geometrie chladicí soustavy (geometry/system.stl – stěny kanálů,
vstupy a výstupy; nezávisí na projektu ani na tom, jak se návrh od té doby změnil) a poloha heatboxu. Heatbox
v ní (starý se prázdnou dutinou, nebo i novější) se nahradí současným modelem: skořepina s otvory jen u napojených
kanálů, hotend s pevnou teplotou, dráty a šroub (cfd_heatbox). Výstupy si nechají okrajové podmínky z původního
výpočtu, ostatní nastavení (vzduch, blok, šroub, vstup, dopočet) je z Nastavení. Výsledek je úplně nová dávka.

Poloha heatboxu: z case.json (hb_frame, od 9. 12. 2026), u starších dávek z jeho skořepiny ve STL – střed krychle
a u otočeného heatboxu osy stěn (z 24 souměrných natočení krychle to nejbližší bez otočení).
Starý i nový heatbox mají stejnou vnější krychli 50 mm a otvory Ø16 uprostřed stěn, kanály končí v rovině vnější
stěny – na nový heatbox tedy navazují stejně jako na starý.
"""
import copy
import json
import os
import time

import numpy as np

from . import cfd_batch as cb
from . import cfd_heatbox
from . import cooling_cfd as cc
from .pose import Pose, euler_deg

HB_SOLIDS = ("heatbox", "hotend")          # bloky STL, které patří heatboxu (+ vše, co začíná "hb_")
PORT_PLANE = 0.3                            # konec kanálu leží v rovině vnější stěny heatboxu [mm]
PORT_RING = 0.5                             # ... na kružnici otvoru [mm]


def read_stl(path):
    """ASCII STL s pojmenovanými bloky 'solid' -> {jméno: PolyData} (body sloučené)."""
    import pyvista as pv
    out, name, verts = {}, None, []
    with open(path, encoding="ascii", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if s.startswith("solid"):
                name, verts = s[5:].strip() or "solid", []
            elif s.startswith("vertex"):
                verts.append(s[6:])
            elif s.startswith("endsolid") and name is not None:
                V = np.array(" ".join(verts).split(), float).reshape(-1, 3)
                if len(V) >= 3:
                    n = len(V) // 3
                    faces = np.column_stack([np.full(n, 3), np.arange(3 * n).reshape(-1, 3)]).ravel()
                    m = pv.PolyData(V[:3 * n], faces).clean(tolerance=1e-7, absolute=True)
                    if m.n_lines or m.n_verts:        # zdegenerované trojúhelníky -> čáry: jen plochy
                        m = pv.PolyData(m.points, m.faces).clean()
                    out[name] = m
                name = None
    return out


def _is_hb_solid(name):
    return name in HB_SOLIDS or name.startswith("hb_")


# ------------------------------------------------------------------ zdroje
def _source(b, it, root=None, need_results=True):
    """Návrh dávky jako zdroj přepočtu, nebo None (chybí geometrie, case.json, případně stažené výsledky)."""
    d = cb.item_dir(b, it["slug"], root)
    if not (os.path.isfile(os.path.join(d, "geometry", "system.stl")) and os.path.isfile(os.path.join(d, "case.json"))):
        return None
    if need_results and not os.path.isfile(os.path.join(d, "results", "summary.json")):
        return None
    try:
        with open(os.path.join(d, "case.json"), encoding="utf-8") as fh:
            case = json.load(fh)
    except Exception:  # noqa: BLE001
        return None
    return {"id": "%s/%s" % (b["id"], it["slug"]), "batch": b["id"], "slug": it["slug"],
            "label": case.get("label", it.get("label", it["slug"])), "model": case.get("model", ""),
            "title": case.get("title", ""), "key": case.get("key", it.get("key", it["slug"])),
            "nid": case.get("nid", ""), "dir": d, "case": case,
            "kind": (case.get("heatbox") or {}).get("model", "dutina"),
            "speeds": [float(c["v"]) for c in case.get("cases", [])], "created": b.get("created", "")}


def sources(root=None):
    """Návrhy ze všech dávek se staženými výsledky a uloženou geometrií:
    [{id, batch, slug, label, model, title, key, dir, case, kind, speeds, created}] (nejnovější dávky první)."""
    out = []
    for b in cb.list_batches(root):
        for it in b.get("items", []):
            src = _source(b, it, root)
            if src is not None:
                out.append(src)
    return out


def batch_sources(batch, root=None):
    """Všechny návrhy jedné dávky s uloženou geometrií (výsledky nemusí být stažené)."""
    return [s for s in (_source(batch, it, root, need_results=False) for it in batch.get("items", [])) if s]


def batch_compatible(batch, root=None):
    """Dávka počítaná s novým heatboxem (hotend) – jde přepočítat s aktuálními skripty (recompute). Dávky se
    starým heatboxem (prázdná dutina) mají Přepočítat s novým heatboxem."""
    srcs = batch_sources(batch, root)
    return bool(srcs) and len(srcs) == len(batch.get("items", [])) and all(s["kind"] == "hotend" for s in srcs)


def recompute(batch, platform, progress=None, root=None):
    """Stejná dávka znovu jako nová dávka: stejné návrhy (geometrie kanálů ze system.stl), rychlosti, nastavení
    a síť, ale heatbox, síťovací a výpočetní skripty i jejich parametry z aktuální verze aplikace. Původní
    výsledky zůstanou. Vrací (batch, přeskočené)."""
    setup = copy.deepcopy(batch.get("setup") or {})
    speeds = setup.get("speeds") or sorted({v for s in batch_sources(batch, root) for v in s["speeds"]}) or [35.0]
    return prepare(batch_sources(batch, root), platform, setup, speeds, batch.get("mesh", "standard"), progress,
                   root, kind="prepocet")


# ------------------------------------------------------------------ poloha heatboxu
def _axes_from_shell(shell):
    """Osy stěn krychle ze skořepiny (normály největších rovinných ploch) – matice se sloupci os."""
    m = shell.compute_cell_sizes(length=False, volume=False)
    A = np.asarray(m["Area"], float)
    N = np.asarray(shell.compute_normals(cell_normals=True, point_normals=False)["Normals"], float)

    def mean_dir(n0):
        s = N @ n0
        sel = np.abs(s) > 0.995
        v = (N[sel] * (np.sign(s[sel]) * A[sel])[:, None]).sum(axis=0)
        return v / np.linalg.norm(v)
    a1 = mean_dir(N[int(np.argmax(A))])
    rest = np.abs(N @ a1) < 0.05
    if not rest.any():
        raise ValueError("ze skořepiny heatboxu nejdou určit osy")
    a2 = mean_dir(N[np.nonzero(rest)[0][int(np.argmax(A[rest]))]])
    a2 = a2 - (a2 @ a1) * a1
    a2 /= np.linalg.norm(a2)
    R0 = np.column_stack([a1, a2, np.cross(a1, a2)])
    # z 24 natočení krychle (stejný tvar) to nejbližší bez otočení
    best, bt = R0, -9.0
    import itertools
    for perm in itertools.permutations(range(3)):
        for sg in itertools.product((1.0, -1.0), repeat=3):
            P = np.zeros((3, 3))
            for i, j in enumerate(perm):
                P[j, i] = sg[i]
            if np.linalg.det(P) < 0:
                continue
            R = R0 @ P
            if np.trace(R) > bt + 1e-9:
                best, bt = R, float(np.trace(R))
    return best


def heatbox_pose(case, shell, platform):
    """(Pose nového heatboxu na místě starého, poznámka nebo None). shell: skořepina heatboxu ze STL (nebo None)."""
    boxes = cfd_heatbox.cube_boxes(platform, np.zeros(3))
    if boxes is None:
        raise ValueError("platforma nemá heatbox")
    olo, ohi = np.asarray(boxes[0][0], float), np.asarray(boxes[0][1], float)
    c_new, size_new = (olo + ohi) / 2, float(np.max(ohi - olo))
    note = None
    fr = case.get("hb_frame")
    if fr and fr.get("axes") and fr.get("center"):
        R = np.column_stack([np.asarray(a, float) for a in fr["axes"]])
        center = np.asarray(fr["center"], float)
    elif shell is not None:
        P = np.asarray(shell.points, float)
        lo, hi = P.min(axis=0), P.max(axis=0)
        if np.abs((hi - lo) - (ohi - olo)).max() < 0.2:
            R = np.eye(3)
        else:
            R = _axes_from_shell(shell)
            note = ("heatbox byl otočený a dávka natočení neuložila – osy vzaté ze stěn, z natočení krychle to "
                    "nejbližší bez otočení")
        L = P @ R
        center = R @ ((L.min(axis=0) + L.max(axis=0)) / 2)
        size_old = float(np.max(L.max(axis=0) - L.min(axis=0)))
        if abs(size_old - size_new) > 0.5:
            note = ((note + "; ") if note else "") + ("starý heatbox měl %.1f mm, nový %.1f mm – otvory nemusí "
                                                      "sedět" % (size_old, size_new))
    elif case.get("hb_center") is not None:
        R, center = np.eye(3), np.asarray(case["hb_center"], float)
    else:
        raise ValueError("dávka nemá polohu heatboxu")
    if np.abs(R - np.eye(3)).max() < 1e-6:
        rot = [0.0, 0.0, 0.0]
    else:
        rot = euler_deg(R)
    return Pose(center - c_new, rot, c_new), note


class _At:
    """Náhrada návrhu pro cfd_heatbox: z návrhu potřebuje jen polohu heatboxu."""

    def __init__(self, pose):
        self._pose = pose

    def part_pose(self, cat):
        return self._pose


def used_holes(walls, pose, platform):
    """Otvory nového heatboxu, na které navazuje stěna kanálu (kružnice otvoru v rovině vnější stěny):
    [(osa, znaménko, střed v rámci heatboxu, r)] jako cfd_heatbox.used_ports."""
    from .channels import heatbox_ports
    W = np.vstack([np.asarray(w.points, float) for w in walls]) if walls else np.zeros((0, 3))
    out = []
    for p in heatbox_ports(platform):
        c, n, r = np.asarray(p["c"], float), np.asarray(p["n"], float), float(p["r"])
        cw, nw = pose.apply(c[None])[0], pose.dir(n[None])[0]
        D = W - cw
        h = D @ nw
        rad = np.linalg.norm(D - np.outer(h, nw), axis=1)
        if ((np.abs(h) < PORT_PLANE) & (np.abs(rad - r) < PORT_RING)).sum() >= 6:
            ax = int(np.argmax(np.abs(n)))
            out.append((ax, float(np.sign(n[ax])), c, r))
    return out


def rebuild(src, platform):
    """Geometrie pro CFD (jako cooling_cfd.build_geometry) ze staré dávky s novým heatboxem. Vrací (geo, bod
    tekutiny, poznámky)."""
    case = src["case"]
    solids = read_stl(os.path.join(src["dir"], "geometry", "system.stl"))
    walls = {n: m for n, m in solids.items() if n.startswith("wall_")}
    if not walls:
        raise ValueError("geometrie nemá stěny kanálů")
    pose, note = heatbox_pose(case, solids.get("heatbox"), platform)
    notes = [note] if note else []
    holes = used_holes(list(walls.values()), pose, platform)
    if not holes:
        raise ValueError("žádný kanál nevede do otvoru heatboxu")
    boxes = cfd_heatbox.cube_boxes(platform, np.zeros(3))
    inner = (boxes[1][0] + cfd_heatbox.SEAL, boxes[1][1] - cfd_heatbox.SEAL)
    at = _At(pose)
    geo = {"walls": {}, "bounds": [], "warnings": list(notes), "hb_holes": len(holes),
           "heatbox": pose.poly(cfd_heatbox.shell(boxes[0], inner, holes)),
           "hb_parts": cfd_heatbox.inner_parts(at, platform), "bolt_fins": cfd_heatbox.bolt_fins(at, platform)}
    lo, hi = np.asarray(boxes[1][0], float), np.asarray(boxes[1][1], float)
    geo["hb_inner"] = pose.aabb(lo, hi)
    geo["hb_frame"] = {"center": [float(v) for v in pose.apply(((lo + hi) / 2)[None])[0]],
                       "axes": [[float(v) for v in pose.R[:, i]] for i in range(3)],
                       "half": [float(v) for v in (hi - lo) / 2], "rot": list(pose.rot),
                       "rotated": bool(pose.rotated)}
    if not any(z == "hotend" for z, _ in geo["hb_parts"]):
        raise ValueError("model heatboxu nemá hotend – tepelný výpočet nemá zdroj tepla")
    for n, m in walls.items():
        geo["walls"][n[len("wall_"):]] = (n[len("wall_"):], False, m)
    by_zone = {b["zone"]: b for b in case.get("bounds", [])}
    for n, m in solids.items():
        if n.startswith("wall_") or _is_hb_solid(n):
            continue
        b = by_zone.get(n)
        role = b["role"] if b else ("inlet" if n.startswith("inlet") else "outlet" if n.startswith("outlet") else None)
        if role is None:
            notes.append("neznámý blok geometrie %s vynechán" % n)
            continue
        area = float(b["area_mm2"]) if b else float(m.area)
        geo["bounds"].append((role, b["label"] if b else n, m, area))
    if not any(r == "inlet" for r, *_ in geo["bounds"]) or not any(r == "outlet" for r, *_ in geo["bounds"]):
        raise ValueError("geometrie nemá vstup i výstup")
    mp = cfd_heatbox.fluid_point(at, platform)
    if mp is None:
        mp = cfd_heatbox.fluid_point(at, platform, margin=1.0)
    if mp is None:
        raise ValueError("v dutině heatboxu se nenašel bod tekutiny pro síťovač")
    return geo, mp, notes


def item_outlets(case):
    """Okrajové podmínky výstupů z původního výpočtu {jméno výstupu: {type, value}}."""
    return {b["label"]: dict(b["bc"]) for b in case.get("bounds", []) if b.get("role") == "outlet" and b.get("bc")}


# ------------------------------------------------------------------ nová dávka
def prepare(srcs, platform, setup, speeds, mesh_preset="standard", progress=None, root=None, kind="novy_heatbox"):
    """Připraví lokálně novou dávku ze starých geometrií s novým heatboxem. setup: nastavení z dialogu (vzduch,
    blok, šroub, vstup, dopočet), speeds: rychlosti [m/s]; kind: druh dávky do batch["source"] ("novy_heatbox" =
    starší výsledky s novým heatboxem, "prepocet" = stejná dávka s aktuálními skripty). Vrací (batch,
    [(návrh, chyba)] přeskočené)."""
    root = root or cb.LOCAL_ROOT
    bid = cb.new_batch_id()
    bdir = os.path.join(root, bid)
    items, skipped, seen = [], [], {}
    base = copy.deepcopy(setup) if isinstance(setup, dict) else {}
    base["speeds"] = sorted(float(v) for v in speeds)
    for i, src in enumerate(srcs):
        if progress:
            progress("Připravuji %d/%d: %s (dávka %s)" % (i + 1, len(srcs), src["label"], src["batch"]))
        try:
            geo, mp, notes = rebuild(src, platform)
        except Exception as e:  # noqa: BLE001 – jeden vadný návrh nezastaví ostatní
            skipped.append((src["label"], str(e)))
            continue
        for n in notes:
            if progress:
                progress("  %s: %s" % (src["label"], n))
        slug_ = src["slug"]
        seen[slug_] = seen.get(slug_, 0) + 1
        if seen[slug_] > 1:
            slug_ = "%s_%d" % (slug_, seen[slug_])
        cand = {"slug": slug_, "key": src["key"], "label": src["label"], "model": src["model"], "nid": src["nid"],
                "title": src["title"], "source": {"batch": src["batch"], "slug": src["slug"], "heatbox": src["kind"]}}
        s = dict(base, outlets_by_item={src["key"]: item_outlets(src["case"])})
        folder = os.path.join(bdir, "models", slug_)
        info = cb.write_item(geo, platform, s, cand, folder, mesh_preset, mp, src["case"].get("channels") or [])
        info["remote_dir"] = "%s/%s/%s" % (cb.REMOTE_ROOT, slug_, bid)
        items.append(info)
    if not items:
        raise ValueError("žádný návrh nejde připravit: " + "; ".join("%s – %s" % x for x in skipped))
    batch = {"id": bid, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "mesh": mesh_preset,
             "setup": {k: v for k, v in cc.merged_setup(base).items() if k != "outlets"},
             "remote_dir": "%s/_batch/%s" % (cb.REMOTE_ROOT, bid),
             "source": {"kind": kind, "from": sorted({s["batch"] for s in srcs})},
             "items": [{k: it[k] for k in ("slug", "key", "label", "model", "title", "remote_dir")} for it in items]}
    cb.save_batch(batch, root)
    return batch, skipped
