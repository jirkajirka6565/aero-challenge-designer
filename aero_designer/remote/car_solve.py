# =====================================================================
#  car_solve.py  -  vypocet celeho auta v tunelu ve Fluentu 2025 (Python journal)
#  Vygenerovano programem Aero Challenge Designer
#
#  Spousti se z run_item.sh jako solve.py:  fluent 3ddp -g -tN -i solve.py
#  Postup: sit -> k-omega SST (nebo Transition SST) + energie, vzduch s konstantnimi vlastnostmi -> vstup rychlost,
#  vystup tlak, tunel pevne steny, nastavec pred merici casti klouzavy, hotend 60 C -> Coupled, 2. rad, ustalene.
#  Prvni rychlost (35 m/s) od inicializace, jeji reseni se ulozi (base.dat.h5) a dalsi rychlosti z nej pokracuji -
#  bud po sobe, nebo zaroven v samostatnych behech, kazdy na casti uzlu (slozky cast_*, ridi je run_item.sh).
#  Vysledek kazde rychlosti = prumer pres vsechny iterace po rozjezdu (uplav za autem kmita, jedna iterace nestaci);
#  pocita se, dokud neni nejistota prumeru dost mala. Kdyz vypocet diverguje, zopakuje se opatrneji (LEVELS).
#  Sily [N] a momenty [N m] kolem osy y v bode (0, 0, 0) po dilech: fx (odpor), fz (vztlak), my = z*Fx - x*Fz.
#  Vztlak na snimacich v x = SENSORS: Lf = (my + xr*L) / (xr - xf), Lr = L - Lf.
#  Vystup ve slozce results/: summary.json (po kazde rychlosti), forces.csv (prubeh po iteracich), slice_*, surface_*,
#  hotend_*, probes_* (roviny v usti kanalu a v otvorech heatboxu), flow_* (proud pro proudnice a rezy v aplikaci),
#  slicemesh_* a meshcuts.npz (sit v rezech a v dalsich rovinach kolem auta).
#  Kazdy krok vypisuje ">> ...". Nastaveni, ktera se nepovedla, jsou oznacena "POZOR".
# =====================================================================
#@@PARAMS@@
import json
import math
import os
import re
import sys
import time
import traceback

# Ktere rychlosti ma spocitat tenhle beh, je v pripady.txt (bez nej vsechny). Beh ve slozce cast_* (PART) pokracuje
# z hotoveho reseni prvni rychlosti ../results/<START>.cas.h5 a .dat.h5; bez nich zacne od site.
ALL_CASES, START = list(CASES), CASES[0]["name"]
PART = os.path.basename(os.getcwd()).startswith("cast_")
if os.path.isfile("pripady.txt"):
    with open("pripady.txt") as fh:
        _todo = fh.read().split()
    CASES = [c for c in CASES if c["name"] in _todo]
BASE, SPENT = os.path.abspath("base.dat.h5"), 0.0       # reseni prvni rychlosti; cas, ktery uz spotreboval jeji beh [s]
BEFORE = {}                                             # summary.json behu, na ktery cast navazuje
if PART:
    _done = os.path.join("..", "results", START)
    if os.path.isfile(_done + ".cas.h5") and os.path.isfile(_done + ".dat.h5"):
        MESH_FILE, BASE = _done + ".cas.h5", os.path.abspath(_done + ".dat.h5")
    else:
        MESH_FILE = os.path.join("..", MESH_FILE)
    try:
        with open(os.path.join("..", "results", "summary.json")) as fh:
            BEFORE = json.load(fh)
        SPENT = float(BEFORE.get("seconds") or 0.0)
    except (OSError, ValueError):
        pass
T0 = time.time()
PROBLEMS = []
THERMAL = dict({"t_inf": 298.15, "t_hot": 333.15, "hot": [], "obstacles": []}, **(globals().get("THERMAL") or {}))
TEST = {} if PART else dict(globals().get("TEST") or {})


def node_count():
    """Na kolika uzlech tenhle beh pocita (seznam uzlu pro Fluent zapisuje run_item.sh)."""
    try:
        with open("fluent.hosts") as fh:
            return max(1, len(fh.read().split()))
    except OSError:
        return 1


NODES = node_count()
SUMMARY = {"kind": "auto", "case": CASE,
           "params": {"air": AIR, "turb": TURB, "iter": ITER, "thermal": THERMAL, "sensors": SENSORS},
           "nodes": NODES, "cases": [], "warnings": PROBLEMS}
if TEST:
    SUMMARY["test"] = TEST
ENERGY = bool(THERMAL["hot"])
os.makedirs("results", exist_ok=True)
try:
    import numpy as np
except Exception:
    np = None


#@@BLOK solve.py:zaklad@@


#@@BLOK solve.py:cisla@@


def log_exception(what, e):
    log("CHYBA %s: %s" % (what, str(e)[:300]))
    for line in traceback.format_exc().rstrip().splitlines()[-14:]:
        log("    " + line)


PROBE_NODES = PROBE_NODES + (
    (("setup", "models", "viscous"), True), (("setup", "boundary_conditions", "velocity_inlet"), True),
    (("setup", "reference_values"), True), (("solution", "methods", "pseudo_time_method"), True),
    (("solution", "run_calculation", "pseudo_time_settings"), True),
    (("solution", "controls", "pseudo_time_explicit_relaxation_factor"), True),
    (("solution", "monitor", "residual", "options"), True), (("solution", "report_definitions"), False),
    (("solution", "report_definitions", "drag"), True), (("results", "surfaces"), False))

# ======================= 1) SIT =====================================
#@@BLOK solve.py:sit@@


IN_Z = {n: zones_for(n) for n in INLETS}
OUT_Z = {n: zones_for(n) for n in OUTLETS}
for n, zs in list(IN_Z.items()) + list(OUT_Z.items()):
    if not zs:
        stop("hranice %s nema v siti zonu" % n)
for zs in IN_Z.values():
    for z in zs:
        retype(z, "velocity-inlet")
for zs in OUT_Z.values():
    for z in zs:
        retype(z, "pressure-outlet")
for n in SLIP:                               # nastavec pred merici casti: v siti stena, ve vypoctu klouzava
    for z in zones_for(n):
        retype(z, "symmetry")
PART_Z = {p: [z for z in zones_for(p) if zone_type.get(z) == "wall"] for p in CAR_PARTS}
gone = [p for p, zs in PART_Z.items() if not zs]
if gone:
    warn("dily bez zony v siti (cele schovane v karoserii?): %s" % ", ".join(gone))
PART_Z = {p: zs for p, zs in PART_Z.items() if zs}
if "car_body" not in PART_Z:
    stop("karoserie nema v siti zonu - sily nejde spocitat")
known = {z for zs in PART_Z.values() for z in zs} | {z for n in TUNNEL for z in zones_for(n)}
other = sorted(z for z, t in zone_type.items() if t == "wall" and z not in known)
if other:
    warn("steny, ktere nepatri zadnemu dilu (do sil se nepocitaji): %s" % ", ".join(other))
HOT_Z = [z for n in THERMAL["hot"] for z in zones_for(n)]
OBST_Z = [z for n in THERMAL["obstacles"] for z in zones_for(n)]
if ENERGY and not HOT_Z:
    stop("hotend nema v siti zonu (%s) - prenos tepla nejde spocitat" % THERMAL["hot"])
SUMMARY["parts"] = PART_Z
SUMMARY["hot_zones"] = HOT_Z
log("Dily auta: %s" % ", ".join("%s (%d)" % (p, len(z)) for p, z in PART_Z.items()))

# ======================= 2) MODEL A VZDUCH ===========================
log("FAZE: Nastaveni solveru")
MODEL_TARGET = {"sst": (["k-omega"], ["sst"], None),
                "sst-transition": (["transition-sst", "k-omega"], ["sst"], ["gamma-transport-eqn", "transition-sst"])}
viscous = path("setup", "models", "viscous")
_mt = MODEL_TARGET[TURB["model"]]
set_choice(child(viscous, "model"), _mt[0], "model turbulence")
if key(state(child(viscous, "model"))) == key("k-omega"):
    kw = child(viscous, "k_omega_model")
    if kw is not None:
        set_choice(kw, _mt[1], "k-omega varianta")
    if _mt[2]:
        tm = child(viscous, "transition_module")
        if tm is not None:
            set_choice(tm, _mt[2], "modul prechodu")
        else:
            warn("model prechodu neni k dispozici - pocita se k-omega SST")
if TURB.get("curvature"):
    # zdroj turbulence se v jadre podelnych viru zmensi, model by je jinak utlumil rychleji nez ve skutecnosti
    set_value(path("setup", "models", "viscous", "options", "curvature_correction", "enabled"), True,
              "oprava na zakriveni proudnic")
SUMMARY["viscous"] = str(state(viscous))[:600]
log("Model: %s" % str(state(viscous))[:300])
#@@BLOK solve.py:vzduch@@

# ======================= 3) METODA RESENI ===========================
#@@BLOK solve.py:metoda@@
SUMMARY["methods"] = str(state(methods))[:1200]


