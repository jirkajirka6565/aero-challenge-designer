"""Dávky CFD celého auta v tunelu: výběr návrhů z otevřeného projektu a příprava složek pro cluster. Vedle dávek aut
jsou dva testy: Test simulací (jedno auto zkráceně, jestli sedí nastavení) a Convergence study (stejné auto na třech
nebo čtyřech sítích). Vyhodnocují je car_test a car_study; nahrání, spuštění, stav a stažení obstarává cfd_batch
(společné s dávkami chladicích soustav).

Síť auta vzniká vždy na jednom uzlu a výpočet na něm běží, dokud se do jeho paměti vejde. Větší výpočet dostane skupinu
uzlů a běží přes všechny najednou; kolik jich potřebuje, říká estimate, a jak se zaškrtnuté uzly rozdělí, plan. Když je
uzlů víc než aut, počítají společně i auta, která by se vešla na jeden. Od SPLIT_FROM uzlů počítá celá skupina jen první
rychlost a další dvě potom běží zároveň, každá na polovině uzlů. Dokud dávka běží, drží worker.sh i uzly, které zrovna
čekají (HOLD). Místo uzlu, který už není volný, se vezme jiný (cb.replace_busy), a když síť vyjde větší než odhad, vezme
si výpočet další volný uzel sám (spare.txt).

Na Chronosu (sdílený /home):
  ~/SKODA/_auta/<návrh>/<dávka>/     jeden návrh: geometry/system.stl.gz, case.json, mesh.py, solve.py, run_item.sh,
                                     item.env (limity a paměť), po výpočtu mesh.msh.h5, log.*, results/
  ~/SKODA/_auta/_batch/<dávka>/      řízení dávky (batch.json, items.txt, worker.sh, claims/, workers/, STOP)
  ~/SKODA/_test_auta/<id>/           test (řízení i výpočty)
Lokálně: cfd_auta/<dávka>/ a cfd_auta_testy/<id>/; navíc geometry/auto.npz (povrch auta po dílech pro zobrazení
výsledků) a design.json (data návrhu v okamžiku odeslání) – ty se na cluster neposílají.
"""
import gzip
import hashlib
import heapq
import json
import math
import os
import re
import shutil
import time
from pathlib import Path

import numpy as np

from . import car_cfd as cc
from . import cfd_batch as cb
from . import cfd_test as ct
from . import cooling_cfd as cool
from . import exp_cfd as xc
from . import experiments as ex
from .cluster import ClusterError
from .cut import Cancelled

KIND = "auto"
LOCAL_ROOT = os.path.join(cb.APP_DIR, "cfd_auta")
TEST_ROOT = os.path.join(cb.APP_DIR, "cfd_auta_testy")
REMOTE_ROOT = cb.REMOTE_ROOT + "/_auta"
REMOTE_TEST = cb.REMOTE_ROOT + "/_test_auta"

# Síť: pět sítí stejného tvaru, sousední se liší měřítkem MESH_RATIO (buňky na povrchu i v objemu, úhly zakřivení, růst
# a první vrstva). Rozměry [mm]: povrch = nejmenší a největší buňka a úhel zakřivení; objem near / wake / far = okolí
# auta, úplav a širší okolí, zbytek tunelu max (vždy poloviny, protože hexcore zjemňuje po polovinách). Kola a jejich
# úplav, záď a příď mají buňky poloviční (cc.ZOOM), úzké kanály menší podle šířky (duct_size). U vířičů a clon jsou
# osminové a čtvrtinové (exp_cfd); do otisku recipe nepatří, protože aut bez nich se netýkají.
# Convergence study z 25. 12. 2026 (C1): chlazení se od jemné sítě nemění a extra jemné buňky v kanálech shodily
# výpočet, proto jsou kanály, hotend a první vrstva (SAME) na sítích jemnějších než jemná stejné jako na ní.
# Mezní vrstva: první buňka first (y+ ~ 1 při 45 m/s), poslední last % povrchové buňky; na jemnější síti je vrstev víc.
# layers_hexcore = vrstvy při záložní výplni (car_mesh.py). cells = počet buněk [mil.] běžného auta (C1), pro konkrétní
# ho odhadne mesh_cells. Jemnou síť unese jeden uzel, velmi jemnou dva, extra jemnou tři až čtyři.
MESH_RATIO = 1.27
FINE = {"body": (0.77, 3.8, 18.0), "wheels": (0.77, 2.8, 18.0), "ducts": (0.46, 1.95, 18.0), "hot": (0.23, 0.76, 18.0),
        "floor": (5.4, 16.5, 18), "walls": (13.4, 36.0, 18), "near": 3.8, "wake": 3.8, "far": 7.6, "max": 30.4,
        "growth": 1.3, "first": 0.0171, "last": 35.0}
SAME = ("ducts", "hot", "first")
MIN_CAP = {"ducts": 0.6, "hot": 0.32}   # s většími buňkami by obal slil dráty a štěrbiny uvnitř heatboxu
GROWTH_CAP = 1.4
NARROW = 9.9                            # užší kanál [mm] dostane menší buňky, na standardní síti aspoň 4 přes šířku


def _mesh(label, use, f, cells, layers, layers_hexcore):
    """Síť s buňkami f× většími než FINE (SAME: jen když je hrubší)."""
    at = lambda k: max(f, 1.0) if k in SAME else f                # noqa: E731
    out = {"label": label, "use": use, "cells": cells, "growth": min(round(1.0 + f * (FINE["growth"] - 1.0), 3),
                                                                    GROWTH_CAP), "gap": 2,
           "bl": {"first": round(at("first") * FINE["first"], 4), "layers": layers, "layers_hexcore": layers_hexcore,
                  "last": FINE["last"], "rate": 1.2}}
    for k in ("body", "wheels", "ducts", "hot", "floor", "walls"):
        lo, hi, angle = FINE[k]
        out[k] = (min(round(at(k) * lo, 3), MIN_CAP.get(k, 1e9)), round(at(k) * hi, 3),
                  angle if k in ("floor", "walls") else round(at(k) * angle, 1))
    for k in ("near", "wake", "far", "max"):
        out[k] = round(f * FINE[k], 3)
    return out


MESH_PRESETS = {"coarse": _mesh("Hrubá", "rychlá zkouška", MESH_RATIO ** 2, 2.0, 10, 8),
                "standard": _mesh("Standardní", "rychlé srovnání", MESH_RATIO, 3.5, 13, 10),
                "fine": _mesh("Jemná", "porovnání aut", 1.0, 6.2, 16, 12),
                "finest": _mesh("Velmi jemná", "ověření nejlepších", 1.0 / MESH_RATIO, 10.3, 18, 14),
                "extra": _mesh("Extra jemná", "čtyři uzly", MESH_RATIO ** -2, 17.2, 20, 15)}
DEFAULT_MESH = "fine"
TEST_MESH = "coarse"
STUDY_SLUG = {"coarse": "hruba", "standard": "standardni", "fine": "jemna", "finest": "velmi_jemna",
              "extra": "extra_jemna"}
# síť prvního Testu simulací (2,7 mil. buněk byl jeho odhad) – jen aby šly zobrazit jeho výsledky
OLD_MESHES = {"studie_hruba": {"label": "Hrubá", "use": "", "cells": 2.7, "body": (0.845, 4.225, 20.3)}}

# Odhad počtu buněk (mesh_cells) podle šesti hotových sítí: C1 na čtyřech sítích studie a testy Modelu A a C4. Kolik
# mnohoúhelníků má na jemné síti jedno kolo, vnitřek heatboxu a stěny tunelu, u karoserie a kanálů se spočítají z plochy
# a z délky hran, podél kterých jsou buňky nejmenší (EDGE: na karoserii [mm], u kanálu na milimetr jeho okrajů a ostrých
# hran). core = buňky v objemu mimo vrstvy a boxy ZOOM. POWER = s jakou mocninou měřítka sítě počty klesají.
EDGE = {"body": 8900.0, "duct": 2.8}
COUNT = {"wheel": 4750.0, "inside": 34700.0, "tunnel": 49900.0, "core": 1.0e6}
POWER = {"body": 1.41, "wheel": 1.72, "ducts": 1.78, "inside": 0.74, "tunnel": 1.92, "core": 2.92}
ZOOMED = (4.9e6, 1.226e5)               # objem [mm³] a povrch auta [mm²] v boxech ZOOM (u všech aut stejné na 10 %)
TIGHTENED = (1.3e5, 2.1e4)              # totéž v boxu jednoho těsného kola (cc.tight_wheels)

