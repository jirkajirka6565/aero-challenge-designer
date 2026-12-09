# =====================================================================
#  solve.py  -  vypocet chladici soustavy ve Fluentu 2025 (Python journal)
#  Vygenerovano programem Aero Challenge Designer
#
#  Spousti se z run_item.sh:  fluent 3ddp -g -tN -i solve.py
#  Postup: sit (Fluent Meshing ji zapisuje v metrech; meritko se overi podle plochy vstupu) -> k-omega SST -> vzduch -> okrajove podminky (pressure-inlet: celkovy
#  pretlak, pressure-outlet: staticky pretlak, kazdy vystup zvlast) -> coupled, 2. rad
#  -> pro kazdou rychlost: iterace do ustaleni prutoku -> (nestacionarni dopocet s prumerovanim, kdyz proudeni
#  neni ustalene nebo je nesoumerne) -> vysledky + rezy heatboxem + objemova data.
#  Vystup ve slozce results/: summary.json, slice_<rez>_<pripad>.csv, volume_<pripad>.csv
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
SUMMARY = {"case": CASE, "params": {"air": AIR, "turb": TURB, "iter": ITER, "a_ref_m2": A_REF, "transient": TRANSIENT},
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
    return sorted(z for z in zone_type if z == name or re.match(re.escape(name) + r"([.:\-_]\d+)+$", z))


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

# ======================= 2) MODEL A VZDUCH ===========================
log("FAZE: Nastaveni solveru")
viscous = path("setup", "models", "viscous")
set_choice(child(viscous, "model"), ["k-omega"], "model turbulence")
kw = child(viscous, "k_omega_model")
if kw is not None:
    set_choice(kw, ["sst"], "k-omega varianta")
log("Model: %s" % state(child(viscous, "model")))
air = None
fluids = path("setup", "materials", "fluid")
try:
    air = fluids[fluids.get_object_names()[0]]
except Exception:
    warn("material tekutiny nenalezen")
if air is not None:
    for prop, val in (("density", AIR["density"]), ("viscosity", AIR["viscosity"])):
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


def set_outlet(z, p):
    po = bc.pressure_outlet[z]
    mom = child(po, "momentum") or po
    set_value(child(mom, "gauge_pressure", "p"), p, z + " staticky pretlak")
    set_turb(child(po, "turbulence"), z)


# ======================= 5) VYHODNOCENI ============================
# primo dotazy surface_integrals.get_* (setiny sekundy); report definice jen jako zaloha (pomale zakladani)
SI = path("results", "report", "surface_integrals")


def _query(kind, zones, field=None):
    """Soucet (prutok) nebo plosny prumer (tlak) pres zony; None kdyz nejde."""
    try:
        if kind == "mdot":
            res = SI.get_mass_flow_rate(surface_names=list(zones))
            return float(sum(res.values()))
        if kind == "area":
            res = SI.get_area(surface_names=list(zones))
            return float(sum(res.values()))
        res = SI.get_area_weighted_avg(surface_names=list(zones), report_of=field)
        if len(res) == 1:
            return float(list(res.values())[0])
        ar = SI.get_area(surface_names=list(zones))
        tot = sum(ar.values())
        return float(sum(res[z] * ar[z] for z in res) / tot) if tot else None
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
                    d[kind] = _query("avg", zs, field)
            res[n] = {k: v for k, v in d.items() if v is not None}
        return res
    vals = compute([rn for (n, kind), rn in REPORTS.items() if full or kind == "mdot"])
    for (n, kind), rn in REPORTS.items():
        if rn in vals:
            res.setdefault(n, {})[kind] = vals[rn]
    return res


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


def iterate(n):
    for attempt in (lambda: S.solution.run_calculation.iterate(iter_count=int(n)),
                    lambda: tui("solve/iterate", int(n))):
        try:
            attempt()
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


def time_steps(n, inner):
    for attempt in (lambda: S.solution.run_calculation.dual_time_iterate(time_step_count=int(n),
                                                                        max_iter_per_step=int(inner)),
                    lambda: tui("solve/dual-time-iterate", int(n), int(inner))):
        try:
            attempt()
            return True
        except Exception as e:
            err = e
    warn("casove kroky selhaly (%s)" % err)
    return False


def run_transient(mdot):
    """Nestacionarni dopocet z ustaleneho reseni. Vraci dict s prumery nebo None."""
    vol = fluid_volume()
    q = mdot / AIR["density"] if mdot > 0 else 0.0
    tau = vol / q if vol and q > 0 else 0.03
    dt = min(max(tau / TRANSIENT.get("steps_per_tau", 80), TRANSIENT.get("dt_min", 5e-5)), TRANSIENT.get("dt_max", 2e-3))
    n_spin = int(math.ceil(TRANSIENT.get("spinup", 1.0) * tau / dt))
    n_win = int(math.ceil(TRANSIENT.get("window", 3.0) * tau / dt))
    cap = int(TRANSIENT.get("max_steps", 1500))
    if n_spin + n_win > cap:
        n_spin = int(cap * n_spin / float(n_spin + n_win))
        n_win = cap - n_spin
    inner = int(TRANSIENT.get("inner", 6))
    log("Nestacionarni dopocet: objem %.4g m3, tau = %.4g s, dt = %.3g s, nabeh %d + prumer %d kroku po %d iteracich"
        % (vol or -1, tau, dt, n_spin, n_win, inner))
    if not solver_time("unsteady-2nd-order"):
        return None
    tcs = path("solution", "run_calculation", "transient_controls")
    set_value(child(tcs, "time_step_size"), dt, "casovy krok")
    set_value(child(tcs, "max_iter_per_time_step"), inner, "iterace na krok")
    hist, t = [], 0.0
    every = max(1, (n_spin + n_win) // 60)
    for k in range(n_spin):
        if not time_steps(1, inner):
            return None
        t += dt
        fl = flows()
        hist.append([round(t, 6), total_in(fl), total_out(fl)])
        if k % every == 0:
            log("  nabeh %d/%d: t = %.4f s, prutok %.6g kg/s" % (k + 1, n_spin, t, hist[-1][1]))
    sampled = sampling(True)
    acc, cnt, series = {}, 0, []
    for k in range(n_win):
        if not time_steps(1, inner):
            return None
        t += dt
        fl = flows(full=True)
        mi = total_in(fl)
        hist.append([round(t, 6), mi, total_out(fl)])
        series.append(mi)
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
    return {"mdot_avg": m, "boundaries": mean, "osc": band, "drift": drift, "dt": dt, "tau": tau,
            "volume_m3": vol, "steps": n_spin + n_win, "spinup_steps": n_spin, "window_steps": n_win,
            "inner": inner, "time": round(t, 6), "sampled": sampled, "history": hist[::step]}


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
        initialize()
        ensure_mode()
        if check_scale():
            initialize()
        make_slices()
        first = False
    hist, it, conv = [], 0, False
    while it < ITER["max"]:
        if not iterate(ITER["check"]):
            break
        it += ITER["check"]
        fl = flows()
        mi, mo = total_in(fl), total_out(fl)
        hist.append([it, mi, mo])
        log("  iterace %d: prutok vstup %.6g kg/s, vystup %.6g kg/s" % (it, mi, mo))
        if it >= ITER["min"] and len(hist) >= 4 and mi > 0:
            last = [h[1] for h in hist[-4:]]
            change = (max(last) - min(last)) / mi
            imb = abs(mi - mo) / mi
            if change < ITER["tol"] and imb < ITER["imbalance"]:
                conv = True
                break
    fl = flows(full=True)
    tail = [h[1] for h in hist[-int(ITER.get("avg", 4)):]]
    mavg = sum(tail) / len(tail) if tail else None
    osc = (max(tail) - min(tail)) / mavg if tail and mavg else None
    res = {"name": case["name"], "mdot_avg": mavg, "mdot_osc": osc, "v": case["v"], "q": case["q"], "p0_in": case["p0_in"], "p_out": pout,
           "iterations": it, "converged": conv, "boundaries": fl, "history": hist, "mode": "steady",
           "seconds": round(time.time() - t_case, 1)}
    log("Pripad %s: %s po %d iteracich" % (case["name"], "ustaleno" if conv else "NEUSTALENO", it))
    why = transient_reasons(conv, fl)
    tr = None
    if why:
        log("FAZE: Nestacionarni dopocet %s (%s)" % (case["name"], ", ".join(why)))
        tr = run_transient(mavg or total_in(fl))
        if tr is None:
            warn("%s: nestacionarni dopocet se nepovedl - vysledky jsou z ustaleneho vypoctu" % case["name"])
        else:
            res["steady"] = {"mdot_avg": mavg, "mdot_osc": osc, "converged": conv, "iterations": it, "boundaries": fl}
            res.update({"mode": "transient", "reasons": why, "mdot_avg": tr["mdot_avg"], "mdot_osc": tr["osc"],
                        "boundaries": tr["boundaries"], "converged": tr["drift"] is not None and tr["drift"] < 0.02,
                        "transient": {k: v for k, v in tr.items() if k != "boundaries"}})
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
    res["fields"] = "mean" if means else "instant"
    res["files"] = files
    if tr is not None:                       # dalsi rychlost zase ustalene (z tohoto pole)
        sampling(False)
        solver_time("steady")
    SUMMARY["cases"].append(res)
    save_summary()

SUMMARY["ok"] = True
save_summary()
log("HOTOVO (%.0f s)" % (time.time() - T0))