def set_pseudo_time():
    """Ustaleny Coupled s globalnim pseudo-casovym krokem (vychozi ve Fluentu 2025); True, kdyz je nastaveny."""
    ptm = child(methods, "pseudo_time_method") if methods is not None else None
    form = child(ptm, "formulation") if ptm is not None else None
    for obj in (child(form, "coupled_solver") if form is not None else None, form, ptm):
        if obj is None:
            continue
        try:
            allowed = list(obj.allowed_values())
        except Exception:
            continue
        for a in allowed:
            if key(a) == key("global-time-step"):
                try:
                    obj.set_state(a)
                    return True
                except Exception:
                    pass
    return False


log("Pseudo-casovy krok: %s" % ("globalni" if set_pseudo_time() else "ponechano vychozi nastaveni"))


def set_order(scheme):
    """Diskretizace vseho krome tlaku: 'first-order-upwind' / 'second-order-upwind'."""
    ds_ = child(methods, "discretization_scheme") if methods is not None else None
    if ds_ is None:
        return
    try:
        cur_ = dict(ds_.get_state() or {})
    except Exception:
        return
    for name_ in sorted(cur_):
        if key(name_) == key("pressure"):
            continue
        try:
            want_ = next((a for a in ds_[name_].allowed_values() if key(a) == key(scheme)), None)
            if want_:
                ds_[name_].set_state(want_)
        except Exception as e:
            log("  diskretizace %s: %s" % (name_, str(e)[:120]))


def time_scale(factor):
    """Nasobek automatickeho pseudo-casoveho kroku (1 = vychozi, mensi = opatrnejsi)."""
    pts = path("solution", "run_calculation", "pseudo_time_settings")
    tsm = child(pts, "time_step_method") if pts is not None else None
    sf = None
    for obj in (tsm, pts):
        if obj is not None and sf is None:
            sf = child(obj, "time_step_size_scale_factor", "scale_factor")
    if sf is None:
        log("  nasobek pseudo-casoveho kroku nenalezen (%s)" % names_of(pts))
        return False
    return set_value(sf, factor, "nasobek pseudo-casoveho kroku")


def relaxation(value):
    """Explicitni relaxace tlaku a hybnosti v Coupled (vychozi 0.5, mensi = opatrnejsi); turbulence a teplota (vychozi
    0.75) se zmensi ve stejnem pomeru."""
    pvc = path("solution", "controls", "p_v_controls")
    for name_ in ("explicit_pressure_under_relaxation", "explicit_momentum_under_relaxation"):
        set_value(child(pvc, name_), value, name_)
    other = path("solution", "controls", "pseudo_time_explicit_relaxation_factor", "global_dt_pseudo_relax")
    cur_ = state(other)
    if isinstance(cur_, dict):
        set_value(other, {k: 1.5 * value if k in ("k", "omega", "temperature", "intermit", "retheta") else v
                          for k, v in cur_.items()}, "relaxace turbulence a teploty")


def command(path_, *args):
    """Textovy prikaz Fluentu: pres strom prikazu, a kdyz v nem neni, jako radek textu."""
    try:
        return tui(path_, *args)
    except Exception as e:
        err_ = e
    try:
        return SESSION.execute_tui("/%s %s" % (path_, " ".join(str(a) for a in args)))
    except Exception as e:
        raise RuntimeError("%s / %s" % (str(err_)[:150], str(e)[:150]))


def poor_cells(limit):
    """Numerika pro spatne bunky (poor mesh numerics): v bunkach s ortogonalni kvalitou do limit se reseni opravuje jen
    1. radem, aby z nich nezacala divergence. Fluent to jinak dela jen u bunek s kvalitou 0. Vraci zpusob nebo None."""
    old, new = "solve/set/poor-mesh-numerics/", "solve/set/poor-mesh-robustness/poor-mesh-numerics/"
    err_ = None
    for name_, calls in (("cell-quality-based", ((old + "cell-quality-based?", "yes"),
                                                 (old + "set-quality-threshold", limit))),
                         ("poor-mesh-robustness", ((new + "enable", "yes"),
                                                   (new + "orthogonal-quality-threshold", "yes", limit)))):
        try:
            for c in calls:
                command(*c)
            break
        except Exception as e:
            err_ = e
    else:
        warn("numerika pro spatne bunky se nezapnula (%s)" % str(err_)[:300])
        return None
    log("Numerika pro spatne bunky: kvalita do %g (%s)" % (limit, name_))
    try:
        command(old + "print-poor-elements-count")
    except Exception as e:
        log("  pocet spatnych bunek nejde vypsat (%s)" % str(e)[:120])
    return name_


def improve_mesh(times=2):
    """Zlepsi nejhorsi bunky site (Fluent posune jejich uzly). Jen pred opakovanim po divergenci."""
    for i in range(times):
        try:
            S.mesh.repair_improve.improve_quality()
        except Exception as e1:
            try:
                command("mesh/repair-improve/improve-quality")
            except Exception as e2:
                log("  kvalita site nejde zlepsit (%s / %s)" % (str(e1)[:120], str(e2)[:120]))
                return i > 0
    try:
        S.mesh.quality()
    except Exception as e:
        log("  kvalita site nejde vypsat (%s)" % str(e)[:120])
    return True


# Numerika podle toho, pokolikate se rychlost pocita. pmn = do jake kvality bunky plati numerika pro spatne bunky,
# scale = nasobek pseudo-casoveho kroku, relax = explicitni relaxace; start = opatrny rozjezd opakovani (iteraci, scale,
# relax; od inicializace navic 1. radem). Ve studii (25. 12. 2026) divergoval vypocet na extra jemne siti dvakrat
# stejne: mensi krok a 1. rad na zacatku nestaci, kdyz se nic nezmeni v bunkach, ze kterych divergence zacina.
LEVELS = ({"pmn": 0.1, "scale": 1.0, "relax": 0.5, "start": (0, 1.0, 0.5)},
          {"pmn": 0.2, "scale": 0.5, "relax": 0.5, "start": (150, 0.2, 0.25)},
          {"pmn": 0.3, "scale": 0.3, "relax": 0.25, "start": (250, 0.1, 0.25)})


NUMERICS = {"scale": 1.0, "relax": 0.5, "first_order": False}         # co je prave nastavene (vychozi stav Fluentu)


def numerics(level, starting=False, first_order=False):
    """Nastavi krok, relaxaci a rad schemat podle stupne LEVELS; starting = opatrny rozjezd."""
    lev, was = LEVELS[level], dict(NUMERICS)
    _n, scale, relax = lev["start"] if starting else (0, lev["scale"], lev["relax"])
    NUMERICS.update(scale=scale, relax=relax, first_order=first_order)
    if NUMERICS == was:
        return
    if scale != was["scale"]:
        time_scale(scale)
    if relax != was["relax"]:
        relaxation(relax)
    if first_order != was["first_order"]:
        set_order("first-order-upwind" if first_order else "second-order-upwind")
    log("  numerika: stupen %d%s, pseudo-casovy krok %gx, relaxace %g" % (
        level, (", opatrny rozjezd" + (" 1. radem" if first_order else "")) if starting else "", scale, relax))


# vypocet nesmi skoncit driv kvuli reziduim - ustaleni se posuzuje podle sil a tepla
eqs = path("solution", "monitor", "residual", "equations")
if eqs is not None:
    try:
        eq_names = list(eqs.get_object_names())
    except Exception:
        eq_names = names_of(eqs)
    n_ok = 0
    for eq in eq_names:
        try:
            crit = child(eqs[eq], "absolute_criteria")
            if crit is not None and set_value(crit, 1e-12, eq + " kriterium"):
                n_ok += 1
        except Exception:
            pass
    log("Kriterium rezidui 1e-12 (%d z %d rovnic)" % (n_ok, len(eq_names)))
else:
    warn("rezidua: kriterium zustalo vychozi")
probe("po_nastaveni")


# ======================= 4) OKRAJOVE PODMINKY =======================
def set_turb(turb, label):
    if turb is None:
        return
    spec = ["Intensity and Viscosity Ratio", "Intermittency, Intensity and Viscosity Ratio"]
    if TURB["model"] == "sst-transition":
        spec.reverse()
    set_choice(child(turb, "turbulence_specification", "turbulent_specification"), spec, label + " turbulence")
    set_value(child(turb, "turbulent_intensity", "backflow_turbulent_intensity"), TURB["intensity"],
              label + " intenzita")
    set_value(child(turb, "turbulent_viscosity_ratio", "backflow_turbulent_viscosity_ratio"), TURB["ratio"],
              label + " pomer viskozit")
    im = child(turb, "intermittency", "backflow_intermittency") if TURB["model"] == "sst-transition" else None
    if im is not None:
        set_value(im, 1.0, label + " intermitence")


#@@BLOK solve.py:hranice@@


def set_velocity(z, v, full):
    """Vstup: rychlost v podel osy x; full = i smer, turbulence a teplota (staci jednou)."""
    vi = bc.velocity_inlet[z]
    mom = child(vi, "momentum") or vi
    if full:
        set_choice(child(mom, "velocity_specification_method"), ["Magnitude and Direction"], z + " zadani rychlosti")
    ok_ = set_value(child(mom, "velocity_magnitude", "velocity"), float(v), z + " rychlost")
    if full:
        fd = child(mom, "flow_direction", "direction")
        if fd is not None and not _set_dir(fd, (1.0, 0.0, 0.0)):
            warn("%s: smer proudu se nenastavil (%s)" % (z, state(fd)))
        set_turb(child(vi, "turbulence"), z)
        if ENERGY:
            th = child(vi, "thermal") or vi
            set_value(child(th, "temperature", "t", "total_temperature"), THERMAL["t_inf"], z + " teplota vstupu")
    return ok_