# Čas a paměť ze stejných výpočtů (12 jader na uzel). Iterace trvá na jednom uzlu SEC_PER_MCELL s na milion buněk
# a k tomu průměrně EVAL_S[0] + EVAL_S[1] · počet uzlů sekund vyhodnocení sil: každý dotaz na sílu totiž trvá tím déle,
# čím víc uzlů počítá (0,19 s na jednom, 0,8 s na deseti). Do 28. 12. 2026 se síly vyhodnocovaly pokaždé po dílech
# a trvalo to OLD_EVAL_S, na deseti uzlech víc než samotná iterace.
# Obsazená paměť uzlu = SYSTEM_GB (uzel sám, i když se na něm nic nepočítá) + FLUENT_GB (spuštěný Fluent bez sítě)
# + síť: GB_PER_MCELL na milion buněk a GB_PER_MFACE na milion jejich ploch.
# Přes víc uzlů má první z nich až o GROUP_GB víc než ostatní.
FACES_PER_CELL, SEC_PER_MCELL, EVAL_S, OLD_EVAL_S = 4.0, 5.8, (0.35, 0.15), (0.69, 0.38)
SYSTEM_GB, FLUENT_GB, GB_PER_MCELL, GB_PER_MFACE, GROUP_GB = 5.0, 5.5, 1.5, 0.76, 4.0
# Síťovač běží na jednom uzlu, i když výpočet potom počítá víc uzlů. Obsazená paměť toho uzlu = MESHER[0] + MESHER[1]
# na milion buněk (studie: 12 GB při 5,4 mil., 20 GB při 9,9 mil. a 28 GB při 18 mil.); největší síť má asi 31 mil.
MESHER = (6.4, 1.23)
TRANSITION = {"time": 1.25, "ram": 1.2}                  # Transition SST řeší o dvě rovnice víc
NODE_GB, SAFE_GB = 47.0, 44.0                            # paměť uzlu a kolik z ní smí být obsazeno
SMALL_NODES = {"n04": 39.0}                              # uzly s menší pamětí; před spuštěním se ještě ověří
# Výpočet přes N uzlů: paměť i počítání se mezi ně rozdělí rovným dílem a čas navíc zabere jejich spojení – LINK[0]
# a za každý uzel nad dva LINK[1]. Změřeno: dva až pět uzlů 19–25 %, deset uzlů 37 % (3,9 mil. buněk). Jedno auto
# dostane nejvýš MAX_GROUP uzlů a další uzel, jen když výpočet zkrátí aspoň o 2 % (MORE_NODES).
LINK, MAX_GROUP, MORE_NODES = (0.22, 0.02), 12, 0.98
# Od SPLIT_FROM uzlů se na všech počítá jen první rychlost a další dvě potom zároveň, každá na polovině uzlů: dvě menší
# skupiny ztratí na spojení míň než jedna velká. Test simulací to zkouší už od dvou uzlů.
SPLIT_FROM, TEST_SPLIT = 4, 2
WORTH = 0.95                                             # malá auta počítá skupina, jen když to celek zkrátí o 5 %
LIC_WAIT = 2 * 3600                                      # [s] jak dlouho výpočet počká na volné licence ANSYS

# Průběh výpočtu: první rychlost od začátku, další z jejího řešení. check = po kolika iteracích se postupně vyhodnotí
# síly (nestejně, aby se kmitání řešení nepotkalo s krokem vyhodnocení). Prvních skip iterací je rozjezd a do průměru
# nepatří, průměruje se všechno po něm, nejméně avg iterací. Hotovo je, když nejistota průměru (dvě směrodatné chyby)
# klesne pod tol (odpor), tol_l (vztlaky, obojí podíl odporu) a tol_q (teplo) – car_solve.settled.
# Studie: rozjezd trval na všech sítích ~250 iterací, potom řešení kmitá s periodou 20–70 iterací. Podle tohoto
# pravidla by výpočty skončily po 450–510 iteracích a odpor by se od dlouhého průměru lišil nejvýš o 0,4 %, vztlaky
# a teplo o 0,7 %. Další rychlosti se v testech přizpůsobily do 30 iterací, proto mají rozjezd kratší.
CHECK = [8, 9, 6, 7, 5, 11, 10]
ITER = {"check": CHECK, "tol": 0.01, "tol_l": 0.015, "tol_q": 0.02,
        "first": {"max": 900, "min": 450, "skip": 250, "avg": 200},
        "next": {"max": 450, "min": 230, "skip": 80, "avg": 150}}
TEST_ITER = {"check": CHECK, "tol": 0.01, "tol_l": 0.015, "tol_q": 0.02,
             "first": {"max": 200, "min": 200, "skip": 80, "avg": 120},
             "next": {"max": 80, "min": 80, "skip": 30, "avg": 50}}
# studie: rozdíly mezi sítěmi jsou jen pár procent, proto průměruje déle než dávka aut
STUDY_ITER = {"check": CHECK, "tol": 0.006, "tol_l": 0.01, "tol_q": 0.01,
              "first": {"max": 1000, "min": 600, "skip": 250, "avg": 350}, "next": ITER["next"]}
TEST = {"probe": True, "careful": True}      # zapsat nastavení Fluentu, zkusit i opatrné opakování po divergenci
VISC_RATIO = 5.0                 # poměr turbulentní a molekulární viskozity na vstupu
# Oprava SST na zakřivení proudnic (Spalart, Shur; Fluent curvature correction): bez ní model tlumí podélné víry – za
# vířiči, ze zádě a z kol – rychleji než měření. Mají ji všechna auta, jinak by nešla porovnat.
CURVATURE = True
CUT_STEP = 20.0                  # rozestup rovin [mm], ve kterých výpočet uloží síť pro 3D zobrazení
# limity uzlu: síť [s] na jeden pokus, výpočet [s] a rezerva na export; po stall s bez výpisu při nečinném uzlu se
# síť ukončí a zkusí opatrněji (síťovač se u prizmat občas zasekne). Pokusy jsou čtyři, každý o stupeň opatrnější.
# Objemová síť vzniká na jednom jádru a nic přitom nevypisuje (~180 s na milion buněk), proto je u velkých sítí
# potřeba čekat déle: STALL = [s], [s na milion buněk].
# silent = výpočet, který tak dlouho nic nevypíše (a uzel přitom nic nepočítá), se ukončí.
LIMITS = {"silent": 3600, "mesh": 4 * 3600, "solve": 34 * 3600, "reserve": 3 * 3600, "stall": 1500, "tries": 4}
STALL = (600, 330)
TEST_LIMITS = {"silent": 1800, "mesh": int(1.5 * 3600), "solve": 6 * 3600, "reserve": 1800, "stall": 1200, "tries": 4}


def mesh_preset(name):
    return MESH_PRESETS.get(name) or OLD_MESHES.get(name) or MESH_PRESETS[DEFAULT_MESH]


def recipe():
    """Otisk velikostí sítí. Každá dávka si ho ukládá, aby bylo poznat, že se sítě od té doby změnily."""
    what = [MESH_PRESETS, NARROW, cc.SLIT, cc.TIGHT, cc.ZOOM, cc.WAKE, xc.RECIPE]
    return hashlib.md5(json.dumps(what, sort_keys=True).encode()).hexdigest()[:8]


def recipe_of(batch):
    """Otisk sítí, se kterými dávka vznikla; "" = před 26. 12. 2026 (tehdy ho ukládal jen test, a to jinde)."""
    return batch.get("recipe") or (batch.get("test") or {}).get("recipe") or ""


def item_mesh(batch, slug_):
    """Jméno sítě, na které se auto v dávce počítá (ve studii má každé jinou)."""
    it = next((i for i in batch["items"] if i["slug"] == slug_), {})
    return it.get("mesh") or batch.get("mesh")


KIND_NAME = {"test": "Test simulací", "study": "Convergence study", "": "Dávka"}


def kind(batch):
    """Druh dávky: "test" (Test simulací), "study" (Convergence study) nebo "" (dávka aut); jména v KIND_NAME."""
    return "test" if batch.get("test") else "study" if batch.get("study") else ""


# ------------------------------------------------------------------ odhad
def iterations(iters, n_speeds, key="max"):
    """Počet iterací jednoho auta: nejvýš ("max"), nebo když se každá rychlost ustálí hned ("min")."""
    return iters["first"][key] + iters["next"][key] * max(0, n_speeds - 1)


def _solver_s(cells, nodes):
    link = LINK[0] + LINK[1] * (nodes - 2) if nodes > 1 else 0.0
    return SEC_PER_MCELL * cells / nodes * (1.0 + link)


def iteration_s(cells, nodes=1, pace=1.0):
    """Odhad doby jedné iterace [s] na síti s cells mil. buněk (12 jader na uzel) i s podílem vyhodnocení sil. pace =
    kolikrát déle než obvykle trvá samotné počítání."""
    return pace * _solver_s(cells, nodes) + EVAL_S[0] + EVAL_S[1] * nodes


def _slower(s):
    """Kolikrát déle než u _solver_s se počítá s nastavením s (počet jader, model turbulence)."""
    return 12.0 / max(1, s["np"]) * (TRANSITION["time"] if s["turb"] == "sst-transition" else 1.0)


def pace_of(setup, seconds, cells, nodes=1, eval_s=None):
    """Kolikrát se změřené iterace (seconds na síti s cells mil. buněk) počítaly déle než podle odhadu – pace pro
    estimate. eval_s = kolik z toho zabralo vyhodnocení sil; výpočty do 28. 12. 2026 to nezapisovaly."""
    if eval_s is None:
        eval_s = OLD_EVAL_S[0] + OLD_EVAL_S[1] * nodes
    return max(float(seconds) - eval_s, 0.1) / (_solver_s(cells, nodes) * _slower(cc.merged_setup(setup)))


def duct_size(m, width):
    """(nejmenší, největší) buňka [mm] sítě m na stěně kanálu, který má v úzkých místech šířku width [mm]."""
    hi = m["ducts"][1] * min(1.0, max(width, 3.0) / NARROW)
    return round(min(m["ducts"][0], 0.5 * hi), 3), round(hi, 3)


def _polygons(area, edge, size):
    """Kolik buněk by na jemné síti měl povrch s plochou area [mm²]: size = (nejmenší, největší) buňka; nejmenší jsou
    podél hran délky edge [mm] a na obě strany od nich rostou."""
    lo, hi = size[:2]
    return (area / hi ** 2 + 2.0 * edge * (1.0 / lo - 1.0 / hi - (hi - lo) / hi ** 2) / (FINE["growth"] - 1.0)) / 0.866


def _inside(a, b):
    """Leží kvádr a celý v kvádru b?"""
    return all(b[i] <= a[i] and a[i + 3] <= b[i + 3] for i in range(3))


