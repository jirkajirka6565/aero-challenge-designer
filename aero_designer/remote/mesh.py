# =====================================================================
#  mesh.py  -  sit chladici soustavy (Fluent Meshing 2025, Fault-tolerant workflow)
#  Vygenerovano programem Aero Challenge Designer
#
#  Spousti se z run_item.sh:  fluent 3d -meshing -g -tN -i mesh.py
#  Vnitrni proudeni: kanaly + heatbox, vstupy/vystupy jsou zaslepky (pressure-inlet/outlet),
#  bod tekutiny = misto v dutine heatboxu mimo hotend a drate. Vystup: mesh.msh.h5 + mesh_info.json.
#  Hotend (zona 'hotend') ma jemnejsi povrch a mezni vrstvu y+ ~ 1 (prestup tepla); drate a sroub
#  (hb_wires, hb_bolt) jsou adiabaticke prekazky bez mezni vrstvy (bl=False) - mene bunek, zadne srazky prizmat.
#  Kazdy krok vypisuje ">> ...". Pri chybe skript skonci ">> CHYBA".
# =====================================================================
#@@PARAMS@@
# --- BLOK zaklad (vklada se i do car_mesh.py)
import json
import os
import time

T0 = time.time()
INFO = {"case": CASE, "warnings": []}
# absolutni cesta: v davce z 19. 12. 2026 chybel mesh_info.json u vsech siti, kde se objemova sit opakovala
# (Revert ulohy) - Fluent pri tom nejspis meni pracovni slozku a relativni soubor skoncil jinde
WORK_DIR = os.getcwd()
INFO_FILE = os.path.join(WORK_DIR, "mesh_info.json")
# Fluent prevadi jmena objektu na mala pismena
for _p in PARTS:
    _p["name"] = _p["name"].lower()


def log(msg):
    print(">> " + str(msg), flush=True)


def warn(msg):
    INFO["warnings"].append(str(msg))
    log("POZOR: " + str(msg))


def save_info():
    INFO["seconds"] = round(time.time() - T0, 1)
    with open(INFO_FILE, "w") as fh:
        json.dump(INFO, fh, indent=1)


def stop(msg):
    log("CHYBA: " + str(msg))
    INFO["error"] = str(msg)
    save_info()
    raise SystemExit(">> CHYBA: " + str(msg))


def T(name):
    return workflow.TaskObject[name]


def task_names():
    try:
        return list(workflow.TaskObject.get_object_names())
    except Exception:
        try:
            return list(workflow.TaskObject.child_names)
        except Exception:
            return []


def task_exists(name):
    try:
        T(name).Arguments()
        return True
    except Exception:
        return False


def set_args(name, args):
    try:
        T(name).Arguments.set_state(args)
        return True
    except Exception as e:
        warn("argumenty '%s' nesedi (%s)" % (name, e))
        return False


def run(name, args=None, required=True):
    if not task_exists(name):
        if required:
            stop("uloha '%s' ve workflow neexistuje (ulohy: %s)" % (name, task_names()))
        log("uloha '%s' neni ve workflow - preskakuji" % name)
        return True
    if args:
        set_args(name, args)
    log("FAZE: " + name)
    t = time.time()
    try:
        ok = T(name).Execute()
    except Exception as e:
        ok = False
        log("  vyjimka: %s" % e)
    if ok is False:
        if required:
            stop("uloha '%s' selhala - viz vypis vyse" % name)
        log("  -> SELHALO")
        return False
    log("  -> OK (%.0f s)" % (time.time() - t))
    return True


def new_child(parent, candidates, parent_args=None):
    if parent_args:
        set_args(parent, parent_args)
    before = set(task_names())
    try:
        T(parent).AddChildToTask()
        T(parent).InsertCompoundChildTask()
    except Exception as e:
        stop("nelze pridat child k '%s': %s" % (parent, e))
    for c in candidates:
        if task_exists(c):
            return c
    new = [n for n in task_names() if n not in before]
    if new:
        return new[0]
    stop("nenalezena child uloha pro '%s' (zkousel %s, ulohy %s)" % (parent, candidates, task_names()))


def command_info(task_name):
    """Argumenty prikazu ulohy + povolene hodnoty (verze Fluentu se lisi)."""
    try:
        inst = getattr(meshing, T(task_name).CommandName()).create_instance()
        try:
            inst.set_state(T(task_name).Arguments.get_state())
        except Exception:
            pass
        state = inst.get_state() or {}
        allowed = {}
        for k in state:
            try:
                vals = getattr(inst, k).get_attr("allowedValues")
                if vals:
                    allowed[k] = list(vals)
            except Exception:
                pass
        return state, allowed
    except Exception as e:
        warn("nelze zjistit argumenty '%s' (%s)" % (task_name, e))
        return {}, {}