def _set_dir(fd, vec):
    try:
        fd.set_state([float(x) for x in vec])
        return True
    except Exception:
        pass
    try:
        for k, x in zip(names_of(fd)[:3], vec):
            getattr(fd, k).set_state(float(x))
        return True
    except Exception:
        return False


# ======================= 5) VYHODNOCENI ============================
#@@BLOK solve.py:dotazy@@


REPORTS = {}                                 # pouziva heat() jako zalohu
#@@BLOK solve.py:teplo@@


# Referencni hodnoty jen pro reporty: 1/2 * 2 kg/m3 * (1 m/s)^2 * 1 m2 = 1 N, takze "soucinitel" je primo sila v N
# (moment v N m) a nezalezi na tom, jestli Fluent pocita soucinitel nebo silu. Na reseni vliv nemaji.
# Kdyz referencni hodnoty nejdou nastavit, reporty se prepnou primo na silu.
ref = path("setup", "reference_values")
REF_OK = ref is not None
for k, v in (("area", 1.0), ("length", 1.0), ("velocity", 1.0), ("density", 2.0)):
    REF_OK = REF_OK and child(ref, k) is not None and set_value(child(ref, k), v, "referencni " + k)
if not REF_OK:
    warn("referencni hodnoty se nenastavily - reporty se berou primo jako sily")

FORCE = {}                                   # {(dil, "fx" | "fz" | "my"): jmeno reportu}


def force_report(kind, name, zones, vector):
    """Report sily / momentu [N, N m] z danych sten; stred momentu (0, 0, 0)."""
    box = child(RD, kind)
    if box is None:
        return False
    try:
        if name not in box.get_object_names():   # soubor .cas.h5 z prvni rychlosti uz ho ma
            box.create(name)
    except Exception:
        try:
            box[name] = {}
        except Exception as e:
            log("  report %s: %s" % (name, str(e)[:200]))
            return False
    obj = box[name]
    good = set_value(child(obj, "zones"), list(zones), name + " zony")
    if kind == "moment":
        good = set_value(child(obj, "mom_center"), [0.0, 0.0, 0.0], name + " stred") and good
        good = set_value(child(obj, "mom_axis"), list(vector), name + " osa") and good
    else:
        good = set_value(child(obj, "force_vector"), list(vector), name + " smer") and good
    out_ = child(obj, "report_output_type")
    if out_ is not None:
        try:
            pick = [a for a in out_.allowed_values() if ("coefficient" in str(a).lower()) == REF_OK]
            if pick:
                out_.set_state(pick[0])
            elif not REF_OK:
                good = False
        except Exception as e:
            log("  %s: typ vystupu %s (%s)" % (name, state(out_), str(e)[:120]))
    return good


t_rep = time.time()
KINDS = (("fx", "drag", (1.0, 0.0, 0.0)), ("fz", "lift", (0.0, 0.0, 1.0)), ("my", "moment", (0.0, 1.0, 0.0)))
for p, zs in PART_Z.items():
    for q_, kind, vec in KINDS:
        rn = "%s-%s" % (q_, p.replace("_", "-"))
        if not force_report(kind, rn, zs, vec):
            stop("report sily %s se nezalozil" % rn)
        FORCE[(p, q_)] = rn
# Cele auto jednim reportem na kazdou slozku. Jeden report trva na deseti uzlech skoro sekundu a po dilech jich je
# kolem ctyriceti, proto se po dilech vyhodnocuje jen kazda PARTS_EVERY-ta kontrola (car_forces).
PARTS_EVERY, WHOLE, LAST, CHECKS = 3, {}, {}, [0]
n_prob = len(PROBLEMS)
for q_, kind, vec in KINDS:
    if force_report(kind, q_ + "-cele-auto", [z for zs in PART_Z.values() for z in zs], vec):
        WHOLE[q_] = q_ + "-cele-auto"
if len(WHOLE) < len(KINDS):
    WHOLE.clear()
    log("Sily celeho auta jednim reportem nejdou, vyhodnoti se vzdy po dilech")
del PROBLEMS[n_prob:]
log("Reporty sil: %d (%.0f s)" % (len(FORCE) + len(WHOLE), time.time() - t_rep))
FORCE_MODE = [None]                          # "compute" = primo, "file" = soubor s reporty (zapisuje Fluent)
REPORT_FILE = [None]


def _forces_of(vals):
    out_ = {}
    for (p, q_), rn in FORCE.items():
        if rn not in vals:
            return {}
        out_.setdefault(p, {})[q_] = float(vals[rn])
    return out_


def report_file(tag):
    """Zaloha: Fluent zapisuje reporty kazdou iteraci do results/forces_<tag>.out. Pro kazdou rychlost novy soubor -
    po nacteni ulozeneho reseni se vrati citac iteraci a na zapis do stareho souboru by se Fluent ptal."""
    files = path("solution", "monitor", "report_files")
    if files is None:
        return False
    fn = os.path.abspath(os.path.join("results", "forces_%s.out" % tag))
    try:
        if os.path.exists(fn):
            os.remove(fn)
        try:
            files.create("sily")
        except Exception:
            files["sily"] = {}
        rf = files["sily"]
        if REPORT_FILE[0] is None:
            set_value(child(rf, "report_defs"), list(FORCE.values()), "soubor s reporty")
        set_value(child(rf, "file_name"), fn, "soubor s reporty - jmeno")
        REPORT_FILE[0] = fn
        return True
    except Exception as e:
        warn("soubor s reporty: %s" % str(e)[:200])
        return False


def last_report_row():
    fn = REPORT_FILE[0]
    if not fn or not os.path.isfile(fn):
        return {}
    head, row = [], []
    with open(fn) as fh:
        for line in fh:
            if "Iteration" in line or "iteration" in line:
                head = re.findall(r'"([^"]+)"', line)
            parts_ = line.split()
            if parts_ and re.match(r"^\d+$", parts_[0]):
                row = parts_
    try:
        return {h: float(x) for h, x in zip(head, row)}
    except ValueError:
        return {}


def forces():
    """{dil: {fx, fz [N], my [N m]}} z aktualniho reseni; {} kdyz nejde zjistit."""
    if FORCE_MODE[0] == "file":
        return _forces_of(last_report_row())
    n0 = len(PROBLEMS)
    f = _forces_of(compute(list(FORCE.values())))
    if f:
        FORCE_MODE[0] = "compute"
        return f
    del PROBLEMS[n0:]
    return {}


def whole_forces():
    """Sily celeho auta {"fx", "fz", "my"} ze tri reportu WHOLE; {} = nejde."""
    n0 = len(PROBLEMS)
    v = compute(list(WHOLE.values()))
    if all(rn in v for rn in WHOLE.values()):
        return {q_: v[rn] for q_, rn in WHOLE.items()}
    del PROBLEMS[n0:]
    return {}


def car_forces():
    """Sily po dilech jako forces(), jen rychleji: mezi uplnymi vyhodnocenimi se spocita soucet za cele auto, dily
    zustanou z posledniho uplneho vyhodnoceni a karoserie je zbytek do souctu. Soucet je proto presny pokazde. Pri
    prvnim uplnem vyhodnoceni se overi, ze oba zpusoby davaji totez."""
    if WHOLE and LAST and CHECKS[0] % PARTS_EVERY:
        t = whole_forces()
        if t:
            CHECKS[0] += 1
            f = {p: dict(v) for p, v in LAST.items()}
            for q_ in t:
                f["car_body"][q_] = t[q_] - sum(v[q_] for p, v in f.items() if p != "car_body")
            return f
        WHOLE.clear()
        log("  soucet sil celeho auta nejde zjistit, dal se vyhodnocuje vzdy po dilech")
    f = forces()
    if f and FORCE_MODE[0] != "compute":
        WHOLE.clear()
    if f and WHOLE and not LAST:
        t = whole_forces()
        size = sum(abs(v[q_]) for v in f.values() for q_ in ("fx", "fz")) or 1.0
        off = max([abs(t[q_] - sum(v[q_] for v in f.values())) for q_ in t] or [size]) / size
        if finite(size) and not off <= 1e-3:
            WHOLE.clear()
            log("  soucet sil celeho auta nesedi s dily (%.2g), dal se vyhodnocuje vzdy po dilech" % off)
    LAST.clear()
    LAST.update(f)
    CHECKS[0] += 1
    return f


HOT_AREA = {}


def hot_heat():
    """Teplo [W] po teplych zonach jako heat_zones(), ale jednim dotazem: plochy se nemeni, ctou se jen jednou."""
    if HOT_AREA:
        try:
            r = _only(SI.get_area_weighted_avg(surface_names=list(HOT_Z), report_of="heat-flux"), HOT_Z)
            return {n: abs(float(sum(r[z] * HOT_AREA[z] for z in zones_for(n)))) for n in HOT_ORDER}
        except Exception as e:
            log("  teplo jednim dotazem nejde (%s)" % str(e)[:150])
            HOT_AREA.clear()
            return heat_zones()[0]
    q = heat_zones()[0]
    if q and CHECKS[0] <= 1:
        try:
            HOT_AREA.update(_only(SI.get_area(surface_names=list(HOT_Z)), HOT_Z))
        except Exception:
            HOT_AREA.clear()
    return q