def mesh_cells(geo, mesh):
    """Odhad počtu buněk [mil.] konkrétního auta (geometrie z cc.build_geometry) na síti mesh: nejvíc ho mění délka
    a šířka kanálů, těsná mezera kolem kol a heatbox."""
    m, area, wheels = mesh_preset(mesh), geo["areas"], len(geo["wheels"])
    near, stack, base = m["near"], m["bl"]["layers"] + 2.2, MESH_PRESETS["fine"]    # vrstvy a mnohostěny nad nimi
    f = {k: near / FINE["near"] for k in POWER}
    f["ducts"], f["inside"] = [m["ducts"][i] / FINE["ducts"][i] for i in (0, 1)]
    n = {"body": 1.053 * _polygons(sum(area.get(z, 0.0) for z in ("car_body", "car_plate", "car_payload")),
                                   EDGE["body"], FINE["body"]),
         "wheel": wheels * COUNT["wheel"], "inside": COUNT["inside"] if geo["cooling"] else 0.0,
         "ducts": 0.907 * sum(_polygons(area[z], EDGE["duct"] * d["edge"], duct_size(base, d["width"]))
                              for z, d in geo["ducts"].items()),
         "tunnel": COUNT["tunnel"]}
    out = stack * sum(v * f[k] ** -POWER[k] for k, v in n.items()) + COUNT["core"] * f["core"] ** -POWER["core"]

    def finer(what, size, than, times=1):
        """Buňky navíc v boxech s objemem a povrchem what, když jsou v nich buňky size místo than."""
        return times * (what[0] * (size ** -3 - than ** -3) + stack * what[1] / 0.866 * (size ** -2 - than ** -2))
    out += finer(ZOOMED, near / 2.0, near)
    out += finer(TIGHTENED, near / 4.0, near / 2.0, wheels) if cc.tight_wheels(geo) else 0.0
    # vířiče a clona: buňky na lamelách a jemnější místa kolem nich, každé proti tomu, co by v něm bylo jinak
    if geo.get("vane_cell"):
        out += stack * _polygons(area[cc.VG_ZONE], 0.75 * area[cc.VG_ZONE], geo["vane_cell"])
    fine = [{"box": z["box"], "size": near / 2.0 ** z["level"]} for z in geo.get("zoom") or ()]
    usual = cc.refinement(dict(geo, zoom=()), m) + fine if fine else ()
    for z, own in zip(geo.get("zoom") or (), fine):
        c = [0.5 * (z["box"][i] + z["box"][i + 3]) for i in range(3)]
        than = min([r["size"] for r in usual if all(r["box"][i] <= c[i] <= r["box"][i + 3] for i in range(3))
                    and r["size"] > own["size"] + 1e-6] + [near])
        out += 0.0 if any(r["size"] < own["size"] + 1e-6 and r is not own and _inside(own["box"], r["box"])
                          for r in usual) else finer((z["free"], z["area"]), own["size"], than)
    return out / 1e6


def node_ram(grow, nodes, own=SYSTEM_GB + FLUENT_GB):
    """Obsazená paměť [GB] nejplnějšího z uzlů, když výpočet potřebuje grow GB na síť a own GB na každém uzlu navíc."""
    return own + grow / nodes + (GROUP_GB if nodes > 1 else 0.0)


def nodes_for(grow, own=SYSTEM_GB + FLUENT_GB):
    """Na kolik uzlů se výpočet musí rozdělit, aby se vešel do paměti."""
    return next((k for k in range(1, 9) if node_ram(grow, k, own) <= SAFE_GB), 9)


def estimate(setup, mesh=None, iters=None, nodes=1, cells=None, split=SPLIT_FROM, pace=1.0):
    """Odhad jednoho auta: {"cells" [mil.], "nodes" (na kolika uzlech výpočet běží – aspoň tolik, aby se vešel do
    paměti), "half" (na kolika uzlech se počítá každá z dalších rychlostí, když běží zároveň; 0 = po sobě), "mesh_h",
    "first_h" (první rychlost), "solve_h", "hours", "hours_min", "ram_gb" (obsazená paměť každého uzlu), "mesh_gb"
    (paměť uzlu, na kterém vzniká síť)}. first_h, solve_h a hours platí pro nejvyšší počet iterací, hours_min pro
    nejnižší (výpočet skončí, jakmile se ustálí).
    cells = počet buněk [mil.] konkrétního auta (mesh_cells), None = běžné auto; split = od kolika uzlů se další
    rychlosti počítají zároveň; pace = kolikrát déle než obvykle se iterace počítají (pace_of)."""
    s = cc.merged_setup(setup)
    iters = iters or ITER
    n, k = float(cells or mesh_preset(mesh or s["mesh"])["cells"]), len(s["speeds"])
    more = TRANSITION["ram"] if s["turb"] == "sst-transition" else 1.0
    grow = (GB_PER_MCELL + GB_PER_MFACE * FACES_PER_CELL) * more * n
    nodes = max(int(nodes), nodes_for(grow))
    pace *= _slower(s)
    half = nodes // 2 if k > 2 and nodes >= split and node_ram(grow, nodes // 2) <= SAFE_GB else 0
    mesh_h = (200.0 + 185.0 * n) / 3600.0

    def run(on, its, speeds):          # načtení a nastavení sítě, iterace a po každé rychlosti výpis celého objemu
        return (60.0 + (70.0 + 36.0 * speeds) * n + iteration_s(n, on, pace) * its) / 3600.0

    def solve(key):                                                             # (první rychlost, další rychlosti)
        first, rest = iters["first"][key], iters["next"][key]
        one = run(nodes, first, 1)
        return one, (run(half, rest * (k - 2), k - 2) if half else run(nodes, first + rest * (k - 1), k) - one)
    first, rest = solve("max")
    return {"cells": n, "nodes": nodes, "half": half, "s_per_iter": iteration_s(n, nodes, pace),
            "iterations": iterations(iters, k), "mesh_h": mesh_h, "first_h": first, "solve_h": first + rest,
            "hours": mesh_h + first + rest, "hours_min": mesh_h + sum(solve("min")), "ram_gb": node_ram(grow, nodes),
            "mesh_gb": MESHER[0] + MESHER[1] * n}


def node_gb(est, first=True):
    """Jakou paměť [GB] musí mít uzel, aby na něj výpočet mohl; first = uzel, na kterém vzniká i síť (MEM_GB
    v item.env)."""
    return math.ceil(max(est["ram_gb"], est["mesh_gb"] if first else 0.0)) + 2


# ------------------------------------------------------------------ rozdělení uzlů
def job(slug_, setup, mesh=None, iters=None, nodes=1, cells=None, split=SPLIT_FROM):
    """Výpočet pro plan: {"slug", "cells" [mil.], "nodes" (kolik uzlů nejméně potřebuje), "gb" (jakou paměť musí mít
    první z nich), "ram" {počet uzlů: jakou musí mít ostatní}, "hours" {počet uzlů: (nejméně, nejvýš)}}."""
    least = estimate(setup, mesh, iters, nodes, cells)["nodes"]
    est = {k: estimate(setup, mesh, iters, k, cells, split) for k in range(least, max(least, MAX_GROUP) + 1)}
    return {"slug": slug_, "cells": est[least]["cells"], "nodes": least, "gb": node_gb(est[least]),
            "ram": {k: node_gb(e, False) for k, e in est.items()},
            "hours": {k: (e["hours_min"], e["hours"]) for k, e in est.items()}}


def too_big(j):
    """Síť výpočtu by se už při vzniku nevešla do paměti žádného uzlu."""
    return j["gb"] > NODE_GB


def timeline(jobs, groups, every=False, i=1, memory=None):
    """Průběh dávky: {slug: (na kolika uzlech se výpočet počítá, za kolik hodin skončí)}. Výpočty se berou jako ve
    worker.sh: skupina bere ty, které se na jeden uzel nevejdou (every = všechny), a když už pro ni žádný není, berou si
    její uzly ostatní po jednom. Uzel s malou pamětí velký výpočet nevezme (memory jako ve weak_nodes). i = 0 nejkratší
    doba výpočtů, 1 nejdelší."""
    left, out = list(jobs), {}
    free = [(0.0, k, list(g)) for k, g in enumerate(groups)]             # (odkdy je volná, pořadí, uzly)
    while free and left:
        t, k, g = heapq.heappop(free)
        n = len(g)
        at = next((a for a, j in enumerate(left)
                   if (n == 1 or every or j["nodes"] > 1) and fits(j, g, memory)), None)
        if at is not None:
            j = left.pop(at)
            end = t + j["hours"][min(n, max(j["hours"]))][i]
            out[j["slug"]] = n, end
            heapq.heappush(free, (end, k, g))
        elif n > 1:
            for node in g:
                heapq.heappush(free, (t, k, [node]))
    return out


def finish(jobs, groups, every=False, memory=None):
    """Za kolik hodin (nejméně, nejvýš) budou všechny výpočty hotové."""
    return tuple(max((t for _n, t in timeline(jobs, groups, every, i, memory).values()), default=0.0) for i in (0, 1))


def memory_of(node, memory=None):
    """Paměť uzlu [GB]: změřená v memory = {uzel: GB}, jinak podle SMALL_NODES."""
    return (memory or SMALL_NODES).get(node, NODE_GB)


def weak_nodes(jobs, nodes, memory=None):
    """Uzly, které mají na výpočty přes víc uzlů málo paměti (memory viz memory_of). Přidat se můžou jen k větší
    skupině, kde na každý uzel připadne menší díl (own_groups)."""
    need = max((j["gb"] for j in jobs if j["nodes"] > 1), default=0)
    return [n for n in nodes if memory_of(n, memory) < need]


def fits(j, nodes, memory=None):
    """Má na výpočet j dost paměti tolik z uzlů nodes, kolik jich potřebuje?"""
    have = sorted((memory_of(n, memory) for n in nodes), reverse=True)
    return bool(have) and have[0] >= j["gb"] and any(
        k <= len(have) and have[k - 1] >= gb for k, gb in j["ram"].items())


def pick_nodes(needs, nodes, memory=None):
    """Každému požadavku z needs (GB) nejslabší uzel, který mu stačí, od nejnáročnějšího: [uzel nebo None, …]."""
    rest, out = sorted(nodes, key=lambda n: memory_of(n, memory)), [None] * len(needs)
    for i in sorted(range(len(needs)), key=lambda i: -needs[i]):
        out[i] = next((n for n in rest if memory_of(n, memory) >= needs[i]), None)
        if out[i] is not None:
            rest.remove(out[i])
    return out


