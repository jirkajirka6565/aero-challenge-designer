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
# size: celá soustava; hot: povrch hotendu (přenos tepla – jemně); obst: dráty a šroub (adiabatické překážky –
# tvar stačí zachytit, bez mezní vrstvy: méně buněk a žádné srážky prizmat v úzkých koutech u stěn).
# bl: mezní vrstva na stěnách kanálů, heatboxu a hotendu. Změřeno z 22 starších výpočtů (35 m/s, první vrstva
# 0,015 mm): y+ v kanálech medián 0,3–0,6, p99 do 1,4, max 2,9; jádro proudu dopadá na hotend rychlostí ~33 m/s
# (45 m/s: ~42 m/s), y+ při dopadu by s 0,015 mm vyšlo ~1,6–2. Pro přestup tepla (y+ ~ 1) standardní síť
# 0,010 mm × 16 vrstev (stejná tloušťka ~0,87 mm, poslední vrstva 0,15 mm), jemná 0,006 mm × 19.
MESH_PRESETS = {
    "coarse": {"label": "Hrubá – test nastavení", "size": {"min": 0.5, "max": 2.5, "growth": 1.2, "angle": 15.0, "gap": 2},
               "hot": {"min": 0.3, "max": 1.0, "growth": 1.2, "angle": 12.0, "gap": 2},
               "obst": {"min": 0.4, "max": 1.5, "growth": 1.25, "angle": 15.0, "gap": 2},
               "bl": {"layers": 6, "first": 0.04, "rate": 1.3}},
    "standard": {"label": "Standardní – porovnání soustav",
                 "size": {"min": 0.25, "max": 1.2, "growth": 1.2, "angle": 10.0, "gap": 3},
                 "hot": {"min": 0.15, "max": 0.5, "growth": 1.15, "angle": 8.0, "gap": 3},
                 "obst": {"min": 0.25, "max": 0.8, "growth": 1.2, "angle": 12.0, "gap": 2},
                 "bl": {"layers": 16, "first": 0.010, "rate": 1.2}},
    "fine": {"label": "Jemná – ověření nejlepších", "size": {"min": 0.15, "max": 0.8, "growth": 1.15, "angle": 8.0, "gap": 4},
             "hot": {"min": 0.1, "max": 0.35, "growth": 1.12, "angle": 6.0, "gap": 4},
             "obst": {"min": 0.2, "max": 0.6, "growth": 1.15, "angle": 10.0, "gap": 3},
             "bl": {"layers": 19, "first": 0.006, "rate": 1.18}},
}
HOT_ZONE = "hotend"
BOLT_ZONES = ("hb_bolt_top", "hb_bolt_bot")      # šroub nad / pod blokem (cfd_heatbox.BOLT_ZONES)
OBSTACLE_ZONES = ("hb_wires", "hb_bolt")
# ustaleni: rozptyl prutoku za poslednich 200 iteraci < 0.5 % a bilance vstup/vystup < 0.5 %;
# kmitajici proudeni v heatboxu se vyhodnoti prumerem poslednich avg*check = 300 iteraci (mdot_avg, mdot_osc)
ITER = {"max": 2000, "min": 400, "check": 50, "tol": 5e-3, "imbalance": 5e-3, "avg": 6,
        "tol_q": 5e-3, "energy_imbalance": 0.02}     # + ustálení odvedeného tepla a energetická bilance
TURB = {"intensity": 0.02, "ratio": 10.0}
# nestacionární dopočet (remote/solve.py): krok = tau / steps_per_tau (tau = doba průchodu soustavou, krok z nastavení),
# náběh spinup·tau, průměr nejméně window·tau (z nastavení), dokud se průměr průtoku / tepla mezi polovinami okna liší
# o víc než avg_tol, prodlužuje se po 1 tau až do window_max·tau; nejvýš max_steps kroků po inner iteracích.
# Spřažení Coupled s explicitní relaxací relax (Fluent ho při přepnutí do času sám mění na SIMPLE – do 20. 12. 2026
# dopočet běžel se SIMPLE a 6 iteracemi na krok; když Coupled nejde, inner_simple iterací). Nesouměrné = zrcadlené
# výstupy se liší o víc než asym.
# Divergence (průtok / teplo není číslo nebo uletí o víc než diverge): obnoví se ustálené řešení a dopočet se jednou
# zopakuje opatrněji (retry: krok ×dt, víc iterací, omezený 2. řád v čase, relaxace, kratší náběh a okno) v rámci
# časového rozpočtu budget_s od startu výpočtu; když diverguje i tak, platí ustálený výsledek (s upozorněním).
TRANSIENT = {"spinup": 1.0, "steps_per_tau": 80, "inner": 10, "inner_simple": 20, "relax": 0.75,
             "window_max": 8.0, "avg_tol": 0.01, "dt_min": 5e-5, "dt_max": 2e-3, "asym": 0.15,
             "max_steps": 1500, "diverge": 0.35, "budget_s": 20 * 3600,
             "retry": {"dt": 0.5, "inner": 15, "spinup": 0.5, "window": 2.0, "relax": 0.5}}