def zones_like(prefix):
    """Zony hranic odvozene od objektu (po wrappingu napr. 'wall_K1', 'wall_K1.1', 'wall_K1:2')."""
    try:
        names = list(meshing.meshing_queries.GetFaceZoneLabelsOfObjects(ObjectList=[prefix]))
        if names:
            return names
    except Exception:
        pass
    out = []
    for z in ALL_ZONES[0]:
        if z == prefix or z.startswith(prefix + ".") or z.startswith(prefix + ":") or z.startswith(prefix + "-"):
            out.append(z)
    return out


ALL_ZONES = [[]]


def api_names(obj, filt=("quer", "util", "zone", "label")):
    try:
        return [a for a in dir(obj) if not a.startswith("_") and any(f in a.lower() for f in filt)]
    except Exception:
        return []


def refresh_zones():
    """Jmena vsech plosnych zon (verze Fluentu se lisi -> nekolik cest, prvni funkcni se pouzije)."""
    tries = [
        ("meshing_utilities.get_face_zones(filter)", lambda: meshing.meshing_utilities.convert_zone_ids_to_name_strings(
            zone_id_list=list(meshing.meshing_utilities.get_face_zones(filter="*")))),
        ("meshing_utilities.get_face_zones(prism)", lambda: meshing.meshing_utilities.convert_zone_ids_to_name_strings(
            zone_id_list=list(meshing.meshing_utilities.get_face_zones(prism_control_name="*")))),
        ("scheme get-face-zones-of-filter", lambda: meshing.scheme_eval.scheme_eval(
            '(map (lambda (z) (symbol->string (thread-name z))) (get-face-zones-of-filter (quote *)))')),
        ("scheme tgapi", lambda: meshing.scheme_eval.scheme_eval(
            "(tgapi-util-convert-zone-ids-to-name-strings (get-face-zones-of-filter '*))")),
    ]
    for label, fn in tries:
        try:
            res = fn()
            names = [str(x) for x in (res or [])]
            if names:
                ALL_ZONES[0] = names
                log("Zony nacteny pres %s" % label)
                return names
        except Exception as e:
            log("  zony pres %s: %s" % (label, str(e)[:150]))
    return ALL_ZONES[0]
# --- KONEC BLOKU zaklad


# ======================= 0) START ====================================
stl = os.path.abspath(STL_FILE)
out = os.path.abspath(MESH_FILE)
if not os.path.isfile(stl):
    stop("chybi geometrie " + stl)
log("Pripad %s | %s | dily: %s" % (CASE, os.path.basename(stl), ", ".join(p["name"] for p in PARTS)))
log("Velikosti: min %g max %g mm, rust %g, uhel %g, bunek v mezere %d; mezni vrstva %d x %g mm (rust %g)"
    % (SIZE["min"], SIZE["max"], SIZE["growth"], SIZE["angle"], SIZE["gap"], BL["layers"], BL["first"], BL["rate"]))
try:
    meshing.GlobalSettings.LengthUnit.set_state("mm")
except Exception as e:
    warn("jednotky se nepodarilo nastavit (%s)" % e)

workflow.InitializeWorkflow(WorkflowType="Fault-tolerant Meshing")
log("Ulohy workflow: %s" % task_names())

# ======================= 1) IMPORT ===================================
# multi-solid STL: kazdy blok 'solid' = samostatny dil se svou zonou
meshing.PartManagement.InputFileChanged(FilePath=stl, IgnoreSolidNames=False, PartPerBody=True)
meshing.PMFileManagement.FileManager.LoadFiles()
try:
    meshing.PartManagement.ObjectSetting["DefaultObjectSetting"].OneZonePer.set_state("body")
except Exception as e:
    warn("OneZonePer (%s)" % e)
run("Import CAD and Part Management", {
    "Context": 0,
    "CreateObjectPer": "One per part",
    "FMDFileName": stl,
    "FileLoaded": "yes",
    "ObjectSetting": "DefaultObjectSetting",
})