def own_groups(jobs, nodes, memory=None, pair=True):
    """Každý výpočet má svou skupinu uzlů: nejdřív tolik, kolik nutně potřebuje, a zbylé uzly dostává po jednom vždycky
    ten, který by skončil poslední (dokud ho další uzel zkrátí aspoň o 2 %). Čím větší skupina, tím menší díl sítě na
    uzel připadne, takže se k ní může přidat i uzel s menší pamětí; první uzel síť i vytváří, ten ji mít musí.
    pair=False: výpočty, které se vejdou na jeden uzel, na něm zůstanou. None = tolik uzlů není."""
    size = [j["nodes"] for j in jobs]

    def share():
        who = [(k, j["gb"] if i == 0 else j["ram"][size[k]]) for k, j in enumerate(jobs) for i in range(size[k])]
        got, same, groups = pick_nodes([gb for _k, gb in who], nodes, memory), {}, []
        if None in got:
            return None
        for i, n in enumerate(got):
            same.setdefault(memory_of(n, memory), []).append(i)
        for at in same.values():       # uzly se stejnou pamětí se rozdají, jak jdou v nodes (rychlé karty k sobě)
            for i, n in zip(at, sorted((got[i] for i in at), key=list(nodes).index)):
                got[i] = n
        for k, j in enumerate(jobs):
            mine = sorted((n for n, (q, _gb) in zip(got, who) if q == k), key=list(nodes).index)
            first = next(n for n in mine if memory_of(n, memory) >= j["gb"])
            groups.append([first] + [n for n in mine if n != first])
        return groups
    out = share()
    grow = [k for k, j in enumerate(jobs) if pair or j["nodes"] > 1] if out else []
    while grow:
        k = max(grow, key=lambda k: (jobs[k]["hours"][size[k]][1], -k))
        now, more = jobs[k]["hours"][size[k]][1], jobs[k]["hours"].get(size[k] + 1)
        size[k] += 1
        bigger = share() if more is not None and more[1] <= MORE_NODES * now else None
        if bigger is None:
            size[k] -= 1
            grow.remove(k)
        out = bigger or out
    return out


def plan(jobs, nodes, memory=None, pair=True):
    """Rozdělí uzly mezi výpočty: {"groups" [[první uzel, další…], …], "every" (skupiny počítají i výpočty, které by se
    vešly na jeden uzel), "on" {slug: na kolika uzlech}, "hours" (nejméně, nejvýš) do konce, "wait" [výpočty, které
    potřebují víc uzlů nebo víc paměti, než je k dispozici]}.

    Výpočet, který se do paměti jednoho uzlu nevejde, dostane skupinu, kam nepatří uzly s málo pamětí (weak_nodes). Když
    je uzlů víc než výpočtů, rozdělí se mezi ně všechny (own_groups); pair=False (výpočet přes víc uzlů nefunguje) to
    dovolí jen těm, které to nutně potřebují. Jinak si každý uzel bere výpočty sám: postupně na všech uzlech by dávka
    trvala déle. Vybere se rozdělení, které skončí nejdřív, a ze stejně dlouhých to s dřívějšími výsledky."""
    weak = weak_nodes(jobs, nodes, memory)
    strong = [n for n in nodes if n not in weak]
    todo = [j for j in jobs if j["nodes"] <= max(1, len(strong)) and fits(j, nodes, memory)]
    sizes = sorted((j["nodes"] for j in todo if j["nodes"] > 1), reverse=True)                # nejmenší skupiny
    small = sorted((j["gb"] for j in todo if j["nodes"] == 1), reverse=True)                  # paměť pro ostatní
    n_small, own, best = len(small), own_groups(todo, nodes, memory, pair), None
    ways = [(own, any(len(g) > j["nodes"] == 1 for g, j in zip(own, todo)))] if own else []   # [(skupiny, every)]
    for k in range(1, len(sizes) + 1) if sizes else (0,):
        if sum(sizes[:k]) > len(strong):
            break
        rest = [n for n in nodes if n not in strong[:sum(sizes[:k])]]
        good = [gb for gb in small if any(memory_of(n, memory) >= gb for n in rest)]
        most = min(len(good), len(rest))
        for single in range(most + 1) if k else (most,):
            groups = [strong[sum(sizes[:i]):sum(sizes[:i + 1])] for i in range(k)]
            alone = [n for n in pick_nodes(good[:single], rest, memory) if n]        # radši ty, které do skupiny nesmí
            for n in [n for n in rest if n not in alone and n not in weak]:
                g = min(groups, key=len, default=None)
                if g and len(g) < MAX_GROUP:
                    g.append(n)
            ways.append((groups + [[n] for n in alone], False))

    def ends(line):                                              # kdy skončí celek a v průměru jeden výpočet
        t = [t for _n, t in line.values()]
        return (max(t), sum(t) / len(t)) if t and len(t) == len(todo) else (math.inf, math.inf)
    for groups, every in ways:
        line = timeline(todo, groups, every, memory=memory)
        if pair and n_small and not every:                       # malé výpočty společně, jen když to celek zkrátí
            both = timeline(todo, groups, True, memory=memory)
            if ends(both)[0] <= WORTH * ends(line)[0]:
                line, every = both, True
        rank = tuple(round(t, 2) for t in ends(line)) + (sum(map(len, groups)),)
        if groups and rank[0] < math.inf and (best is None or rank < best[0]):
            best = rank, groups, every, {k: n for k, (n, _t) in line.items()}
    _rank, groups, every, on = best or (None, [], False, {})
    return {"groups": groups, "every": every, "on": on, "hours": finish(todo, groups, every, memory),
            "wait": [j["slug"] for j in jobs if j not in todo]}


def nodes_text(groups):
    """Uzly do textu: skupina, která počítá společně, je spojená znaménkem plus – "n03 + n04, n05"."""
    return ", ".join(" + ".join(g) for g in groups)


def used_nodes(batch):
    """Uzly, na kterých se dávka spustila, do textu (nodes_text)."""
    groups = batch.get("groups") or []
    known = {n for g in groups for n in g}
    return nodes_text([[n] for n in batch.get("nodes") or [] if n not in known] + groups)


# ------------------------------------------------------------------ návrhy
def candidates(ctrl):
    """Auta z otevřeného projektu: konec každé větve a aktuální krok každého modelu, i bez kanálů."""
    return cb.candidates(ctrl, channels=False)


design_of = cb.design_of


def rule_problems(design, platform):
    """Porušená pravidla soutěže [(úroveň "fail" / "warn", název, hodnota)]; auto se spočítá i tak."""
    from . import rules
    return [(r.status, r.title, r.value) for r in rules.check(design, platform) if r.status != rules.OK]


# ------------------------------------------------------------------ geometrie na disk
def _check(cancel):
    """Uživatel přípravu mezitím zrušil?"""
    if cancel is not None and cancel():
        raise Cancelled()


_FACET = (" facet normal %.5e %.5e %.5e\n  outer loop\n   vertex %.4f %.4f %.4f\n   vertex %.4f %.4f %.4f\n"
          "   vertex %.4f %.4f %.4f\n  endloop\n endfacet\n")


def write_stl_gz(parts, path, cancel=None):
    """Komprimovaný ASCII STL s bloky `solid` = jména zón [mm, na 0,1 µm]. Vrací [(zóna, typ, plocha mm²)]."""
    out = []
    with gzip.open(path, "wt", encoding="ascii", newline="\n", compresslevel=4) as fh:
        for zone, typ, poly in parts:
            P, F = cc.tris_of(poly)
            P = np.round(P, 4) + 0.0
            T = P[F]
            N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
            L = np.linalg.norm(N, axis=1)
            ok = L > 1e-9                        # trojúhelníky, které zaokrouhlením zmizely
            if not ok.any():
                continue
            rows = np.concatenate([N[ok] / L[ok, None], T[ok].reshape(-1, 9)], axis=1).tolist()
            fh.write("solid %s\n" % zone)
            for i in range(0, len(rows), 20000):
                _check(cancel)
                fh.write("".join([_FACET % tuple(r) for r in rows[i:i + 20000]]))
            fh.write("endsolid %s\n" % zone)
            out.append((zone, typ, float(L[ok].sum() / 2.0)))
    return out


def save_surface(geo, path):
    """Povrch auta po zónách (bez tunelu) pro zobrazení výsledků: points, tris, zone (číslo), names."""
    Ps, Fs, Zs, names, base = [], [], [], [], 0
    for zone, _t, poly in geo["parts"]:
        if zone in cc.TUNNEL_ZONES:
            continue
        P, F = cc.tris_of(poly)
        Ps.append(P.astype(np.float32))
        Fs.append((F + base).astype(np.int32))
        Zs.append(np.full(len(F), len(names), np.int16))
        names.append(zone)
        base += len(P)
    np.savez_compressed(path, points=np.vstack(Ps), tris=np.vstack(Fs), zone=np.concatenate(Zs),
                        names=np.array(names))


def write_geometry(geo, folder, cancel=None):
    """Zapíše geometrii auta do folder/geometry a vrátí [(zóna, typ, plocha mm²)]. Podruhé (stejné auto na jiné síti)
    ji jen zkopíruje."""
    dst = os.path.join(folder, "geometry")
    src, parts = geo.get("written") or ("", None)
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)
        return parts
    os.makedirs(dst, exist_ok=True)
    parts = write_stl_gz(geo["parts"], os.path.join(dst, "system.stl.gz"), cancel)
    save_surface(geo, os.path.join(dst, "auto.npz"))
    geo["written"] = (dst, parts)
    return parts


# ------------------------------------------------------------------ parametry skriptů
def _size(t):
    return {"min": t[0], "max": t[1], "angle": t[2]}


def zone_kind(zone, hot):
    """Druh povrchu pro velikost sítě."""
    if zone == "tun_floor":
        return "floor"
    if zone in cc.TUNNEL_ZONES:
        return "walls"
    if zone in hot:
        return "hot"
    if zone in ("car_body", "car_payload", "car_plate"):
        return "body"
    if zone in ("car_holder", "car_wheels_f", "car_wheels_r"):
        return "wheels"
    return "ducts"


