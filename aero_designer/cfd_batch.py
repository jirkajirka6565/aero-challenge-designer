"""Dávka CFD chladicích soustav: výběr návrhů s kanály, příprava složek pro cluster, stav a výsledky.

Na Chronosu (sdílený /home):
  ~/SKODA/<model>/<dávka>/      jeden návrh: geometry/system.stl, case.json, mesh.py, solve.py, run_item.sh,
                                po výpočtu mesh.msh.h5, log.*, state.json a results/
  ~/SKODA/_batch/<dávka>/       řízení: batch.json, items.txt, worker.sh, claims/, workers/, STOP, logy uzlů
Lokálně: <aplikace>/cfd_batches/<dávka>/ – stejná struktura (připravené soubory a stažené výsledky).
"""
import copy
import json
import os
import re
import shutil
import time

import numpy as np

from . import cooling_cfd as cc

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_ROOT = os.path.join(APP_DIR, "cfd_batches")
REMOTE_ROOT = "~/SKODA"
REMOTE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "remote")

# Síť: "standard" je navržená pro porovnání soustav – stejná pravidla pro všechny návrhy, průměr kanálu
# ~16 mm dostane po obvodu ~60-80 buněk, mezní vrstva y+ ~ 1-2 při 45 m/s (u_kanál ~ 40 m/s),
# vypln poly-hexcore do 1.2 mm. Odhad 1.5-4 mil. buněk na soustavu.
MESH_PRESETS = {
    "coarse": {"label": "Hrubá – test nastavení", "size": {"min": 0.5, "max": 2.5, "growth": 1.2, "angle": 15.0, "gap": 2},
               "bl": {"layers": 6, "first": 0.04, "rate": 1.3}},
    "standard": {"label": "Standardní – porovnání soustav",
                 "size": {"min": 0.25, "max": 1.2, "growth": 1.2, "angle": 10.0, "gap": 3},
                 "bl": {"layers": 14, "first": 0.015, "rate": 1.2}},
    "fine": {"label": "Jemná – ověření nejlepších", "size": {"min": 0.15, "max": 0.8, "growth": 1.15, "angle": 8.0, "gap": 4},
             "bl": {"layers": 18, "first": 0.008, "rate": 1.18}},
}
# ustaleni: rozptyl prutoku za poslednich 200 iteraci < 0.5 % a bilance vstup/vystup < 0.5 %;
# kmitajici proudeni v heatboxu se vyhodnoti prumerem poslednich avg*check = 300 iteraci (mdot_avg, mdot_osc)
ITER = {"max": 2000, "min": 400, "check": 50, "tol": 5e-3, "imbalance": 5e-3, "avg": 6}
TURB = {"intensity": 0.02, "ratio": 10.0}
# nestacionární dopočet (remote/solve.py): krok = tau / steps_per_tau (tau = doba průchodu soustavou), náběh spinup·tau,
# průměr window·tau (z nastavení), nejvýš max_steps kroků po inner iteracích; nesouměrné = zrcadlené výstupy liší > asym
TRANSIENT = {"spinup": 1.0, "steps_per_tau": 80, "inner": 6, "dt_min": 5e-5, "dt_max": 2e-3, "asym": 0.15,
             "max_steps": 1500}
ITER_BEFORE_TRANSIENT = 1000      # s dopočtem stačí kratší ustálená fáze – co se do té doby neustálí, dopočítá se v čase


def slug(text):
    s = text.lower()
    for a, b in zip("áčďéěíňóřšťúůýž", "acdeeinorstuuyz"):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "model"


# ------------------------------------------------------------------ návrhy s kanály
def _path(m, nid):
    out, n = [], m["nodes"].get(str(nid))
    while n is not None:
        out.append(n)
        n = m["nodes"].get(str(n["parent"])) if n["parent"] is not None else None
    return out[::-1]


def _draft(m, nid):
    d = m.get("draft")
    if d and str(d.get("base")) == str(nid) and str(nid) == str(m["current"]) and d.get("data"):
        return d
    return None


def _channel_items(m, nid):
    items = None
    for n in _path(m, nid):
        if "channels" in n["data"]:
            items = n["data"]["channels"].get("items")
    d = _draft(m, nid)
    if d and "channels" in d["data"]:
        items = d["data"]["channels"].get("items")
    return items or []


