# =====================================================================
#  car_mesh.py  -  sit celeho auta v tunelu (Fluent Meshing 2025, Fault-tolerant workflow)
#  Vygenerovano programem Aero Challenge Designer
#
#  Spousti se z run_item.sh jako mesh.py:  fluent 3d -meshing -g -tN -i mesh.py
#  Vnejsi obtekani: tunel (vstup, vystup, podlaha, steny) je soucasti geometrie, auto je v nem jako plne teleso
#  s otevrenymi kanaly; bod tekutiny je v tunelu pred autem. Vystup: mesh.msh.h5 + mesh_info.json.
#  Mezni vrstva: vyska prvni bunky + posledni vrstva jako podil velikosti povrchove bunky (last-ratio), v mistech, kam
#  se vsechny vrstvy nevejdou, odstupnovana (Stair Step).
#  Boxy zjemneni (REFINE): okoli auta, uplav a sirsi okoli, s polovicni bunkou kola a jejich uplav, zad a prid.
#  Kazdy krok vypisuje ">> ...". Pri chybe skript skonci ">> CHYBA"; kdyz se nepovede objemova sit, skonci
#  ">> OPAKOVAT" a run_item.sh ho pusti znovu o stupen opatrneji (mesh_relax.txt):
#    0 = vypln VOLUME_FILL (poly-hexcore), bunky se vylepsuji uz od kvality QUALITY,
#    1 = totez s vychozi mezi kvality Fluentu (0.04),
#    2 = hexcore se ctyrsteny a min vrstvami,
#    3 = navic tensi mezni vrstva.
# =====================================================================
#@@PARAMS@@
#@@BLOK mesh.py:zaklad@@


def child_task(names):
    """Prvni existujici uloha ze seznamu."""
    for n in names:
        if task_exists(n):
            return n
    return None


def allowed_of(task, key):
    """Povolene hodnoty podargumentu slovniku key, napr. LocalPrismPreferences."""
    try:
        inst = getattr(meshing, T(task).CommandName()).create_instance()
        try:
            inst.set_state(T(task).Arguments.get_state())
        except Exception:
            pass
        sub = (inst.get_state() or {}).get(key)
        if not isinstance(sub, dict):
            return None, {}
        al = {}
        for k in sub:
            try:
                vals = getattr(getattr(inst, key), k).get_attr("allowedValues")
                if vals:
                    al[k] = list(vals)
            except Exception:
                pass
        return sub, al
    except Exception as e:
        log("  povolene hodnoty %s.%s: %s" % (task, key, str(e)[:150]))
        return None, {}


# ======================= 0) START ====================================
stl = os.path.abspath(STL_FILE)
out = os.path.abspath(MESH_FILE)
if not os.path.isfile(stl):
    stop("chybi geometrie " + stl)
CAR = [p["name"] for p in PARTS if not p["name"].startswith("tun_")]
# Mez ortogonalni kvality, pod kterou sitovac bunky po objemove siti vylepsuje. S vychozi 0.04 zbylo ve studii
# (25. 12. 2026) na jemne siti 552 bunek pod 0.1; vypocet na extra jemne zacal divergovat prave od takovych v kanalu K2.
QUALITY = 0.1
RELAX = 0                                        # stupen, viz zacatek souboru
try:
    if os.path.isfile("mesh_relax.txt"):
        RELAX = min(3, int(open("mesh_relax.txt").read().strip() or 0))
except Exception:
    RELAX = 0
FILL = VOLUME_FILL if RELAX < 2 else "hexcore"
INFO["stage"], INFO["fill_want"] = RELAX, FILL
log("Pripad %s | %s | dily: %s" % (CASE, os.path.basename(stl), ", ".join(p["name"] for p in PARTS)))
for p in PARTS:
    log("  %-16s %-16s min %g max %g mm, uhel %g" % (p["name"], p["type"], p["size"]["min"], p["size"]["max"],
                                                    p["size"]["angle"]))