def mesh_params(cand, geo, stl_parts, hot, preset):
    m = mesh_preset(preset)
    own = {z: duct_size(m, d["width"]) + m["ducts"][2:] for z, d in geo["ducts"].items()}
    if geo.get("vane_cell"):
        own[cc.VG_ZONE] = tuple(geo["vane_cell"]) + m["body"][2:]
    parts = [{"name": z, "type": t, "size": _size(own.get(z) or m[zone_kind(z, hot)])} for z, t, _a in stl_parts]
    return {"CASE": cand["slug"], "STL_FILE": "geometry/system.stl", "MESH_FILE": "mesh.msh.h5", "PARTS": parts,
            "SIZE": {"min": min(p["size"]["min"] for p in parts), "max": m["max"], "growth": m["growth"],
                     "gap": m["gap"]},
            "BL": dict(m["bl"]), "REFINE": cc.refinement(geo, m),
            "MATERIAL_POINT": [float(v) for v in geo["point"]], "VOLUME_FILL": "poly-hexcore",
            "AREA_CAR": round(sum(a for z, _t, a in stl_parts if z not in cc.TUNNEL_ZONES), 1)}


GRID_CELLS = 1.5e6                       # nejvíc políček v mřížce kanálů (paměť uzlu, velikost souboru)
GRID_ALL = 4.0e6                         # totéž i s nevyužitými mezi nimi (paměť aplikace)


def _cubes_volume(T, h=4.0):
    """Společný objem krychlí T [[x, y, z, polovina hrany], …] [mm³], v rastru h."""
    lo = (T[:, :3] - T[:, 3:]).min(axis=0)
    use = np.zeros(np.ceil(((T[:, :3] + T[:, 3:]).max(axis=0) - lo) / h).astype(int) + 1, bool)
    for a, b in zip(np.floor((T[:, :3] - T[:, 3:] - lo) / h).astype(int),
                    np.ceil((T[:, :3] + T[:, 3:] - lo) / h).astype(int)):
        use[a[0]:b[0], a[1]:b[1], a[2]:b[2]] = True
    return float(use.sum()) * h ** 3


def flow_grids(geo, box_flow, m):
    """Mřížky, na které výpočet uloží proud pro 3D zobrazení (car_flow, FlowGrid v car_solve.py). Políčko je stejně
    velké jako buňky sítě v daném místě (car_cfd.refinement), takže v proudu do každého padne aspoň jeden uzel; na
    nejjemnějších sítích je větší, mřížka by jinak měla moc políček. V m."""
    def grid(name, lo, hi, h, **more):
        n = np.ceil((np.asarray(hi, float) - lo) / h - 1e-6).astype(int)
        return dict({"name": name, "lo": [round(float(v) * 1e-3, 6) for v in lo], "h": round(h * 1e-3, 6),
                     "n": [int(k) for k in n]}, **more)
    ref = {r["name"]: r["box"] for r in cc.refinement(geo, m)}
    car, wake, near = ref["ref_car"], ref["ref_wake"], max(m["near"], 2.8)
    y = min(car[4], wake[4]) - 1.0
    out = [grid("near", [car[0] + 1.0, -y, geo["box"]["z0"]],
                [min(geo["bounds"][1][0] + 180.0, wake[3] - 1.0), y, min(car[5], wake[5]) - 1.0], near),
           grid("far", box_flow[0], box_flow[1], 2.0 * near)]
    # úzké kanály mají menší buňky, a proto i vlastní mřížku
    size = {z: duct_size(m, d["width"])[1] for z, d in geo["ducts"].items()}
    slit = [z for z in size if size[z] < 0.75 * m["ducts"][1]]
    for name, zones, h in (("duct", [z for z in geo["flow_tubes"] if z not in slit], m["ducts"][1]),
                           ("slit", slit, min([size[z] for z in slit], default=0.0))):
        T = np.asarray([t for z in zones for t in geo["flow_tubes"][z]], float)
        if len(T):
            h = max(1.25 * h, 1.0, (_cubes_volume(T) / GRID_CELLS) ** (1.0 / 3.0))
            out.append(grid(name, (T[:, :3] - T[:, 3:]).min(axis=0), (T[:, :3] + T[:, 3:]).max(axis=0), h,
                            cubes=[[round(v * 1e-3, 5) for v in t] for t in T.tolist()]))
    # víry za vířiči, proud z clony a ústí kanálů jsou menší než políčka kolem auta
    for name, part in (("vg", 4.0), ("jet", 4.0), ("mouth", 2.0)):
        B = np.asarray([z["box"] for z in geo.get("zoom") or () if z["kind"] == name], float)
        if len(B):
            lo, hi = B[:, :3].min(axis=0), B[:, 3:].max(axis=0)
            h = max(m["near"] / part, 1.0, (np.prod(B[:, 3:] - B[:, :3], axis=1).sum() / GRID_CELLS) ** (1.0 / 3.0),
                    ((hi - lo).prod() / GRID_ALL) ** (1.0 / 3.0))
            out.append(grid(name, lo, hi, h, boxes=[[round(v * 1e-3, 5) for v in b] for b in B.tolist()]))
    return out


def mesh_cuts(geo, planes):
    """Roviny, ve kterých výpočet uloží síť pro 3D zobrazení: [[osa 0–2, poloha [m]]]. Příčné od předku až za auto,
    podélné a vodorovné přes auto a jeho okolí, vždy po CUT_STEP, a středy heatboxu. Řezy planes síť mají i bez toho."""
    lo, hi = [np.asarray(v, float) for v in geo["bounds"]]
    hb, z0 = geo.get("hb_frame"), geo["box"]["z0"]
    out = []
    for a, (b, e) in enumerate(((lo[0] - 50.0, hi[0] + 200.0), (-120.0, 120.0), (1.0, hi[2] + 60.0))):
        have = [1000.0 * p["value"] for p in planes if p["field"][0] == "xyz"[a] and p.get("export", True)]
        mid = [round(float(hb["center"][a]), 1)] if hb else []
        more = [m for m in mid if all(abs(m - h) > 0.3 * CUT_STEP for h in have)]
        at = [CUT_STEP * k for k in range(math.ceil(b / CUT_STEP), math.floor(e / CUT_STEP) + 1)]
        at += [round(0.5 * z0)] if a == 2 else []                # pod autem
        for v in at:
            if any(abs(v - w) < 2.0 for w in (lo[a], hi[a])):    # ne přesně v rovné stěně auta
                v += 4.0
            if all(abs(v - h) > 0.3 * CUT_STEP for h in have + mid):
                more.append(v)
        out += [[a, round(v * 1e-3, 6)] for v in sorted(more)]
    return out


def solve_params(cand, geo, stl_parts, hot, setup, air, iters, budget_s):
    s = setup
    car = [z for z, _t, _a in stl_parts if z not in cc.TUNNEL_ZONES]
    area = {z: a for z, _t, a in stl_parts}
    ducts = [z for z in car if z.startswith("wall_")]
    groups = {"karoserie": [z for z in car if cc.group_of(z) == "body" and z not in ducts and z != cc.VG_ZONE],
              "virice": [z for z in car if z == cc.VG_ZONE],
              "podvozek": [z for z in car if cc.group_of(z) == "chassis"],
              "kola": [z for z in car if cc.group_of(z) == "wheels"], "kanaly": ducts,
              "heatbox": [z for z in car if z in ("heatbox", "hb_wires")], "hotend": list(hot),
              "podlaha": ["tun_floor"]}
    lo, hi = [np.asarray(v, float) for v in geo["bounds"]]
    box = geo["box"]
    hb = geo.get("hb_frame")
    # řezy: svislý středem auta, vodorovný středem kol (heatboxu), příčný v úplavu; "predni" jen pro tlak a rychlost
    # před autem (tam se bere tlak pro součinitel tlaku)
    z_mid = float(hb["center"][2]) if hb else 0.5 * (max(lo[2], 0.0) + hi[2])
    planes = [{"name": "auto", "field": "y-coordinate", "value": 0.0},
              {"name": "shora", "field": "z-coordinate", "value": round(z_mid * 1e-3, 6)},
              {"name": "uplav", "field": "x-coordinate", "value": round((hi[0] + 60.0) * 1e-3, 6)},
              {"name": "predni", "field": "x-coordinate", "value": round((lo[0] - 300.0) * 1e-3, 6), "export": False}]
    flow = [[lo[0] - 220.0, -260.0, box["z0"] - 1.0], [hi[0] + 480.0, 260.0, hi[2] + 180.0]]
    vols = geo["volumes"]
    fins = [f["zone"] for f in geo.get("bolt_fins") or []]
    return {"CASE": cand["slug"], "MESH_FILE": "mesh.msh.h5",
            "AIR": {"density": air["density"], "viscosity": air["viscosity"], "cp": air["cp"], "k": air["k"]},
            "TURB": {"model": s["turb"], "intensity": s["tu"] / 100.0, "ratio": VISC_RATIO, "curvature": CURVATURE},
            "THERMAL": {"t_inf": air["t_inf"] + 273.15, "t_hot": air["t_hot"] + 273.15, "hot": list(hot),
                        "obstacles": [z for z in car if z == "hb_wires" or (z in fins and z not in hot)]},
            "ITER": iters,
            "CASES": [{"name": case_name(v), "v": v, "q": round(0.5 * air["density"] * v * v, 4)}
                      for v in cc.speed_order(s["speeds"])],
            "SENSORS": [float(v) for v in geo["sensors"]], "INLETS": ["tun_inlet"], "OUTLETS": ["tun_outlet"],
            "SLIP": ["tun_slip"], "TUNNEL": list(cc.TUNNEL_ZONES), "CAR_PARTS": car,
            "YPLUS_GROUPS": {k: v for k, v in groups.items() if v},
            "INLET_AREAS_MM2": {"tun_inlet": round(area["tun_inlet"], 3)},
            "FRONTAL_M2": round(geo["frontal_mm2"] * 1e-6, 8),
            "FINE_MM2": {z: round(area[z], 2) for z in [cc.VG_ZONE] + sorted(geo["ducts"])
                         if z in area and geo["ducts"].get(z, {}).get("width", 0.0) < NARROW},
            "EXPECT": {"fluid_m3": round(vols["fluid"] * 1e-9, 9), "solid_m3": round(vols["solid"] * 1e-9, 9)},
            "BUDGET_S": int(budget_s), "PLANES": planes,
            "PROBES": [{k: p[k] for k in ("name", "kind", "point", "normal", "poly")} for p in geo["probes"]],
            "BOX_FLOW": [[round(v * 1e-3, 5) for v in b] for b in flow],
            "FLOW": flow_grids(geo, flow, mesh_preset(s["mesh"])), "CUTS": mesh_cuts(geo, planes),
            "HB_CENTER": [round(v, 4) for v in hb["center"]] if hb else None,
            "HB_AXES": hb["axes"] if hb and hb.get("rotated") else None}