TRANSIENT_BATCH_KEYS = ("mode", "window", "steps_per_tau")     # z nastavení dávky; ostatní je numerika skriptu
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


def candidates(ctrl, channels=True):
    """Návrhy s kanály: konec každé větve historie a aktuální krok každého modelu. channels=False: všechny návrhy,
    i bez kanálů, a bez soustav importovaných jen pro srovnání (CFD celého auta).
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
            if channels and not items:
                continue
            node = nodes[str(nid)]
            dr = _draft(m, nid) is not None
            title = node.get("title", "krok %s" % nid)
            label = "%s · %s%s" % (m["name"], title, " (rozpracováno)" if dr else "")
            out.append({"key": "%s|%s" % (m["name"], nid), "mi": mi, "model": m["name"], "nid": str(nid),
                        "title": title, "draft": dr, "n_channels": len(items), "label": label,
                        "slug": "%s_%s" % (slug(m["name"]), slug(title))})
    # soustavy importované jen pro srovnání (bez auta, nejsou v žádném modelu)
    for imp in (ctrl.cooling_cfd.get("imported") or []) if channels else []:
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
                             "ports": heatbox_ports(plat), "hb_box": plat.bbox_of("heatbox"),
                             "plate_top": float(plat.z_top)}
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
                         "ports": heatbox_ports(plat), "hb_box": plat.bbox_of("heatbox"),
                         "plate_top": float(plat.z_top)}
    return Design(data)


# ------------------------------------------------------------------ příprava souborů
def write_stl(geo, path):
    """Jeden ASCII STL s pojmenovanými bloky 'solid' (mm, malá písmena = jména zón ve Fluentu).
    Vrací [(jméno, typ)]."""
    parts = []
    blocks = []
    if geo.get("heatbox") is not None:
        blocks.append(("heatbox", "wall", geo["heatbox"]))
    for zone, poly in geo.get("hb_parts") or []:      # hotend (60 °C), dráty a šroub (adiabatické)
        blocks.append((zone, "wall", poly))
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


def material_point(design, geo, platform=None):
    """Bod uvnitř tekutiny: v dutině heatboxu co nejdál od hotendu, drátů a stěn (když do ní vede kanál),
    jinak střed osy kanálu. Střed dutiny nestačí – leží v bloku hotendu."""
    if geo.get("hb_inner") is not None and geo.get("hb_holes", 0) > 0:
        from . import cfd_heatbox
        p = cfd_heatbox.fluid_point(design, platform) if platform is not None else None
        if p is not None:
            return [float(v) for v in p]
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


# šablony skriptů podle druhu dávky (batch["kind"]): na clusteru se vždy jmenují mesh.py a solve.py
SCRIPT_TEMPLATES = {"auto": {"mesh.py": "car_mesh.py", "solve.py": "car_solve.py"}}


def template_text(name):
    """Šablona skriptu z remote/ s vloženými bloky jiných skriptů: řádek `#@@BLOK soubor.py:jmeno@@` se nahradí
    úsekem mezi `# --- BLOK jmeno` a `# --- KONEC BLOKU jmeno` (skripty auta tak sdílejí části s mesh.py a solve.py)."""
    with open(os.path.join(REMOTE_DIR, name), encoding="utf-8") as fh:
        text = fh.read()

    def block(m):
        with open(os.path.join(REMOTE_DIR, m.group(1)), encoding="utf-8") as fh:
            src = fh.read()
        a = re.search(r"^# --- BLOK %s\b.*\n" % re.escape(m.group(2)), src, re.M)
        b = re.search(r"^# --- KONEC BLOKU %s$" % re.escape(m.group(2)), src, re.M)
        if a is None or b is None or b.start() < a.end():
            raise ValueError("%s: blok %s v %s chybí" % (name, m.group(2), m.group(1)))
        return src[a.end():b.start()]
    return re.sub(r"^#@@BLOK ([\w.]+):(\w+)@@\n", block, text, flags=re.M)


def _template(name, params):
    return template_text(name).replace("#@@PARAMS@@\n", _params(params), 1)


def item_setup(setup, cand_key):
    """Nastavení jednoho návrhu: společné hodnoty + tlaky jeho výstupů."""
    s = cc.merged_setup(setup)
    s["outlets"] = dict((setup.get("outlets_by_item") or {}).get(cand_key) or {})
    return s


def heatbox_tag(platform):
    """S jakým heatboxem se návrh počítá (uloží se do case.json): {"model": "hotend"|"dutina", "sha": ...}.
    Starší dávky tento údaj nemají – počítaly se s prázdnou dutinou starého heatboxu."""
    from .platform_step import HEATBOX_STEP, _file_hash
    inner = platform is not None and any(getattr(p, "inner", False) for p in platform.parts_of("heatbox"))
    if not inner:
        return {"model": "dutina"}
    try:
        sha = _file_hash(HEATBOX_STEP)
    except OSError:
        sha = None
    return {"model": "hotend", "sha": sha}


def prepare_item(design, platform, setup, cand, folder, mesh_preset="standard", geo=None, progress=None,
                 cancel=None, solve_extra=None):
    """Složka jednoho návrhu pro cluster. Vrací popis (dict) pro batch.json."""
    if geo is None:
        geo = cc.build_geometry(design, platform, progress, cancel)
    inner = geo.get("hb_inner")
    return write_item(geo, platform, setup, cand, folder, mesh_preset,
                      material_point(design, geo, platform), cc.system_summary(design),
                      None if inner is not None else material_point(design, geo), solve_extra=solve_extra)


def write_item(geo, platform, setup, cand, folder, mesh_preset, mat_point, channels, hb_center=None,
               solve_extra=None):
    """Zapíše složku návrhu z hotové geometrie (geo jako z cooling_cfd.build_geometry): system.stl, mesh.py,
    solve.py, run_item.sh a case.json. mat_point: bod tekutiny pro síťovač; channels: přehled kanálů do case.json;
    hb_center: střed heatboxu, když geometrie nemá dutinu; solve_extra: parametry solve.py, které přepíšou
    vypočtené (testovací dávka: ITER, TRANSIENT, TEST). Vrací popis (dict) pro batch.json."""
    os.makedirs(os.path.join(folder, "geometry"), exist_ok=True)
    parts = write_stl(geo, os.path.join(folder, "geometry", "system.stl"))
    if not any(t == "pressure-inlet" for _, t in parts) or not any(t == "pressure-outlet" for _, t in parts):
        raise ValueError("%s: soustava musí mít aspoň jeden vstup a jeden výstup" % cand["label"])
    s = item_setup(setup, cand["key"])
    zones = [b[1] for b in geo["bounds"] if b[0] == "outlet"]
    cases = cc.cases(s, zones)
    inner = geo.get("hb_inner")
    if inner is not None:
        hb_center = [float(v) for v in ((np.asarray(inner[0], float) + np.asarray(inner[1], float)) / 2)]
    hb_frame = geo.get("hb_frame")
    preset = MESH_PRESETS[mesh_preset]
    air = cc.air_props(s)
    rho, mu = air["density"], air["viscosity"]
    # šroub: vodivý = povrch s teplotou bloku (přestup tepla – jemná síť a mezní vrstva jako hotend), vedení oceli
    # se započítá rovnicí žebra ve vyhodnocení; adiabatický = překážka jako dráty
    bolt_k = cc.BOLT_K.get(s.get("bolt", "ocel"), cc.BOLT_K["ocel"])
    fins = [f for f in (geo.get("bolt_fins") or []) if any(n == f["zone"] for n, _t in parts)] if bolt_k > 0 else []
    hot_names = [n for n, _t in parts if n == HOT_ZONE] + [f["zone"] for f in fins]
    obst_names = [n for n, _t in parts if n in OBSTACLE_ZONES or (n in BOLT_ZONES and n not in hot_names)]
    mesh_parts = []
    for n, t in parts:
        d = {"name": n, "type": t}
        if n in hot_names:
            d["size"] = preset["hot"]
        elif n in obst_names:
            d["size"] = preset["obst"]
            d["bl"] = False
        mesh_parts.append(d)
    hot_area = sum(float(pp.area) for z, pp in (geo.get("hb_parts") or []) if z == HOT_ZONE)
    mesh_params = {"CASE": cand["slug"], "STL_FILE": "geometry/system.stl", "MESH_FILE": "mesh.msh.h5",
                   "PARTS": mesh_parts, "MATERIAL_POINT": [float(v) for v in mat_point],
                   "SIZE": preset["size"], "BL": preset["bl"], "VOLUME_FILL": "poly-hexcore"}
    solve_cases = [{"name": c["name"], "v": c["v"], "q": round(c["q"], 4), "p0_in": round(c["p0_in"], 4),
                    "p_out": {z.lower(): round(p, 4) for z, p in c["p_out"].items()}} for c in cases]
    solve_params = {"CASE": cand["slug"], "MESH_FILE": "mesh.msh.h5",
                    "AIR": {"density": rho, "viscosity": mu, "cp": air["cp"], "k": air["k"]}, "TURB": TURB,
                    # přenos tepla: vzduch na vstupu T∞, blok hotendu pevná teplota, ostatní stěny adiabatické
                    "THERMAL": {"t_inf": air["t_inf"] + 273.15, "t_hot": air["t_hot"] + 273.15,
                                "hot": hot_names if hot_area > 0 else [], "obstacles": obst_names},
                    "ITER": ITER if s["transient"]["mode"] == "off" else dict(ITER, max=ITER_BEFORE_TRANSIENT),
                    "TRANSIENT": dict(TRANSIENT, mode=s["transient"]["mode"], window=s["transient"]["window"],
                                      steps_per_tau=s["transient"].get("steps_per_tau", TRANSIENT["steps_per_tau"])),
                    "A_REF": cc.A_REF * 1e-6,
                    "INLETS": [n for n, t in parts if t == "pressure-inlet"],
                    "OUTLETS": [n for n, t in parts if t == "pressure-outlet"],
                    "INLET_AREAS_MM2": {b[1].lower(): round(float(b[3]), 4) for b in geo["bounds"] if b[0] == "inlet"},
                    "CASES": solve_cases, "HB_CENTER": hb_center, "EXPORT_VOLUME": True,
                    # otočený heatbox: řezy rovinami jeho vlastních os (jinak rovinami os auta)
                    "HB_AXES": hb_frame["axes"] if hb_frame and hb_frame.get("rotated") else None}
    solve_params.update(solve_extra or {})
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
            "heatbox": heatbox_tag(platform),
            "thermal": {"t_inf_C": air["t_inf"], "t_hot_C": air["t_hot"], "t_film_C": air["t_film"],
                        "cp": air["cp"], "k": air["k"], "hot_area_mm2": round(hot_area, 2),
                        "bolt": s.get("bolt", "ocel"), "bolt_k": bolt_k, "fins": fins},
            "a_ref_mm2": cc.A_REF, "rho": rho, "mu": mu, "channels": channels,
            "warnings": geo.get("warnings", [])}
    if cand.get("source"):
        info["source"] = cand["source"]
    if solve_extra and solve_extra.get("TEST"):
        info["test"] = solve_extra["TEST"]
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


# ------------------------------------------------------------------ uzly
FIRST_NODE = "n01"               # sem aplikace výpočet sama nepřesune (rozhodnutí uživatele), jen když se zaškrtne
HELD = "čeká na výpočet přes víc uzlů"


def node_status(cl):
    """Stav uzlů jako Cluster.node_status (jen seznam). Uzel, který čeká, až na něm první uzel jeho skupiny spustí
    výpočet auta, je tu vždycky obsazený, i kdyby ho Chronos hlásil jako volný; "seen" říká, jak ho hlásí. Pozná se
    podle souboru workers/<uzel>.json, který jeho worker.sh každých 5 minut obnoví."""
    find = "find %s/_auta/_batch/*/workers %s/_test_auta/*/workers -name '*.json' -mmin -12 -exec grep -l helps {} +"
    nodes = cl.node_status()[0]
    out = cl.run("bash -c %s" % _q(find % (REMOTE_ROOT, REMOTE_ROOT) + " 2>/dev/null; true"), timeout=30)[1]
    held = set(re.findall(r"([^/\s]+)\.json\s", out + "\n"))
    idle = [n["node"] for n in nodes if n["state"] in ("free", "busy") and (n.get("load") or 0.0) < 1.0]
    return [dict(n, state="busy", who=HELD, seen=n["state"]) if n["node"] in held and n["node"] in idle else n
            for n in nodes]


def replace_busy(status, nodes, keep=(), last=()):
    """Vybrané uzly podle jejich stavu (node_status): místo uzlu, který není volný, se vezme jiný volný – nejmíň
    zatížený, nikdy první uzel clusteru ani uzly pro FEM. keep = uzly, za které se náhrada nehledá, last = uzly, které
    se berou až nakonec (málo paměti). Vrací (volné uzly, {uzel, který volný není: náhrada nebo None}, další volné)."""
    free = {n["node"]: n for n in status if n["state"] == "free"}
    rest = sorted((k for k in free if k not in nodes and k != FIRST_NODE),
                  key=lambda k: (k in last, free[k].get("load") or 0.0, k))
    swap = {n: None for n in nodes if n not in free and n not in keep}
    for n in list(swap)[:len(rest)]:
        swap[n] = rest.pop(0)
    return [n for n in (swap.get(n) or n for n in nodes) if n in free], swap, rest


def and_list(names):
    """Výčet do věty: „n05“, „n05 a n07“, „n05, n06 a n07“."""
    return " a ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def swap_text(swap):
    """Věta o náhradách z replace_busy: „Uzel n05 už není volný, místo něj je vybraný n12.“ """
    old, gone, out = [n for n in swap if swap[n]], [n for n in swap if not swap[n]], []
    if old:
        out.append(("Uzly %s už nejsou volné, místo nich jsou vybrané %s." if len(old) > 1 else
                    "Uzel %s už není volný, místo něj je vybraný %s.") % (
                        and_list(old), and_list([swap[n] for n in old])))
    if gone:
        out.append(("Uzly %s už nejsou volné a náhrada za ně není." if len(gone) > 1 else
                    "Uzel %s už není volný a náhrada za něj není.") % and_list(gone))
    return " ".join(out)


def swap_checked(status, wanted, user, last=()):
    """Zaškrtnuté uzly po načtení stavu: místo uzlu, který si mezitím vzal někdo jiný, se zaškrtne jiný volný. Uzly,
    na kterých počítá nebo čeká vlastní dávka, zůstanou. Vrací (zaškrtnuté uzly, {uzel: náhrada})."""
    mine = [n["node"] for n in status if n["state"] == "busy" and (n.get("who") or "").startswith((user + " ", HELD))]
    swap = {n: new for n, new in replace_busy(status, wanted, mine, last)[1].items() if new}
    return [swap.get(n, n) for n in wanted], swap


def free_nodes(cl, nodes, progress=None, last=()):
    """Uzly pro spuštění podle stavu těsně před ním (replace_busy): (uzly, další volné uzly)."""
    use, swap, rest = replace_busy(node_status(cl), nodes, last=last)
    if swap and progress:
        progress(swap_text(swap))
    return use, rest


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
        files = ["case.json", "mesh.py", "solve.py", "run_item.sh"]
        if os.path.isfile(os.path.join(local, "item.env")):          # limity a paměť jen pro tento návrh (dávky aut)
            files.append("item.env")
        cl.upload({n: Path(os.path.join(local, n)) for n in files}, rd)
        # geometrie auta je velká (~100 MB) – posílá se komprimovaná, rozbalí ji run_item.sh
        stl = "system.stl.gz" if os.path.isfile(os.path.join(local, "geometry", "system.stl.gz")) else "system.stl"
        cl.upload({stl: Path(os.path.join(local, "geometry", stl))}, rd + "/geometry")
    items_txt = "".join("%s %s\n" % (it["slug"], cl.abspath(it["remote_dir"])) for it in batch["items"])
    with open(os.path.join(REMOTE_DIR, "worker.sh"), encoding="utf-8") as fh:
        worker = fh.read()
    cl.upload({"batch.json": json.dumps(batch, ensure_ascii=False, indent=1), "items.txt": items_txt,
               "worker.sh": worker}, batch["remote_dir"])


def start_batch(cl, batch, nodes, np_per_node=12, env=None, groups=()):
    """Spustí worker na každém zvoleném uzlu (Chronos nemá plánovač: ssh nXX nohup ...). Licenci ANSYS bere Fluent
    z nastavení clusteru (aplikace ji neposílá).
    env: další proměnné prostředí pro worker.sh a run_item.sh (testovací dávka: kratší MESH_TIMEOUT, SOLVE_TIMEOUT,
    dávky aut: HOLD, GROUP_ALL).
    groups: skupiny uzlů, které mají výpočty velkých aut počítat společně (worker.sh: "n03,n04 <značka spuštění>")."""
    bd = cl.abspath(batch["remote_dir"])
    started, errors = [], []
    group = {n: " %s %d" % (",".join(g), time.time()) for g in groups if len(g) > 1 for n in g}
    env = "".join("%s=%s " % (k, _q(str(v))) for k, v in (env or {}).items() if re.fullmatch(r"[A-Z_][A-Z0-9_]*", k))
    for node in nodes:
        # na pozadí jen worker (výstup do logu) – ssh se hned vrátí. Do 20. 12. 2026 tu bylo `cd ... && nohup ... &`:
        # bash poslal na pozadí celý řetěz i s výstupem ssh, příkaz visel až do konce workeru a po 40 s hlásil
        # „trval příliš dlouho“, i když worker běžel (dávky pak měly v batch.json prázdné "nodes")
        cmd = ("cd %s || exit 1; %snohup bash worker.sh %s %d%s > worker_%s.log 2>&1 < /dev/null & echo SPUSTENO $!" %
               (_q(bd), env, batch["id"], int(np_per_node), group.get(node, ""), node))
        why = None
        try:
            code, o, e = cl.node_run(node, "bash -c %s" % _q(cmd), timeout=40)
            if code == 0 and "SPUSTENO" in o:
                started.append(node)
                continue
            why = (e or o).strip()[:200] or "kód %s" % code
        except Exception as ex:  # noqa: BLE001
            why = str(ex)
        if worker_running(cl, bd, node):         # odpověď nepřišla, ale worker na uzlu běží
            started.append(node)
        else:
            errors.append("%s: %s" % (node, why))
    batch["nodes"] = started
    batch["started"] = time.strftime("%Y-%m-%d %H:%M:%S")
    batch["np"] = int(np_per_node)
    return started, errors


def worker_running(cl, bd, node, wait=4.0):
    """Běží na uzlu worker dávky (bd = absolutní složka řízení dávky)? Podle workers/<uzel>.json, který worker
    zapíše hned po startu, a kill -0 jeho pid na uzlu."""
    time.sleep(wait)
    try:
        code, out, _e = cl.run("cat %s 2>/dev/null" % _q("%s/workers/%s.json" % (bd, node)), timeout=20)
        w = json.loads(out or "{}")
        if not w.get("start") or not w.get("pid"):
            return False
        code, o, _e = cl.node_run(node, "kill -0 %d 2>/dev/null && echo ANO || echo NE" % int(w["pid"]), timeout=20)
        return "ANO" in o
    except Exception:  # noqa: BLE001
        return False


def diverged_item(s):
    """Hotový návrh, jehož výpočet divergoval (summary.json na clusteru: průtok NaN nebo "diverged": true)."""
    try:
        return int(s.get("bad") or 0) > 0
    except (TypeError, ValueError):
        return False


def retry_items(status):
    """Návrhy dávky, které je třeba spočítat znovu: skončily chybou nebo zastavením, výpočet divergoval (hotové,
    ale výsledek není číslo), nebo je zabral uzel, na kterém už worker neběží (uzel spadl, restart) a nejsou hotové."""
    alive = status.get("alive") or {}
    out = []
    for slug_, s in (status.get("items") or {}).items():
        st = s.get("state") if isinstance(s.get("state"), dict) else {}
        stage = st.get("stage")
        node = s.get("claimed") or st.get("node")
        if stage in ("failed", "stopped") or (stage == "done" and diverged_item(s)):
            out.append(slug_)
        elif node and stage != "done" and alive.get(node) is False:
            out.append(slug_)
    return out


def _refresh_transient(line):
    """Řádek TRANSIENT = {...} starší dávky: nastavení dávky (TRANSIENT_BATCH_KEYS) zůstane, numerika dopočtu
    (iterace na krok, relaxace, okno, rozpočet, opakování po divergenci) z aktuální verze."""
    import ast
    try:
        old = ast.literal_eval(line.split("=", 1)[1].strip())
    except (ValueError, SyntaxError, IndexError):
        return line
    if not isinstance(old, dict):
        return line
    new = dict(TRANSIENT, **{k: old[k] for k in TRANSIENT_BATCH_KEYS if k in old})
    return _params({"TRANSIENT": new})


def regenerate_script(text, name, template=None):
    """Skript návrhu (mesh.py / solve.py) z aktuální šablony se zachovanými parametry návrhu (řádky NAME = ... za
    úvodní hlavičkou; u solve.py numerika nestacionárního dopočtu z aktuální verze). template: jméno šablony v
    remote/, když se liší od jména skriptu (dávky aut). Vrací nový text, nebo None, když parametry nejde najít."""
    lines = text.splitlines(keepends=True)
    i = next((k for k, ln in enumerate(lines) if re.match(r"[A-Z][A-Z0-9_]* = ", ln)), None)
    if i is None:
        return None
    j = i
    while j < len(lines) and re.match(r"[A-Z][A-Z0-9_]* = ", lines[j]):
        j += 1
    block = lines[i:j]
    if name == "solve.py" and not any(ln.startswith("TEST = ") for ln in block):   # test si nechá svou numeriku
        block = [_refresh_transient(ln) if ln.startswith("TRANSIENT = ") else ln for ln in block]
    params = "".join(block)
    tpl = template_text(template or name)
    if "#@@PARAMS@@\n" not in tpl:
        return None
    return tpl.replace("#@@PARAMS@@\n", params if params.endswith("\n") else params + "\n", 1)


def refresh_item_scripts(cl, batch, slug_, root=None):
    """Návrh, který se počítá znovu (chyba, zastavení): mesh.py, solve.py a run_item.sh z aktuální verze aplikace
    (opravy skriptů platí i pro starší dávku), parametry návrhu zůstanou. Zapíše lokálně a nahraje na cluster.
    Vrací seznam obnovených souborů."""
    from pathlib import Path
    it = next((i for i in batch["items"] if i["slug"] == slug_), None)
    if it is None:
        return []
    local = item_dir(batch, slug_, root)
    done = {}
    templates = SCRIPT_TEMPLATES.get(batch.get("kind"), {})
    for name in ("mesh.py", "solve.py"):
        p = os.path.join(local, name)
        if not os.path.isfile(p):
            continue
        with open(p, encoding="utf-8") as fh:
            new = regenerate_script(fh.read(), name, templates.get(name))
        if new is None:
            continue
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(new)
        done[name] = Path(p)
    if os.path.isdir(local):
        shutil.copyfile(os.path.join(REMOTE_DIR, "run_item.sh"), os.path.join(local, "run_item.sh"))
        done["run_item.sh"] = Path(os.path.join(local, "run_item.sh"))
    if done:
        cl.upload(done, it["remote_dir"])
    return sorted(done)


def resume_batch(cl, batch, nodes, np_per_node=12, retry=(), root=None, groups=(), env=None):
    """Spustí existující dávku na dalších uzlech: chybí-li na clusteru (nahrání se dřív nepovedlo), nahraje ji,
    smaže STOP, uvolní návrhy `retry` (spočítají se znovu, hotová síť se použije) a spustí workery. Každý návrh si
    worker bere atomickým mkdir, takže rozběhnuté návrhy se nezdvojí. Skripty dávky (worker.sh) se znovu
    nenahrávají, když už na clusteru jsou – bash čte běžící skript průběžně a přepsání by rozbilo běžící výpočet;
    návrhy `retry` neběží, a tak dostanou mesh.py, solve.py a run_item.sh z aktuální verze aplikace."""
    have = {n for n, _s, _m in cl.listdir(batch["remote_dir"])}
    if not {"items.txt", "worker.sh"} <= have:
        upload_batch(cl, batch, root=root)
    for s in retry:                         # znovu počítané návrhy dostanou opravené skripty (neběží, přepis je bezpečný)
        refresh_item_scripts(cl, batch, s, root)
    bd = cl.abspath(batch["remote_dir"])
    cmd = "cd %s && rm -f STOP" % _q(bd) + "".join(" && rm -rf %s" % _q("claims/" + s) for s in retry
                                                    if re.fullmatch(r"[A-Za-z0-9_.-]+", s))
    code, _o, err = cl.run("bash -c %s" % _q(cmd), timeout=60)
    if code not in (0, None):
        raise RuntimeError("dávku nejde připravit ke spuštění: %s" % (err or "").strip()[:200])
    before = list(batch.get("nodes") or [])
    started, errors = start_batch(cl, batch, nodes, np_per_node, env, groups)
    batch["nodes"] = before + [n for n in started if n not in before]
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
  # dalsi rychlosti auta bezi zaroven ve slozkach cast_*: faze obou, iterace ta mensi (run_item.sh)
  it=''; ph=''
  for d in $(ls -d "$dir"/cast_[0-9] 2>/dev/null || echo "$dir"); do
    if [ "$d" != "$dir" ]; then
      ph=${ph:-cast}
      grep -q '^>> HOTOVO' "$d/log.solve" 2>/dev/null && continue
    fi
    i=$(grep -oE '^>>   iterace [0-9]+' "$d/log.solve" 2>/dev/null | tail -1 | grep -oE '[0-9]+$')
    p=$(grep -E '^>> FAZE' "$dir/log.mesh" "$d/log.solve" 2>/dev/null | tail -1 | sed 's/.*FAZE: //')
    ph="$ph$(echo "${ph:+ }$p" | tr -cd '[:alnum:] ._:/()+=,-' | head -c 120)"
    if [ -z "$it" ] || [ "${i:-0}" -lt "$it" ]; then it=$i; fi
  done
  bad=$(grep -cE '"diverged": true|"mdot_avg": (NaN|-?Infinity|-?[0-9.]+e\+[0-9]{2,})|"q_hot": (NaN|-?Infinity)' "$dir/results/summary.json" 2>/dev/null)
  [ $first = 1 ] || echo ','
  first=0
  printf '"%%s":{"state":%%s,"claimed":"%%s","iter":"%%s","phase":"%%s","bad":"%%s"}' "$item" "$st" "$node" "$it" "$ph" "$bad"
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


ITEM_LOGS = ("log.mesh", "log.solve", "mesh_info.json", "run.log", "state.json", "env.txt", "pamet.log",
             "log.mesh.pokus1", "log.mesh.pokus2", "log.spojeni1", "log.spojeni2", "log.spojeni3")

_RES_HEAD = re.compile(r"^\s*iter\s+continuity\s")
_RES_ROW = re.compile(r"^\s*\d+\s+((?:[-+]?\d\.\d+e[-+]\d+\s+)+)\d+:\d\d:\d\d\s+\d+\s*$")
RES_SHORT = {"continuity": "kontinuita", "x-velocity": "rychlost x", "y-velocity": "rychlost y",
             "z-velocity": "rychlost z", "energy": "energie", "k": "k", "omega": "ω"}


def step_residuals(text):
    """Pokles reziduí uvnitř časových kroků z výpisu iterací Fluentu (log.solve). V journalu solve.py rezidua
    přečíst nejdou (session.monitors nemá žádné sady – ověřeno testovací dávkou 20. 12. 2026), výpis ano.
    Pokles v kroku = největší reziduum v kroku / reziduum na konci kroku (první řádek kroku je konec předchozího).
    Vrací [{"case", "robust", "steps", "inner", "drop": {veličina: medián}, "worst": {veličina: nejmenší pokles}}]
    pro každý dopočet zvlášť (běžný i opatrný, každá rychlost)."""
    import statistics
    runs, cur, names, block, case = [], None, None, None, None
    for ln in text.splitlines():
        if ln.startswith(">> FAZE: Pripad "):
            case = ln.split()[3]
        elif ln.startswith(">> Nestacionarni dopocet"):
            cur = {"case": case, "robust": "(opatrne)" in ln, "blocks": []}
            runs.append(cur)
        elif ln.startswith(">> FAZE:") or ln.startswith(">> HOTOVO"):
            cur = None
        if cur is None:
            continue
        if ln.startswith("Updating solution at time levels"):
            block = []
        elif _RES_HEAD.match(ln):
            names = ln.split()[1:-1]                  # bez "iter" a "time/iter"
        elif block is not None and names:
            m = _RES_ROW.match(ln)
            if m:
                vals = [float(x) for x in m.group(1).split()]
                if len(vals) == len(names):
                    block.append(vals)
            elif ln.startswith("Flow time ="):
                if len(block) >= 3:
                    cur["blocks"].append(block)
                block = None
    out = []
    for r in runs:
        bs = r.pop("blocks")
        if not bs:
            continue
        drop, worst = {}, {}
        for j, n in enumerate(names or []):
            ds = [max(b[i][j] for i in range(1, len(b))) / b[-1][j] for b in bs if b[-1][j] > 0]
            if ds:
                drop[n], worst[n] = statistics.median(ds), min(ds)
        out.append(dict(r, steps=len(bs), inner=int(statistics.median(len(b) - 1 for b in bs)), drop=drop,
                        worst=worst))
    return out


def residual_text(run):
    """Krátký popis poklesu reziduí v kroku (do nápovědy a vyhodnocení testu)."""
    d = run.get("drop") or {}
    vel = [d[k] for k in ("x-velocity", "y-velocity", "z-velocity") if k in d]
    parts = []
    if "continuity" in d:
        parts.append("kontinuita %.1f× (nejhůř %.1f×)" % (d["continuity"], run["worst"]["continuity"]))
    if vel:
        parts.append("rychlosti %.1f×" % (sum(vel) / len(vel)))
    if "energy" in d:
        parts.append("energie %.1f×" % d["energy"])
    if "k" in d and "omega" in d:
        parts.append("k / ω %.1f× / %.1f×" % (d["k"], d["omega"]))
    return ", ".join(parts)


def up_to_date(path, size, mtime):
    """Soubor z clusteru už je stažený: má stejnou velikost a od stažení se tam nezměnil (nový výpočet na stejné síti
    dává soubory stejné velikosti)."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return st.st_size == size and st.st_mtime >= (mtime or 0)


