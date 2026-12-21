#!/bin/bash
# =====================================================================
#  run_item.sh  -  jeden model chladici soustavy na vypocetnim uzlu Chronosu
#  Vygenerovano programem Aero Challenge Designer
#
#  Pouziti (spousti worker.sh):  bash run_item.sh <pocet jader>
#  Kroky: sit (mesh.py, Fluent Meshing) -> vypocet vsech rychlosti (solve.py) -> zabaleni vysledku.
#  Stav pro aplikaci: state.json (stage, node, start, end, code, message).
#  Prostredi Fluentu a hledani prikazu prevzato z Fluent Configuratoru (run.sh).
# =====================================================================
cd "$(dirname "$0")" || exit 1
NP=${1:-12}
T0=$(date +%s)
FLUENT_CMD=${FLUENT_CMD:-fluent_v25R1}
MESH_TIMEOUT=${MESH_TIMEOUT:-10800}       # [s]
SOLVE_TIMEOUT=${SOLVE_TIMEOUT:-86400}     # [s] (24 h - s nestacionarnim dopoctem trva vypocet dele)

write_state() {   # stage [code] [message]
    local end=""
    [ -n "$2" ] && end=",\"end\":$(date +%s),\"code\":$2"
    printf '{"stage":"%s","node":"%s","np":%s,"start":%s%s,"message":"%s"}\n' \
        "$1" "$(hostname -s)" "$NP" "$T0" "$end" "$(echo "${3:-}" | tr '"\\' "''" | head -c 300)" > state.json.tmp
    mv -f state.json.tmp state.json
}
fail() {   # chyba: stav + logy do results/ (stahnou se s vysledky, i kdyz sit nebo vypocet spadl)
    write_state failed "${2:-1}" "$1"; echo ">> CHYBA: $1"
    mkdir -p results; cp -f log.mesh log.solve mesh_info.json case.json state.json env.txt results/ 2>/dev/null
    exit "${2:-1}"
}

# ---------------------- PROSTREDI CHRONOSU ---------------------------
# licenci ANSYS bere Fluent z nastaveni clusteru (aplikace zadnou neposila)
shopt -s expand_aliases
source /etc/profile > /dev/null 2>&1
[ -f ~/.bashrc ] && source ~/.bashrc > /dev/null 2>&1
FLUENT_RUN=""
if [ -n "$(alias "$FLUENT_CMD" 2>/dev/null)" ]; then
    FLUENT_RUN=$(alias "$FLUENT_CMD" | sed -E "s/^alias [^=]+=//; s/^'(.*)'$/\1/")
elif [ "$(type -t "$FLUENT_CMD" 2>/dev/null)" = "function" ]; then
    FLUENT_RUN=$FLUENT_CMD
elif FP=$(type -P "$FLUENT_CMD" 2>/dev/null) && [ -n "$FP" ]; then
    FLUENT_RUN=$FP
else
    for FP in /software/ansys_inc/v251/fluent/bin/fluent /software/ansys_inc/v25*/fluent/bin/fluent \
              /software/ansys-2025/R1/ansys_inc/v251/fluent/bin/fluent \
              /usr/ansys_inc/v251/fluent/bin/fluent /ansys_inc/v251/fluent/bin/fluent; do
        [ -x "$FP" ] && { FLUENT_RUN=$FP; break; }
    done
fi
[ -z "$FLUENT_RUN" ] && fail "Fluent nenalezen ('$FLUENT_CMD' neni alias, funkce ani program)"
[ -n "${ANSYSLMD_LICENSE_FILE:-}" ] && export ANSYSLMD_LICENSE_FILE   # pripadne nastaveni z profilu clusteru
run_fluent() { eval "$FLUENT_RUN" '"$@"'; }

# prostredi uzlu pro rozbor (env.txt)
{
    echo "uzel: $(hostname -s)"; echo "datum: $(date '+%F %T')"; echo "jader: $(nproc 2>/dev/null) (pouzito $NP)"
    echo "fluent: $FLUENT_RUN"
    echo "limity: sit ${MESH_TIMEOUT} s, vypocet ${SOLVE_TIMEOUT} s"
    echo "python3: $(command -v python3 2>/dev/null) $(python3 -c 'import numpy; print("numpy", numpy.__version__)' 2>&1 | tail -1)"
    echo "zatez: $(cat /proc/loadavg 2>/dev/null)"
    echo "pamet [GB]:"; free -g 2>/dev/null | head -2
    echo "disk:"; df -h . 2>/dev/null | tail -1
} > env.txt 2>&1

stop_fluent() {
    local pid=$1 cleanup
    cleanup=$(ls -t cleanup-fluent-*.sh 2>/dev/null | head -1)
    [ -n "$cleanup" ] && bash "$cleanup" > /dev/null 2>&1 && rm -f "$cleanup"
    pkill -P "$pid" 2>/dev/null
    kill "$pid" 2>/dev/null
    sleep 2
    kill -9 "$pid" 2>/dev/null
}
CUR_PID=""
trap '[ -n "$CUR_PID" ] && stop_fluent "$CUR_PID"; write_state stopped 130 "preruseno"; exit 130' INT TERM