def case_name(v):
    return "v%s" % (("%g" % v).replace(".", "p"))


# ------------------------------------------------------------------ příprava
class CarError(ValueError):
    """Auto nejde spočítat (karoserie nejde uzavřít, nevejde se do tunelu …) – text pro uživatele."""


# O jaký podíl buněk běžného auta síť naroste: na 100 mm šířky vířičů a na obě clony (C1 a Model A, všechny sítě)
MORE_VG, MORE_CURTAIN = 0.28, 0.16


def extras(design):
    """{řada vířičů nebo clona: o jaký podíl buněk běžného auta zvětší síť}, odhad před kontrolou geometrie."""
    d = ex.data_of(design.data.get("experiments"))
    out = {("vg", r["x"], r["s"], r["w"]): MORE_VG * (r["w"] + 10.0) / 100.0 * (2 if 2.0 * r["s"] > r["w"] else 1)
           for r in d["vg"]}
    return dict(out, clona=MORE_CURTAIN) if d["curtain"]["on"] else out


def same_body(design, others):
    """Návrhy z others se stejnou karoserií jako design, ale s jinými vířiči nebo clonou. Všechny dostanou stejně jemnou
    síť na stejných místech, takže rozdíl mezi nimi dělají opravdu jen vířiče a clona."""
    key = design.body_key()
    return [d for d in others if d is not design and d.body_key() == key]


def build(ctrl, cand, setup, progress=None, cancel=None):
    """(design, geometrie) návrhu. Chyby geometrie zůstávají v geo["errors"]."""
    design = design_of(ctrl, cand)
    return design, cc.build_geometry(design, ctrl.platform, setup, progress, cancel)