def totals(f):
    """Odpor D, vztlak L, moment M a vztlak na prednim a zadnim snimaci [N, N m]."""
    d = sum(v["fx"] for v in f.values())
    l_ = sum(v["fz"] for v in f.values())
    m = sum(v["my"] for v in f.values())
    xf, xr = SENSORS[0] * 0.001, SENSORS[1] * 0.001
    lf = (m + xr * l_) / (xr - xf)
    return {"D": d, "L": l_, "M": m, "Lf": lf, "Lr": l_ - lf}


def wall_yplus():
    """y+ prvni bunky (plosny prumer a maximum) po skupinach sten."""
    out_ = {}
    for g, names_ in YPLUS_GROUPS.items():
        zs = [z for n in names_ for z in (PART_Z.get(n) or zones_for(n)) if zone_type.get(z) == "wall"]
        if not zs:
            continue
        d = {}
        try:
            res_ = _only(SI.get_area_weighted_avg(surface_names=list(zs), report_of="y-plus"), zs)
            ar = _only(SI.get_area(surface_names=list(zs)), zs)
            tot = sum(ar.values())
            d["avg"] = float(sum(res_[z] * ar[z] for z in res_ if z in ar) / tot) if tot else None
            d["max"] = float(max(SI.get_facet_max(surface_names=list(zs), report_of="y-plus").values()))
        except Exception as e:
            d["err"] = str(e)[:120]
        out_[g] = d
    log("y+ steny: %s" % ", ".join("%s prumer %s max %s" % (g, "%.2f" % d["avg"] if d.get("avg") is not None else "-",
                                                             "%.1f" % d["max"] if d.get("max") is not None else "-")
                                    for g, d in out_.items()))
    return out_


#@@BLOK solve.py:vypocet@@


#@@BLOK solve.py:objem@@


#@@BLOK solve.py:data@@


# ======================= 6) REZY A EXPORT ============================
#@@BLOK solve.py:rezy@@


#@@BLOK solve.py:sit_rezu@@


FIELDS = ["velocity-magnitude", "x-velocity", "y-velocity", "z-velocity", "pressure", "total-pressure"]
if ENERGY:
    FIELDS = FIELDS + ["temperature"]


#@@BLOK solve.py:export@@


def read_ascii(fn):
    """(jmena sloupcu, pole hodnot) z ASCII exportu Fluentu."""
    with open(fn) as fh:
        names_ = [h.strip() for h in fh.readline().split(",")]
        d = np.loadtxt(fh, delimiter=",", ndmin=2)
    return names_[:d.shape[1]], d


def export_points(tag, surfaces, fields, keep=None):
    """Hodnoty v uzlech ploch do results/<tag>.npz (float32, sloupce podle jmen poli). keep(xyz) = maska bodu.
    Bez numpy zustane CSV. Vraci jmeno souboru nebo None."""
    fn = os.path.abspath(os.path.join("results", tag + ".csv"))
    if not surfaces or not export_ascii(fn, list(surfaces), list(fields)):
        return None
    if np is None:
        return os.path.basename(fn)
    try:
        names_, d = read_ascii(fn)
        if keep is not None:
            d = d[keep(d[:, 1:4])]
        np.savez_compressed(fn[:-4] + ".npz", **{n: d[:, i].astype(np.float32) for i, n in enumerate(names_)
                                                 if n != "nodenumber"})
        os.remove(fn)
        return tag + ".npz"
    except Exception as e:
        warn("prevod %s (%s)" % (tag, str(e)[:200]))
        return os.path.basename(fn)


def in_box(lo, hi):
    return lambda x: np.all((x >= np.asarray(lo)) & (x <= np.asarray(hi)), axis=1)


PLANE_OK = {}                                # {jmeno rezu: jmeno plochy}
PROBE_SURF = {}                              # {sonda: jmeno plochy}
HB_SLICES = []


def make_planes():
    """Rezy celym autem, rezy heatboxem a roviny sond (plochy jdou zalozit az po inicializaci)."""
    for p in PLANES:
        nm = "rez_" + p["name"]
        if make_iso(nm, p["field"], p["value"]):
            PLANE_OK[p["name"]] = nm
    if HB_CENTER:
        c = [v * 0.001 for v in HB_CENTER]
        for k, (nm, fld) in enumerate((("rez_x", "x-coordinate"), ("rez_y", "y-coordinate"),
                                       ("rez_z", "z-coordinate"))):
            if (HB_AXES and make_plane(nm, c, HB_AXES[k])) or make_iso(nm, fld, c[k]):
                HB_SLICES.append(nm)
    for s in PROBES:
        nm = "sonda_" + s["name"]
        n = s["normal"]
        k = max(range(3), key=lambda i: abs(n[i]))
        pt = [v * 0.001 for v in s["point"]]
        n0 = len(PROBLEMS)
        if abs(n[k]) > 0.9999:
            ok_ = make_iso(nm, ("x-coordinate", "y-coordinate", "z-coordinate")[k], pt[k])
        else:
            ok_ = make_plane(nm, pt, n)
        if ok_:
            PROBE_SURF[s["name"]] = nm
        else:
            del PROBLEMS[n0:]
    log("Rezy: %s, heatbox: %s, sondy: %d z %d" % (", ".join(sorted(PLANE_OK)) or "zadny",
                                                  ", ".join(HB_SLICES) or "zadny", len(PROBE_SURF), len(PROBES)))
    if len(PROBE_SURF) < len(PROBES):
        warn("roviny sond se nezalozily: %s - prutok v techto mistech nebude"
             % ", ".join(s["name"] for s in PROBES if s["name"] not in PROBE_SURF))


def export_meshes():
    """Sit v rezech (results/slicemesh_<rez>.npz): okoli heatboxu a rezy celym autem. Aplikace na ni kresli pole a
    ukazuje bunky (kontrola mezni vrstvy a zjemneni)."""
    global HB_CENTER, HB_AXES, SLICE_MESH_HALF
    keep = (HB_CENTER, HB_AXES, SLICE_MESH_HALF)
    try:
        if HB_SLICES:
            SLICES[:] = list(HB_SLICES)
            export_slice_mesh()
        lo, hi = BOX_FLOW
        HB_CENTER = [500.0 * (a + b) for a, b in zip(lo, hi)]
        HB_AXES = None
        SLICE_MESH_HALF = 0.5 * max(b - a for a, b in zip(lo, hi))
        SLICES[:] = [PLANE_OK[p["name"]] for p in PLANES if p.get("export", True) and p["name"] in PLANE_OK]
        export_slice_mesh()
    except Exception as e:
        log_exception("pri exportu site v rezech", e)
    finally:
        HB_CENTER, HB_AXES, SLICE_MESH_HALF = keep


CUTS_LIMIT = 900.0                           # [s] nejdelsi doba ukladani site v dalsich rovinach


def cut_mesh(name, axis):
    """Sit v rovine kolme na osu axis (jen bunky v BOX_FLOW): (body v rovine [um] (N, 2), pocty vrcholu
    mnohouhelniku, propojeni). Data se ctou tim zpusobem, ktery fungoval u rezu v export_slice_mesh."""
    call = next(c for label, c in _mesh_attempts(_field_data(), name) if label == SLICE_MESH["api"])
    r = call()
    V = _mesh_verts(_pick(r, ("vert",)), np)
    cnt, conn = _mesh_faces(_pick(r, ("face", "conn")), np)
    lo, hi = BOX_FLOW
    inside = in_box(lo, hi)(V)
    starts = np.concatenate([[0], np.cumsum(cnt)[:-1]])
    keep = (np.minimum.reduceat(inside[conn].astype(np.int8), starts) > 0) & (cnt >= 3) & (cnt < 256)
    uv = np.round(V[conn[np.repeat(keep, cnt)]][:, [i for i in range(3) if i != axis]] * 1e6).astype(np.int64)
    key, inv = np.unique((uv[:, 0] << 32) + uv[:, 1], return_inverse=True)       # stejne body jen jednou
    u = (key + (1 << 31)) >> 32
    return np.column_stack([u, key - (u << 32)]).astype(np.int32), cnt[keep].astype(np.uint8), inv.astype(np.int32)