# ======================= 2) POPIS PROUDENI ===========================
# vnitrni proudeni, zaslepky jsou soucasti geometrie -> bez enclosure a bez cappingu
DESCRIBE = {
    "FlowType": "Internal flow through the object",
    "AddEnclosure": "No",
    "CloseCaps": "No",
    "DescribeGeometryAndFlowOptions": {"AdvancedOptions": True, "ExtractEdgeFeatures": "No"},
}
set_args("Describe Geometry and Flow", DESCRIBE)
try:
    st = T("Describe Geometry and Flow").Arguments()
    log("Popis proudeni: %s" % {k: st.get(k) for k in DESCRIBE})
except Exception:
    pass
try:
    T("Describe Geometry and Flow").UpdateChildTasks(SetupTypeChanged=False)
except Exception as e:
    warn("UpdateChildTasks (%s)" % e)
run("Describe Geometry and Flow")
log("Ulohy workflow: %s" % task_names())

# ======================= 3) BOD TEKUTINY =============================
mp = MATERIAL_POINT
region_args = {
    "MaterialPointsName": "fluid",
    "MptMethodType": "Numerical Inputs",
    "NewRegionType": "fluid",
    "X": mp[0], "Y": mp[1], "Z": mp[2],
}
child = new_child("Identify Regions", ["fluid", "fluid-region-1"], parent_args=region_args)
set_args(child, region_args)
log("FAZE: Bod tekutiny (%.2f, %.2f, %.2f) mm" % tuple(mp))
try:
    ok = T(child).Execute()
except Exception as e:
    stop("bod tekutiny selhal: %s" % e)
if ok is False:
    stop("bod tekutiny selhal")

run("Define Leakage Threshold", {"AddChild": "no"}, required=False)
run("Update Region Settings", required=False)
# objemova vypln poly-hexcore (mene bunek, lepsi kvalita nez hexcore s tetra prechodem)
try:
    reg = T("Update Region Settings").Arguments()
    names_r = list(reg.get("AllRegionNameList") or [])
    fills = list(reg.get("AllRegionVolumeFillList") or [])
    if names_r and len(fills) == len(names_r):
        fills = [VOLUME_FILL if f not in ("none", None) else f for f in fills]
        run("Update Region Settings", {"AllRegionNameList": names_r, "AllRegionVolumeFillList": fills}, required=False)
except Exception as e:
    warn("vypln %s se nenastavila (%s)" % (VOLUME_FILL, e))
try:
    reg = T("Update Region Settings").Arguments()
    log("Oblasti: %s | vypln %s" % (list(reg.get("AllRegionNameList") or []),
                                     list(reg.get("AllRegionVolumeFillList") or [])))
    INFO["regions"] = list(reg.get("AllRegionNameList") or [])
except Exception:
    pass

# ======================= 4) VELIKOSTI SITE ===========================
run("Choose Mesh Control Options")
sz_file = os.path.abspath(CASE + "_sizing.szcontrol")
lines = [";; Scoped Sizing", ";; Name Type Parameters Scope", "("]
for p in PARTS:
    s = dict(SIZE)
    s.update(p.get("size") or {})
    lines.append('("%s-curv" "curvature" %g %g %g %g %d 12 "Object Faces and Edges" "%s" #t #t)'
                 % (p["name"], s["min"], s["max"], s["growth"], s["angle"], s["gap"], p["name"]))
    lines.append('("%s-prox" "proximity" %g %g %g %g %d 12 "Object Edges" "%s" #t #t)'
                 % (p["name"], s["min"], s["max"], s["growth"], s["angle"], s["gap"], p["name"]))
# globalni minimum = nejmensi mistni (jinak by globalni min. velikost oriznula jemnejsi sit hotendu)
G_MIN = min([SIZE["min"]] + [p["size"]["min"] for p in PARTS if p.get("size")])
lines += [")", ";; Global Parameters", ";; Min Max Growth Ref",
          "(%g %g %g 2)" % (G_MIN, SIZE["max"], SIZE["growth"])]
with open(sz_file, "w") as fh:
    fh.write("\n".join(lines) + "\n")
sz = meshing.tui.scoped_sizing
try:
    sz.delete_all()
except Exception as e:
    warn("delete_all: %s" % e)
try:
    sz.read(sz_file)
except Exception as e:
    stop("scoped sizing se nenacetl: %s" % e)
chk = os.path.abspath(CASE + "_sizing_check.szcontrol")
sz.write(chk)
if ("%s-curv" % PARTS[0]["name"]) not in open(chk).read():
    stop("vlastni velikosti se nenacetly - viz " + chk)