def prepare_item(design, platform, setup, cand, folder, geo=None, iters=None, limits=None, test=None, progress=None,
                 cancel=None, same=()):
    """Složka jednoho auta pro cluster. Vrací popis (case.json). CarError, když geometrie nejde počítat. same = návrhy
    z dávky se stejnou karoserií (same_body)."""
    s = cc.merged_setup(setup)
    s["mesh"] = s["mesh"] if s["mesh"] in MESH_PRESETS else DEFAULT_MESH
    if geo is None:
        geo = cc.build_geometry(design, platform, s, progress, cancel, same)
    if geo["errors"]:
        raise CarError(" ".join(geo["errors"]))
    iters, limits = iters or ITER, limits or LIMITS
    if progress:
        progress("Zapisuji geometrii…")
    stl_parts = write_geometry(geo, folder, cancel)
    air = cc.air(s)
    # šroub: vodivý = povrch s teplotou bloku a vedení oceli ve vyhodnocení (žebro), adiabatický = překážka
    names = [z for z, _t, _a in stl_parts]
    bolt_k = cool.BOLT_K.get(s["bolt"], cool.BOLT_K["ocel"])
    fins = [f for f in geo["bolt_fins"] if f["zone"] in names] if bolt_k > 0 else []
    hot = ([cb.HOT_ZONE] + [f["zone"] for f in fins]) if geo["cooling"] and cb.HOT_ZONE in names else []
    preset, cells = s["mesh"], {k: round(mesh_cells(geo, k), 2) for k in MESH_PRESETS}
    est = estimate(s, preset, iters, cells=cells[preset])
    if node_gb(est) > NODE_GB:
        raise CarError("%s síť by u tohoto auta měla asi %.0f mil. buněk a při vzniku by se nevešla do paměti uzlu. "
                       "Vyber hrubší." % (mesh_preset(preset)["label"], est["cells"]))
    with open(os.path.join(folder, "mesh.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(cb._template("car_mesh.py", mesh_params(cand, geo, stl_parts, hot, preset)))
    sp = solve_params(cand, geo, stl_parts, hot, s, air, iters, limits["solve"] - limits["reserve"])
    if test:
        sp["TEST"] = test
    with open(os.path.join(folder, "solve.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(cb._template("car_solve.py", sp))
    shutil.copyfile(os.path.join(cb.REMOTE_DIR, "run_item.sh"), os.path.join(folder, "run_item.sh"))
    more = TRANSITION["ram"] if s["turb"] == "sst-transition" else 1.0
    write_env(folder, MESH_TIMEOUT=limits["mesh"], SOLVE_TIMEOUT=limits["solve"],
              MESH_STALL=max(limits["stall"], int(STALL[0] + STALL[1] * est["cells"])), MESH_TRIES=limits["tries"],
              MEM_FLUENT=FLUENT_GB, MEM_PER_MCELL=round(GB_PER_MCELL * more, 2),
              MEM_PER_MFACE=round(GB_PER_MFACE * more, 2), MEM_GROUP=GROUP_GB, SOLVE_STALL=limits["silent"],
              SPEEDS=",".join(c["name"] for c in sp["CASES"]), SPLIT_FROM=TEST_SPLIT if test else SPLIT_FROM,
              **node_env(est))
    with open(os.path.join(folder, "design.json"), "w", encoding="utf-8") as fh:
        json.dump({k: v for k, v in design.data.items() if not str(k).startswith("_")}, fh, ensure_ascii=False,
                  default=lambda o: np.asarray(o).tolist())
    area = {z: round(a, 2) for z, _t, a in stl_parts}
    info = {"kind": KIND, "slug": cand["slug"], "key": cand["key"], "label": cand["label"], "model": cand["model"],
            "nid": cand["nid"], "title": cand["title"], "design_hash": cc.design_hash(design), "setup": s,
            "mesh": preset, "estimate": est, "n_nodes": est["nodes"], "cells": est["cells"], "mesh_cells": cells,
            "iter": iters, "box": geo["box"],
            "bounds": geo["bounds"], "sensors": geo["sensors"],
            "parts": [{"zone": z, "group": cc.group_of(z), "area_mm2": area[z]} for z in names
                      if z not in cc.TUNNEL_ZONES],
            "probes": geo["probes"], "planes": sp["PLANES"], "cases": sp["CASES"], "cooling": bool(hot),
            "frontal_mm2": round(geo["frontal_mm2"], 1), "volumes": geo["volumes"],
            "rho": air["density"], "mu": air["viscosity"], "hb_frame": geo["hb_frame"], "hb_inner": geo["hb_inner"],
            "hb_center": geo["hb_frame"]["center"] if geo["hb_frame"] else None,
            "heatbox": cb.heatbox_tag(platform),
            "thermal": {"t_inf_C": air["t_inf"], "t_hot_C": air["t_hot"], "t_film_C": air["t_film"], "cp": air["cp"],
                        "k": air["k"], "hot_area_mm2": area.get(cb.HOT_ZONE, 0.0), "bolt": s["bolt"],
                        "bolt_k": bolt_k, "fins": fins},
            "channels": geo["channels"], "warnings": geo["warnings"], "n_vanes": geo["n_vanes"],
            "body": hashlib.md5(design.body_key().encode()).hexdigest()[:12], "curvature": sp["TURB"]["curvature"],
            "zoom": [[z["level"]] + z["box"] for z in geo["zoom"]]}
    if "rules" not in geo:
        try:
            geo["rules"] = [list(r) for r in rule_problems(design, platform)]
        except Exception:  # noqa: BLE001  - kontrola pravidel je jen informace
            geo["rules"] = []
    info["rules"] = geo["rules"]
    if test:
        info["test"] = test
    with open(os.path.join(folder, "case.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh, ensure_ascii=False, indent=1)
    _check(cancel)
    return info


def node_env(est):
    """Část item.env, která závisí na počtu uzlů: kolik jich výpočet dostane, jakou musí mít paměť a jak dlouho se čeká
    na licence."""
    return {"NODES": est["nodes"], "MEM_GB": node_gb(est), "LIC_WAIT": LIC_WAIT}


def write_env(folder, **values):
    """item.env – limity a nároky výpočtu pro worker.sh a run_item.sh; v hotovém souboru změní jen dané hodnoty."""
    path, old = os.path.join(folder, "item.env"), {}
    if os.path.isfile(path):
        with open(path, encoding="ascii") as fh:
            old = dict(ln.strip().split("=", 1) for ln in fh if "=" in ln)
    with open(path, "w", encoding="ascii", newline="\n") as fh:
        fh.write("".join("%s=%s\n" % kv for kv in dict(old, **values).items()))
    return path


ITEM_KEYS = ("slug", "key", "label", "model", "title", "mesh", "cells", "n_nodes", "remote_dir")


def prepare_batch(ctrl, cands, setup, progress=None, cancel=None, root=None, designs=None):
    """Připraví lokálně dávku aut. Vrací batch; auta, která spočítat nejdou, jsou v batch["skipped"]
    [{"label", "error"}]. CarError, když nezbyde žádné. designs: návrhy vyhodnocené předem v hlavním vlákně (projekt
    se během přípravy může měnit)."""
    root = root or LOCAL_ROOT
    plat = ctrl.platform
    designs = designs or [design_of(ctrl, c) for c in cands]
    s = cc.merged_setup(setup)
    bid = cb.new_batch_id()
    bdir = os.path.join(root, bid)
    items, skipped = [], []
    try:
        for i, cand in enumerate(cands):
            head = "Auto %d/%d: %s – " % (i + 1, len(cands), cand["model"])
            tell = (lambda t, h=head: progress(h + t)) if progress else None
            folder = os.path.join(bdir, "models", cand["slug"])
            try:
                info = prepare_item(designs[i], plat, s, cand, folder, progress=tell, cancel=cancel,
                                    same=same_body(designs[i], designs))
            except CarError as e:
                skipped.append({"label": cand["label"], "error": str(e)})
                shutil.rmtree(folder, ignore_errors=True)
                continue
            info["remote_dir"] = "%s/%s/%s" % (REMOTE_ROOT, cand["slug"], bid)
            items.append(info)
        if not items:
            raise CarError("\n".join("%s: %s" % (k["label"], k["error"]) for k in skipped) or "Není co počítat.")
    except BaseException:                        # chyba nebo přerušení: rozdělaná složka by zmátla seznam dávek
        shutil.rmtree(bdir, ignore_errors=True)
        raise
    batch = {"id": bid, "kind": KIND, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "mesh": items[0]["mesh"],
             "recipe": recipe(), "setup": items[0]["setup"], "remote_dir": "%s/_batch/%s" % (REMOTE_ROOT, bid),
             "items": [{k: it[k] for k in ITEM_KEYS} for it in items], "skipped": skipped}
    cb.save_batch(batch, root)
    return batch


def prepare_test(ctrl, cand, setup, progress=None, cancel=None, root=None, design=None):
    """Test simulací: jedno auto na hrubé síti a zkrácený výpočet všech tří rychlostí. Vrací batch."""
    root = root or TEST_ROOT
    s = cc.merged_setup(setup)
    s.update(mesh=TEST_MESH, speeds=list(cc.SPEEDS))
    bid = cb.new_batch_id()
    folder = os.path.join(root, bid, "models", cand["slug"])
    tell = (lambda t: progress("Test %s: %s" % (cand["model"], t))) if progress else None
    try:
        info = prepare_item(design or design_of(ctrl, cand), ctrl.platform, s, cand, folder, iters=TEST_ITER,
                            limits=TEST_LIMITS, test=TEST, progress=tell, cancel=cancel)
    except BaseException:
        shutil.rmtree(os.path.join(root, bid), ignore_errors=True)
        raise
    remote = "%s/%s" % (REMOTE_TEST, bid)
    info["remote_dir"] = remote + "/navrh"
    batch = {"id": bid, "kind": KIND, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "mesh": TEST_MESH,
             "recipe": recipe(), "setup": info["setup"], "remote_dir": remote,
             "items": [{k: info[k] for k in ITEM_KEYS}],
             "test": {"label": cand["label"], "speeds": info["setup"]["speeds"], "iter": TEST_ITER, "test": TEST,
                      "limits": TEST_LIMITS, "np": s["np"]}}
    cb.save_batch(batch, root)
    return batch


FEW_MESHES = ("Studie potřebuje aspoň tři sítě, na zaškrtnuté uzly se jich pro tohle auto tolik nevejde. Zaškrtni "
              "aspoň dva uzly.")


def study_setup(setup):
    """Nastavení studie: jedna rychlost, ostatní jako v dávce aut."""
    return dict(cc.merged_setup(setup), speeds=[cc.FIRST_SPEED])


def study_jobs(setup, nodes, pair=True, cells=None):
    """Sítě studie jako výpočty pro plan (slug = síť): tři nejjemnější, jaké zadané uzly unesou, a s extra jemnou ještě
    čtvrtá. pair=False: bez výpočtů přes víc uzlů; cells = {síť: mil. buněk} konkrétního auta (mesh_cells). Pořadí ve
    frontě: na jednom uzlu od hrubé (první výsledek je brzy), jinak od jemné (celek skončí dřív)."""
    s = study_setup(setup)
    fit = [j for j in (job(m, s, m, STUDY_ITER, cells=(cells or {}).get(m)) for m in MESH_PRESETS)
           if fits(j, nodes) and (pair or j["nodes"] == 1)]
    fit = fit[-4 if fit and fit[-1]["slug"] == "extra" else -3:]
    return fit if len(nodes) <= 1 else fit[::-1]


def prepare_study(ctrl, cand, setup, nodes, pair=True, progress=None, cancel=None, root=None, design=None):
    """Convergence study: stejné auto při jedné rychlosti na sítích, které unesou uzly nodes (study_jobs), každá síť
    jako samostatný výpočet. Vrací batch. CarError, když se jich vejde málo na to, aby šla určit chyba sítě."""
    root = root or TEST_ROOT
    s = study_setup(setup)
    bid = cb.new_batch_id()
    bdir, remote = os.path.join(root, bid), "%s/%s" % (REMOTE_TEST, bid)
    tell = (lambda t: progress("Convergence study %s: %s" % (cand["model"], t))) if progress else None
    design = design or design_of(ctrl, cand)
    items = []
    try:
        geo = cc.build_geometry(design, ctrl.platform, s, tell, cancel)
        if geo["errors"]:
            raise CarError(" ".join(geo["errors"]))
        order = [j["slug"] for j in study_jobs(s, nodes, pair, {m: mesh_cells(geo, m) for m in MESH_PRESETS})]
        if len(order) < 3:
            raise CarError(FEW_MESHES)
        meshes = [m for m in MESH_PRESETS if m in order]                 # od hrubé
        if tell:
            tell("sítě %s" % ", ".join(MESH_PRESETS[m]["label"].lower() for m in meshes))
        for mesh in order:
            slug = "%s_%s" % (cand["slug"], STUDY_SLUG[mesh])
            info = prepare_item(design, ctrl.platform, dict(s, mesh=mesh), dict(cand, slug=slug),
                                os.path.join(bdir, "models", slug), geo=geo, iters=STUDY_ITER, progress=tell,
                                cancel=cancel)
            info["remote_dir"] = "%s/%s" % (remote, slug)
            items.append(info)
    except BaseException:
        shutil.rmtree(bdir, ignore_errors=True)
        raise
    batch = {"id": bid, "kind": KIND, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "mesh": meshes[-1],
             "recipe": recipe(), "setup": s, "remote_dir": remote,
             "items": [{k: it[k] for k in ITEM_KEYS} for it in items],
             "study": {"label": cand["label"], "meshes": meshes, "speeds": s["speeds"], "iter": STUDY_ITER,
                       "np": s["np"]}}
    cb.save_batch(batch, root)
    return batch


# ------------------------------------------------------------------ dávky na disku a clusteru
def list_batches(root=None):
    return cb.list_batches(root or LOCAL_ROOT)


def list_tests(root=None):
    return cb.list_batches(root or TEST_ROOT)


def last_test(kind_, root=None):
    """Nejnovější Test simulací ("test") nebo Convergence study ("study"), nebo None."""
    return next((b for b in list_tests(root) if kind(b) == kind_), None)


def item_dir(batch, slug_, root=None):
    return cb.item_dir(batch, slug_, root_of(batch, root))


def todo(batch, status=None):
    """Výpočty dávky, které při spuštění přijdou na řadu (nespočítané a ty, které se mají počítat znovu), pro plan.
    status = stav dávky z clusteru, None = nová dávka. Kolik uzlů potřebuje výpočet, který už jednou neměl dost paměti,
    je v jeho stavu."""
    status = status or {}
    retry, spec, out = cb.retry_items(status), batch.get("test") or batch.get("study") or {}, []
    s = cc.merged_setup(batch.get("setup"))
    s["speeds"] = spec.get("speeds") or s["speeds"]
    for it in batch["items"]:
        now = (status.get("items") or {}).get(it["slug"]) or {}
        if it["slug"] in retry or not now.get("claimed"):
            state = now.get("state") if isinstance(now.get("state"), dict) else {}
            out.append(job(it["slug"], s, item_mesh(batch, it["slug"]), spec.get("iter"),
                           max(it.get("n_nodes") or 1, state.get("need_nodes") or 1), it.get("cells"),
                           split_from(batch)))
    return out


def split_from(batch):
    """Od kolika uzlů se v dávce počítají další rychlosti zároveň."""
    return TEST_SPLIT if batch.get("test") else SPLIT_FROM


def share(batch, jobs, nodes, memory=None, pair=True):
    """Rozdělení uzlů pro dávku (plan). Test počítají všechny zaškrtnuté uzly společně, ať vyzkouší i spojení, které
    pak bude mít dávka."""
    if batch.get("test"):
        use = list(nodes[:MAX_GROUP]) if jobs else []
        return {"groups": [use] if use else [], "every": len(use) > 1, "on": {j["slug"]: len(use) for j in jobs if use},
                "wait": [], "hours": finish(jobs, [use], True) if use else (0.0, 0.0)}
    return plan(jobs, nodes, memory, pair)


FAST_CARD = 10000                    # [Mb/s] rychlá síťová karta uzlu; obyčejná má 1000


def _look(cl, nodes):
    """Paměť [GB] a rychlost nejrychlejší síťové karty [Mb/s] uzlů: ({uzel: …}, {uzel: …}); co nejde zjistit, chybí."""
    memory, card = {}, {}
    for n in nodes:
        out = cl.node_run(n, "grep MemTotal: /proc/meminfo; cat /sys/class/net/*/speed 2>/dev/null", timeout=20)[1]
        got = re.search(r"MemTotal:\s*(\d+)", out)
        memory[n] = int(int(got.group(1)) / 1048576.0 + 0.5) if got else SMALL_NODES.get(n, NODE_GB)
        speeds = [int(v) for v in re.findall(r"^\s*(\d+)\s*$", out, re.M)]
        if speeds:
            card[n] = max(speeds)
    return memory, card


def _place(cl, batch, jobs, nodes, progress, pair):
    """Rozdělí volné uzly mezi výpočty (share). ClusterError, když se žádný nedá spustit."""
    big = [j for j in jobs if j["nodes"] > 1]
    memory, card = _look(cl, nodes) if big or len(nodes) > max(1, len(jobs)) else ({}, {})
    nodes = sorted(nodes, key=lambda n: card.get(n, FAST_CARD) < FAST_CARD)       # uzly s rychlou kartou k sobě
    p, weak = share(batch, jobs, nodes, memory, pair), weak_nodes(jobs, nodes, memory)
    names = {i["slug"]: i["label"] for i in batch["items"]}
    apart = [n for n in weak if not any(n in g for g in p["groups"] if len(g) > 1)]
    if apart and progress:
        progress("Uzly s malou pamětí nepočítají společně s jinými: %s" % ", ".join(apart))
    slow = [n for g in p["groups"] if len(g) > 1 for n in g if card.get(n, FAST_CARD) < FAST_CARD]
    if slow and progress:
        progress("Pomalou síťovou kartu (%g Gb/s) %s: %s. Společný výpočet na nich potrvá o něco déle." % (
            min(card[n] for n in slow) / 1000.0, "má uzel" if len(slow) == 1 else "mají uzly", ", ".join(slow)))
    if not p["groups"]:
        if not big:
            raise ClusterError("Na tuhle síť má uzel %s málo paměti." % " i ".join(nodes))
        raise ClusterError("%s potřebuje aspoň %d volné uzly s %d GB paměti, k dispozici %s." % (
            names[big[0]["slug"]], min(j["nodes"] for j in big), max(j["gb"] for j in big), "je jen %s" % ", ".join(
                n for n in nodes if n not in weak) if len(weak) < len(nodes) else "není žádný"))
    if p["wait"] and progress:
        progress("Zatím čeká, na zaškrtnuté uzly se nevejde: %s" % ", ".join(names[k] for k in p["wait"]))
    return p


def _env(cl, batch, p, rest):
    """Proměnné pro worker.sh: HOLD = uzly zůstanou pro ostatní obsazené, i když na nich zrovna nic neběží; GROUP_ALL =
    skupiny počítají i auta, která se vejdou na jeden uzel. S dávkou se nahraje i seznam dalších volných uzlů: výpočet
    si z něj vezme náhradu, když některý jeho uzel bude obsazený, nebo další uzel, když síť vyjde větší než odhad."""
    cl.upload({"spare.txt": "".join(n + "\n" for n in rest)}, batch["remote_dir"])
    return dict({"HOLD": 1}, **({"GROUP_ALL": 1} if p["every"] else {}))


def _started(batch, p, started, root):
    """Zapíše do dávky, na čem běží, a vrátí nové skupiny. Ty z dřívějška zůstanou, pokud jejich uzly nedostaly něco
    nového."""
    new = [g for g in ([n for n in g if n in started] for g in p["groups"]) if g]
    batch["groups"] = [g for g in batch.get("groups") or [] if not set(g) & set(started)] + new
    batch["every"] = p["every"]
    if batch.get("test") and new:
        batch["test"]["node"] = new[0][0]
    cb.save_batch(batch, root)
    return new


def send(cl, batch, nodes, np_per_node, progress=None, root=None, pair=True):
    """Nahraje dávku (i test) a spustí ji na vybraných uzlech; místo těch, které už těsně před spuštěním volné nejsou,
    vezme jiné. pair viz plan. Vrací (skupiny uzlů, na kterých běží, chyby)."""
    root = root_of(batch, root)
    cb.upload_batch(cl, batch, progress, root)
    try:
        nodes, rest = cb.free_nodes(cl, nodes, progress, SMALL_NODES)
        if not nodes:
            raise ClusterError("Žádný uzel pro CFD už není volný.")
        p = _place(cl, batch, todo(batch), nodes, progress, pair)
        env = _env(cl, batch, p, rest)
    except ClusterError as e:
        cb.save_batch(batch, root)
        raise ClusterError("%s Dávka %s je nahraná – spusť ji později v záložce Vyhodnocení výsledků tlačítkem "
                           "Spustit / dopočítat." % (e, batch["id"]))
    started, errors = cb.start_batch(cl, batch, sum(p["groups"], []), np_per_node, env, p["groups"])
    return _started(batch, p, started, root), errors


def running(batch):
    """Dávka podle posledního známého stavu ještě počítá (nebo se její stav po spuštění zatím nenačetl)."""
    if not batch.get("nodes"):
        return False
    st = batch.get("last_status")
    if not st:
        return True
    items = [(st.get("items") or {}).get(i["slug"]) or {} for i in batch["items"]]
    if all((s.get("state") or {}).get("stage") in ct.DONE_STAGES and s.get("claimed") != "" for s in items):
        return False                              # claimed "" = auto vrácené do fronty, na uzel teprve čeká
    alive = st.get("alive") or {}
    return not alive or any(a is not False for a in alive.values())


def root_of(batch, root=None):
    """Složka, ve které je dávka uložená (testy mají vlastní)."""
    return root or (TEST_ROOT if kind(batch) else LOCAL_ROOT)


def reload(batch, root=None):
    """Obnoví batch podle batch.json na disku. Stejnou dávku drží krok CFD i záložka s výsledky; bez toho by uložení
    starší kopie smazalo uzly nebo stav, které mezitím zapsala ta druhá."""
    cur = ct._json(os.path.join(root_of(batch, root), batch["id"], "batch.json"))
    if cur:                                       # nikdy prázdný slovník – z hlavního vlákna se mezitím čte
        batch.update(cur)
        for k in set(batch) - set(cur):
            del batch[k]
    return batch


def refresh(cl, batch, root=None):
    """Stav dávky z clusteru; uloží se do batch.json (last_status). Vrací stav, nebo {"error": …}."""
    root = root_of(batch, root)
    st = ct.refresh(cl, reload(batch, root), root)
    if batch.get("test"):
        _see_held(cl, batch, st, root)
    return st


def _see_held(cl, batch, st, root):
    """Test na víc uzlech: zapíše, jestli Chronos hlásí uzel, který zatím jen čeká, jako obsazený (worker.sh ho drží
    přihlášením). Ptá se nejdřív 4 minuty po startu a dokud ho hlásí jako volný."""
    held, spec = next((n for n, w in (st.get("workers") or {}).items() if isinstance(w, dict) and w.get("helps")
                       and time.time() - (w.get("start") or 0) > 240), None), batch["test"]
    if held and (spec.get("held") or {}).get("free", True):
        try:
            seen = next((n["seen"] for n in cb.node_status(cl) if n["node"] == held and n.get("seen")), None)
        except ClusterError:
            return
        if seen:
            spec["held"] = {"node": held, "free": seen == "free"}
            cb.save_batch(batch, root)


def resume(cl, batch, nodes, np_per_node, progress=None, root=None, pair=True):
    """Spustit / dopočítat: dávka se spustí na vybraných uzlech (místo obsazených na jiných volných); auta, která
    skončila chybou nebo zastavením, divergovala nebo jejichž uzel přestal běžet, se spočítají znovu (hotová síť se
    použije). Vrací (skupiny uzlů, na kterých běží, chyby, znovu počítaná auta)."""
    root = root_of(batch, root)
    reload(batch, root)
    st = cb.batch_status(cl, batch)
    if "error" in st:                             # na clusteru ještě není, nahraje se celá
        st = {}
    st["alive"] = cb.alive_workers(cl, batch, st)
    jobs, retry = todo(batch, st), cb.retry_items(st)
    if not jobs:
        raise ClusterError("Není co dopočítat, všechno je hotové nebo se právě počítá.")
    nodes, rest = cb.free_nodes(cl, nodes, progress, SMALL_NODES)
    if not nodes:
        raise ClusterError("Žádný uzel pro CFD není volný.")
    p = _place(cl, batch, jobs, nodes, progress, pair)
    _renew(cl, batch, jobs, st, root)
    started, errors = cb.resume_batch(cl, batch, sum(p["groups"], []), np_per_node, retry, root, p["groups"],
                                      _env(cl, batch, p, rest))
    batch.pop("last_status", None)                # starý stav by ukazoval dávku jako dokončenou
    return _started(batch, p, started, root), errors, retry


def _renew(cl, batch, jobs, status, root):
    """Před spuštěním starší dávky: item.env podle současné aplikace – kolik uzlů výpočet potřebuje a od kolika běží
    další rychlosti zároveň. Když už na clusteru žádný její worker neběží, nahraje se i současný worker.sh (běžící
    skript čte bash průběžně, ten se přepsat nesmí)."""
    for j in jobs:
        it = next(i for i in batch["items"] if i["slug"] == j["slug"])
        cases = (load_case(batch, it["slug"], root) or {}).get("cases") or []
        env = {"SPEEDS": ",".join(c["name"] for c in cases), "SPLIT_FROM": split_from(batch)}
        if j["nodes"] != (it.get("n_nodes") or 1):
            it["n_nodes"] = j["nodes"]
            env.update(NODES=j["nodes"], MEM_GB=j["gb"], LIC_WAIT=LIC_WAIT)
        cl.upload({"item.env": Path(write_env(item_dir(batch, it["slug"], root), **env))}, it["remote_dir"])
    if status.get("items") and all(a is False for a in status["alive"].values()):
        cl.upload({"worker.sh": Path(cb.REMOTE_DIR, "worker.sh")}, batch["remote_dir"])
        claims = cb._q(cl.abspath(batch["remote_dir"]) + "/claims")
        cl.run("bash -c %s" % cb._q("rm -rf %s/.nahradni.*" % claims), timeout=30)


def results_plan(cl, batch, slug_, root=None):
    return cb.results_plan(cl, batch, slug_, "none", root_of(batch, root))


def load_case(batch, slug_, root=None):
    """case.json návrhu, nebo None."""
    return ct._json(os.path.join(item_dir(batch, slug_, root), "case.json"))


def results_dir(batch, slug_, root=None):
    """Složka se staženými výsledky (u testu cluster/results)."""
    if batch.get("test"):
        return os.path.join(root or TEST_ROOT, batch["id"], "cluster", "results")
    return os.path.join(item_dir(batch, slug_, root), "results")