def export_cuts():
    """Sit v dalsich rovinach kolem auta (CUTS: osa, poloha [m]) do results/meshcuts.npz - aplikace ji ukazuje ve 3D
    v kterekoli z techto poloh. Sit je pro vsechny rychlosti stejna, uklada se jednou. Chyba vypocet nezastavi."""
    cuts = globals().get("CUTS") or []
    if np is None or not cuts:
        return
    t0, iso = time.time(), child(SURF, "iso_surface")
    info = {"want": len(cuts), "n": 0, "polygons": 0, "errors": []}
    SUMMARY["mesh_cuts"] = info
    if not SLICE_MESH["api"]:
        info["errors"].append("sit se necte ani v zakladnich rezech")
        return
    out, where = {}, []
    for k, (axis, value) in enumerate(cuts[::2] + cuts[1::2]):     # kdyz dojde cas, chybi kazda druha rovina
        if time.time() - t0 > CUTS_LIMIT or (len(info["errors"]) >= 5 and not where):
            info["errors"].append("ukonceno po %d rovinach" % k)
            break
        nm, n0 = "sit_%d" % k, len(PROBLEMS)
        try:
            if not make_iso(nm, "xyz"[axis] + "-coordinate", value):
                raise ValueError("rovina nejde zalozit")
            P, cnt, conn = cut_mesh(nm, axis)
            if len(cnt):
                i = len(where)
                out.update({"p%d" % i: P, "c%d" % i: cnt, "i%d" % i: conn})
                where.append((axis, value))
                info["polygons"] += len(cnt)
        except Exception as e:
            info["errors"].append("%s = %g m: %s" % ("xyz"[axis], value, str(e)[:160]))
        del PROBLEMS[n0:]
        _drop_surface(iso, nm)
    info["n"] = len(where)
    if where:
        fn = os.path.join("results", "meshcuts.npz")
        np.savez_compressed(fn, axis=np.array([a for a, _v in where], np.uint8), pos=np.array([v for _a, v in where]),
                            **out)
        info["mb"] = round(os.path.getsize(fn) / 1e6, 1)
    info["seconds"] = round(time.time() - t0, 1)
    log("Sit v dalsich rovinach: %d z %d, %d bunek, %s MB, %.0f s%s" % (
        info["n"], info["want"], info["polygons"], info.get("mb", 0), info["seconds"],
        (" - " + "; ".join(info["errors"][:3])) if info["errors"] else ""))


def export_probes(tag):
    """Hodnoty v rovinach sond (jen okoli usti) do results/probes_<pripad>.npz: sloupec probe = poradi v PROBES."""
    if np is None or not PROBE_SURF:
        return None
    fields = ["x-velocity", "y-velocity", "z-velocity", "pressure", "total-pressure"]
    if ENERGY:
        fields.append("temperature")
    rows, names_ = [], None
    for i, s in enumerate(PROBES):
        nm = PROBE_SURF.get(s["name"])
        if not nm:
            continue
        fn = os.path.abspath(os.path.join("results", "sonda.csv"))
        n0 = len(PROBLEMS)
        if not export_ascii(fn, [nm], fields):
            del PROBLEMS[n0:]
            log("  sonda %s: export selhal" % s["name"])
            continue
        head, d = read_ascii(fn)
        os.remove(fn)
        c = np.asarray(s["point"], float) * 0.001
        r = 0.001 * (max(math.hypot(a, b) for a, b in s["poly"]) + 1.0)
        d = d[np.linalg.norm(d[:, 1:4] - c, axis=1) <= r]
        if len(d):
            names_ = head
            rows.append(np.column_stack([np.full(len(d), i, float), d[:, 1:]]))
    if not rows:
        warn("sondy: zadna data - prutok kanaly nebude")
        return None
    d = np.vstack(rows)
    fn = "probes_%s.npz" % tag
    np.savez_compressed(os.path.join("results", fn), probe=d[:, 0].astype(np.int32),
                        **{n: d[:, j + 1].astype(np.float32) for j, n in enumerate(names_[1:])})
    return fn


SHEAR = [None]


def shear_fields():
    """Slozky smykoveho napeti (smer proudu primo na povrchu, aplikace podle nich ukaze odtrzeni). Jestli je Fluent
    pod temito jmeny ma, se zjisti dotazem; [] = nema."""
    if SHEAR[0] is None:
        names_ = [a + "-wall-shear" for a in "xyz"]
        SHEAR[0] = names_ if all(_query("avg", PART_Z["car_body"], n) is not None for n in names_) else []
        if not SHEAR[0]:
            log("  slozky smykoveho napeti nejdou zjistit (%s)" % str(getattr(_query, "err", "?"))[:150])
    return SHEAR[0]


def export_all(tag, full):
    files = []

    def add(fn):
        if fn:
            files.append(fn)
    lo, hi = BOX_FLOW
    keep = None if np is None else in_box(lo, hi)
    for p in PLANES:
        name_, nm = p["name"], PLANE_OK.get(p["name"])
        if nm and p.get("export", True) and (full or name_ == "auto"):
            add(export_points("slice_%s_%s" % (name_, tag), [nm], FIELDS, keep))
    walls = [z for zs in PART_Z.values() for z in zs]
    n0, fn, basic = len(PROBLEMS), None, ["pressure", "wall-shear", "y-plus"]
    for fields in ([basic + shear_fields()] if shear_fields() else []) + [basic, ["pressure"]]:
        del PROBLEMS[n0:]
        fn = export_points("surface_%s" % tag, walls, fields)
        if fn:
            break
    add(fn)
    if full and HB_SLICES:
        c = [v * 0.001 for v in HB_CENTER]
        near = None if np is None else in_box([v - 0.06 for v in c], [v + 0.06 for v in c])
        for nm in HB_SLICES:
            add(export_points("slice_%s_%s" % (nm.split("_")[1], tag), [nm], FIELDS, near))
    if full and HOT_Z:
        add(export_points("hotend_%s" % tag, HOT_Z, ["heat-flux", "y-plus"]))
    add(export_probes(tag))
    return files


class FlowGrid:
    """Pravidelna mrizka FLOW, na kterou se prevede proud z uzlu site. Hodnota ve stredu policka je z nejblizsiho uzlu
    v kazde z osmi okolnich osmin (vaha podle vzdalenosti), takze ji neposouva hustota uzlu v mezni vrstve. Policko bez
    uzlu je mimo proud (auto) a neuklada se. "cubes" = jen policka v krychlich [x, y, z, polovina hrany], "boxes" jen
    v kvadrech [x0, y0, z0, x1, y1, z1]. Pamet uzlu je pri vypoctu skoro plna, proto float16 (na 3 platne cislice,
    stejne jako vysledek)."""

    def __init__(self, g, m):
        self.name, self.h = g["name"], float(g["h"])
        self.lo, self.n = np.asarray(g["lo"], float), np.asarray(g["n"], int)
        only = [(c[:3] - c[3], c[:3] + c[3]) for c in np.asarray(g.get("cubes") or np.zeros((0, 4)), float)]
        only += [(c[:3], c[3:]) for c in np.asarray(g.get("boxes") or np.zeros((0, 6)), float)]
        use = np.full(self.n, not only)
        for lo, hi in only:
            a = np.maximum(np.floor((lo - self.lo) / self.h).astype(int), 0)
            b = np.minimum(np.ceil((hi - self.lo) / self.h).astype(int), self.n)
            use[a[0]:b[0], a[1]:b[1], a[2]:b[2]] = True
        self.ids = np.flatnonzero(use)
        self.pos = np.full(use.size, -1, np.int64)
        self.pos[self.ids] = np.arange(len(self.ids))
        k = len(self.ids)
        self.wet = np.zeros(k, bool)
        self.dist = np.full((8, k), np.inf, np.float16)
        self.weight = np.zeros((8, k), np.float16)
        self.val = np.zeros((8, k, m), np.float16)

    def find(self, i):
        """Poradi policek (m, 3) mezi pouzitymi, -1 = mimo."""
        ok = ((i >= 0) & (i < self.n)).all(axis=1)
        p = np.full(len(i), -1, np.int64)
        j = i[ok]
        p[ok] = self.pos[(j[:, 0] * self.n[1] + j[:, 1]) * self.n[2] + j[:, 2]]
        return p

    def add(self, x, v):
        """Uzly site x [m] (m, 3) s hodnotami v (m, k)."""
        g = (x - self.lo) / self.h
        near = ((g > -1.0) & (g < self.n + 1.0)).all(axis=1)
        g, v = g[near], v[near]
        if not len(g):
            return
        eps = 0.02                           # uzel na rozhrani policek plati pro obe (pravidelna sit stejne velka)
        a, b = np.floor(g - eps).astype(int), np.floor(g + eps).astype(int)
        edge = np.flatnonzero((a != b).any(axis=1))
        p = [self.find(a)]
        for k in range(1, 8):
            o = np.array([(k >> 2) & 1, (k >> 1) & 1, k & 1], bool)
            p.append(self.find(np.where(o, b[edge], a[edge])))
        p = np.concatenate(p)
        self.wet[p[p >= 0]] = True
        c = np.floor(g - 0.5)
        t = g - 0.5 - c
        c = c.astype(int)
        for k in range(8):
            o = np.array([(k >> 2) & 1, (k >> 1) & 1, k & 1])
            p = self.find(c + o)
            off = np.abs(t - o)
            d = (off ** 2).sum(axis=1)
            i = np.flatnonzero(p >= 0)
            i = i[d[i] < self.dist[k, p[i]]]
            i = i[np.lexsort((d[i], p[i]))]  # v kazdem policku nejblizsi uzel prvni
            if not len(i):
                continue
            i = i[np.concatenate([[True], p[i][1:] != p[i][:-1]])]
            self.dist[k, p[i]] = d[i]
            self.weight[k, p[i]] = np.prod(1.0 - off[i], axis=1) + 1e-4
            self.val[k, p[i]] = v[i]

    def result(self):
        """(cislo policka v cele mrizce, hodnoty) policek v proudu."""
        s = self.weight.sum(axis=0, dtype=np.float32)
        ok = np.flatnonzero(self.wet & (s > 0))
        v = np.empty((len(ok), self.val.shape[2]), np.float32)
        for a in range(0, len(ok), 200000):
            i = ok[a:a + 200000]
            v[a:a + 200000] = (self.weight[:, i, None].astype(np.float32) * self.val[:, i]).sum(axis=0) / s[i, None]
        return self.ids[ok].astype(np.int32), v