def candidates(ctrl):
    """Návrhy s kanály: konec každé větve historie a aktuální krok každého modelu.
    [{key, mi, model, nid, title, draft, n_channels, label, slug}]"""
    out = []
    for mi, m in enumerate(ctrl.models):
        nodes = m["nodes"]
        parents = {str(n["parent"]) for n in nodes.values() if n["parent"] is not None}
        ids = [nid for nid in nodes if nid not in parents]
        cur = str(m["current"])
        if cur not in ids:
            ids.append(cur)
        for nid in sorted(ids, key=lambda x: int(x) if str(x).isdigit() else 0):
            items = _channel_items(m, nid)
            if not items:
                continue
            node = nodes[str(nid)]
            dr = _draft(m, nid) is not None
            title = node.get("title", "krok %s" % nid)
            label = "%s · %s%s" % (m["name"], title, " (rozpracováno)" if dr else "")
            out.append({"key": "%s|%s" % (m["name"], nid), "mi": mi, "model": m["name"], "nid": str(nid),
                        "title": title, "draft": dr, "n_channels": len(items), "label": label,
                        "slug": "%s_%s" % (slug(m["name"]), slug(title))})
    # soustavy importované jen pro srovnání (bez auta, nejsou v žádném modelu)
    for imp in ctrl.cooling_cfd.get("imported") or []:
        items = imp.get("items") or []
        if not items:
            continue
        out.append({"key": "import|%s" % imp["id"], "mi": None, "model": "Import", "nid": imp["id"],
                    "title": imp["name"], "draft": False, "n_channels": len(items), "imported": True,
                    "label": "Import · %s" % imp["name"], "slug": "import_%s" % slug(imp["name"])})
    # jedinečné složky
    seen = {}
    for c in out:
        s = c["slug"]
        if s in seen:
            seen[s] += 1
            c["slug"] = "%s_%d" % (s, seen[s])
        else:
            seen[s] = 1
    return out


def design_of(ctrl, cand):
    """Design návrhu (libovolný model a krok, u aktuálního kroku vč. rozpracovaných změn)."""
    from .geometry import Design, default_design
    from .channels import heatbox_ports
    data = default_design(ctrl.platform)
    plat = ctrl.platform
    if cand.get("imported"):
        imp = next((i for i in ctrl.cooling_cfd.get("imported") or [] if i["id"] == cand["nid"]), None)
        data["channels"] = {"items": copy.deepcopy(imp["items"] if imp else [])}
        data["standalone"] = True               # konce se uzavřou koncovou plochou potrubí, ne karoserií
        data["_platform"] = {"wheels": [(w.cx, w.cz, w.r, w.y_in) for w in plat.wheels],
                             "ports": heatbox_ports(plat), "hb_box": plat.bbox_of("heatbox")}
        return Design(data)
    m = ctrl.models[cand["mi"]]
    for n in _path(m, cand["nid"]):
        for k, v in n["data"].items():
            data[k] = copy.deepcopy(v)
    d = _draft(m, cand["nid"])
    if d:
        for k, v in d["data"].items():
            data[k] = copy.deepcopy(v)
    data["_platform"] = {"wheels": [(w.cx, w.cz, w.r, w.y_in) for w in plat.wheels],
                         "ports": heatbox_ports(plat), "hb_box": plat.bbox_of("heatbox")}
    return Design(data)


# ------------------------------------------------------------------ příprava souborů
def write_stl(geo, path):
    """Jeden ASCII STL s pojmenovanými bloky 'solid' (mm, malá písmena = jména zón ve Fluentu).
    Vrací [(jméno, typ)]."""
    parts = []
    blocks = []
    if geo.get("heatbox") is not None:
        blocks.append(("heatbox", "wall", geo["heatbox"]))
    for key, (_n, _m, w) in geo["walls"].items():
        blocks.append(("wall_%s" % key.lower(), "wall", w))
    for role, name, poly, _a in geo["bounds"]:
        blocks.append((name.lower(), "pressure-inlet" if role == "inlet" else "pressure-outlet", poly))
    with open(path, "w") as fh:
        for name, typ, poly in blocks:
            m = poly.extract_surface(algorithm="dataset_surface").triangulate()
            P = np.asarray(m.points, float)
            F = np.asarray(m.faces).reshape(-1, 4)[:, 1:]
            if not len(F):
                continue
            N = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
            L = np.linalg.norm(N, axis=1)
            ok = L > 1e-14
            F, N = F[ok], N[ok] / L[ok, None]
            fh.write("solid %s\n" % name)
            lines = []
            for (a, b, c), n in zip(F, N):
                lines.append(" facet normal %.6e %.6e %.6e\n  outer loop\n"
                             "   vertex %.6f %.6f %.6f\n   vertex %.6f %.6f %.6f\n   vertex %.6f %.6f %.6f\n"
                             "  endloop\n endfacet\n" % (n[0], n[1], n[2], *P[a], *P[b], *P[c]))
            fh.write("".join(lines))
            fh.write("endsolid %s\n" % name)
            parts.append((name, typ))
    return parts