# Fluent po konci journalu ceka na vyzve -> po ">> HOTOVO" / ">> CHYBA" a klidu v logu ukoncit;
# taky casovy limit a STOP soubor davky.
monitor() {   # pid log limit
    local pid=$1 log=$2 limit=$3 last_size=-1 last_change now size
    last_change=$(date +%s)
    while kill -0 "$pid" 2>/dev/null; do
        sleep 5
        now=$(date +%s)
        size=$(stat -c %s "$log" 2>/dev/null || echo 0)
        [ "$size" != "$last_size" ] && { last_size=$size; last_change=$now; }
        if grep -qE "^>> (HOTOVO|CHYBA)" "$log" 2>/dev/null && [ $((now - last_change)) -ge 15 ]; then
            stop_fluent "$pid"; break
        fi
        if [ $((now - last_change)) -ge 120 ] && tail -1 "$log" 2>/dev/null | grep -qE '^(Meshing)?> *$'; then
            stop_fluent "$pid"; break
        fi
        if [ $((now - T_STEP)) -ge "$limit" ]; then
            echo ">> CHYBA: casovy limit $limit s" >> "$log"; stop_fluent "$pid"; break
        fi
        if [ -n "${STOP_FILE:-}" ] && [ -f "$STOP_FILE" ]; then
            echo ">> CHYBA: zastaveno uzivatelem" >> "$log"; stop_fluent "$pid"; break
        fi
    done
    wait "$pid" 2>/dev/null
    CUR_PID=""
}

echo ">> $(date '+%F %T') uzel $(hostname -s), $NP jader, Fluent: $FLUENT_RUN"

# ---------------------- SIT -------------------------------------------
# hotova sit: mesh_info.json s "ok", nebo (davky do 19. 12. 2026, kde mesh_info.json po opakovani site chybel)
# zaznam HOTOVO v log.mesh
if [ ! -f mesh.msh.h5 ] || ! { grep -q '"ok": true' mesh_info.json 2>/dev/null || grep -q "^>> HOTOVO" log.mesh 2>/dev/null; }; then
    write_state meshing
    rm -f mesh.msh.h5 mesh_info.json
    T_STEP=$(date +%s)
    run_fluent 3d -meshing -g -t"$NP" -i mesh.py > log.mesh 2>&1 < /dev/null &
    CUR_PID=$!; monitor $CUR_PID log.mesh "$MESH_TIMEOUT"
    if [ ! -f mesh.msh.h5 ] || ! grep -q "^>> HOTOVO" log.mesh; then
        fail "sit se nevytvorila: $(grep -E '^>> CHYBA|Error' log.mesh | tail -1 | cut -c1-140) | prvni potiz: $(grep -E '^>> POZOR' log.mesh | head -1 | cut -c4-150)"
    fi
fi

# ---------------------- VYPOCET ---------------------------------------
write_state solving
rm -rf results; mkdir -p results
T_STEP=$(date +%s)
run_fluent 3ddp -g -t"$NP" -i solve.py > log.solve 2>&1 < /dev/null &
CUR_PID=$!; monitor $CUR_PID log.solve "$SOLVE_TIMEOUT"
if ! grep -q '"ok": true' results/summary.json 2>/dev/null; then
    fail "vypocet nedobehl: $(grep -E '^>> (CHYBA|POZOR)|Error' log.solve | tail -1)"
fi

# ---------------------- ZABALENI --------------------------------------
write_state packing
# objemova data (rychlosti v uzlech site) -> float32 .npz (numpy z python3 uzlu nebo z Fluentu), jinak gzip
PYX=""
for p in python3 /software/ansys_inc/v251/commonfiles/CPython/3_10/*/Release/python/bin/python3; do
    if command -v "$p" > /dev/null 2>&1 && "$p" -c "import numpy" > /dev/null 2>&1; then PYX=$p; break; fi
done
for f in results/volume_*.csv; do
    [ -f "$f" ] || continue
    if [ -n "$PYX" ] && "$PYX" - "$f" > /dev/null 2>&1 << 'PY'
import sys
import numpy as np
f = sys.argv[1]
with open(f) as fh:
    names = [h.strip() for h in fh.readline().split(",")]
    d = np.loadtxt(fh, delimiter=",", ndmin=2)
cols = {n: d[:, i].astype(np.float32) for i, n in enumerate(names[:d.shape[1]]) if n != "nodenumber"}
np.savez_compressed(f[:-4] + ".npz", **cols)
PY
    then rm -f "$f"; else gzip -f "$f"; fi
done
cp -f log.mesh log.solve mesh_info.json case.json env.txt results/ 2>/dev/null
write_state done 0 "$(grep -c '"converged": true' results/summary.json) ustalenych pripadu"
echo ">> $(date '+%F %T') HOTOVO za $(( $(date +%s) - T0 )) s"