def export_flow(tag, case):
    """Proud kolem auta a v kanalech do results/flow_<pripad>.npz: rychlost / v, tlak / q a ohrati [K] na mrizkach FLOW.
    Cely objem ma miliony uzlu (ASCII kolem 1 GB), cte se proto po kusech a hned se maze."""
    if np is None or not FLOW:
        return None
    t0 = time.time()
    fields = ["x-velocity", "y-velocity", "z-velocity", "pressure"] + (["temperature"] if ENERGY else [])
    div = np.array([case["v"]] * 3 + [case["q"]] + [1.0] * ENERGY)
    sub = np.array([0.0] * 4 + [THERMAL["t_inf"]] * ENERGY)
    fn = os.path.abspath(os.path.join("results", "objem.csv"))
    n = 0
    try:
        if not export_ascii(fn, [], fields):
            return None
        size = os.path.getsize(fn)
        grids = [FlowGrid(g, len(fields)) for g in FLOW]
        with open(fn) as fh:
            head = [h.strip() for h in fh.readline().split(",")]
            cols = [head.index(k) for k in ["x-coordinate", "y-coordinate", "z-coordinate"] + fields]
            while True:
                lines = fh.readlines(1 << 26)
                if not lines:
                    break
                d = np.loadtxt(lines, delimiter=",", usecols=cols, ndmin=2)
                n += len(d)
                v = ((d[:, 3:] - sub) / div).astype(np.float32)
                for g in grids:
                    g.add(d[:, :3], v)
    finally:
        try:
            os.remove(fn)
        except OSError:
            pass
    out, info = {}, []
    for g in grids:
        i, v = g.result()
        out.update({g.name + "_lo": g.lo, g.name + "_h": np.array(g.h), g.name + "_n": g.n.astype(np.int32),
                    g.name + "_i": i, g.name + "_u": v[:, :3].astype(np.float16),
                    g.name + "_p": v[:, 3].astype(np.float16)})
        if ENERGY:
            out[g.name + "_t"] = v[:, 4].astype(np.float16)
        info.append("%s %d policek (%.0f %%)" % (g.name, len(i), 100.0 * len(i) / max(1, len(g.ids))))
    name_ = "flow_%s.npz" % tag
    np.savez_compressed(os.path.join("results", name_), **out)
    log("Proud pro 3D: %d uzlu (%.0f MB) -> %s, %.1f MB, %.0f s"
        % (n, size / 1e6, ", ".join(info), os.path.getsize(os.path.join("results", name_)) / 1e6, time.time() - t0))
    return name_


# ======================= 7) VYPOCET =================================
CSV = {"fh": None}
PARTS_ORDER = list(PART_Z)
HOT_ORDER = [n for n in THERMAL["hot"] if zones_for(n)]
MIDWAY = [None]                  # po kolika iteracich prvni rychlosti se do BASE ulozilo rozjete reseni
PMN = {"limit": None, "way": None}
SUMMARY["poor_cells"] = PMN


def csv_row(tag, it, f, qz):
    """Prubeh sil a tepla do results/forces.csv (graf ustaleni; zustane i po padu vypoctu)."""
    try:
        if CSV["fh"] is None:
            CSV["fh"] = open(os.path.join("results", "forces.csv"), "w")
            CSV["fh"].write(",".join(["case", "iter"] + ["%s:%s" % (p, q_) for p in PARTS_ORDER
                                                         for q_ in ("fx", "fz", "my")]
                                     + ["q:" + n for n in HOT_ORDER]) + "\n")
        CSV["fh"].write(",".join([tag, str(it)] + ["%.7g" % f[p][q_] for p in PARTS_ORDER for q_ in ("fx", "fz", "my")]
                                 + ["%.7g" % qz.get(n, float("nan")) for n in HOT_ORDER]) + "\n")
        CSV["fh"].flush()
    except Exception as e:
        log("  forces.csv: %s" % str(e)[:150])


def save_base():
    """Reseni prvni rychlosti do BASE; stary soubor se smaze predem, na prepsani by se Fluent ptal."""
    try:
        os.remove(BASE)
    except OSError:
        pass
    return write_dat(BASE)


def mean(xs):
    return sum(xs) / float(len(xs)) if xs else None


BATCHES = 5                      # na kolik useku se okno prumeru deli pri odhadu nejistoty


def average_from(hist, skip, avg):
    """Od ktereho vzorku se prumeruje. Prvnich skip iteraci je rozjezd a vynecha se vzdy; z dalsich zacatku se vezme
    ten, se kterym vyjde rozptyl prumeru nejmensi (MSER), v okne ale zustane aspon avg iteraci. None = malo vzorku."""
    last, before = hist[-1]["it"], [0] + [h["it"] for h in hist[:-1]]
    ok_ = [i for i in range(len(hist)) if before[i] >= skip and last - before[i] >= avg
           and len(hist) - i >= 2 * BATCHES]
    if not ok_:
        return None
    keys, scale = scales(hist[ok_[0]:])

    def spread(i):
        n, out_ = len(hist) - i, 0.0
        for k in keys:
            xs = [h[k] / scale[k] for h in hist[i:]]
            m = mean(xs)
            out_ += sum((x - m) ** 2 for x in xs) / n / n
        return out_
    return min(ok_, key=spread)


def scales(h):
    """(veliciny, cim se deli): sily se vztahuji k odporu, teplo samo k sobe."""
    d = abs(mean([x["D"] for x in h])) or 1.0
    out_ = {"D": d, "Lf": d, "Lr": d}
    if ENERGY and all(x.get("Q") for x in h):
        out_["Q"] = abs(mean([x["Q"] for x in h])) or 1.0
    return list(out_), out_