log("Velikosti nacteny (%d dilu)" % len(PARTS))
for p in PARTS:
    if p.get("size"):
        log("  vlastni velikost %s: %s" % (p["name"], p["size"]))

# ======================= 5) POVRCHOVA SIT ============================
run("Generate the Surface Mesh")

# ======================= 6) TYPY HRANIC ==============================
# typy hranic podle stitku (label = jmeno objektu) v uloze Update Boundaries; mezni vrstva pak roste jen na stenach
NON_WALL = [p for p in PARTS if p["type"] != "wall"]
ub_state, ub_allowed = command_info("Update Boundaries")
log("Update Boundaries - argumenty: %s" % ub_state)
ub = {}
if "BoundaryLabelList" in ub_state:
    ub["BoundaryLabelList"] = [p["name"] for p in NON_WALL]
    ub["BoundaryLabelTypeList"] = [p["type"] for p in NON_WALL]
    if "OldBoundaryLabelList" in ub_state:
        ub["OldBoundaryLabelList"] = [p["name"] for p in NON_WALL]
    if "OldBoundaryLabelTypeList" in ub_state:
        ub["OldBoundaryLabelTypeList"] = ["wall" for p in NON_WALL]
if "SelectionType" in ub_state:
    ub["SelectionType"] = "label" if "label" in ub_allowed.get("SelectionType", ["label"]) else ub_state["SelectionType"]
run("Update Boundaries", ub or None, required=False)
try:
    log("Update Boundaries - po: %s" % T("Update Boundaries").Arguments())
except Exception:
    pass
refresh_zones()
log("Zony po povrchove siti: %s" % ALL_ZONES[0])
ZONES = {}
for p in PARTS:
    zs = zones_like(p["name"])
    ZONES[p["name"]] = zs
    if p["type"] != "wall":
        cand = zs or [p["name"], p["name"] + ".1"]
        for zl in ([cand] if zs else [[c] for c in cand]):
            try:
                meshing.tui.boundary.manage.type(zl, p["type"])
                log("Typ hranice (TUI): %s -> %s" % (zl, p["type"]))
                break
            except Exception as e:
                log("  TUI typ %s: %s" % (zl, str(e)[:120]))
INFO["zones"] = ZONES
try:
    meshing.tui.boundary.manage.list()
except Exception:
    pass

# ======================= 7) MEZNI VRSTVA =============================
# Omezeni mezni vrstvy jen na nektere steny (bez dratu) je VYPNUTE: v davce z 15. 12. 2026 Fluent prijal
# GrowOn "selected-zones" bez chyby, ale pak nevytvoril prizmata nikde (0 klinovych bunek, y+ hotendu 6-21).
# Vrstva tedy roste na vsech stenach vcetne dratu (vic bunek, pri srazce prizmat pomuze opakovani stair-step).
SCOPE_BL = False
BL_PARTS = [p for p in PARTS if p["type"] == "wall" and p.get("bl", True)]
NO_BL = [p["name"] for p in PARTS if p["type"] == "wall" and not p.get("bl", True)]
bl_walls = [z for p in BL_PARTS for z in ZONES.get(p["name"], [])]
bl_labels = [p["name"] for p in BL_PARTS]


def arg_names(task):
    """Jmena argumentu prikazu ulohy (verze Fluentu se lisi; prazdne, kdyz nejdou zjistit)."""
    try:
        inst = getattr(meshing, T(task).CommandName()).create_instance()
        return sorted(n for n in dir(inst) if n[:1].isupper())
    except Exception:
        return []


def task_ok(task, args, label):
    """Nastavi argumenty ulohy a spusti ji. True = probehla (uloha je platna)."""
    if not set_args(task, args):
        return False
    try:
        ok = T(task).Execute()
    except Exception as e:
        log("  %s: %s" % (label, str(e).strip().replace("\n", " ")[:200]))
        return False
    return ok is not False