def material_point(design, geo):
    """Bod uvnitř tekutiny: střed dutiny heatboxu, když do něj vede kanál, jinak střed osy kanálu."""
    if geo.get("hb_inner") is not None and geo.get("hb_holes", 0) > 0:
        lo, hi = geo["hb_inner"]
        return [float(v) for v in (lo + hi) / 2]
    for ch in design.channels:
        if ch is not None and ch.end_kind("a") != "join" and ch.end_kind("b") != "join":
            return [float(v) for v in ch.C[len(ch.C) // 2]]
    ch = next(c for c in design.channels if c is not None)
    return [float(v) for v in ch.C[len(ch.C) // 2]]


def _params(d):
    # Python literaly (True/False/None), ne JSON; pres JSON jen kvuli cistym typum (zadne numpy skalary)
    return "\n".join("%s = %r" % (k, json.loads(json.dumps(v, ensure_ascii=True))) for k, v in d.items()) + "\n"


def _template(name, params):
    with open(os.path.join(REMOTE_DIR, name), encoding="utf-8") as fh:
        text = fh.read()
    return text.replace("#@@PARAMS@@\n", _params(params), 1)


def item_setup(setup, cand_key):
    """Nastavení jednoho návrhu: společné hodnoty + tlaky jeho výstupů."""
    s = cc.merged_setup(setup)
    s["outlets"] = dict((setup.get("outlets_by_item") or {}).get(cand_key) or {})
    return s


def prepare_item(design, platform, setup, cand, folder, mesh_preset="standard", geo=None, progress=None,
                 cancel=None):
    """Složka jednoho návrhu pro cluster. Vrací popis (dict) pro batch.json."""
    if geo is None:
        geo = cc.build_geometry(design, platform, progress, cancel)
    os.makedirs(os.path.join(folder, "geometry"), exist_ok=True)
    parts = write_stl(geo, os.path.join(folder, "geometry", "system.stl"))
    if not any(t == "pressure-inlet" for _, t in parts) or not any(t == "pressure-outlet" for _, t in parts):
        raise ValueError("%s: soustava musí mít aspoň jeden vstup a jeden výstup" % cand["label"])
    s = item_setup(setup, cand["key"])
    zones = [b[1] for b in geo["bounds"] if b[0] == "outlet"]
    cases = cc.cases(s, zones)
    inner = geo.get("hb_inner")
    hb_center = [float(v) for v in ((inner[0] + inner[1]) / 2)] if inner is not None else material_point(design, geo)
    hb_frame = geo.get("hb_frame")
    preset = MESH_PRESETS[mesh_preset]
    rho = cc.rho(float(s["air_T"]))
    mu = cc.MU_AIR
    mesh_params = {"CASE": cand["slug"], "STL_FILE": "geometry/system.stl", "MESH_FILE": "mesh.msh.h5",
                   "PARTS": [{"name": n, "type": t} for n, t in parts],
                   "MATERIAL_POINT": material_point(design, geo), "SIZE": preset["size"], "BL": preset["bl"],
                   "VOLUME_FILL": "poly-hexcore"}
    solve_cases = [{"name": c["name"], "v": c["v"], "q": round(c["q"], 4), "p0_in": round(c["p0_in"], 4),
                    "p_out": {z.lower(): round(p, 4) for z, p in c["p_out"].items()}} for c in cases]
    solve_params = {"CASE": cand["slug"], "MESH_FILE": "mesh.msh.h5",
                    "AIR": {"density": rho, "viscosity": mu}, "TURB": TURB,
                    "ITER": ITER if s["transient"]["mode"] == "off" else dict(ITER, max=ITER_BEFORE_TRANSIENT),
                    "TRANSIENT": dict(TRANSIENT, mode=s["transient"]["mode"], window=s["transient"]["window"]),
                    "A_REF": cc.A_REF * 1e-6,
                    "INLETS": [n for n, t in parts if t == "pressure-inlet"],
                    "OUTLETS": [n for n, t in parts if t == "pressure-outlet"],
                    "INLET_AREAS_MM2": {b[1].lower(): round(float(b[3]), 4) for b in geo["bounds"] if b[0] == "inlet"},
                    "CASES": solve_cases, "HB_CENTER": hb_center, "EXPORT_VOLUME": True,
                    # otočený heatbox: řezy rovinami jeho vlastních os (jinak rovinami os auta)
                    "HB_AXES": hb_frame["axes"] if hb_frame and hb_frame.get("rotated") else None}
    with open(os.path.join(folder, "mesh.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_template("mesh.py", mesh_params))
    with open(os.path.join(folder, "solve.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_template("solve.py", solve_params))
    shutil.copyfile(os.path.join(REMOTE_DIR, "run_item.sh"), os.path.join(folder, "run_item.sh"))
    bounds = []
    for role, name, poly, area in geo["bounds"]:
        b = {"role": role, "zone": name.lower(), "label": name, "area_mm2": round(area, 3),
             "center": [round(float(v), 4) for v in np.asarray(poly.points).mean(axis=0)]}
        if role == "outlet":
            b["bc"] = cc.outlet_bc(s, name)
        bounds.append(b)
    info = {"slug": cand["slug"], "key": cand["key"], "label": cand["label"], "model": cand["model"],
            "nid": cand["nid"], "title": cand["title"], "setup": s, "mesh": mesh_preset,
            "bounds": bounds, "cases": solve_cases, "hb_center": hb_center,
            "hb_inner": None if inner is None else [[float(v) for v in inner[0]], [float(v) for v in inner[1]]],
            "hb_frame": hb_frame,
            "a_ref_mm2": cc.A_REF, "rho": rho, "mu": mu, "channels": cc.system_summary(design),
            "warnings": geo.get("warnings", [])}
    with open(os.path.join(folder, "case.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh, ensure_ascii=False, indent=1)
    return info


def new_batch_id():
    return time.strftime("%Y%m%d_%H%M%S")


def prepare_batch(ctrl, cands, setup, mesh_preset="standard", progress=None, cancel=None, root=None):
    """Připraví lokálně celou dávku. Vrací batch (dict, uložen i jako batch.json)."""
    root = root or LOCAL_ROOT
    bid = new_batch_id()
    bdir = os.path.join(root, bid)
    items = []
    for i, cand in enumerate(cands):
        if progress:
            progress("Připravuji %d/%d: %s" % (i + 1, len(cands), cand["label"]))
        design = design_of(ctrl, cand)
        folder = os.path.join(bdir, "models", cand["slug"])
        info = prepare_item(design, ctrl.platform, setup, cand, folder, mesh_preset, cancel=cancel)
        info["remote_dir"] = "%s/%s/%s" % (REMOTE_ROOT, cand["slug"], bid)
        items.append(info)
    batch = {"id": bid, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "mesh": mesh_preset,
             "setup": {k: v for k, v in cc.merged_setup(setup).items() if k != "outlets"},
             "remote_dir": "%s/_batch/%s" % (REMOTE_ROOT, bid),
             "items": [{k: it[k] for k in ("slug", "key", "label", "model", "title", "remote_dir")} for it in items]}
    os.makedirs(bdir, exist_ok=True)
    save_batch(batch, root)
    return batch


def save_batch(batch, root=None):
    root = root or LOCAL_ROOT
    bdir = os.path.join(root, batch["id"])
    os.makedirs(bdir, exist_ok=True)
    with open(os.path.join(bdir, "batch.json"), "w", encoding="utf-8") as fh:
        json.dump(batch, fh, ensure_ascii=False, indent=1)


def list_batches(root=None):
    root = root or LOCAL_ROOT
    out = []
    if not os.path.isdir(root):
        return out
    for bid in sorted(os.listdir(root), reverse=True):
        p = os.path.join(root, bid, "batch.json")
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    out.append(json.load(fh))
            except Exception:  # noqa: BLE001
                pass
    return out


def item_dir(batch, slug_, root=None):
    root = root or LOCAL_ROOT
    return os.path.join(root, batch["id"], "models", slug_)


# ------------------------------------------------------------------ cluster
def upload_batch(cl, batch, progress=None, root=None):
    """Nahraje dávku na Chronos (~/SKODA/...)."""
    root = root or LOCAL_ROOT
    from pathlib import Path
    bdir = os.path.join(root, batch["id"])
    for i, it in enumerate(batch["items"]):
        if progress:
            progress("Nahrávám %d/%d: %s" % (i + 1, len(batch["items"]), it["label"]))
        local = os.path.join(bdir, "models", it["slug"])
        rd = it["remote_dir"]
        cl.upload({n: Path(os.path.join(local, n)) for n in ("case.json", "mesh.py", "solve.py", "run_item.sh")}, rd)
        cl.upload({"system.stl": Path(os.path.join(local, "geometry", "system.stl"))}, rd + "/geometry")
    items_txt = "".join("%s %s\n" % (it["slug"], cl.abspath(it["remote_dir"])) for it in batch["items"])
    with open(os.path.join(REMOTE_DIR, "worker.sh"), encoding="utf-8") as fh:
        worker = fh.read()
    cl.upload({"batch.json": json.dumps(batch, ensure_ascii=False, indent=1), "items.txt": items_txt,
               "worker.sh": worker}, batch["remote_dir"])


def start_batch(cl, batch, nodes, np_per_node=12, license=None):
    """Spustí worker na každém zvoleném uzlu (Chronos nemá plánovač: ssh nXX nohup ...).
    license: licenční server ANSYS (port@server) – předá se výpočtu jako ANSYSLMD_LICENSE_FILE."""
    bd = cl.abspath(batch["remote_dir"])
    started, errors = [], []
    env = ("ANSYSLMD_LICENSE_FILE=%s " % _q(license)) if license else ""
    for node in nodes:
        cmd = ("cd %s && %snohup bash worker.sh %s %d > worker_%s.log 2>&1 < /dev/null &" %
               (bd, env, batch["id"], int(np_per_node), node))
        try:
            code, o, e = cl.node_run(node, "bash -c %s" % _q(cmd), timeout=40)
            if code == 0:
                started.append(node)
            else:
                errors.append("%s: %s" % (node, (e or o).strip()[:200]))
        except Exception as ex:  # noqa: BLE001
            errors.append("%s: %s" % (node, ex))
    batch["nodes"] = started
    batch["started"] = time.strftime("%Y-%m-%d %H:%M:%S")
    batch["np"] = int(np_per_node)
    return started, errors


def _q(s):
    import shlex
    return shlex.quote(s)


STATUS_SCRIPT = r'''
bd=%(bd)s
cd "$bd" 2>/dev/null || { echo '{"error":"slozka davky neexistuje"}'; exit 0; }
echo '{"items":{'
first=1
while read -r item dir; do
  [ -z "$item" ] && continue
  st=$(cat "$dir/state.json" 2>/dev/null | tr -d '\n')
  node=$(cat "claims/$item/node" 2>/dev/null)
  [ -z "$st" ] && st='null'
  it=$(grep -oE '^>>   iterace [0-9]+' "$dir/log.solve" 2>/dev/null | tail -1 | grep -oE '[0-9]+$')
  ph=$(grep -E '^>> FAZE' "$dir/log.mesh" "$dir/log.solve" 2>/dev/null | tail -1 | sed 's/.*FAZE: //' | tr -cd '[:alnum:] ._:/()+=,-' | head -c 120)
  [ $first = 1 ] || echo ','
  first=0
  printf '"%%s":{"state":%%s,"claimed":"%%s","iter":"%%s","phase":"%%s"}' "$item" "$st" "$node" "$it" "$ph"
done < items.txt
echo '},"workers":{'
first=1
for f in workers/*.json; do
  [ -f "$f" ] || continue
  n=$(basename "$f" .json)
  pid=$(grep -oE '"pid":[0-9]+' "$f" | grep -oE '[0-9]+')
  [ $first = 1 ] || echo ','
  first=0
  printf '"%%s":%%s' "$n" "$(cat "$f" | tr -d '\n')"
done
echo '},"stop":'$( [ -f STOP ] && echo true || echo false )'}'
'''


def batch_status(cl, batch):
    """Stav dávky na clusteru: {"items": {slug: {...}}, "workers": {...}, "stop": bool}."""
    bd = cl.abspath(batch["remote_dir"])
    code, out, err = cl.run("bash -c %s" % _q(STATUS_SCRIPT % {"bd": _q(bd)}), timeout=60)
    try:
        return json.loads(out)
    except Exception:  # noqa: BLE001
        return {"error": (err or out).strip()[:300] or "stav nejde přečíst"}


def alive_workers(cl, batch, status):
    """Uzly, na kterých worker dávky ještě běží (kill -0 na uzlu)."""
    out = {}
    for node, w in (status.get("workers") or {}).items():
        if not w.get("start"):
            out[node] = False
            continue
        try:
            code, o, e = cl.node_run(node, "kill -0 %d 2>/dev/null && echo ANO || echo NE" % int(w.get("pid", 0)),
                                     timeout=20)
            out[node] = "ANO" in o
        except Exception:  # noqa: BLE001
            out[node] = None
    return out


def delete_batch(batch, cl=None, root=None):
    """Smaže dávku z disku (cfd_batches/<id>) a s připojením i z clusteru (~/SKODA/_batch/<id> a ~/SKODA/<návrh>/<id>
    vč. sítí a .cas/.dat). Vrací smazané vzdálené složky."""
    root = root or LOCAL_ROOT
    bid = str(batch.get("id", ""))
    if not re.fullmatch(r"\d{8}_\d{6}", bid):
        raise ValueError("neplatné id dávky: %r" % bid)
    remote = []
    if cl is not None:
        dirs = [batch.get("remote_dir")] + [it.get("remote_dir") for it in batch.get("items", [])]
        dirs = [d for d in dirs if d and d.startswith("~/SKODA/") and d.rstrip("/").endswith("/" + bid)]
        if dirs:
            paths = [cl.abspath(d) for d in dirs]
            parents = sorted({os.path.dirname(x.rstrip("/")) for x in paths[1:]})
            cmd = "rm -rf %s; rmdir %s 2>/dev/null; true" % (" ".join(_q(x) for x in paths),
                                                           " ".join(_q(x) for x in parents) or "/nonexistent")
            code, _o, err = cl.run(cmd, timeout=600)
            if code not in (0, None):
                raise RuntimeError("mazání na clusteru selhalo: %s" % (err or "").strip()[:200])
            remote = dirs
    local = os.path.join(root, bid)
    if os.path.isfile(os.path.join(local, "batch.json")):
        shutil.rmtree(local)
    return remote


def stop_batch(cl, batch):
    cl.run("touch %s/STOP" % _q(cl.abspath(batch["remote_dir"])), timeout=20)


def results_plan(cl, batch, slug_, with_volume="none", root=None):
    """Soubory results/ jednoho návrhu, které je třeba stáhnout: [(vzdálená cesta, lokální cesta, velikost)].
    with_volume: "none" | "mid" (jen prostřední rychlost) | "all". Soubory .cas.h5/.dat.h5 zůstávají na clusteru,
    už stažené soubory stejné velikosti se přeskočí. FileNotFoundError, když výsledky na clusteru nejsou."""
    root = root or LOCAL_ROOT
    it = next(i for i in batch["items"] if i["slug"] == slug_)
    rd = it["remote_dir"] + "/results"
    local = os.path.join(item_dir(batch, slug_, root), "results")
    files = cl.listdir(rd)
    if not files:
        raise FileNotFoundError(rd)
    vols = sorted(n for n, _s, _m in files if n.startswith("volume_"))
    keep_vol = set()
    if with_volume == "all":
        keep_vol = set(vols)
    elif with_volume == "mid" and vols:
        def speed(n):
            m = re.search(r"_v(\d+)", n)
            return int(m.group(1)) if m else 0
        sp = sorted({speed(n) for n in vols})
        mid = sp[len(sp) // 2]
        keep_vol = {n for n in vols if speed(n) == mid}
    plan = []
    for name, size, _mt in files:
        if name.endswith(".cas.h5") or name.endswith(".dat.h5"):
            continue
        if name.startswith("volume_") and name not in keep_vol:
            continue
        dst = os.path.join(local, name)
        if os.path.isfile(dst) and os.path.getsize(dst) == size:
            continue
        plan.append((rd + "/" + name, dst, int(size)))
    return plan


def download_results(cl, batch, slug_, with_volume="none", progress=None, root=None):
    """Stáhne results/ jednoho návrhu (viz results_plan). Vrací lokální složku."""
    root = root or LOCAL_ROOT
    it = next(i for i in batch["items"] if i["slug"] == slug_)
    local = os.path.join(item_dir(batch, slug_, root), "results")
    os.makedirs(local, exist_ok=True)
    for rem, dst, size in results_plan(cl, batch, slug_, with_volume, root):
        if progress:
            progress("%s: %s (%.1f MB)" % (it["label"], os.path.basename(dst), size / 1e6))
        cl.download(rem, dst)
    return local