def quality(h):
    """Jak dobry je prumer vzorku h: (sem, drift). sem = smerodatna chyba prumeru z rozptylu prumeru po usecich
    (sousedni vzorky na sobe zavisi, z jednotlivych by vysla moc mala), drift = o kolik se lisi poloviny okna. Oboji
    pomerne."""
    keys, scale = scales(h)
    n = len(h)
    cut = [int(round(i * n / float(BATCHES))) for i in range(BATCHES + 1)]
    sem, drift = {}, {}
    for k in keys:
        xs = [x[k] for x in h]
        if n >= 2 * BATCHES:
            b = [mean(xs[i:j]) for i, j in zip(cut, cut[1:])]
            m = mean(b)
            sem[k] = math.sqrt(sum((x - m) ** 2 for x in b) / (BATCHES - 1.0) / BATCHES) / scale[k]
        if n >= 4:
            drift[k] = abs(mean(xs[n // 2:]) - mean(xs[:n // 2])) / scale[k]
    return sem, drift


def settled(hist, skip, avg):
    """(ustaleno, prvni vzorek prumeru, sem, drift). Ustaleno = dvojnasobek smerodatne chyby prumeru je pod toleranci
    a poloviny okna se nelisi o vic, nez odpovida nahode (dvojnasobek tolerance)."""
    i = average_from(hist, skip, avg)
    if i is None:
        return False, None, {}, {}
    sem, drift = quality(hist[i:])
    tol = {"D": ITER["tol"], "Lf": ITER["tol_l"], "Lr": ITER["tol_l"], "Q": ITER["tol_q"]}
    return all(2.0 * sem[k] <= tol[k] and drift[k] <= 2.0 * tol[k] for k in sem), i, sem, drift


def is_bad(t, q, f, case):
    """Diverguje: sila nebo teplo neni cislo, nebo je nesmyslne velke. Zdrave vypocty mely od prvniho vyhodnoceni silu
    na dil nejvys 0.7 x dynamicky tlak x celni plocha a teplo do 20 W; divergujici skocil na stonasobek, resp. 86 kW."""
    if not all(finite(t[k]) for k in ("D", "Lf", "Lr")) or (q is not None and not (finite(q) and q < 500.0)):
        return True
    return max(abs(v[k]) for v in f.values() for k in ("fx", "fz")) > 5.0 * case["q"] * FRONTAL_M2


def run_speed(case, lim, t_limit, level=0, again=False, fresh=True):
    """Iterace do ustaleni prumeru. level = stupen opatrnosti (LEVELS), again = opakovani po divergenci (zacne opatrnym
    rozjezdem), fresh = od inicializace. Vraci dict: state (ok / diverged / failed), hist, rows, iterations, converged,
    from (prvni vzorek prumeru), sem, drift."""
    start = LEVELS[level]["start"][0] if again else 0
    skip = start + (ITER["first"] if fresh else ITER["next"])["skip"]
    most, least = start + lim["max"], start + lim["min"]
    hist, rows, it, k = [], [], 0, 0
    out_ = {"state": "ok", "hist": hist, "rows": rows, "converged": False, "from": None, "sem": {}, "drift": {}}
    t1, eval_s = time.time(), 0.0
    LAST.clear()                             # prvni vyhodnoceni bude po dilech
    numerics(level, bool(start), bool(start) and fresh)
    while it < most:
        n = min(int(ITER["check"][k % len(ITER["check"])]), most - it, start - it if it < start else most)
        k += 1
        if not iterate(n):
            out_["state"] = "failed"
            break
        it += n
        t2 = time.time()
        f = car_forces()
        if not f and FORCE_MODE[0] is None:
            # prime vyhodnoceni nejde -> soubor s reporty; prvni radek vznikne az s dalsi iteraci
            log("Prime vyhodnoceni reportu nejde (%s) - prechazim na soubor s reporty" % getattr(compute, "err", "?"))
            FORCE_MODE[0] = "file"
            if not report_file(case["name"]) or not iterate(1):
                stop("sily nejde vyhodnotit (reporty ani soubor s reporty)")
            it += 1
            f = forces()
        if not f and CSV["fh"]:                  # drive to slo: reseni je rozbite, ne vyhodnoceni
            out_["state"] = "failed"
            break
        if not f:
            stop("sily nejde vyhodnotit (zpusob: %s)" % FORCE_MODE[0])
        t = totals(f)
        qz = hot_heat() if ENERGY else {}
        q = sum(qz.values()) if qz else None
        eval_s += time.time() - t2
        t["it"], t["Q"] = it, q
        hist.append(t)
        rows.append((f, qz))
        csv_row(case["name"], it, f, qz)
        log("  iterace %d: odpor %.4f N, vztlak predni %.4f N, zadni %.4f N%s"
            % (it, t["D"], t["Lf"], t["Lr"], (", teplo %.4g W" % q) if q is not None else ""))
        if is_bad(t, q, f, case):
            out_["state"] = "diverged"
            break
        if start and it - n < start <= it:
            numerics(level)
        good, out_["from"], out_["sem"], out_["drift"] = settled(hist, skip, lim["avg"])
        if it >= least and good:
            out_["converged"] = True
            break
        if fresh and it - n < skip <= it and case is CASES[0]:
            MIDWAY[0] = it if save_base() else None          # kdyby vypocet divergoval az pozdeji
        if time.time() - t1 > t_limit:
            log("  casovy rozpocet teto rychlosti (%.1f h) vycerpan" % (t_limit / 3600.0))
            out_["budget"] = True
            break
    if out_["from"] is None and hist:            # malo iteraci (Test simulaci): vsechno po rozjezdu nebo pul prubehu
        before = [0] + [h["it"] for h in hist[:-1]]
        out_["from"] = next((i for i, b in enumerate(before) if b >= skip and i <= len(hist) - 3), len(hist) // 2)
        out_["sem"], out_["drift"] = quality(hist[out_["from"]:])
    out_.update(iterations=it, seconds=time.time() - t1, eval_s=eval_s)
    return out_


def summarize(case, r):
    """Prumery od vzorku r["from"] do vysledku pripadu."""
    h, rows = r["hist"][r["from"]:], r["rows"][r["from"]:]
    parts_ = {p: {q_: mean([f[p][q_] for f, _q in rows]) for q_ in ("fx", "fz", "my")} for p in PARTS_ORDER}
    tot = totals(parts_)
    band = {k: [min(x[k] for x in h), max(x[k] for x in h)] for k in ("D", "L", "Lf", "Lr")}
    std = {k: math.sqrt(mean([(x[k] - tot[k]) ** 2 for x in h])) for k in ("D", "L", "Lf", "Lr")}
    res = {"name": case["name"], "v": case["v"], "q": case["q"], "iterations": r["iterations"],
           "converged": r["converged"], "drift": r["drift"], "sem": r["sem"], "avg_samples": len(h),
           "avg_from": r["hist"][r["from"] - 1]["it"] if r["from"] else 0, "forces": parts_, "total": tot,
           "band": band, "std": std, "force_mode": FORCE_MODE[0], "seconds": round(r["seconds"], 1),
           "s_per_iter": round(r["seconds"] / max(1, r["iterations"]), 3), "nodes": NODES,
           "eval_s_per_iter": round(r["eval_s"] / max(1, r["iterations"]), 3)}
    if r.get("budget"):
        res["budget"] = True
    if ENERGY:
        qz = {z: mean([q_[z] for _f, q_ in rows if z in q_]) for z in HOT_ORDER}
        qz = {z: v for z, v in qz.items() if v is not None}
        _q, az = heat_zones()
        qq = [x["Q"] for x in h if x.get("Q") is not None]
        res["thermal"] = {"q_hot": sum(qz.values()) if qz else None, "q_zones": qz, "area_zones": az,
                          "area_hot_m2": sum(az.values()) if az else None, "t_inf": THERMAL["t_inf"],
                          "t_hot": THERMAL["t_hot"], "mode": "steady", "sum_fixed": True,
                          "q_osc": ((max(qq) - min(qq)) / mean(qq)) if qq and mean(qq) else None}
    fl = {}
    for n_, zs in list(IN_Z.items()) + list(OUT_Z.items()):
        fl[n_] = {"mdot": _query("mdot", zs), "ps": _query("avg", zs, "pressure")}
    if "predni" in PLANE_OK:
        fl["predni"] = {"ps": _query("avg", [PLANE_OK["predni"]], "pressure"),
                        "vel": _query("avg", [PLANE_OK["predni"]], "velocity-magnitude")}
    res["boundaries"] = fl
    return res


def solve_case(case, lim, t_limit, first, have_base, level):
    """Spocita rychlost, po divergenci znovu o stupen opatrneji (LEVELS). first = prvni rychlost (od inicializace, dalsi
    pokracuji z jejiho reseni), have_base = jeji reseni je ulozene v BASE, level = od ktereho stupne zacit.
    Vraci (vysledek run_speed, stupen, [neuspesne pokusy])."""
    tries, r, fresh = [], None, first
    for lev in range(level, len(LEVELS)):
        if tries:
            what = "divergoval" if r["state"] == "diverged" else "skoncil chybou"
            warn("%s: vypocet %s po %d iteracich - opakuji opatrneji (stupen %d)"
                 % (case["name"], what, r["iterations"], lev))
            t_limit = max(600.0, t_limit - r["seconds"])
            if FORCE_MODE[0] == "file":
                report_file("%s_%d" % (case["name"], lev + 1))
            improve_mesh()
            # od ulozeneho reseni, kdyz vypocet divergoval az dlouho po jeho ulozeni; jinak od zacatku
            late = first and MIDWAY[0] and r["iterations"] >= MIDWAY[0] + 40
            fresh = not ((have_base or late) and read_dat(BASE))
            if fresh:
                initialize()
        if tries or LEVELS[lev]["pmn"] != PMN["limit"]:
            PMN.update(limit=LEVELS[lev]["pmn"], way=poor_cells(LEVELS[lev]["pmn"]))
        r = run_speed(case, lim, t_limit, lev, bool(tries), fresh)
        if r["state"] == "ok":
            break
        MIDWAY[0] = MIDWAY[0] if fresh else None  # z ulozeneho reseni uz jednou divergoval
        tries.append({"level": lev, "iterations": r["iterations"], "state": r["state"]})
    return r, lev, tries


def try_careful():
    """Test simulaci: vyzkousi opatrne opakovani po divergenci (zlepseni site, numerika, rozjezd 1. radem), aby bylo
    jiste, ze ve Fluentu funguje drive, nez bude potreba. Vysledky uz jsou zapsane."""
    n0, t0 = len(PROBLEMS), time.time()
    out_ = {"ok": False, "improved": improve_mesh(1)}
    initialize()
    out_["pmn"] = poor_cells(LEVELS[1]["pmn"])
    done = []
    for first_order in (True, False):
        numerics(1, first_order, first_order)
        if iterate(15):
            f = forces()
            t = totals(f) if f else {}
            done.append(bool(f) and not is_bad(t, None, f, CASES[0]))
            if f:
                log("  zkouska opatrneho opakovani: odpor %.4f N" % t["D"])
    numerics(0)
    out_.update(ok=len(done) == 2 and all(done) and bool(out_["pmn"]), seconds=round(time.time() - t0, 1),
                problems=PROBLEMS[n0:])
    del PROBLEMS[n0:]
    SUMMARY["careful"] = out_
    log("Zkouska opatrneho opakovani: %s" % ("funguje" if out_["ok"] else "NEFUNGUJE %s" % out_))


def check_volume():
    """Objem site proti geometrii: kdyz tekutina natekla do karoserie, je vetsi o jeji objem."""
    v = fluid_volume()
    SUMMARY["volume_m3"] = v
    if not v:
        return
    extra = v - EXPECT["fluid_m3"]
    log("Objem tekutiny %.6g m3 (z geometrie %.6g), rozdil %+.1f %% objemu auta"
        % (v, EXPECT["fluid_m3"], 100.0 * extra / EXPECT["solid_m3"]))
    SUMMARY["volume_extra"] = extra / EXPECT["solid_m3"]
    if extra > 0.3 * EXPECT["solid_m3"]:
        stop("tekutina je i uvnitr karoserie (objem site o %.0f %% objemu auta vetsi) - sit ma diru"
             % (100.0 * extra / EXPECT["solid_m3"]))
    if extra < -0.3 * EXPECT["solid_m3"]:
        warn("objem tekutiny je o %.0f %% objemu auta mensi nez z geometrie - cast oblasti chybi"
             % (-100.0 * extra / EXPECT["solid_m3"]))


def check_fine():
    """Virice a steny vzduchove clony: kolik jejich plochy po obaleni v siti zustalo (0 = ztratily se)."""
    for n, want in FINE_MM2.items():
        a = _query("area", PART_Z[n]) if n in PART_Z else 0.0
        if a is None:
            continue
        SUMMARY.setdefault("fine_parts", {})[n] = a / (want * 1e-6)
        log("Plocha %s v siti: %.0f mm2, z geometrie %.0f mm2" % (n, a * 1e6, want))


def continue_from_first():
    """Cast: nacte reseni prvni rychlosti a sily z nej srovna s poslednim radkem ../results/forces.csv. False = neda se
    z nej pokracovat. Case je ulozeny i s numerikou stupne, na kterem prvni rychlost dobehla."""
    lev = LEVELS[START_LEVEL]
    NUMERICS.update(scale=lev["scale"], relax=lev["relax"])
    if not read_dat(BASE):
        return False
    want = {}
    try:
        with open(os.path.join("..", "results", "forces.csv")) as fh:
            head = fh.readline().strip().split(",")
            row = [ln for ln in fh if ln.startswith(START + ",")][-1].strip().split(",")
        for k, x in zip(head[2:], row[2:]):
            p, _sep, q_ = k.partition(":")
            if p in PARTS_ORDER:
                want.setdefault(p, {})[q_] = float(x)
        want = totals(want)
    except (OSError, ValueError, IndexError, KeyError) as e:
        log("  sily prvni rychlosti nejde precist (%s)" % str(e)[:120])
        want = {}
    f = forces()
    if not want or not f:
        log("Reseni %s nactene, sily se neoverily" % START)
        return True
    got = totals(f)
    off = max(abs(got[k] - want[k]) for k in ("D", "Lf", "Lr")) / max(abs(want["D"]), 1e-9)
    SUMMARY["start"] = {"from": START, "D": got["D"], "off": off}
    log("Reseni %s nactene: odpor %.4f N, sily se lisi nejvys o %.2f %% odporu" % (START, got["D"], 100.0 * off))
    if off < 0.02:
        return True
    warn("nactene reseni %s nesedi se silami jeho behu (rozdil %.1f %% odporu) - pocita se od zacatku"
         % (START, 100.0 * off))
    return False


def readback():
    """Okrajove podminky tak, jak je Fluent opravdu drzi (precteno zpet) - report testu je srovna se zadanim."""
    out_ = {}
    for kind, zs in (("velocity_inlet", [z for v in IN_Z.values() for z in v]),
                     ("pressure_outlet", [z for v in OUT_Z.values() for z in v]), ("wall", HOT_Z)):
        for z in zs:
            try:
                out_[z] = child(bc, kind)[z].get_state()
            except Exception as e:
                out_[z] = "nelze precist: %s" % str(e)[:200]
    SUMMARY["readback"] = json.loads(json.dumps(out_, default=str))


for zs in OUT_Z.values():
    for z in zs:
        set_outlet(z, 0.0)
for zs in IN_Z.values():
    for z in zs:
        set_velocity(z, CASES[0]["v"], True)
if ENERGY:
    set_hot_walls()
readback()
# stupen opatrnosti, na kterem dobehla prvni rychlost; na stejne siti plati i pro ostatni
START_LEVEL = next((c.get("level") or 0 for c in BEFORE.get("cases") or [] if c["name"] == START), 0)
at_base = PART and MESH_FILE.endswith(".cas.h5") and continue_from_first()
if not at_base:
    BASE = os.path.abspath("base.dat.h5")
    initialize()
    if check_scale():
        initialize()
    check_volume()
    check_fine()
make_planes()
if not PART:                                 # sit je pro vsechny rychlosti stejna, uklada ji jen prvni beh
    export_meshes()
    try:
        export_cuts()
    except Exception as e:
        log_exception("pri ukladani site v dalsich rovinach", e)
save_summary()
probe("po_inicializaci")

base_ok, level = at_base, START_LEVEL
SHARED_BASE = at_base                        # reseni patri prvnimu behu: nemazat, neprepisovat
for i_case, case in enumerate(CASES):
    first = i_case == 0 and not base_ok      # od zacatku
    lim = ITER["first"] if first else ITER["next"]
    left = BUDGET_S - SPENT - (time.time() - T0)
    # rychlosti, ktere jeste prijdou: i ty, ktere spocitaji zaroven jine behy, trvaji stejne dlouho jako po sobe
    rest = len(CASES if PART else ALL_CASES) - 1 - i_case
    weight = lim["max"] / float(lim["max"] + ITER["next"]["max"] * rest)
    t_limit = left * weight
    if (i_case or PART) and t_limit < 600:
        warn("%s se nepocital - vycerpany cas" % case["name"])
        SUMMARY.setdefault("skipped", []).append(case["name"])
        continue
    log("FAZE: Pripad %s (v = %g m/s, q = %.1f Pa, nejvys %.1f h)" % (case["name"], case["v"], case["q"],
                                                                     t_limit / 3600.0))
    if i_case and base_ok and not at_base:
        log("  pokracuje z reseni %s" % (START if SHARED_BASE else CASES[0]["name"]))
        read_dat(BASE)
    at_base = False
    for zs in IN_Z.values():
        for z in zs:
            if not set_velocity(z, case["v"], False):
                stop("rychlost na vstupu se nenastavila")
    if FORCE_MODE[0] == "file":
        report_file(case["name"])
    # na stejne siti plati stupen opatrnosti, na kterem dobehla predchozi rychlost
    r, lev, tries = solve_case(case, lim, t_limit, first, base_ok, level)
    if r["state"] != "ok":
        what = "divergoval" if r["state"] == "diverged" else "skoncil chybou"
        if first:
            stop("%s: vypocet %s i opatrne - bez prvni rychlosti nejde pokracovat" % (case["name"], what))
        warn("%s: vypocet %s i opatrne - tato rychlost nema platny vysledek" % (case["name"], what))
        SUMMARY["cases"].append({"name": case["name"], "v": case["v"], "q": case["q"], "diverged": True,
                                 "iterations": r["iterations"], "tries": tries})
        save_summary()
        continue
    level = lev
    res = summarize(case, r)
    res["level"] = level
    if tries:
        res["tries"] = tries
    SUMMARY["cases"].append(res)
    save_summary()                           # nejdriv vysledek, export uz ho nesmi ohrozit
    log("Pripad %s: %s po %d iteracich - odpor %.4f N, vztlak predni %.4f N, zadni %.4f N%s"
        % (case["name"], "ustaleno" if r["converged"] else "NEUSTALENO", r["iterations"], res["total"]["D"],
           res["total"]["Lf"], res["total"]["Lr"],
           (", teplo %.4g W" % res["thermal"]["q_hot"]) if (res.get("thermal") or {}).get("q_hot") else ""))
    log("  prumer od iterace %d, nejistota %s" % (res["avg_from"], ", ".join(
        "%s +-%.2f %%" % (k, 200.0 * r["sem"][k]) for k in ("D", "Lf", "Lr", "Q") if k in r["sem"]) or "nejde urcit"))
    if first:
        base_ok = save_base()
        at_base = True
    try:
        res["yplus"] = wall_yplus()
    except Exception as e:
        warn("y+ sten nejde zjistit (%s)" % e)
    t_exp = time.time()
    try:
        res["files"] = export_all(case["name"], first and not PART)
    except Exception as e:
        log_exception("pri exportu %s" % case["name"], e)
        warn("%s: export poli selhal (%s)" % (case["name"], str(e)[:150]))
    try:
        fn = export_flow(case["name"], case)
        if fn:
            res["files"] = (res.get("files") or []) + [fn]
    except Exception as e:
        log_exception("pri ukladani proudu %s" % case["name"], e)
        warn("%s: proud pro 3D se neulozil (%s)" % (case["name"], str(e)[:150]))
    log("Export %s: %.0f s, %s" % (case["name"], time.time() - t_exp, ", ".join(res.get("files") or [])))
    if first and not PART:
        write_data(os.path.join("results", case["name"]))
    else:
        write_dat(os.path.abspath(os.path.join("results", "%s.dat.h5" % case["name"])))
    save_summary()

if not SHARED_BASE:
    try:
        os.remove(BASE)
    except OSError:
        pass
if CSV["fh"]:
    CSV["fh"].close()
probe("konec")
SUMMARY["ok"] = any(not c.get("diverged") for c in SUMMARY["cases"])
save_summary()
if TEST.get("careful"):
    try:
        try_careful()
    except Exception as e:
        log_exception("pri zkousce opatrneho opakovani", e)
        SUMMARY["careful"] = {"ok": False, "problems": [str(e)[:300]]}
    save_summary()
log("HOTOVO (%.0f s)" % (time.time() - T0))
