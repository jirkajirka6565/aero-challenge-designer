# =====================================================================
#  solve.py  -  vypocet chladici soustavy ve Fluentu 2025 (Python journal)
#  Vygenerovano programem Aero Challenge Designer
#
#  Spousti se z run_item.sh:  fluent 3ddp -g -tN -i solve.py
#  Postup: sit (Fluent Meshing ji zapisuje v metrech; meritko se overi podle plochy vstupu) -> k-omega SST
#  + energeticka rovnice -> vzduch (konstantni vlastnosti) -> okrajove podminky (pressure-inlet: celkovy
#  pretlak a teplota T_inf, pressure-outlet: staticky pretlak, kazdy vystup zvlast; hotend: stena s teplotou
#  T_hot = 60 C, ostatni steny adiabaticke) -> coupled, 2. rad
#  -> pro kazdou rychlost: iterace do ustaleni prutoku a odvedeneho tepla -> (nestacionarni dopocet
#  s prumerovanim, kdyz proudeni neni ustalene nebo je nesoumerne) -> vysledky + rezy + objemova data.
#  Hlavni vysledek: teplo odvedene z hotendu Q [W] = vykon topeni, ktery pravidla mereni pri udrzovani bloku na
#  60 C (kontrola: energeticka bilance vzduchu sum(m_dot * cp * (T_out - T_inf))). Sroub M5 (zony hb_bolt_*) ma
#  povrch s teplotou bloku; teplo kazde teple zony zvlast (q_zones) - vedeni oceli se zapocita rovnici zebra
#  pri vyhodnoceni.
#  Vystup ve slozce results/: summary.json, slice_<rez>_<pripad>.csv, volume_<pripad>.csv, hotend_<pripad>.csv
#  Kazdy krok vypisuje ">> ...". Nastaveni, ktera se nepovedla, jsou oznacena "POZOR".
# =====================================================================
#@@PARAMS@@
import json
import math
import os
import re
import time

T0 = time.time()
PROBLEMS = []
TRANSIENT = dict({"mode": "off"}, **(globals().get("TRANSIENT") or {}))
THERMAL = dict({"t_inf": 293.15, "t_hot": 333.15, "hot": [], "obstacles": []}, **(globals().get("THERMAL") or {}))
SUMMARY = {"case": CASE, "params": {"air": AIR, "turb": TURB, "iter": ITER, "a_ref_m2": A_REF, "transient": TRANSIENT,
                                    "thermal": THERMAL},
           "cases": [], "warnings": PROBLEMS}
os.makedirs("results", exist_ok=True)


def log(msg):
    print(">> " + str(msg), flush=True)


def warn(msg):
    PROBLEMS.append(str(msg))
    log("POZOR: " + str(msg))


def save_summary():
    SUMMARY["seconds"] = round(time.time() - T0, 1)
    tmp = os.path.join("results", "summary.json.tmp")
    with open(tmp, "w") as fh:
        json.dump(SUMMARY, fh, indent=1)
    os.replace(tmp, os.path.join("results", "summary.json"))


def stop(msg):
    log("CHYBA: " + str(msg))
    SUMMARY["error"] = str(msg)
    save_summary()
    raise SystemExit(">> CHYBA: " + str(msg))


def _session():
    g = globals()
    for name in ("solver", "session", "fluent"):
        obj = g.get(name)
        if obj is not None:
            return obj
    stop("Fluent Python objekt 'solver' nenalezen")


SESSION = _session()
S = getattr(SESSION, "settings", SESSION)


def tui(path, *args):
    obj = SESSION.tui
    for part in path.strip("/").split("/"):
        obj = getattr(obj, part.replace("-", "_").replace("?", ""))
    return obj(*args)


def names_of(obj):
    try:
        return list(obj.child_names)
    except Exception:
        return []


def child(obj, *patterns):
    if obj is None:
        return None
    kids = names_of(obj)
    for p in patterns:
        if p in kids:
            return getattr(obj, p)
    for p in patterns:
        for k in kids:
            if p in k:
                return getattr(obj, k)
    return None


def path(*parts):
    obj = S
    for p in parts:
        nxt = child(obj, p) if names_of(obj) else getattr(obj, p, None)
        if nxt is None:
            return None
        obj = nxt
    return obj