def results_plan(cl, batch, slug_, with_volume="none", root=None):
    """Soubory results/ jednoho návrhu, které je třeba stáhnout: [(vzdálená cesta, lokální cesta, velikost)].
    with_volume: "none" | "mid" (jen prostřední rychlost) | "all". Soubory .cas.h5/.dat.h5 zůstávají na clusteru,
    už stažené nezměněné soubory se přeskočí. Stav a logy (ITEM_LOGS) se berou přímo ze složky návrhu: v results/ je
    jen jejich kopie, a když se návrh počítá znovu, tak z minulého pokusu. FileNotFoundError, když na clusteru není
    nic."""
    root = root or LOCAL_ROOT
    it = next(i for i in batch["items"] if i["slug"] == slug_)
    rd = it["remote_dir"] + "/results"
    local = os.path.join(item_dir(batch, slug_, root), "results")
    logs = [f for f in cl.listdir(it["remote_dir"]) if f[0] in ITEM_LOGS]
    have = {n for n, _s, _m in logs}
    files = [f for f in cl.listdir(rd) if f[0] not in have]
    if not files and not logs:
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
    for name, size, mtime in files:
        if name.endswith(".cas.h5") or name.endswith(".dat.h5"):
            continue
        if name.startswith("volume_") and name not in keep_vol:
            continue
        dst = os.path.join(local, name)
        if up_to_date(dst, size, mtime):
            continue
        plan.append((rd + "/" + name, dst, int(size)))
    for name, size, mtime in logs:
        dst = os.path.join(local, name)
        if up_to_date(dst, size, mtime):
            continue
        plan.append((it["remote_dir"] + "/" + name, dst, int(size)))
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