def scope_bl(task, keep, drop):
    """Omezi mezni vrstvu bez zon 'drop' (prekazky bez mezni vrstvy). Ve FTM ma uloha seznam sten (BLZoneList) az
    po prvnim Execute - predtim v argumentech neni a vrstva roste na vsech stenach. Zkusi GrowOn na vybrane zony
    (nebo stitky) s ruznymi jmeny seznamu (verze Fluentu se lisi); kdyz Fluent zadnou variantu neprijme, VRATI
    puvodni platne nastaveni (vrstva pak roste i na prekazkach) - uloha nesmi zustat neplatna, jinak objemova sit
    odmitne bezet. Vraci seznam zon, na kterych vrstva roste."""
    try:
        a0 = dict(T(task).Arguments.get_state() or {})
    except Exception as e:
        warn("mezni vrstva - argumenty po spusteni (%s)" % e)
        return None
    have = list(a0.get("BLZoneList") or [])
    log("Mezni vrstva - zony po prvnim spusteni: %s" % have)
    want = [z for z in have if z not in drop]        # jen vyradit prekazky - nic jineho neubrat
    if not have or not want:
        warn("mezni vrstva - seznam zon nelze omezit (%s) - poroste na vsech stenach" % have)
        return have
    if len(want) == len(have):
        return have
    names = arg_names(task)
    grow0 = (a0.get("FaceScope") or {}).get("GrowOn") or "only-walls"
    try:
        inst = getattr(meshing, T(task).CommandName()).create_instance()
        grows = list(inst.FaceScope.GrowOn.get_attr("allowedValues") or [])
    except Exception:
        grows = []
    log("Mezni vrstva - argumenty prikazu: %s | GrowOn: %s (ted %s)" % (names, grows, grow0))
    INFO["bl_args"] = names
    labels = [n for n in bl_labels if any(z == n or z.startswith(n + ".") for z in want)] or bl_labels
    variants = [("selected-zones", ("ZoneSelectionList", "CompleteZoneSelectionList", "BLZoneList",
                                    "CompleteBLZoneList"), want),
                ("selected-labels", ("LabelSelectionList", "CompleteLabelSelectionList", "BLLabelList",
                                     "BlLabelList", "CompleteBLLabelList", "CompleteBlLabelList"), labels)]
    for grow, keys, items in variants:
        if grows and grow not in grows:
            continue
        known = [k for k in keys if k in names]
        for use in ([known] if known else []) + ([list(keys)] if known != list(keys) else []):
            a = dict(a0)
            for k in use:
                a[k] = list(items)
            fs = dict(a0.get("FaceScope") or {})
            fs["GrowOn"] = grow
            a["FaceScope"] = fs
            if not task_ok(task, a, "mezni vrstva %s (%s)" % (grow, ", ".join(use))):
                continue
            try:
                got = list((T(task).Arguments.get_state() or {}).get("BLZoneList") or [])
            except Exception:
                got = []
            bad = [z for z in got if z in drop]
            log("Mezni vrstva (%s) na zonach: %s" % (grow, got))
            if got and not bad:
                INFO["bl_scope"] = grow
                return got
    # zadna varianta neprosla - zpet puvodni nastaveni, aby byla uloha platna
    a = dict(a0)
    a["FaceScope"] = dict(a0.get("FaceScope") or {}, GrowOn=grow0)
    if not task_ok(task, a, "mezni vrstva - navrat puvodniho nastaveni"):
        warn("mezni vrstva - puvodni nastaveni nejde obnovit")
    warn("mezni vrstva zustala i na prekazkach %s - vic bunek, jinak bez vlivu na vysledek" % drop)
    try:
        return list((T(task).Arguments.get_state() or {}).get("BLZoneList") or [])
    except Exception:
        return have


log("Mezni vrstva na: %s | bez mezni vrstvy: %s" % (bl_labels, [p["name"] for p in PARTS
                                                              if p["type"] == "wall" and not p.get("bl", True)]))
if BL["layers"] > 0:
    bl_args = {"NumberOfLayers": BL["layers"], "Rate": BL["rate"], "BLControlName": "walls"}
    child = new_child("Add Boundary Layers", ["walls", "uniform_1", "aspect-ratio_1", "smooth-transition_1",
                                              "last-ratio_1"], parent_args=bl_args)
    state, allowed = command_info(child)
    log("Mezni vrstva - argumenty: %s" % state)
    log("Mezni vrstva - povolene hodnoty: %s" % allowed)
    args = dict(bl_args)
    meth = allowed.get("OffsetMethodType", [])
    if "uniform" in meth:
        args.update(OffsetMethodType="uniform", FirstHeight=BL["first"])
    else:
        warn("uniform mezni vrstva neni (povoleno %s) - ponechano vychozi" % meth)
    sel = allowed.get("SelectionType", [])
    if "label" in sel and ("LabelSelectionList" in state or "BLLabelList" in state):
        args["SelectionType"] = "label"
        for k in ("LabelSelectionList", "BLLabelList"):
            if k in state:
                args[k] = bl_labels
    elif bl_walls:
        for k in ("BLZoneList", "ZoneSelectionList"):
            if k in state:
                args[k] = bl_walls
        if "SelectionType" in state and "zone" in sel:
            args["SelectionType"] = "zone"
    for k in ("BLRegionList", "RegionSelectionList"):
        if k in state:
            args[k] = ["fluid"]
    set_args(child, args)
    log("Mezni vrstva: %s" % T(child).Arguments())
    log("FAZE: Mezni vrstva (nastaveni)")
    try:
        ok = T(child).Execute()
    except Exception as e:
        ok = False
        warn("mezni vrstva: %s" % e)
    if ok is False:
        warn("mezni vrstva se nenastavila - sit bude bez prizmat")
    elif NO_BL and SCOPE_BL:
        INFO["bl_zones"] = scope_bl(child, bl_walls, [z for n in NO_BL for z in ZONES.get(n, [])])