def key(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def set_value(obj, value, label):
    if obj is None:
        warn("%s: polozka neexistuje" % label)
        return False
    for attempt in (lambda: obj.set_state(value),
                    lambda: obj.set_state({"option": "value", "value": value}),
                    lambda: setattr(obj, "value", value),
                    lambda: obj.value.set_state(value)):
        try:
            attempt()
            return True
        except Exception:
            pass
    warn("%s: hodnotu %r nelze nastavit" % (label, value))
    return False


def set_choice(obj, wanted, label):
    if obj is None:
        warn("%s: polozka neexistuje" % label)
        return False
    try:
        allowed = list(obj.allowed_values())
    except Exception:
        allowed = []
    for w in wanted:
        for a in allowed or [w]:
            if key(a) == key(w):
                try:
                    obj.set_state(a)
                    return True
                except Exception:
                    pass
    warn("%s: zadna z %s (povoleno: %s)" % (label, wanted, allowed))
    return False


def state(obj):
    try:
        return obj.get_state()
    except Exception as e:
        return "nelze precist: %s" % e


# ======================= 1) SIT =====================================
log("FAZE: Nacteni site")
mesh_file = os.path.abspath(MESH_FILE)
if not os.path.isfile(mesh_file):
    stop("chybi sit " + mesh_file)
err = None
for attempt in (lambda: S.file.read_case(file_name=mesh_file),
                lambda: S.file.read(file_type="case", file_name=mesh_file),
                lambda: tui("file/read-case", mesh_file)):
    try:
        attempt()
        err = None
        break
    except Exception as e:
        err = e
if err is not None:
    stop("sit nejde nacist: %s" % err)
for attempt in (lambda: S.mesh.check(), lambda: tui("mesh/check")):
    try:
        attempt()
        break
    except Exception:
        pass

bc = path("setup", "boundary_conditions")
zone_type = {}
for t in names_of(bc):
    try:
        for z in getattr(bc, t).get_object_names():
            zone_type[z] = t
    except Exception:
        pass
log("Zony: %s" % ", ".join("%s(%s)" % (z, t) for z, t in sorted(zone_type.items())))
SUMMARY["zones"] = zone_type


def zones_for(name):
    """Hranicni zony oblasti `name` (name, name.1, name.1:123 ...). Vnitrni plochy (typ interior) se vynechaji:
    Fluent Meshing pri mezni vrstve obcas pojmenuje cast vnitrnich sten prizmat po stene, od ktere rostou
    (napr. hotend.1:40736 - 2128 vnitrnich ctyruhelniku), a ty nejsou stena ani hranice."""
    return sorted(z for z in zone_type if (z == name or re.match(re.escape(name) + r"([.:\-_]\d+)+$", z))
                  and zone_type[z] != "interior")


DELETED_Z = sorted(z for z in zone_type if z.startswith("_faces2deleted"))
if DELETED_Z:
    # sitovac smazal bunky s kvalitou < 0.0001; jejich steny jsou symetrie (klouzava stena) uvnitr proudu
    warn("sit ma smazane spatne bunky - jejich steny jsou symetrie: %s" % ", ".join(DELETED_Z))
SUMMARY["deleted_cell_zones"] = DELETED_Z


def retype(z, new):
    if zone_type.get(z) == new.replace("-", "_"):
        return
    for attempt in (lambda: bc.set_zone_type(zone_list=[z], new_type=new),
                    lambda: tui("define/boundary-conditions/zone-type", z, new)):
        try:
            attempt()
            zone_type[z] = new.replace("-", "_")
            log("Typ zony %s -> %s" % (z, new))
            return
        except Exception:
            pass
    warn("typ zony %s -> %s se nenastavil" % (z, new))


IN_Z = {n: zones_for(n) for n in INLETS}
OUT_Z = {n: zones_for(n) for n in OUTLETS}
for n, zs in list(IN_Z.items()) + list(OUT_Z.items()):
    if not zs:
        stop("hranice %s nema v siti zonu" % n)
for zs in IN_Z.values():
    for z in zs:
        retype(z, "pressure-inlet")
for zs in OUT_Z.values():
    for z in zs:
        retype(z, "pressure-outlet")
SUMMARY["inlets"] = IN_Z
SUMMARY["outlets"] = OUT_Z
HOT_Z = [z for n in THERMAL["hot"] for z in zones_for(n)]
OBST_Z = [z for n in THERMAL["obstacles"] for z in zones_for(n)]
ENERGY = bool(THERMAL["hot"])
if THERMAL["hot"] and not HOT_Z:
    stop("hotend nema v siti zonu (%s) - prenos tepla nejde spocitat" % THERMAL["hot"])
SUMMARY["hot_zones"] = HOT_Z
SUMMARY["obstacle_zones"] = OBST_Z
log("Hotend: %s | prekazky: %s" % (HOT_Z, OBST_Z))

# ======================= 2) MODEL A VZDUCH ===========================
log("FAZE: Nastaveni solveru")
viscous = path("setup", "models", "viscous")
set_choice(child(viscous, "model"), ["k-omega"], "model turbulence")
kw = child(viscous, "k_omega_model")
if kw is not None:
    set_choice(kw, ["sst"], "k-omega varianta")
log("Model: %s" % state(child(viscous, "model")))
if ENERGY:
    energy = path("setup", "models", "energy")
    ok = False
    for attempt in (lambda: setattr(energy, "enabled", True), lambda: child(energy, "enabled").set_state(True),
                    lambda: energy.set_state({"enabled": True})):
        try:
            attempt()
            ok = True
            break
        except Exception:
            pass
    if not ok:
        stop("energeticka rovnice se nezapnula (%s)" % state(energy))
    log("Energeticka rovnice: %s" % state(energy))
air = None
fluids = path("setup", "materials", "fluid")
try:
    air = fluids[fluids.get_object_names()[0]]
except Exception:
    warn("material tekutiny nenalezen")
if air is not None:
    props = [("density", AIR["density"]), ("viscosity", AIR["viscosity"])]
    if ENERGY:
        props += [("specific_heat", AIR.get("cp", 1006.43)), ("thermal_conductivity", AIR.get("k", 0.0262))]
    for prop, val in props:
        obj = child(air, prop)
        try:
            obj.set_state({"option": "constant", "value": val})
        except Exception:
            try:
                child(obj, "option").set_state("constant")
                child(obj, "value").set_state(val)
            except Exception as e:
                warn("vzduch: %s se nenastavilo (%s)" % (prop, e))
    SUMMARY["air_state"] = str(state(air))[:400]

# ======================= 3) METODA RESENI ===========================
pv = path("solution", "methods", "p_v_coupling")
if pv is not None:
    set_choice(child(pv, "flow_scheme"), ["Coupled"], "p-v coupling")
methods = path("solution", "methods")
ds = child(methods, "discretization_scheme") if methods is not None else None
if ds is not None:
    try:
        cur = dict(ds.get_state() or {})
        for name, val in sorted(cur.items()):
            if key(name) == key("pressure"):
                continue
            try:
                allowed = list(ds[name].allowed_values())
            except Exception:
                allowed = []
            want = next((a for a in allowed if key(a) == key("second-order-upwind")), None)
            if want and key(val) != key(want):
                ds[name].set_state(want)
        log("Diskretizace: %s" % ds.get_state())
    except Exception as e:
        warn("diskretizace (%s)" % e)
for name, val in (("high_order_term_relaxation", True),):
    obj = child(path("solution", "methods"), name)
    if obj is not None:
        try:
            child(obj, "enable").set_state(val)
        except Exception:
            pass


# ======================= 4) OKRAJOVE PODMINKY =======================
def set_turb(turb, label):
    if turb is None:
        return
    set_choice(child(turb, "turbulence_specification", "turbulent_specification"),
               ["Intensity and Viscosity Ratio"], label + " turbulence")
    set_value(child(turb, "turbulent_intensity", "backflow_turbulent_intensity"), TURB["intensity"],
              label + " intenzita")
    set_value(child(turb, "turbulent_viscosity_ratio", "backflow_turbulent_viscosity_ratio"), TURB["ratio"],
              label + " pomer viskozit")


def set_inlet(z, p0, p_init):
    pi = bc.pressure_inlet[z]
    mom = child(pi, "momentum") or pi
    set_value(child(mom, "gauge_total_pressure", "p0", "total_pressure"), p0, z + " celkovy pretlak")
    set_value(child(mom, "supersonic_or_initial_gauge_pressure", "initial_gauge_pressure", "p"), p_init,
              z + " pocatecni tlak")
    dsm = child(mom, "direction_specification_method", "direction_specification")
    if dsm is not None:
        set_choice(dsm, ["Normal to Boundary"], z + " smer")
    set_turb(child(pi, "turbulence"), z)
    if ENERGY:
        th = child(pi, "thermal") or pi
        set_value(child(th, "total_temperature", "t0", "temperature"), THERMAL["t_inf"], z + " teplota vstupu")


def set_outlet(z, p):
    po = bc.pressure_outlet[z]
    mom = child(po, "momentum") or po
    set_value(child(mom, "gauge_pressure", "p"), p, z + " staticky pretlak")
    set_turb(child(po, "turbulence"), z)
    if ENERGY:
        th = child(po, "thermal") or po
        set_value(child(th, "backflow_total_temperature", "t0", "total_temperature"), THERMAL["t_inf"],
                  z + " teplota zpetneho proudu")


def set_hot_walls():
    """Hotend: stena s pevnou teplotou THERMAL["t_hot"] (ostatni steny zustavaji adiabaticke)."""
    walls = child(bc, "wall")
    for z in HOT_Z:
        w = None
        try:
            w = walls[z]
        except Exception as e:
            stop("stena hotendu %s nenalezena (%s)" % (z, e))
        th = child(w, "thermal") or w
        ok = set_choice(child(th, "thermal_condition", "thermal_bc", "thermal_conditions"), ["Temperature"],
                        z + " tepelna podminka")
        ok = set_value(child(th, "temperature", "t"), THERMAL["t_hot"], z + " teplota steny") and ok
        if not ok:
            stop("teplota hotendu %s se nenastavila (%s)" % (z, str(state(th))[:300]))
        log("Tepla stena %s: %.2f K" % (z, THERMAL["t_hot"]))


# ======================= 5) VYHODNOCENI ============================
# primo dotazy surface_integrals.get_* (setiny sekundy); report definice jen jako zaloha (pomale zakladani)
SI = path("results", "report", "surface_integrals")


def _only(res, zones):
    """Vysledek dotazu surface_integrals jen pro pozadovane zony. Fluent 2025 R1 u vice zon vraci navic i jejich
    soucet / prumer (dalsi klic) - secteni vseho by dalo dvojnasobek (tak vysly davky do 19. 12. 2026)."""
    res = dict(res or {})
    want = set(zones)
    got = {k: v for k, v in res.items() if k in want}
    if got:
        return got
    low = {str(z).lower() for z in zones}
    got = {k: v for k, v in res.items() if str(k).lower() in low}
    if got:
        return got
    if len(zones) > 1 and len(res) == len(zones) + 1:         # jmena nesedi: vyradit klic se souctem
        for k in list(res):
            if any(t in str(k).lower() for t in ("net", "total", "sum")):
                return {kk: v for kk, v in res.items() if kk != k}
    return res


def _query(kind, zones, field=None):
    """Soucet (prutok) nebo plosny prumer (tlak) pres zony; None kdyz nejde."""
    try:
        if kind == "mdot":
            res = _only(SI.get_mass_flow_rate(surface_names=list(zones)), zones)
            return float(sum(res.values()))
        if kind == "area":
            res = _only(SI.get_area(surface_names=list(zones)), zones)
            return float(sum(res.values()))
        if kind == "mw":                           # hmotnostne vazeny prumer (teplota na hranici)
            res = _only(SI.get_mass_weighted_avg(surface_names=list(zones), report_of=field), zones)
            if len(res) == 1:
                return float(list(res.values())[0])
            mf = _only(SI.get_mass_flow_rate(surface_names=list(zones)), zones)
            tot = sum(abs(v) for v in mf.values())
            return float(sum(res[z] * abs(mf[z]) for z in res if z in mf) / tot) if tot else None
        res = _only(SI.get_area_weighted_avg(surface_names=list(zones), report_of=field), zones)
        if len(res) == 1:
            return float(list(res.values())[0])
        ar = _only(SI.get_area(surface_names=list(zones)), zones)
        tot = sum(ar.values())
        return float(sum(res[z] * ar[z] for z in res if z in ar) / tot) if tot else None
    except Exception as e:
        _query.err = e
        return None


RD = path("solution", "report_definitions")


def make_report(name, rtype, zones, field=None):
    surf = child(RD, "surface")
    if surf is None:
        return False
    st = {"report_type": rtype, "surface_names": list(zones)}
    if field is not None:
        st["field"] = field
    try:
        surf[name] = st
        return True
    except Exception as e:
        warn("report %s nejde vytvorit (%s)" % (name, e))
        return False


def compute(names):
    out = {}
    try:
        res = RD.compute(report_defs=list(names))
    except Exception as e:
        warn("reporty nejde spocitat (%s)" % e)
        return out
    for item in res if isinstance(res, (list, tuple)) else [res]:
        if isinstance(item, dict):
            for k, v in item.items():
                try:
                    out[k] = float(v[0] if isinstance(v, (list, tuple)) else v)
                except Exception:
                    pass
    return out


KINDS = (("mdot", "surface-massflowrate", None), ("p0", "surface-areaavg", "total-pressure"),
         ("ps", "surface-areaavg", "pressure"), ("vel", "surface-areaavg", "velocity-magnitude"))
if ENERGY:
    KINDS = KINDS + (("t", "surface-massavg", "temperature"),)
BOUNDS = list(IN_Z.items()) + list(OUT_Z.items())
USE_QUERY = [None]
REPORTS = {}


def ensure_mode():
    """Po inicializaci: funguji primo dotazy? Jinak zalozit report definice (pomalejsi)."""
    if USE_QUERY[0] is not None:
        return
    USE_QUERY[0] = _query("mdot", BOUNDS[0][1]) is not None
    if USE_QUERY[0]:
        log("Vyhodnoceni: primo dotazy surface_integrals")
        return
    warn("dotazy surface_integrals nejdou (%s) - pouziji report definice" % getattr(_query, "err", "?"))
    for n, zs in BOUNDS:
        base = re.sub(r"[^a-z0-9]", "", n.lower())
        for kind, rtype, field in KINDS:
            rn = "%s-%s" % (kind, base)
            if make_report(rn, rtype, zs, field):
                REPORTS[(n, kind)] = rn


def flows(full=False):
    """{hranice: {mdot, p0, ps, vel}}; full=False jen prutoky (kontrola ustaleni)."""
    res = {}
    ensure_mode()
    if USE_QUERY[0]:
        for n, zs in BOUNDS:
            d = {"mdot": _query("mdot", zs)}
            if full:
                for kind, _rt, field in KINDS[1:]:
                    d[kind] = _query("mw" if kind == "t" else "avg", zs, field)
            res[n] = {k: v for k, v in d.items() if v is not None}
        return res
    vals = compute([rn for (n, kind), rn in REPORTS.items() if full or kind == "mdot"])
    for (n, kind), rn in REPORTS.items():
        if rn in vals:
            res.setdefault(n, {})[kind] = vals[rn]
    return res


HEAT_MODE = [None]


def heat():
    """Teplo odvedene z hotendu do vzduchu [W] (kladne = blok chladi): integral celkoveho tepelneho toku stenou
    hotendu. Nejde-li dotaz, report definice typu flux. None bez hotendu."""
    if not HOT_Z:
        return None
    if HEAT_MODE[0] in (None, "query"):
        try:
            res = _only(SI.get_area_weighted_avg(surface_names=list(HOT_Z), report_of="heat-flux"), HOT_Z)
            ar = _only(SI.get_area(surface_names=list(HOT_Z)), HOT_Z)
            q = float(sum(res[z] * ar[z] for z in res if z in ar))
            HEAT_MODE[0] = "query"
            return q
        except Exception as e:
            if HEAT_MODE[0] == "query":
                warn("dotaz na teplo hotendu selhal (%s)" % e)
            HEAT_MODE[0] = "report"
    if "q-hot" not in REPORTS.values():
        fx = child(RD, "flux")
        try:
            fx["q-hot"] = {"report_type": "flux-heattransfer", "boundaries": list(HOT_Z)}
            REPORTS[("hotend", "q")] = "q-hot"
        except Exception as e:
            warn("report tepla hotendu nejde vytvorit (%s)" % e)
            return None
    return compute(["q-hot"]).get("q-hot")


def hot_area():
    a = _query("area", HOT_Z) if HOT_Z else None
    return a


def heat_zones():
    """Teplo [W] a plocha [m2] kazde teple zony zvlast (hotend, casti sroubu): ({jmeno: Q}, {jmeno: A})."""
    q, a = {}, {}
    for n in THERMAL["hot"]:
        zs = zones_for(n)
        if not zs:
            continue
        try:
            res = _only(SI.get_area_weighted_avg(surface_names=list(zs), report_of="heat-flux"), zs)
            ar = _only(SI.get_area(surface_names=list(zs)), zs)
            q[n] = abs(float(sum(res[z] * ar[z] for z in res if z in ar)))
            a[n] = float(sum(ar.values()))
        except Exception as e:
            if not q:
                warn("teplo po zonach nejde zjistit (%s)" % e)
            return {}, {}
    return q, a


def air_heat(fl):
    """Teplo, ktere vzduch odnese hranicemi [W]: -sum(m_dot * cp * (T - T_inf)) (m_dot kladny dovnitr)."""
    cp = AIR.get("cp", 1006.43)
    q, ok = 0.0, False
    for n, d in fl.items():
        if "mdot" in d and "t" in d:
            q -= d["mdot"] * cp * (d["t"] - THERMAL["t_inf"])
            ok = True
    return q if ok else None


def wall_yplus():
    """Kontrola mezni vrstvy: y+ prvni bunky (plosny prumer a maximum) po skupinach sten. Pro prestup tepla
    z hotendu ma byt kolem 1 (do ~3), na prekazkach bez mezni vrstvy vychazi vic."""
    walls = [z for z, t in zone_type.items() if t == "wall"]
    groups = {"hotend": HOT_Z, "prekazky": OBST_Z,
              "heatbox": [z for z in walls if z.startswith("heatbox")],
              "kanaly": [z for z in walls if z.startswith("wall_")]}
    out = {}
    for g, zs in groups.items():
        if not zs:
            continue
        d = {}
        try:
            res = _only(SI.get_area_weighted_avg(surface_names=list(zs), report_of="y-plus"), zs)
            ar = _only(SI.get_area(surface_names=list(zs)), zs)
            tot = sum(ar.values())
            d["avg"] = float(sum(res[z] * ar[z] for z in res if z in ar) / tot) if tot else None
        except Exception as e:
            d["err"] = str(e)[:120]
        try:
            res = SI.get_facet_max(surface_names=list(zs), report_of="y-plus")
            d["max"] = float(max(res.values()))
        except Exception as e:
            d.setdefault("err", str(e)[:120])
        out[g] = d
    log("y+ steny: %s" % ", ".join("%s prumer %s max %s" % (g, "%.2f" % d["avg"] if d.get("avg") is not None else "-",
                                                             "%.2f" % d["max"] if d.get("max") is not None else "-")
                                    for g, d in out.items()))
    return out


def check_scale():
    """Sit z Fluent Meshingu je v metrech. Kdyby nebyla (plocha vstupu vyjde 1e6x vetsi), preskaluje se mm -> m."""
    n0 = INLETS[0]
    a = _query("area", IN_Z[n0])
    if a is None and make_report("area-check", "surface-area", IN_Z[n0]):
        a = compute(["area-check"]).get("area-check")
    want = INLET_AREAS_MM2.get(n0, 0.0) * 1e-6
    if not a or want <= 0:
        warn("plocha vstupu %s: %s (ocekavano %.4g m2) - meritko se neoveri" % (n0, a, want))
        return
    ratio = a / want
    log("Plocha vstupu %s: %.4g m2 (z geometrie %.4g m2, pomer %.3g)" % (n0, a, want, ratio))
    SUMMARY["inlet_area_m2"] = a
    if 1e5 < ratio < 1e7:
        try:
            S.mesh.scale(x_scale=0.001, y_scale=0.001, z_scale=0.001)
        except Exception:
            tui("mesh/scale", 0.001, 0.001, 0.001)
        warn("sit byla v mm - preskalovano na metry")
    elif not 0.5 < ratio < 2.0:
        stop("plocha vstupu nesedi s geometrii (pomer %.3g) - spatne meritko site" % ratio)
    return 1e5 < ratio < 1e7


CLOCK = [0, 0.0]                 # iterace a sekundy vypoctu (odhad casu na opatrny dopocet)


def iterate(n):
    t0 = time.time()
    for attempt in (lambda: S.solution.run_calculation.iterate(iter_count=int(n)),
                    lambda: tui("solve/iterate", int(n))):
        try:
            attempt()
            CLOCK[0] += int(n)
            CLOCK[1] += time.time() - t0
            return True
        except Exception as e:
            err = e
    warn("iterace selhaly (%s)" % err)
    return False


def initialize():
    init = path("solution", "initialization")
    for attempt in (lambda: init.hybrid_initialize(), lambda: tui("solve/initialize/hyb-initialization")):
        try:
            attempt()
            log("Hybridni inicializace")
            return
        except Exception:
            pass
    for attempt in (lambda: init.initialize(), lambda: tui("solve/initialize/initialize-flow")):
        try:
            attempt()
            log("Standardni inicializace")
            return
        except Exception:
            pass
    warn("inicializace selhala")


def total_in(fl):
    return sum(abs(fl.get(n, {}).get("mdot", 0.0)) for n in IN_Z)


def total_out(fl):
    return sum(abs(fl.get(n, {}).get("mdot", 0.0)) for n in OUT_Z)


# ======================= 6) REZY A EXPORT ============================
SURF = path("results", "surfaces")


def make_iso(name, field, value):
    iso = child(SURF, "iso_surface")
    if iso is None:
        return False
    for attempt in (lambda: iso.create(name=name), lambda: iso.create(name),
                    lambda: iso.__setitem__(name, {"field": field, "iso_values": [value]})):
        try:
            attempt()
            break
        except Exception:
            pass
    try:
        obj = iso[name]
        set_value(child(obj, "field"), field, name + " velicina")
        set_value(child(obj, "iso_values"), [value], name + " hodnota")
        return True
    except Exception as e:
        warn("rez %s nejde vytvorit (%s)" % (name, e))
        return False


SLICES = []


def _set_vec(obj, vec, label):
    """Bod / normala roviny: cely vektor najednou, jinak po slozkach (x y z / x0 y0 z0 / i j k)."""
    if obj is None:
        return False
    try:
        obj.set_state([float(v) for v in vec])
        return True
    except Exception:
        pass
    kids = names_of(obj)
    for names in (("x", "y", "z"), ("x0", "y0", "z0"), ("i", "j", "k"), ("nx", "ny", "nz")):
        if all(n in kids for n in names):
            try:
                for n, v in zip(names, vec):
                    getattr(obj, n).set_state(float(v))
                return True
            except Exception:
                pass
    warn("%s: vektor nejde nastavit (%s)" % (label, state(obj)))
    return False


def _drop_surface(group, name):
    try:
        del group[name]
    except Exception:
        pass


def make_plane(name, point, normal):
    """Rovina bodem a normalou (rez v osach otoceneho heatboxu). Bez uspechu vrati False."""
    ps = child(SURF, "plane_surface", "plane")
    if ps is not None:
        for attempt in (lambda: ps.create(name=name), lambda: ps.create(name), lambda: ps.__setitem__(name, {})):
            try:
                attempt()
                break
            except Exception:
                pass
        try:
            obj = ps[name]
            if (set_choice(child(obj, "method"), ["point-and-normal", "point-normal"], name + " metoda")
                    and _set_vec(child(obj, "point"), point, name + " bod")
                    and _set_vec(child(obj, "normal"), normal, name + " normala")):
                log("  rovina %s: %s" % (name, state(obj)))
                return True
        except Exception as e:
            warn("rovina %s: %s" % (name, e))
        _drop_surface(ps, name)
    try:
        tui("surface/plane-surface", name, "point-and-normal", *(list(point) + list(normal)))
        if ps is None or name in names_of(ps) or name in list(getattr(ps, "get_object_names", lambda: [])()):
            log("  rovina %s zalozena pres TUI" % name)
            return True
    except Exception as e:
        warn("rovina %s pres TUI: %s" % (name, e))
    return False


def make_slices():
    """Rezy stredem dutiny heatboxu (plochy jdou zalozit az po inicializaci). U otoceneho heatboxu roviny
    jeho vlastnich os; kdyz to nejde, roviny os auta (prohlizec pozna, ktere to jsou, podle bodu)."""
    c = [v * 0.001 for v in HB_CENTER]
    axes = globals().get("HB_AXES")
    for k, (nm, fld) in enumerate((("rez_x", "x-coordinate"), ("rez_y", "y-coordinate"), ("rez_z", "z-coordinate"))):
        if axes and make_plane(nm, c, axes[k]):
            SLICES.append(nm)
        elif make_iso(nm, fld, c[k]):
            SLICES.append(nm)
    log("Rezy heatboxem: %s%s" % (SLICES, " (osy heatboxu)" if axes else ""))
FIELDS = ["velocity-magnitude", "x-velocity", "y-velocity", "z-velocity", "pressure", "total-pressure",
          "turb-kinetic-energy"]
VOL_FIELDS = ["x-velocity", "y-velocity", "z-velocity"]
FIELDS_MEAN = ["mean-velocity-magnitude", "mean-x-velocity", "mean-y-velocity", "mean-z-velocity", "mean-pressure",
               "total-pressure", "turb-kinetic-energy"]     # celkovy tlak se dopocte z prumeru (demean_csv)
HOT_FIELDS = ["heat-flux", "y-plus"]                         # povrch hotendu: kde blok odevzdava teplo
if ENERGY:
    FIELDS = FIELDS + ["temperature"]
    VOL_FIELDS = VOL_FIELDS + ["temperature"]
    FIELDS_MEAN = FIELDS_MEAN + ["mean-temperature"]


def export_ascii(fname, surfaces, fields=None, location="node"):
    """ASCII export hodnot v uzlech: rezy pres settings API, vnitrni zony (objem) jen pres TUI."""
    fields = fields or FIELDS
    exp = path("file", "export")
    err = None
    for attempt in (lambda: exp.ascii(file_name=fname, surface_name_list=surfaces, delimiter="comma",
                                      cell_func_domain=fields, location=location),
                    lambda: tui("file/export/ascii", fname, *(list(surfaces) + ["()", "yes"] + fields + ["()", "no"]))):
        try:
            attempt()
            if os.path.isfile(fname) and os.path.getsize(fname) > 200:
                return True
        except Exception as e:
            err = e
    warn("export %s selhal (%s)" % (os.path.basename(fname), err))
    return False


def interior_zones():
    out = []
    for z, t in zone_type.items():
        if t == "interior" or z.startswith("interior"):
            out.append(z)
    return out


def write_data(name):
    fn = os.path.abspath("%s.cas.h5" % name)
    for attempt in (lambda: S.file.write(file_type="case-data", file_name=fn),
                    lambda: tui("file/write-case-data", fn)):
        try:
            attempt()
            return
        except Exception:
            pass
    warn("zapis %s selhal" % fn)


# ======================= 6b) NESTACIONARNI DOPOCET ==================
# Proud z heatboxu do rozvetveni se muze prisat k jedne vetvi a kmitat; ustaleny vypocet pak skonci v jednom z
# moznych stavu (souverne navrhy davaji nesoumerne vysledky, vystup muze nasavat). Dopocet v case: krok podle
# doby pruchodu soustavou tau = objem tekutiny / objemovy prutok, nabeh spinup*tau, prumer pres window*tau.
def transient_reasons(conv, fl):
    """Duvody pro nestacionarni dopocet (prazdny seznam = neni treba)."""
    mode = TRANSIENT.get("mode", "off")
    if mode == "off":
        return []
    out = {n: -float(fl.get(n, {}).get("mdot", 0.0)) for n in OUT_Z}
    why = [] if conv else ["neustaleno"]
    why += ["%s nasava" % n for n, v in out.items() if v < 0]
    for n, v in out.items():
        z = out.get(n + "_zrc")
        if z is not None and v > 0 and z > 0 and abs(v - z) / (v + z) > TRANSIENT.get("asym", 0.15):
            why.append("%s nesoumerne %.0f:%.0f" % (n, 100 * v / (v + z), 100 * z / (v + z)))
    if mode == "always" and not why:
        why = ["vzdy"]
    return why


def solver_time(mode):
    return set_choice(path("setup", "general", "solver", "time"), [mode], "casovy rezim")


def fluid_volume():
    """Objem tekutiny [m3] (soucet bunkovych zon)."""
    try:
        zones = list(path("setup", "cell_zone_conditions", "fluid").get_object_names())
        res = S.results.report.volume_integrals.get_volume(cell_zones=zones)
        return float(res.get("Net", sum(v for k, v in res.items() if k != "Net")))
    except Exception as e:
        warn("objem tekutiny nejde zjistit (%s)" % e)
        return None


def sampling(on):
    ds = path("solution", "run_calculation", "data_sampling")
    try:
        if on:
            for attempt in (lambda: S.solution.initialization.init_flow_statistics(),
                            lambda: tui("solve/initialize/init-flow-statistics")):
                try:
                    attempt()
                    break
                except Exception:
                    pass
        ds.enabled = bool(on)
        if on:
            ds.sampling_interval = 1
        return True
    except Exception as e:
        warn("statistiky v case (data sampling) se nenastavily (%s)" % e)
        return False


def write_dat(fn):
    """Jen data (bez case) - zaloha ustaleneho reseni pred nestacionarnim dopoctem."""
    for attempt in (lambda: S.file.write(file_type="data", file_name=fn),
                    lambda: tui("file/write-data", fn)):
        try:
            attempt()
            if os.path.isfile(fn):
                return True
        except Exception:
            pass
    warn("zaloha ustaleneho reseni %s se nezapsala" % os.path.basename(fn))
    return False


def read_dat(fn):
    err = None
    for attempt in (lambda: S.file.read(file_type="data", file_name=fn),
                    lambda: S.file.read_data(file_name=fn),
                    lambda: tui("file/read-data", fn)):
        try:
            attempt()
            return True
        except Exception as e:
            err = e
    warn("zaloha %s nejde nacist (%s)" % (os.path.basename(fn), err))
    return False


def restore_steady(fn):
    """Po divergenci dopoctu zpet na ustalene reseni (ustaleny rezim, bez statistik v case)."""
    sampling(False)
    solver_time("steady")
    if fn and read_dat(fn):
        fl = flows()
        log("  po obnoveni ustaleneho reseni: prutok %.6g kg/s" % total_in(fl))
        return finite(total_in(fl))
    return False


def finite(v, lim=1e6):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return False
    return v == v and abs(v) < lim


def diverged(mi, m0, q=None, q0=None):
    """Divergence v case: prutok nebo teplo neni cislo / ulet od ustaleneho stavu o vic nez TRANSIENT["diverge"]
    (bezne kmitani pruteku je do ~15 %, v davce z 19. 12. 2026 se pri divergenci prutok behem 5 kroku zvetsil 1,5x
    a pak 1e18x)."""
    lim = TRANSIENT.get("diverge", 0.35)
    if not finite(mi) or (m0 and abs(mi - m0) / m0 > lim):
        return True
    if q is not None and (not finite(q) or (q0 and abs(abs(q) - q0) / q0 > 2 * lim)):
        return True
    return False


RELAX_BAK = []


def set_relaxation(mom, pres):
    """Explicitni relaxace hybnosti a tlaku (Coupled, nestacionarne) - nizsi = stabilnejsi vnitrni iterace kroku.
    Puvodni hodnoty vrati restore_relaxation() (plati i pro ustaleny vypocet dalsi rychlosti)."""
    ctl = path("solution", "controls")
    pv = child(ctl, "p_v_controls", "pv_controls") if ctl is not None else None
    done = []
    for pat, val in (("explicit_momentum", mom), ("explicit_pressure", pres)):
        obj = child(pv, pat) if pv is not None else None
        if obj is None:
            continue
        old = state(obj)
        if set_value(obj, val, "relaxace " + pat):
            RELAX_BAK.append((obj, old, pat))
            done.append("%s %s -> %g" % (pat, old, val))
    log("  relaxace: %s" % (", ".join(done) if done else "nenastavena (%s)" % (names_of(pv) if pv is not None
                                                                              else "controls nenalezeny")))


def restore_relaxation():
    while RELAX_BAK:
        obj, old, pat = RELAX_BAK.pop()
        if isinstance(old, (int, float)):
            set_value(obj, old, "relaxace " + pat)


def time_steps(n, inner):
    t0 = time.time()
    for attempt in (lambda: S.solution.run_calculation.dual_time_iterate(time_step_count=int(n),
                                                                        max_iter_per_step=int(inner)),
                    lambda: tui("solve/dual-time-iterate", int(n), int(inner))):
        try:
            attempt()
            CLOCK[0] += int(n) * int(inner)
            CLOCK[1] += time.time() - t0
            return True
        except Exception as e:
            err = e
    warn("casove kroky selhaly (%s)" % err)
    return False


def run_transient(mdot, q0=None, robust=False):
    """Nestacionarni dopocet z ustaleneho reseni. Vraci dict s prumery, {"diverged": ...} pri divergenci nebo None.
    robust: opakovani po divergenci - kratsi krok, vic iteraci na krok, omezene 2. radu v case, nizsi relaxace
    a kratsi okno (TRANSIENT["retry"])."""
    rt = dict({"dt": 0.5, "inner": 10, "spinup": 0.5, "window": 2.0, "relax": 0.5}, **(TRANSIENT.get("retry") or {}))
    vol = fluid_volume()
    q = mdot / AIR["density"] if mdot > 0 else 0.0
    tau = vol / q if vol and q > 0 else 0.03
    dt = min(max(tau / TRANSIENT.get("steps_per_tau", 80), TRANSIENT.get("dt_min", 5e-5)), TRANSIENT.get("dt_max", 2e-3))
    spin, win = TRANSIENT.get("spinup", 1.0), TRANSIENT.get("window", 3.0)
    inner = int(TRANSIENT.get("inner", 6))
    if robust:
        dt *= rt["dt"]
        spin, win, inner = min(spin, rt["spinup"]), min(win, rt["window"]), max(inner, int(rt["inner"]))
    n_spin = int(math.ceil(spin * tau / dt))
    n_win = int(math.ceil(win * tau / dt))
    cap = int(TRANSIENT.get("max_steps", 1500))
    spi = CLOCK[1] / CLOCK[0] if CLOCK[0] > 0 else 0.0
    if robust and spi > 0:
        # casovy limit vypoctu na clusteru (run_item.sh SOLVE_TIMEOUT 24 h): opatrny dopocet se vejde do zbytku
        # rozpoctu, jinak se zkrati okno; pod 1 tau nema smysl
        left = TRANSIENT.get("budget_s", 20 * 3600) - (time.time() - T0)
        fit = int(0.85 * left / (spi * inner)) if left > 0 else 0
        if fit < n_spin + n_win:
            log("  casovy rozpocet: zbyva %.1f h, %.2f s/iteraci -> nejvys %d kroku" % (left / 3600.0, spi, fit))
            cap = min(cap, fit)
    if n_spin + n_win > cap:
        n_spin = int(cap * n_spin / float(n_spin + n_win))
        n_win = cap - n_spin
    if robust and n_win * dt < 1.0 * tau:
        warn("na opatrny dopocet nezbyva cas (okno %.2f tau)" % (n_win * dt / tau))
        return None
    log("Nestacionarni dopocet%s: objem %.4g m3, tau = %.4g s, dt = %.3g s, nabeh %d + prumer %d kroku po %d iteracich"
        % (" (opatrne)" if robust else "", vol or -1, tau, dt, n_spin, n_win, inner))
    schemes = ["unsteady-2nd-order-bounded", "unsteady-1st-order"] if robust else ["unsteady-2nd-order"]
    if not set_choice(path("setup", "general", "solver", "time"), schemes, "casovy rezim"):
        return None
    if robust:
        set_relaxation(rt["relax"], rt["relax"])
    tcs = path("solution", "run_calculation", "transient_controls")
    set_value(child(tcs, "time_step_size"), dt, "casovy krok")
    set_value(child(tcs, "max_iter_per_time_step"), inner, "iterace na krok")
    hist, t = [], 0.0
    every = max(1, (n_spin + n_win) // 60)

    def broke(phase, k, mi, why=None):
        log("  DIVERGENCE v case (%s %d, t = %.4f s): %s" % (phase, k + 1, t, why or "prutok %.6g kg/s" % mi))
        return {"diverged": True, "phase": phase, "step": k + 1, "t": round(t, 6), "dt": dt, "inner": inner,
                "robust": robust, "mdot": mi if finite(mi) else str(mi),
                "history": [[v if finite(v, 1e30) else None for v in h] for h in hist[-40:]]}

    for k in range(n_spin):
        if not time_steps(1, inner):
            return broke("nabeh", k, float("nan"), "casove kroky selhaly")
        t += dt
        fl = flows()
        hist.append([round(t, 6), total_in(fl), total_out(fl)])
        if k % every == 0:
            log("  nabeh %d/%d: t = %.4f s, prutok %.6g kg/s" % (k + 1, n_spin, t, hist[-1][1]))
        if diverged(hist[-1][1], mdot):
            return broke("nabeh", k, hist[-1][1])
    sampled = sampling(True)
    acc, cnt, series, qs, qa, qz, nz = {}, 0, [], [], [], {}, 0
    for k in range(n_win):
        if not time_steps(1, inner):
            return broke("prumer", k, float("nan"), "casove kroky selhaly")
        t += dt
        fl = flows(full=True)
        mi = total_in(fl)
        q = heat()
        hist.append([round(t, 6), mi, total_out(fl)] + ([q] if q is not None else []))
        if diverged(mi, mdot, q, q0):
            return broke("prumer", k, mi, "prutok %.6g kg/s, teplo %s W" % (mi, q))
        series.append(mi)
        if q is not None:
            qs.append(abs(q))
            a = air_heat(fl)
            if a is not None:
                qa.append(a)
            zq = heat_zones()[0] if len(THERMAL["hot"]) > 1 else {}
            if zq:
                nz += 1
                for n, v in zq.items():
                    qz[n] = qz.get(n, 0.0) + v
        for n, d in fl.items():
            for kk, v in d.items():
                acc.setdefault(n, {}).setdefault(kk, 0.0)
                acc[n][kk] += v
        cnt += 1
        if k % every == 0:
            log("  prumer %d/%d: t = %.4f s, prutok %.6g kg/s" % (k + 1, n_win, t, mi))
    if not cnt:
        return None
    mean = {n: {kk: v / cnt for kk, v in d.items()} for n, d in acc.items()}
    srt = sorted(series)
    m = sum(series) / len(series)
    half = len(series) // 2
    drift = abs(sum(series[:half]) / max(half, 1) - sum(series[half:]) / max(len(series) - half, 1)) / m if m else None
    band = (srt[int(0.95 * (len(srt) - 1))] - srt[int(0.05 * (len(srt) - 1))]) / m if m else None
    step = max(1, len(hist) // 400)
    qd = None
    if qs:
        qm = sum(qs) / len(qs)
        hq = len(qs) // 2
        q_srt = sorted(qs)
        qd = {"q_hot": qm, "q_air": (sum(qa) / len(qa)) if qa else None,
              "q_osc": (q_srt[int(0.95 * (len(qs) - 1))] - q_srt[int(0.05 * (len(qs) - 1))]) / qm if qm else None,
              "q_drift": abs(sum(qs[:hq]) / max(hq, 1) - sum(qs[hq:]) / max(len(qs) - hq, 1)) / qm if qm else None,
              "q_zones": {n: v / nz for n, v in qz.items()} if nz else None}
    return {"mdot_avg": m, "boundaries": mean, "osc": band, "drift": drift, "dt": dt, "tau": tau, "heat": qd,
            "volume_m3": vol, "steps": n_spin + n_win, "spinup_steps": n_spin, "window_steps": n_win,
            "inner": inner, "time": round(t, 6), "sampled": sampled, "history": hist[::step], "robust": robust,
            "scheme": state(path("setup", "general", "solver", "time"))}


def demean_csv(fn, rho):
    """Export prumernych poli: sloupce mean-* prejmenovat na bezna jmena; celkovy tlak z prumernych hodnot
    (p + 1/2 rho |u|^2, bez energie fluktuaci)."""
    try:
        tmp = fn + ".tmp"
        with open(fn) as src, open(tmp, "w") as dst:
            head = src.readline()
            names = [h.strip() for h in head.strip().split(",")]
            new = [n[5:] if n.startswith("mean-") else n for n in names]
            fix = None
            if "total-pressure" in new and "pressure" in new and "velocity-magnitude" in new:
                fix = (new.index("total-pressure"), new.index("pressure"), new.index("velocity-magnitude"))
            dst.write(",".join(new) + "\n")
            for line in src:
                if fix is None:
                    dst.write(line)
                    continue
                parts = line.rstrip("\n").split(",")
                try:
                    p, u = float(parts[fix[1]]), float(parts[fix[2]])
                    parts[fix[0]] = "%.6e" % (p + 0.5 * rho * u * u)
                except (ValueError, IndexError):
                    pass
                dst.write(",".join(parts) + "\n")
        os.replace(tmp, fn)
    except Exception as e:
        warn("uprava prumerneho exportu %s (%s)" % (os.path.basename(fn), e))


# ======================= 7) VYPOCET =================================
first = True
for case in CASES:
    t_case = time.time()
    log("FAZE: Pripad %s (v = %g m/s, q = %.1f Pa)" % (case["name"], case["v"], case["q"]))
    pout = case["p_out"]
    p_init = min(pout.values()) if pout else 0.0
    for n, zs in IN_Z.items():
        for z in zs:
            set_inlet(z, case["p0_in"], p_init)
    for n, zs in OUT_Z.items():
        for z in zs:
            set_outlet(z, pout.get(n, 0.0))
    if first:
        if ENERGY:
            set_hot_walls()
        initialize()
        ensure_mode()
        if check_scale():
            initialize()
        make_slices()
        first = False
    hist, it, conv, flow_ok = [], 0, False, False
    while it < ITER["max"]:
        if not iterate(ITER["check"]):
            break
        it += ITER["check"]
        fl = flows()
        mi, mo = total_in(fl), total_out(fl)
        q = heat() if ENERGY else None
        hist.append([it, mi, mo] + ([abs(q)] if q is not None else []))
        log("  iterace %d: prutok vstup %.6g kg/s, vystup %.6g kg/s%s"
            % (it, mi, mo, (", teplo hotendu %.4g W" % abs(q)) if q is not None else ""))
        if it >= ITER["min"] and len(hist) >= 4 and mi > 0:
            last = [h[1] for h in hist[-4:]]
            change = (max(last) - min(last)) / mi
            imb = abs(mi - mo) / mi
            flow_ok = change < ITER["tol"] and imb < ITER["imbalance"]
            ok_q = True                  # bez dotazu na teplo (heat() hlasi POZOR) se ceka jen na prutok
            if ENERGY and q is not None:
                lq = [h[3] for h in hist[-4:] if len(h) > 3]
                qq = abs(q)
                ok_q = len(lq) == 4 and qq > 0 and (max(lq) - min(lq)) / qq < ITER.get("tol_q", 5e-3)
                if ok_q and flow_ok:
                    # energeticka bilance: teplo z hotendu = teplo, ktere vzduch odnese; po 2x min. iteraci uz jen
                    # zapis (pri zpetnem proudeni ve vystupu je hmotnostne vazena teplota jen priblizna)
                    qa = air_heat(flows(full=True))
                    if qa is not None and abs(qa - qq) / qq >= ITER.get("energy_imbalance", 0.02) \
                            and it < 2 * ITER["min"]:
                        ok_q = False
                        log("  energeticka bilance: hotend %.4g W, vzduch %.4g W - jeste ne" % (qq, qa))
            if flow_ok and ok_q:
                conv = True
                break
    fl = flows(full=True)
    tail = [h[1] for h in hist[-int(ITER.get("avg", 4)):]]
    mavg = sum(tail) / len(tail) if tail else None
    osc = (max(tail) - min(tail)) / mavg if tail and mavg else None
    res = {"name": case["name"], "mdot_avg": mavg, "mdot_osc": osc, "v": case["v"], "q": case["q"], "p0_in": case["p0_in"], "p_out": pout,
           "iterations": it, "converged": conv, "flow_converged": flow_ok, "boundaries": fl, "history": hist,
           "mode": "steady", "seconds": round(time.time() - t_case, 1)}
    if ENERGY:
        tq = [h[3] for h in hist[-int(ITER.get("avg", 4)):] if len(h) > 3]
        q_raw = heat()
        qz, az = heat_zones()
        res["thermal"] = {"q_hot": (sum(tq) / len(tq)) if tq else (abs(q_raw) if q_raw is not None else None),
                          "q_hot_raw": q_raw, "q_air": air_heat(fl), "area_hot_m2": hot_area(),
                          "q_zones": qz, "area_zones": az,
                          "t_inf": THERMAL["t_inf"], "t_hot": THERMAL["t_hot"],
                          "q_osc": ((max(tq) - min(tq)) / (sum(tq) / len(tq))) if tq and sum(tq) > 0 else None,
                          "mode": "steady", "sum_fixed": True}
        log("Pripad %s: teplo teplych sten %.4g W (%s), ve vzduchu %s W"
            % (case["name"], res["thermal"]["q_hot"] or 0.0,
               ", ".join("%s %.4g" % kv for kv in sorted(qz.items())), res["thermal"]["q_air"]))
    log("Pripad %s: %s po %d iteracich" % (case["name"], "ustaleno" if conv else "NEUSTALENO", it))
    # nestacionarni dopocet jen kvuli proudeni (ustalene proudeni s neustalenym teplem dopocet nespravi)
    why = transient_reasons(conv or flow_ok, fl)
    tr = None
    if why:
        log("FAZE: Nestacionarni dopocet %s (%s)" % (case["name"], ", ".join(why)))
        m0 = mavg or total_in(fl)
        q0 = (res.get("thermal") or {}).get("q_hot")
        bak = os.path.abspath("steady_%s.dat.h5" % case["name"])
        saved = write_dat(bak)
        failed = []
        for robust in (False, True):
            tr = run_transient(m0, q0, robust=robust)
            if not (tr and tr.get("diverged")):
                break
            failed.append({k: v for k, v in tr.items() if k != "history"})
            # bez klice "diverged" - ten v summary.json znamena neplatny vysledek (aplikace ho pocita znovu)
            res.setdefault("transient_failed", []).append({k: v for k, v in tr.items() if k != "diverged"})
            tr = None
            ok_back = saved and restore_steady(bak)
            if not ok_back:
                warn("%s: nestacionarni dopocet divergoval a ustalene reseni nejde obnovit - vysledky NEPLATI"
                     % case["name"])
                res["diverged"] = True
                break
            if robust:
                warn("%s: nestacionarni dopocet divergoval i opatrne - vysledky jsou z ustaleneho vypoctu"
                     % case["name"])
            else:
                warn("%s: nestacionarni dopocet divergoval (%s krok %d) - opakuji opatrneji"
                     % (case["name"], failed[-1]["phase"], failed[-1]["step"]))
        restore_relaxation()
        if tr is None and not failed:
            warn("%s: nestacionarni dopocet se nepovedl - vysledky jsou z ustaleneho vypoctu" % case["name"])
        elif tr is None and len(failed) == 1 and not res.get("diverged"):
            warn("%s: opatrny dopocet se nespustil - vysledky jsou z ustaleneho vypoctu" % case["name"])
        if tr is not None:
            res["steady"] = {"mdot_avg": mavg, "mdot_osc": osc, "converged": conv, "iterations": it, "boundaries": fl}
            if res.get("thermal"):
                res["steady"]["thermal"] = dict(res["thermal"])
            res.update({"mode": "transient", "reasons": why, "mdot_avg": tr["mdot_avg"], "mdot_osc": tr["osc"],
                        "boundaries": tr["boundaries"], "converged": tr["drift"] is not None and tr["drift"] < 0.02,
                        "transient": {k: v for k, v in tr.items() if k != "boundaries"}})
            if res.get("thermal") and tr.get("heat"):
                h = tr["heat"]
                res["thermal"].update({"q_hot": h["q_hot"], "q_air": h["q_air"], "q_osc": h["q_osc"],
                                       "q_drift": h["q_drift"], "mode": "transient"})
                if h.get("q_zones"):
                    res["thermal"]["q_zones"] = h["q_zones"]
                log("Pripad %s: teplo hotendu prumer v case %.4g W (ustalene %.4g W)"
                    % (case["name"], h["q_hot"], res["steady"]["thermal"].get("q_hot") or 0.0))
            log("Pripad %s: prumer v case %.6g kg/s (ustalene %.6g), drift %.2f %%, pasmo %.2f %%"
                % (case["name"], tr["mdot_avg"], mavg or 0.0, 100 * (tr["drift"] or 0), 100 * (tr["osc"] or 0)))
        res["seconds"] = round(time.time() - t_case, 1)
    write_data(os.path.join("results", case["name"]))
    files = []
    means = tr is not None and tr.get("sampled")
    for s in SLICES:
        fn = os.path.abspath(os.path.join("results", "slice_%s_%s.csv" % (s.split("_")[1], case["name"])))
        if means and export_ascii(fn, [s], FIELDS_MEAN):
            demean_csv(fn, AIR["density"])
            files.append(os.path.basename(fn))
        elif export_ascii(fn, [s]):
            files.append(os.path.basename(fn))
    if HOT_Z:                                # mapa tepelneho toku po povrchu hotendu (okamzita hodnota)
        fn = os.path.abspath(os.path.join("results", "hotend_%s.csv" % case["name"]))
        if export_ascii(fn, list(HOT_Z), HOT_FIELDS):
            files.append(os.path.basename(fn))
    if EXPORT_VOLUME:
        iz = interior_zones()
        fn = os.path.abspath(os.path.join("results", "volume_%s.csv" % case["name"]))
        if iz and means and export_ascii(fn, iz, ["mean-" + f for f in VOL_FIELDS]):
            demean_csv(fn, None)
            files.append(os.path.basename(fn))
        elif iz and export_ascii(fn, iz, VOL_FIELDS):
            files.append(os.path.basename(fn))
        elif not iz:
            warn("vnitrni zona site nenalezena - objemova data se neexportuji")
    try:
        res["yplus"] = wall_yplus()
    except Exception as e:
        warn("y+ sten nejde zjistit (%s)" % e)
    res["fields"] = "mean" if means else "instant"
    res["files"] = files
    if tr is not None or res.get("transient_failed"):   # dalsi rychlost zase ustalene (z tohoto pole)
        sampling(False)
        solver_time("steady")
    if why:
        try:
            os.remove(os.path.abspath("steady_%s.dat.h5" % case["name"]))
        except OSError:
            pass
    if not finite(res.get("mdot_avg")) or (res.get("thermal") and not finite(res["thermal"].get("q_hot"))):
        res["diverged"] = True
        warn("%s: vysledek neni cislo (diverguje) - neplati" % case["name"])
    SUMMARY["cases"].append(res)
    save_summary()

SUMMARY["ok"] = True
save_summary()
log("HOTOVO (%.0f s)" % (time.time() - T0))