log("Globalne %g az %g mm, rust %g; mezni vrstva od %g mm, posledni %g %% povrchove bunky; vypln %s, stupen %d"
    % (SIZE["min"], SIZE["max"], SIZE["growth"], BL["first"], BL["last"], FILL, RELAX))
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
# Vse jednim volanim: set_state prepise cely stav ulohy a AddEnclosure by se jinak vratilo na Yes.
DESCRIBE = {
    "FlowType": "External flow around object",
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

# ======================= 2b) ZJEMNENI OBJEMU =========================
# Boxy s nejvetsi velikosti bunky (body of influence): uloha "Create Local Refinement Regions", zaloha hexcore
# local regions pred objemovou siti. Kdyz nejde ani jedno, zbyde jen rust od povrchu - hlasi se jako chyba kvality.
REFINE_DONE = []


def refine_task(r):
    parent = "Create Local Refinement Regions"
    state, allowed = command_info(parent)
    if not REFINE_DONE:
        log("Zjemneni - argumenty: %s | povolene: %s" % (sorted(state.keys()), allowed))
    args = {"RefinementRegionsName": r["name"], "CreationMethod": "Box", "BOIMaxSize": r["size"]}
    if "SelectionType" in state:
        st_ = allowed.get("SelectionType", ["zone"])
        keys = {"zone": "ZoneSelectionList", "label": "LabelSelectionList", "object": "ObjectSelectionList"}
        avail = [t for t in ("object", "zone", "label") if t in st_ and keys[t] in state] or st_[:1]
        args["SelectionType"] = avail[0]
        if avail[0] in keys:
            args[keys[avail[0]]] = [n + ".1" for n in CAR] if avail[0] == "zone" else list(CAR)
    bbo = dict(state.get("BoundingBoxObject") or {})
    bbo["SizeRelativeLength"] = "Directly specify coordinates"
    for i, k in enumerate(("Xmin", "Ymin", "Zmin", "Xmax", "Ymax", "Zmax")):
        bbo[k] = r["box"][i]
    args["BoundingBoxObject"] = bbo
    args = {k: v for k, v in args.items() if not state or k in state}
    set_args(parent, args)
    before = set(task_names())
    try:
        T(parent).AddChildToTask()
        T(parent).InsertCompoundChildTask()
    except Exception as e:
        warn("zjemneni %s nejde pridat (%s)" % (r["name"], e))
        return False
    child_ = child_task([r["name"], r["name"] + "_1"]) or next((n for n in task_names() if n not in before), None)
    if not child_:
        warn("uloha zjemneni %s se nenasla" % r["name"])
        return False
    log("FAZE: Zjemneni %s (bunka %g mm, box %s)" % (r["name"], r["size"], [round(v, 1) for v in r["box"]]))
    try:
        ok_ = T(child_).Execute()
    except Exception as e:
        warn("zjemneni %s selhalo (%s)" % (r["name"], e))
        return False
    if ok_ is False:
        warn("zjemneni %s selhalo" % r["name"])
        return False
    log("  -> OK")
    return True


def refine_hexcore(r):
    """Zaloha: hexcore local region (urovne zjemneni od globalniho maxima)."""
    import math
    b = r["box"]
    level = max(1, int(round(math.log(SIZE["max"] / float(r["size"]), 2))))
    try:
        lr = meshing.tui.mesh.hexcore.local_regions
    except Exception as e:
        warn("hexcore local regions nejsou (%s)" % e)
        return False
    last = ""
    for v in ((r["name"], b[0], b[1], b[2], b[3], b[4], b[5], level),
              (r["name"], b[0], b[1], b[2], b[3], b[4], b[5], level, 0)):
        try:
            lr.define(*v)
            try:
                lr.activate([r["name"]])
            except Exception:
                pass
            log("Zjemneni %s pres hexcore local region: uroven %d (~%g mm)" % (r["name"], level,
                                                                              SIZE["max"] / 2.0 ** level))
            return True
        except Exception as e:
            last = str(e)[:200]
    warn("hexcore local region %s nejde (%s)" % (r["name"], last))
    return False


if REFINE:
    if task_exists("Create Local Refinement Regions"):
        for r in REFINE:
            if refine_task(r):
                REFINE_DONE.append(r["name"])
    else:
        warn("workflow nema ulohu Create Local Refinement Regions")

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

# ======================= 3b) VYPLN OBJEMU ============================
# Fluent zmeni vypln jen u oblasti v seznamech Region... (nove hodnoty) a OldRegion... (puvodni), tedy v radcich, ktere
# clovek v tabulce zmeni; samotnou tabulku AllRegion... prijme, ale neudela nic. Prvni Test simulaci (24. 12. 2026)
# proto mel misto poly-hexcore hexcore se ctyrsteny a o dve tretiny vic bunek.
URS = "Update Region Settings"
REG_KEYS = ("NameList", "MeshMethodList", "TypeList", "VolumeFillList", "LeakageSizeList", "OversetComponenList")
REG_MORE = ("LinkedConstructionSurfaceList", "SourceList", "FilterCategories")
VOL_KEYS = ("NameList", "VolumeFillList", "SizeList")


def region_table():
    """Tabulka oblasti {"NameList": [...], "VolumeFillList": [...], ...} a jestli je primo z dat Fluentu. Argumenty
    ulohy jsou jen zaloha: vraci i to, co Fluent prijal, ale nepouzil."""
    def read(get):
        out = {}
        for k in REG_KEYS + REG_MORE + ("SizeList",):
            try:
                out[k] = [str(v) for v in get("AllRegion" + k) or []]
            except Exception:
                pass
        n = len(out.get("NameList", ()))
        return {k: v for k, v in out.items() if n and len(v) == n}
    table = read(lambda k: getattr(meshing.GlobalSettings.FTMRegionData, k)())
    if "VolumeFillList" in table:
        return table, True
    try:
        state = T(URS).Arguments() or {}
    except Exception:
        state = {}
    return read(state.get), False


def fluid_rows(table):
    return [i for i, f in enumerate(table.get("VolumeFillList", ())) if f not in ("none", "")]


def region_change(table, fill, keys, more=()):
    """Argumenty ulohy, ktere zmeni vypln tekutych oblasti: cela tabulka uz po zmene a zmenene radky zvlast."""
    rows, args = fluid_rows(table), {"AllRegion" + k: table[k] for k in keys + more if k in table}
    args["AllRegionVolumeFillList"] = [fill if i in rows else f for i, f in enumerate(table["VolumeFillList"])]
    default = {"MeshMethodList": "wrap", "TypeList": "fluid", "OversetComponenList": "no"}
    for k in keys:
        use = k in table and k != "LeakageSizeList"
        old = [table[k][i] if use else default.get(k, "") for i in rows]
        args["OldRegion" + k] = old
        args["Region" + k] = [fill] * len(rows) if k == "VolumeFillList" else list(old)
    return args


def set_fill(fill):
    """Nastavi vypln tekutych oblasti a precte ji zpatky. Vraci vypln podle dat Fluentu, None = nejde overit."""
    table, sure = region_table()
    if not fluid_rows(table):                    # tabulku naplni az prvni spusteni ulohy
        run(URS, required=False)
        table, sure = region_table()
        if sure and {table["VolumeFillList"][i] for i in fluid_rows(table)} == {fill}:
            return fill
    if not fluid_rows(table):
        warn("tabulka oblasti nejde precist - vypln %s se nenastavila" % fill)
        return None
    log("Oblasti: %s" % table)
    full = dict(region_change(table, fill, REG_KEYS, REG_MORE), FilterCategory="Identified Regions")
    got = set()
    # treti pokus jen s nejnutnejsimi argumenty, kdyby nektery z ostatnich v teto verzi Fluentu nebyl
    for n, args in enumerate((full, full, region_change(table, fill, VOL_KEYS[:2]))):
        if n or not sure:                        # hotovou ulohu nemusi Fluent s novymi argumenty spustit znovu
            try:
                T(URS).Revert()
            except Exception as e:
                log("  vraceni ulohy nejde (%s)" % str(e)[:160])
        run(URS, args, required=False)
        if not sure:
            return None
        now = region_table()[0]
        got = {now["VolumeFillList"][i] for i in fluid_rows(now)}
        if got == {fill}:
            return fill
    return sorted(got)[0] if got else None


REGION, FILL_NOW = "fluid", None
try:
    FILL_NOW = set_fill(FILL)
except Exception as e:
    warn("vypln %s se nenastavila (%s)" % (FILL, e))
if FILL_NOW not in (FILL, None):
    warn("vypln zustala %s misto %s" % (FILL_NOW, FILL))
REGIONS = region_table()[0]
fluids = [REGIONS["NameList"][i] for i in fluid_rows(REGIONS)]
if fluids and "fluid" not in fluids:
    REGION = fluids[0]
log("Vypln objemu: %s (%s), tekute oblasti %s" % (FILL_NOW or FILL, "overeno" if FILL_NOW else "nejde overit", fluids))
INFO["regions"], INFO["fill"] = REGIONS.get("NameList", []), FILL_NOW

# ======================= 4) VELIKOSTI SITE ===========================
run("Choose Mesh Control Options")
sz = meshing.tui.scoped_sizing
lines = [";; Scoped Sizing", ";; Name Type Parameters Scope", "("]
for p in PARTS:
    s = p["size"]
    lines.append('("%s-curv" "curvature" %g %g %g %g %d 12 "Object Faces and Edges" "%s" #t #t)'
                 % (p["name"], s["min"], s["max"], SIZE["growth"], s["angle"], SIZE["gap"], p["name"]))
    lines.append('("%s-prox" "proximity" %g %g %g %g %d 12 "Object Edges" "%s" #t #t)'
                 % (p["name"], s["min"], s["max"], SIZE["growth"], s["angle"], SIZE["gap"], p["name"]))
# velikosti ze zjemneni (body of influence), ktere uz Fluent ma - vlastni soubor by je jinak smazal
keep = []
if REFINE_DONE:
    prev = os.path.abspath(CASE + "_sizing_before.szcontrol")
    try:
        sz.write(prev)
        for ln in open(prev).read().splitlines():
            t = ln.strip()
            if t.startswith('("') and ("boi" in t.lower() or "influence" in t.lower()
                                       or any('"%s' % r["name"] in t for r in REFINE)):
                keep.append(t)
        log("Zjemneni - prevzato ze scoped sizing %d radku: %s" % (len(keep), keep))
    except Exception as e:
        warn("puvodni scoped sizing nejde precist (%s)" % e)
lines += keep
lines += [")", ";; Global Parameters", ";; Min Max Growth Ref",
          "(%g %g %g 2)" % (SIZE["min"], SIZE["max"], SIZE["growth"])]
sz_file = os.path.abspath(CASE + "_sizing.szcontrol")
with open(sz_file, "w") as fh:
    fh.write("\n".join(lines) + "\n")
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
text = open(chk).read()
if ("%s-curv" % PARTS[0]["name"]) not in text:
    stop("vlastni velikosti se nenacetly - viz " + chk)
log("Velikosti nacteny (%d dilu, %d radku zjemneni)" % (len(PARTS), len(keep)))
INFO["refine"] = {"done": list(REFINE_DONE), "want": [r["name"] for r in REFINE], "sizing_lines": len(keep)}

# ======================= 5) POVRCHOVA SIT ============================
run("Generate the Surface Mesh")

# ======================= 6) TYPY HRANIC ==============================
NON_WALL = [p for p in PARTS if p["type"] != "wall"]
ub_state, ub_allowed = command_info("Update Boundaries")
ub = {}
if "BoundaryLabelList" in ub_state:
    ub["BoundaryLabelList"] = [p["name"] for p in NON_WALL]
    ub["BoundaryLabelTypeList"] = [p["type"] for p in NON_WALL]
    if "OldBoundaryLabelList" in ub_state:
        ub["OldBoundaryLabelList"] = [p["name"] for p in NON_WALL]
    if "OldBoundaryLabelTypeList" in ub_state:
        ub["OldBoundaryLabelTypeList"] = ["wall" for p in NON_WALL]
if "SelectionType" in ub_state:
    ub["SelectionType"] = ("label" if "label" in ub_allowed.get("SelectionType", ["label"])
                           else ub_state["SelectionType"])
run("Update Boundaries", ub or None, required=False)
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
missing = [n for n, zs in ZONES.items() if not zs]
if missing:
    # dil uplne schovany v karoserii nema po obaleni zadnou plochu; bez karoserie nebo tunelu ale nejde pocitat
    warn("dily bez ploch po obaleni: %s" % missing)
    bad = [n for n in missing if n in ("car_body", "tun_inlet", "tun_outlet", "tun_floor", "hotend")]
    if bad:
        stop("po obaleni chybi zony %s" % bad)
try:
    meshing.tui.boundary.manage.list()
except Exception:
    pass


def zone_area(names):
    """Plocha zon [mm2] nebo None (verze Fluentu se lisi)."""
    ids = []
    mu = meshing.meshing_utilities
    for fn in (lambda: mu.get_face_zones(filter="*"),):
        try:
            ids = list(fn())
            break
        except Exception:
            pass
    if not ids:
        return None
    try:
        strs = [str(x) for x in mu.convert_zone_ids_to_name_strings(zone_id_list=ids)]
        want = [i for i, n in zip(ids, strs) if n in names]
        if not want:
            return None
        v = mu.get_face_zone_area(face_zone_id_list=want)
        return float(sum(v)) if isinstance(v, (list, tuple)) else float(v)
    except Exception as e:
        log("  plocha zon nejde zjistit (%s)" % str(e)[:150])
        return None


# unik do karoserie: obal by sel i po vnitrnich stranach sten a plocha auta by byla skoro dvojnasobna
area = zone_area([z for n in CAR for z in ZONES.get(n, [])])
if area:
    ratio = area / AREA_CAR if AREA_CAR else 0.0
    INFO["area_car_mm2"], INFO["area_ratio"] = round(area, 1), round(ratio, 3)
    log("Plocha auta po obaleni %.0f mm2 (v geometrii %.0f mm2, pomer %.2f)" % (area, AREA_CAR, ratio))
    if 1.5 < ratio < 4.0:                        # vic nez 4x uz by znamenalo jine jednotky, ne unik
        stop("plocha auta po obaleni je %.2fx vetsi nez v geometrii - tekutina natekla do karoserie" % ratio)
    if ratio > 1.15 or ratio < 0.7:
        warn("plocha auta po obaleni nesedi (pomer %.2f)" % ratio)

# ======================= 7) MEZNI VRSTVA =============================
def bl_shape():
    """(vrstev, posledni vrstva v %). Prvni bunka (y+) je vzdy stejna. Hexcore ma vrstev min: na kazdem trojuhelniku
    povrchu je v kazde vrstve jeden klin, kdezto mnohosteny poly-hexcore maji bunek polovinu."""
    n = BL["layers"] if (FILL_NOW or FILL) != "hexcore" else BL.get("layers_hexcore") or BL["layers"]
    if RELAX >= 3:
        return max(6, int(round(0.7 * n))), max(15.0, 0.6 * BL["last"])
    return n, BL["last"]


def bl_setup():
    """Nastavi ulohu mezni vrstvy. Vraci True, kdyz ji Fluent prijal."""
    layers, last = bl_shape()
    INFO["layers"] = layers
    args = {"NumberOfLayers": layers, "BLControlName": "walls", "Rate": BL["rate"]}
    task = new_child("Add Boundary Layers", ["walls", "last-ratio_1", "uniform_1", "aspect-ratio_1",
                                             "smooth-transition_1"], parent_args=args)
    state, allowed = command_info(task)
    log("Mezni vrstva - argumenty: %s | povolene: %s" % (state, allowed))
    args = dict(args)
    meth = allowed.get("OffsetMethodType", [])
    for k in ("BLRegionList", "RegionSelectionList"):
        if k in state:
            args[k] = [REGION]
    if "last-ratio" in meth:
        # argumenty jsou dynamicke: FirstHeight a pomer se objevi az po prepnuti metody (rust se pak nezadava)
        args.pop("Rate", None)
        args["OffsetMethodType"] = "last-ratio"
        set_args(task, args)
        state, allowed = command_info(task)
        log("Mezni vrstva (last-ratio) - argumenty: %s" % state)
        args["FirstHeight"] = BL["first"]
        key_ = next((k for k in ("LastRatioPercentage", "LastPercent", "LastRatio", "TransitionRatio") if k in state),
                    None)
        if key_:
            args[key_] = last / 100.0 if key_ == "TransitionRatio" else last
            INFO["bl_last_key"] = key_
        else:
            warn("pomer posledni vrstvy nejde nastavit (argumenty %s)" % sorted(state.keys()))
    elif "uniform" in meth:
        warn("last-ratio neni (povoleno %s) - pouziji uniform" % meth)
        args["OffsetMethodType"] = "uniform"
        set_args(task, args)
        args["FirstHeight"] = BL["first"]
    else:
        warn("metoda mezni vrstvy zustava vychozi (povoleno %s)" % meth)
    # Odstupnovana prizmata: plynula (Continuous) v prvnim Testu simulaci spadla na par nepatrnych ploskach, mensich
    # nez prvni vrstva ("First prism height is too large compared to the base size"), odstupnovana je vynechaji.
    sub, al = allowed_of(task, "LocalPrismPreferences")
    pick = [a for a in al.get("Continuous", ["Stair Step"]) if "stair" in str(a).lower()]
    if pick:
        args["LocalPrismPreferences"] = dict(sub or {}, Continuous=pick[0])
    else:
        warn("Stair Step tu neni (povolene %s)" % al)
    set_args(task, args)
    log("Mezni vrstva (stupen %d): %s" % (RELAX, T(task).Arguments()))
    log("FAZE: Mezni vrstva (nastaveni)")
    try:
        ok_ = T(task).Execute()
    except Exception as e:
        warn("mezni vrstva: %s" % e)
        return False
    return ok_ is not False


if BL["layers"] > 0:
    if not bl_setup():
        stop("mezni vrstva se nenastavila")
    # v uzkych mistech vrstvy stlacit a prvni nechat (co verze nema, preskoci)
    for name_ in ("allow_shrinkage", "keep_first_layer_offsets"):
        try:
            getattr(meshing.tui.mesh.prism.controls.proximity, name_)("yes")
            log("Prizmata (TUI): %s zapnuto" % name_)
        except Exception as e:
            log("Prizmata (TUI): %s nejde (%s)" % (name_, str(e)[:120]))

# ======================= 8) OBJEMOVA SIT =============================
for r in REFINE:
    if r["name"] not in REFINE_DONE and refine_hexcore(r):
        REFINE_DONE.append(r["name"])
INFO["refine"]["done"] = list(REFINE_DONE)
if len(REFINE_DONE) < len(REFINE):
    warn("zjemneni objemu se nepouzilo: %s" % [r["name"] for r in REFINE if r["name"] not in REFINE_DONE])
VOL = "Generate the Volume Mesh"
try:
    log("Objemova sit - argumenty: %s" % command_info(VOL)[0])
except Exception:
    pass
vol_args = {"OrthogonalQuality": QUALITY} if RELAX == 0 else {}
INFO["quality_limit"] = vol_args.get("OrthogonalQuality")
if FILL_NOW not in (FILL, None):                 # posledni moznost: vypln v tabulce primo u objemove site
    vol_args.update(region_change(REGIONS, FILL, VOL_KEYS), EditVolumeSettings=True)
    INFO["fill"] = None
if not run(VOL, vol_args, required=False):
    msg_ = "objemova sit selhala (vypln %s, stupen %d) - viz vypis vyse" % (FILL_NOW or FILL, RELAX)
    if RELAX >= 3:
        stop(msg_)
    INFO["again"] = msg_
    save_info()
    log("OPAKOVAT: " + msg_)
    raise SystemExit("opakovat")

# ======================= 9) KONTROLA A ZAPIS =========================
try:
    meshing.tui.mesh.check_mesh()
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