# ======================= 8) OBJEMOVA SIT =============================
vol = {}
try:
    st, al = command_info("Generate the Volume Mesh")
    log("Objemova sit - argumenty: %s" % st)
    if "VolumeFill" in st and VOLUME_FILL in al.get("VolumeFill", [VOLUME_FILL]):
        vol["VolumeFill"] = VOLUME_FILL
    if "VolumeFillControls" in st and isinstance(st["VolumeFillControls"], dict):
        c = dict(st["VolumeFillControls"])
        for k in c:
            if k.lower().startswith("cellsizing") or k.lower() == "maxsize" or "max" in k.lower() and "size" in k.lower():
                c[k] = SIZE["max"] if not isinstance(c[k], str) else c[k]
        vol["VolumeFillControls"] = c
except Exception as e:
    warn("objemova sit - argumenty (%s)" % e)
ok_vol = run("Generate the Volume Mesh", vol or None, required=False)
# Prizmata se obcas srazi u ostreho klinu (rozdeleni kanalu do Y pod malym uhlem, vlevani kanalu) a cepicka
# prizmat zustane derava ("No cell zones"). Zkusi se stupnovite prizmata (Stair Step), pak min vrstev.
RETRY_BL = [("stair-step", {"LocalPrismPreferences": {"Continuous": "Stair Step"}}),
            ("stair-step, polovina vrstev", {"LocalPrismPreferences": {"Continuous": "Stair Step"},
                                             "NumberOfLayers": max(2, BL["layers"] // 2)})]
if not ok_vol and BL["layers"] > 0 and task_exists(child):
    for label, upd in RETRY_BL:
        warn("objemova sit selhala - opakuji s mezni vrstvou: %s" % label)
        try:
            T("Generate the Volume Mesh").Revert()
        except Exception as e:
            log("  revert objemove site: %s" % e)
        try:
            a = dict(T(child).Arguments.get_state() or {})
        except Exception:
            a = {}
        for k, v in upd.items():
            if isinstance(v, dict):
                d = dict(a.get(k) or {})
                d.update(v)
                a[k] = d
            else:
                a[k] = v
        set_args(child, a)
        log("Mezni vrstva (opakovani): %s" % T(child).Arguments())
        try:
            T(child).Execute()
        except Exception as e:
            log("  mezni vrstva (opakovani): %s" % e)
        if run("Generate the Volume Mesh", vol or None, required=False):
            ok_vol = True
            INFO["bl_retry"] = label
            break
if not ok_vol:
    stop("uloha 'Generate the Volume Mesh' selhala - viz vypis vyse")

# ======================= 9) KONTROLA A ZAPIS =========================
try:
    meshing.tui.mesh.check_mesh()
except Exception:
    pass
try:
    st = meshing.meshing_queries.GetMeshCellCount() if hasattr(meshing, "meshing_queries") else None
    if st:
        INFO["cells"] = int(st)
except Exception:
    pass
try:
    meshing.tui.report.cell_quality_limits()
except Exception:
    pass
try:
    meshing.File.WriteMesh(FileName=out)
except Exception:
    meshing.tui.file.write_mesh(out)
if not os.path.isfile(out):
    stop("sit se nezapsala: " + out)
INFO["mesh_file"] = os.path.basename(out)
INFO["ok"] = True
if os.getcwd() != WORK_DIR:
    log("pracovni slozka se behem site zmenila na %s" % os.getcwd())
    os.chdir(WORK_DIR)
save_info()
log("HOTOVO: sit %s (%.0f s)" % (out, time.time() - T0))
