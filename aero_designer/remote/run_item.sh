#!/bin/bash
# =====================================================================
#  run_item.sh  -  jeden navrh (chladici soustava nebo cele auto) na vypocetnim uzlu Chronosu
#  Vygenerovano programem Aero Challenge Designer
#
#  Pouziti (spousti worker.sh):  bash run_item.sh <pocet jader>
#  Kroky: sit (mesh.py, Fluent Meshing) -> vypocet vsech rychlosti (solve.py) -> zabaleni vysledku.
#  Sit vznika vzdy na tomhle uzlu. Vypocet, ktery se do jeho pameti nevejde, bezi pres vic uzlu najednou; dalsi uzly
#  skupiny preda worker.sh v promenne HELPERS ("n04 n05"); preda je i mensimu vypoctu, kdyz je uzlu vic nez navrhu.
#  Od SPLIT_FROM uzlu se na vsech pocita jen prvni rychlost a dalsi dve potom zaroven, kazda na polovine uzlu ve vlastni
#  slozce (cast_1, cast_2). Druhou polovinu ridi tenhle skript spusteny na jejim prvnim uzlu s promennou CAST.
#  Stav pro aplikaci: state.json (stage, node, start, end, code, message; pri vypoctu pres vic uzlu nodes).
#  Prostredi Fluentu a hledani prikazu prevzato z Fluent Configuratoru (run.sh).
# =====================================================================
cd "$(dirname "$0")" || exit 1
# nastaveni jen pro tento navrh (davky aut): limity MESH_* a SOLVE_TIMEOUT, pamet MEM_*, uzly NODES*, licence LIC_WAIT
[ -f item.env ] && . ./item.env
NP=${1:-12}
T0=$(date +%s)
FLUENT_CMD=${FLUENT_CMD:-fluent_v25R1}
MESH_TIMEOUT=${MESH_TIMEOUT:-10800}       # [s]
SOLVE_TIMEOUT=${SOLVE_TIMEOUT:-86400}     # [s] (24 h - s nestacionarnim dopoctem trva vypocet dele)
MESH_STALL=${MESH_STALL:-0}               # [s] bez vypisu a uzel nic nepocita = zaseknuta sit (0 = nehlidat)
MESH_TRIES=${MESH_TRIES:-1}               # pokusu o sit; dalsi pokus je opatrnejsi (mesh_relax.txt cte car_mesh.py)
MEM_FLUENT=${MEM_FLUENT:-0}               # [GB] pamet spusteneho Fluentu bez site
MEM_PER_MFACE=${MEM_PER_MFACE:-}          # [GB] pamet vypoctu na milion ploch site; zapne i prubeh pameti (pamet.log)
MEM_PER_MCELL=${MEM_PER_MCELL:-0}         # [GB] a k tomu na milion bunek
MEM_GROUP=${MEM_GROUP:-0}                 # [GB] a k tomu navic na kazdem uzlu, kdyz jich vypocet ma vic
SOLVE_STALL=${SOLVE_STALL:-}              # [s] bez vypisu = zaseknuty vypocet (na jednom uzlu jen kdyz nic nepocita)
NODES=${NODES:-1}                         # kolik uzlu ma vypocet dostat
IFS=, read -ra SPEED <<< "${SPEEDS:-}"     # jmena rychlosti v poradi vypoctu, SPEEDS=v35,v45,v25 (jen auta)
SPLIT_FROM=${SPLIT_FROM:-0}               # od kolika uzlu pocitat dalsi rychlosti zaroven (0 = vzdy po sobe)
CAST=${CAST:-}                            # slozka casti vypoctu, kterou tenhle skript pocita pro uzel LEAD ("" = navrh)
OUT=${CAST:-.}                            # kam pise stav a zaznamy
[ -n "$CAST" ] && SOLVE_TIMEOUT=$CAST_LIMIT
NODES_WAIT=${NODES_WAIT:-7200}            # [s] jak dlouho cekat na obsazene uzly skupiny
LIC_WAIT=${LIC_WAIT:-0}                   # [s] jak dlouho cekat na volne licence ANSYS (0 = necekat)
ME=$(hostname -s)
RUN_NODES=("$ME")                         # uzly, na kterych vypocet bezi (prvni je tenhle)
ALL_NODES=""                              # totez, kdyz bezi zaroven i cast na jinych uzlech (run_parts)
NEED_NODES=""                             # kolik uzlu by vypocet potreboval, kdyz se nevejde
SPARES=()                                 # zabrane nahradni uzly (slozky claims/.nahradni.<uzel>)

write_state() {   # stage [code] [message]
    local more="" on=${ALL_NODES:-${RUN_NODES[*]}}
    [ -n "$2" ] && more=",\"end\":$(date +%s),\"code\":$2"
    [ "$on" != "${on% *}" ] && more="$more,\"nodes\":\"$on\""
    [ -n "$NEED_NODES" ] && more="$more,\"need_nodes\":$NEED_NODES"
    printf '{"stage":"%s","node":"%s","np":%s,"start":%s%s,"message":"%s"}\n' \
        "$1" "$ME" "$NP" "$T0" "$more" "$(echo "${3:-}" | tr '"\\' "''" | head -c 300)" > "$OUT/state.json.tmp"
    mv -f "$OUT/state.json.tmp" "$OUT/state.json"
}
stopped() { [ -n "${STOP_FILE:-}" ] && [ -f "$STOP_FILE" ]; }      # uzivatel davku zastavil
free_spares() { [ ${#SPARES[@]} -gt 0 ] && rmdir "${SPARES[@]}" 2>/dev/null; SPARES=(); }
fail() {   # chyba: stav + logy do results/ (stahnou se s vysledky, i kdyz sit nebo vypocet spadl)
    free_spares
    write_state failed "${2:-1}" "$1"; echo ">> CHYBA: $1"
    [ -n "$CAST" ] && exit "${2:-1}"
    mkdir -p results; cp -f log.* mesh_info.json case.json state.json env.txt pamet.log results/ 2>/dev/null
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
    echo "uzel: $ME"; echo "datum: $(date '+%F %T')"; echo "jader: $(nproc 2>/dev/null) (pouzito $NP)"
    echo "fluent: $FLUENT_RUN"
    echo "limity: sit ${MESH_TIMEOUT} s, vypocet ${SOLVE_TIMEOUT} s"
    echo "python3: $(command -v python3 2>/dev/null) $(python3 -c 'import numpy; print("numpy", numpy.__version__)' 2>&1 | tail -1)"
    echo "zatez: $(cat /proc/loadavg 2>/dev/null)"
    echo "pamet [GB]:"; free -g 2>/dev/null | head -2
    echo "disk:"; df -h . 2>/dev/null | tail -1
    [ -n "${HELPERS:-}" ] && \
        echo "skupina uzlu: $ME $HELPERS (InfiniBand $(ls /sys/class/infiniband 2>/dev/null | wc -l))"
} > "$OUT/env.txt" 2>&1

on_node() {   # uzel prikaz - spusti prikaz na jinem uzlu
    timeout 30 ssh -n -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10 "$1" "$2" 2>/dev/null
}
clean_helpers() {   # ukonci na pomocnych uzlech procesy Fluentu, ktere tam po teto slozce zustaly
    local h dir
    dir=$(pwd -P)
    for h in "${RUN_NODES[@]:1}"; do
        on_node "$h" "for p in \$(pgrep -u \$(id -u)); do case \"\$(readlink /proc/\$p/cwd)/\" in '$dir'/*) kill -9 \$p;; esac; done"
    done
}
RUN_DIR=.                                 # slozka, ve ktere bezi Fluent
stop_fluent() {
    local pid=$1 cleanup
    cleanup=$(ls -t "$RUN_DIR"/cleanup-fluent-*.sh 2>/dev/null | head -1)
    [ -n "$cleanup" ] && bash "$cleanup" > /dev/null 2>&1 && rm -f "$cleanup"
    pkill -P "$pid" 2>/dev/null
    kill "$pid" 2>/dev/null
    sleep 2
    kill -9 "$pid" 2>/dev/null
    clean_helpers
}
CUR_PID=""
MEM_PEAK=0
MEM_LAST=0
MEM_TIME=0
MEM_AWK='/^MemTotal:/ {t=$2} /^MemAvailable:/ {a=$2} /^MemFree:/ {f=$2} /^Buffers:/ {b=$2} /^Cached:/ {c=$2}
         END {if (a == "") a = f + b + c; printf "%d", (t - a) / 1024}'
mem_used() { awk "$MEM_AWK" /proc/meminfo 2>/dev/null; }      # obsazena pamet uzlu [MB]
declare -A HELP_PEAK                                          # {pomocny uzel: nejvetsi obsazena pamet [MB]}
mem_helpers() {
    local h m
    for h in "${RUN_NODES[@]:1}"; do
        m=$(on_node "$h" "awk '$MEM_AWK' /proc/meminfo")
        [ "${m:-0}" -gt "${HELP_PEAK[$h]:-0}" ] 2>/dev/null && HELP_PEAK[$h]=$m
    done
}
mem_note() {   # log cas - prubeh pameti do pamet.log: krok, sekundy od zacatku kroku, MB, posledni zprava v logu
    [ -n "$MEM_PER_MFACE" ] || return 0
    local d=$((MEM_NOW - MEM_LAST)) t=$(($2 - T_STEP)) s=${1#./}      # ./log.solve -> solve, cast_1/log.solve -> cast_1/solve
    [ "${d#-}" -ge 500 ] || [ $((t - MEM_TIME)) -ge 300 ] || return 0
    MEM_LAST=$MEM_NOW; MEM_TIME=$t
    echo "${s/log./} $t $MEM_NOW $(grep '^>> ' "$1" 2>/dev/null | tail -1 | cut -c4-70)" >> "$OUT/pamet.log"
}
node_idle() {   # uzel skoro nic nepocita (zatez pod 30 % pouzitych jader, nejmene 2.5)
    awk -v np="$NP" '{lim = 0.3 * np; if (lim < 2.5) lim = 2.5; exit !($1 < lim)}' /proc/loadavg 2>/dev/null
}
end_parts() { [ -n "$CAST" ] || rm -f cast_*/solve.py; }           # cast na jinem uzlu skonci, kdyz o solve.py prijde
trap '[ -n "$CUR_PID" ] && stop_fluent "$CUR_PID"; end_parts; free_spares
      write_state stopped 130 "preruseno"; exit 130' INT TERM
LEAD_AT=$T0
LEAD_MISS=0
lead_gone() {   # cas - cast pocitana pro jiny uzel: 0 = vysledek uz nikdo nechce (run_item.sh na uzlu LEAD nebezi)
    [ -n "$CAST" ] || return 1
    [ -f "$CAST/solve.py" ] || return 0
    [ $(($1 - LEAD_AT)) -ge 300 ] || return 1
    LEAD_AT=$1
    if on_node "${LEAD% *}" "kill -0 ${LEAD#* }"; then LEAD_MISS=0; else LEAD_MISS=$((LEAD_MISS + 1)); fi
    [ "$LEAD_MISS" -ge 3 ]
}

# Hlaseni, po kterych Fluent vubec nenabehne: chybi licence, nebo se nespojily uzly (vypocet pres vic uzlu)
LIC_ERR='license not available|Unable to (check ?out|obtain) .*licen[cs]e|licen[cs]e (checkout|request) failed|LICENSE MANAGER ERROR|Unexpected license problem'
MPI_ERR='Fatal error in PMPI|UCX +ERROR no usable|fi_open domain failed|Abort\([0-9]+\) on node|HYDU?_|mpirun.*not found|Unable to (start|launch|initialize) MPI|Application is timed out'
START=0                                   # [s] do kdy musi Fluent zacit skript (0 = nehlidat)
[ "$LIC_WAIT" -gt 0 ] && START=${START_LIMIT:-1200}
LIC_SPENT=0
lic_wait() {   # log - chybi v nem licence? Pocka 5 minut (celkem nejvys LIC_WAIT) a vrati 0 = zkusit to znovu
    local i
    [ "$LIC_SPENT" -lt "$LIC_WAIT" ] && grep -qE "$LIC_ERR" "$1" 2>/dev/null || return 1
    echo ">> $(date '+%F %T') chybi volne licence ANSYS - dalsi pokus za 5 minut"
    write_state "$STAGE" "" "ceka na licence ANSYS"
    for ((i = 0; i < 30; i++)); do
        stopped && return 1
        sleep 10
    done
    LIC_SPENT=$((LIC_SPENT + 300))
    write_state "$STAGE"
}

# Fluent po konci journalu ceka na vyzve -> po ">> HOTOVO" / ">> CHYBA" / ">> OPAKOVAT" a klidu v logu ukoncit;
# taky casovy limit, STOP soubor davky a (s limitem stall) zaseknuta sit: dlouho zadny vypis a uzel nic nepocita.
# S limitem start se ukonci i Fluent, ktery do te doby nezacal skript (prvni ">> " v logu) - licence nebo spojeni uzlu.
# Pri vypoctu pres vic uzlu se limit stall nediva na zatez: kdyz se spojeni prerusi, procesy na sebe cekaji naplno.
# STALLED=1, kdyz krok skoncil zaseknutim nebo casovym limitem; MEM_PEAK = nejvetsi obsazena pamet uzlu [MB].
monitor() {   # pid log limit [stall] [start]
    local pid=$1 log=$2 limit=$3 stall=${4:-0} start=${5:-0} last_size=-1 last_change now size help_at=0
    last_change=$(date +%s); STALLED=0; MEM_PEAK=0; MEM_LAST=0; MEM_TIME=0; HELP_PEAK=()
    while kill -0 "$pid" 2>/dev/null; do
        sleep 5
        now=$(date +%s)
        size=$(stat -c %s "$log" 2>/dev/null || echo 0)
        [ "$size" != "$last_size" ] && { last_size=$size; last_change=$now; }
        MEM_NOW=$(mem_used); MEM_NOW=${MEM_NOW:-0}
        [ "$MEM_NOW" -gt "$MEM_PEAK" ] && MEM_PEAK=$MEM_NOW
        mem_note "$log" "$now"
        [ ${#RUN_NODES[@]} -gt 1 ] && [ $((now - help_at)) -ge 60 ] && { mem_helpers; help_at=$now; }
        if [ "$start" -gt 0 ]; then
            if grep -q '^>> ' "$log" 2>/dev/null; then
                start=0
            elif [ $((now - T_STEP)) -ge "$start" ] || \
                 { [ $((now - last_change)) -ge 15 ] && grep -qE "$LIC_ERR|$MPI_ERR" "$log" 2>/dev/null; }; then
                stop_fluent "$pid"; break
            fi
        fi
        if grep -qE "^>> (HOTOVO|CHYBA|OPAKOVAT)" "$log" 2>/dev/null && [ $((now - last_change)) -ge 15 ]; then
            stop_fluent "$pid"; break
        fi
        if [ $((now - last_change)) -ge 120 ] && tail -1 "$log" 2>/dev/null | grep -qE '^(Meshing)?> *$'; then
            stop_fluent "$pid"; break
        fi
        if [ "$stall" -gt 0 ] && [ $((now - last_change)) -ge "$stall" ] && { [ ${#RUN_NODES[@]} -gt 1 ] || node_idle; }; then
            echo ">> POZOR: zaseknuto - $((now - last_change)) s bez vypisu" >> "$log"
            STALLED=1; stop_fluent "$pid"; break
        fi
        if [ $((now - T_STEP)) -ge "$limit" ]; then
            echo ">> CHYBA: casovy limit $limit s" >> "$log"; STALLED=1; stop_fluent "$pid"; break
        fi
        if stopped; then
            echo ">> CHYBA: zastaveno uzivatelem" >> "$log"; stop_fluent "$pid"; break
        fi
        if lead_gone "$now"; then
            echo ">> CHYBA: vypocet, ke kteremu cast patri, uz nebezi" >> "$log"; stop_fluent "$pid"; break
        fi
    done
    wait "$pid" 2>/dev/null
    CUR_PID=""
}

echo ">> $(date '+%F %T') uzel $ME, $NP jader, Fluent: $FLUENT_RUN"

# ---------------------- SIT -------------------------------------------
# hotova sit: mesh_info.json s "ok", nebo (davky do 19. 12. 2026, kde mesh_info.json po opakovani site chybel)
# zaznam HOTOVO v log.mesh
if [ -z "$CAST" ] && { [ ! -f mesh.msh.h5 ] || \
        ! { grep -q '"ok": true' mesh_info.json 2>/dev/null || grep -q "^>> HOTOVO" log.mesh 2>/dev/null; }; }; then
    STAGE=meshing; write_state $STAGE
    if [ ! -f geometry/system.stl ] && [ -f geometry/system.stl.gz ]; then     # geometrie auta se posila komprimovana
        gzip -dc geometry/system.stl.gz > geometry/system.stl.tmp && mv -f geometry/system.stl.tmp geometry/system.stl \
            || fail "geometrie nejde rozbalit (plny disk?)"
    fi
    rm -f mesh_relax.txt pamet.log log.mesh.pokus*         # logy a stupen z minuleho spusteni
    for ((try = 1; try <= MESH_TRIES; try++)); do
        rm -f mesh.msh.h5 mesh_info.json
        T_STEP=$(date +%s)
        : > log.mesh                      # ">>": hlaseni pridana timhle skriptem by jinak Fluent prepsal
        run_fluent 3d -meshing -g -t"$NP" -i mesh.py >> log.mesh 2>&1 < /dev/null &
        CUR_PID=$!; monitor $CUR_PID log.mesh "$MESH_TIMEOUT" "$MESH_STALL" "$START"
        echo "spicka pameti sit: $MEM_PEAK MB" >> env.txt
        [ -f mesh.msh.h5 ] && grep -q "^>> HOTOVO" log.mesh && break
        lic_wait log.mesh && { try=$((try - 1)); continue; }
        # dalsi pokus (stupen +1) po OPAKOVAT, zaseknuti, casovem limitu nebo padu Fluentu bez hlasene chyby
        [ "$try" -lt "$MESH_TRIES" ] || break
        [ "$STALLED" = 1 ] || ! grep -q "^>> CHYBA" log.mesh || break
        stopped && break
        cp -f log.mesh "log.mesh.pokus$try"
        if grep -q '^>> ' log.mesh; then
            relax=$(( $(cat mesh_relax.txt 2>/dev/null || echo 0) + 1 ))
            echo "$relax" > mesh_relax.txt
            echo ">> $(date '+%F %T') sit se nedokoncila (pokus $try) - opakuji opatrneji, stupen $relax"
        else
            echo ">> $(date '+%F %T') sitovac nenabehl (pokus $try) - spoustim ho znovu"
        fi
    done
    if [ ! -f mesh.msh.h5 ] || ! grep -q "^>> HOTOVO" log.mesh; then
        fail "sit se nevytvorila: $(grep -E '^>> (CHYBA|OPAKOVAT)|Error' log.mesh | tail -1 | cut -c1-140) | prvni potiz: $(grep -E '^>> POZOR' log.mesh | head -1 | cut -c4-150)"
    fi
    [ -f geometry/system.stl.gz ] && rm -f geometry/system.stl
fi

# ---------------------- VYPOCET ---------------------------------------
total() { grep -oE "^Total $1 : [0-9]+" log.mesh 2>/dev/null | tail -1 | grep -oE '[0-9]+$'; }
FACES=$(total faces)
CELLS=$(total cells)
free_gb() { awk '/^MemAvailable:/ {printf "%d", $2 / 1048576}' /proc/meminfo 2>/dev/null; }
need_gb() {   # pocet uzlu -> pamet, kterou vypocet potrebuje na kazdem z nich [GB]
    awk -v f="${FACES:-0}" -v g="$MEM_PER_MFACE" -v c="${CELLS:-0}" -v m="$MEM_PER_MCELL" -v b="$MEM_FLUENT" \
        -v e="$MEM_GROUP" -v n="$1" 'BEGIN {printf "%d", b + (n > 1 ? e : 0) + (g * f + m * c) / 1e6 / n + 0.5}'
}
check_node() {   # uzel nejvyssi_zatez - da se na nem ted pocitat? GOT = volna pamet [GB], WHY = proc ne
    local out
    WHY=""; GOT=0
    out=$(on_node "$1" "[ -f '$PWD/solve.py' ] && awk '/^MemAvailable:/ {printf \"%d \", \$2 / 1048576}' /proc/meminfo && cat /proc/loadavg")
    if [ -z "$out" ]; then
        WHY="$1 neodpovida"
    elif ! echo "$out" | awk -v lim="$2" '{exit !($2 < lim)}'; then
        WHY="$1 je obsazeny"
    else
        GOT=${out%% *}
    fi
    [ -z "$WHY" ]
}
take_spare() {   # pamet [GB] - zabere jiny volny uzel ze seznamu, ktery k davce nahrala aplikace; SPARE = jeho jmeno
    local claim
    for SPARE in $(cat "${SPARE_FILE:-/dev/null}" 2>/dev/null); do
        case " ${RUN_NODES[*]} ${HELPERS:-} " in *" $SPARE "*) continue;; esac
        # od spusteni davky ho mohl nekdo obsadit: nesmi na nem nic bezet a nikdo byt prihlaseny
        check_node "$SPARE" 1 && [ "$GOT" -ge "$1" ] && [ "$(on_node "$SPARE" "who | wc -l")" = 0 ] || continue
        claim="$(dirname "$SPARE_FILE")/claims/.nahradni.$SPARE"
        mkdir "$claim" 2>/dev/null && { SPARES+=("$claim"); return 0; }
    done
    return 1
}
join_nodes() {   # pouzitelne uzly skupiny do RUN_NODES; LOW = nejmensi volna pamet [GB], BAD = proc nektere chybi
    local h why got want n
    n=$(($(echo ${HELPERS:-} | wc -w) + 1))                          # kolik ji potrebuje kazdy uzel cele skupiny,
    if [ "$SPLIT_FROM" -gt 0 ] && [ "$n" -ge "$SPLIT_FROM" ] && [ "$(need_gb $((n / 2)))" -le "$FREE" ]; then
        n=$((n / 2))                                                 # nebo jeji poloviny (dalsi rychlosti zaroven)
    fi
    want=$(need_gb "$n")
    free_spares
    RUN_NODES=("$ME"); LOW=$FREE; BAD=""
    for h in ${HELPERS:-}; do
        check_node "$h" "$(awk -v np="$NP" 'BEGIN {print (np > 8.4 ? 0.3 * np : 2.5)}')"
        why=$WHY; got=$GOT
        if [ -n "$why" ] || [ "$got" -lt "$want" ]; then
            if take_spare "$want"; then
                echo ">> $(date '+%F %T') ${why:-$h ma jen $got GB volne pameti}, misto nej pocita $SPARE"
                echo "nahradni uzel: $SPARE (${why:-$h ma malo volne pameti})" >> env.txt
                h=$SPARE; got=$GOT
            elif [ -n "$why" ]; then
                BAD="$BAD, $why"; continue
            fi
        fi
        RUN_NODES+=("$h"); [ "$got" -lt "$LOW" ] && LOW=$got
    done
    BAD=${BAD#, }
}
grow_nodes() {   # sit vysla vetsi, nez cekala aplikace: prida k RUN_NODES volne uzly (take_spare), az se vypocet vejde
    local n
    LOW=${LOW:-$FREE}
    for ((n = ${#RUN_NODES[@]}; n < 9; n++)); do
        [ "$(need_gb "$n")" -le "$LOW" ] || continue
        while [ ${#RUN_NODES[@]} -lt "$n" ]; do
            take_spare "$(need_gb "$n")" || return 1
            RUN_NODES+=("$SPARE"); [ "$GOT" -lt "$LOW" ] && LOW=$GOT
        done
        return 0
    done
    return 1
}
fewer_nodes() {   # licence se pocitaji po jadrech: necha polovinu uzlu, nejmene ale tolik, aby se vypocet vesel
    local n=${#RUN_NODES[@]} k
    for ((k = (n + 1) / 2; k < n; k++)); do
        [ "$(need_gb "$k")" -le "$LOW" ] && { RUN_NODES=("${RUN_NODES[@]:0:$k}"); return 0; }
    done
    return 1
}
# Kdyz pamet dojde az za behu, system Fluent ukonci bez hlaseni a cas je pryc - proto se pocita predem ze skutecneho
# poctu ploch site. Vypocet, ktery se na jeden uzel vejde, dostane skupinu taky, kdyz ji worker.sh preda.
pick_nodes() {
    local need n t0 k
    FREE=$(free_gb); need=$(need_gb 1); t0=$(date +%s)
    echo "pamet pro vypocet: odhad $need GB, volnych ${FREE:-?} GB" >> env.txt
    [ -n "$FREE" ] || FREE=999
    if [ "$NODES" -gt 1 ] || [ "$need" -gt "$FREE" ] || [ -n "${HELPERS:-}" ]; then
        while [ -n "${HELPERS:-}" ]; do
            join_nodes; k=${#RUN_NODES[@]}
            # cela skupina, nebo po 10 minutach aspon tolik uzlu, aby se vypocet vesel
            if [ "$(need_gb "$k")" -le "$LOW" ] && { [ -z "$BAD" ] || [ $(($(date +%s) - t0)) -ge 600 ]; }; then
                [ -z "$BAD" ] || echo "vynechane uzly: $BAD" >> env.txt
                return
            fi
            [ -n "$BAD" ] && [ $(($(date +%s) - t0)) -lt "$NODES_WAIT" ] || break
            stopped && fail "zastaveno uzivatelem"
            write_state $STAGE "" "ceka na uzly: $BAD"
            sleep 60
        done
        k=${#RUN_NODES[@]}
        if [ "$need" -gt "$FREE" ] && grow_nodes; then
            echo ">> $(date '+%F %T') vypocet potrebuje vic pameti ($need GB), pocitaji ho uzly ${RUN_NODES[*]}"
            echo "pridane uzly: ${RUN_NODES[*]:$k}" >> env.txt
            return
        fi
        RUN_NODES=("$ME")
        [ -z "${HELPERS:-}" ] || echo "vynechane uzly: ${BAD:-na $HELPERS je malo volne pameti ($LOW GB)}" >> env.txt
        [ "$need" -le "$FREE" ] && return
        for ((n = 2; n < 9; n++)); do [ "$(need_gb $n)" -le "${LOW:-$FREE}" ] && break; done
        NEED_NODES=$n
        [ -n "$BAD" ] && fail "vypocet potrebuje vic uzlu s volnou pameti ($n): $BAD"
        fail "vypocet se do pameti nevejde: na $k uzlu potrebuje asi $(need_gb "$k") GB, volnych je ${LOW:-$FREE} GB; pocet uzlu, na ktere se vejde: $n"
    fi
}
# numpy z python3 uzlu, jinak z Fluentu: prevod vysledku a slozeni casti vypoctu
PYX=""
for p in python3 /software/ansys_inc/v251/commonfiles/CPython/3_10/*/Release/python/bin/python3; do
    if command -v "$p" > /dev/null 2>&1 && "$p" -c "import numpy" > /dev/null 2>&1; then PYX=$p; break; fi
done
# Uzly posilaji data pres nejrychlejsi kartu, kterou maji. Kdyz ji nemaji vsechny (InfiniBand jen nektere), kazdy by
# pouzil jinou sit a nespojily by se - potom se Fluentu urci nejrychlejsi karta spolecna vsem.
declare -A NETS                           # {uzel: radky "karta sit rychlost [Mb/s]" od nejrychlejsi}
NET=""                                    # urcena karta, "" = necha se na Fluentu
NET_CMD='PATH=$PATH:/sbin:/usr/sbin; ip -4 route show proto kernel scope link | while read -r n x c x; do
    [ -e /sys/class/net/$c/device ] || case $c in bond*) ;; *) continue;; esac
    s=$(cat /sys/class/net/$c/speed 2>/dev/null); echo "$c $n ${s:-0}"; done | sort -k3,3nr'
pick_net() {   # karta pro spojeni uzlu RUN_NODES -> NET
    local h c n s top same=1 note
    NET=""
    [ ${#RUN_NODES[@]} -gt 1 ] || return
    for h in "${RUN_NODES[@]}"; do
        [ -n "${NETS[$h]:-}" ] && continue
        [ "$h" = "$ME" ] && NETS[$h]=$(bash -c "$NET_CMD" 2>/dev/null) || NETS[$h]=$(on_node "$h" "$NET_CMD")
        [ -n "${NETS[$h]}" ] || return    # nejde zjistit
    done
    top=$(head -1 <<< "${NETS[$ME]}"); top=${top% *}
    for h in "${RUN_NODES[@]:1}"; do [ "$(head -1 <<< "${NETS[$h]}" | cut -d' ' -f1,2)" = "$top" ] || same=0; done
    note="nejrychlejsi karta uzlu ${top% *} $(head -1 <<< "${NETS[$ME]}" | cut -d' ' -f3) Mb/s"
    if [ "$same" = 0 ]; then
        while read -r c n s; do
            for h in "${RUN_NODES[@]:1}"; do grep -qF "$c $n " <<< "${NETS[$h]}" || continue 2; done
            NET=$c; note="spolecna karta $c $s Mb/s, rychlejsi nemaji vsechny uzly"; break
        done <<< "${NETS[$ME]}"
        [ -n "$NET" ] || note="uzly nemaji spolecnou kartu"
    fi
    echo "spojeni ${RUN_NODES[*]}: $note" >> "$OUT/env.txt"
}
# Spojeni uzlu pres TCP (-peth) je na Chronosu vyzkousene. Bez nej hleda Fluent InfiniBand a na nekterych uzlech hned
# spadne (UCX, OFI). Dalsi zpusoby jsou zaloha, kdyby prvni prestal fungovat; promenne pred prepinaci se nastavi do
# prostredi.
MPI_WAYS=("-peth" "FI_PROVIDER=tcp I_MPI_OFI_PROVIDER=tcp -peth" "-mpi=openmpi -peth")
MPI_WAY=${MPI_WAY:-0}                     # ktery z nich plati (cast vypoctu ho dostane od uzlu LEAD)
MPI_LEFT=$((${#MPI_WAYS[@]} - 1))         # kolik jich jeste zbyva vyzkouset
fluent_solver() {   # Fluent se solve.py na uzlech RUN_NODES, spojenych zpusobem MPI_WAY
    local opts=(-t"$NP") w
    rm -f fluent.hosts                    # podle nej solve.py pozna, na kolika uzlech bezi
    if [ ${#RUN_NODES[@]} -gt 1 ]; then
        printf "%s:$NP\n" "${RUN_NODES[@]}" > fluent.hosts
        opts=(-t$((NP * ${#RUN_NODES[@]})) -cnf=fluent.hosts -ssh)
        for w in ${MPI_WAYS[$MPI_WAY]}; do
            case $w in -*) opts+=("$w");; *) export "$w";; esac
        done
        [ -n "$NET" ] && export FI_TCP_IFACE=$NET FI_SOCKETS_IFACE=$NET OMPI_MCA_btl_tcp_if_include=$NET
    fi
    run_fluent 3ddp -g "${opts[@]}" -i solve.py
}
can_split() {   # muzou dalsi rychlosti bezet zaroven, kazda na polovine uzlu? (dost uzlu i pameti)
    local n=${#RUN_NODES[@]}
    [ "$SPLIT_FROM" -gt 0 ] && [ "$n" -ge "$SPLIT_FROM" ] && [ ${#SPEED[@]} -gt 2 ] && [ -n "$PYX" ] && \
        [ "$(need_gb $((n / 2)))" -le "${LOW:-0}" ]
}
last_error() { grep -E '^>> (CHYBA|POZOR)|Error' "$1" | tail -1 | sed 's/^>> CHYBA: //'; }
solve() {   # slozka limit - spusti solve.py ve slozce a pocka na konec; 0 = vypocet dobehl
    local log=$1/log.solve stall start
    RUN_DIR=$1
    while :; do
        if [ "$RUN_DIR" = . ]; then       # dalsi rychlosti pobezi zaroven -> tady jen prvni
            rm -f pripady.txt
            can_split && echo "${SPEED[0]}" > pripady.txt
        fi
        stall=${SOLVE_STALL:-0}; start=$START
        [ ${#RUN_NODES[@]} -gt 1 ] && { stall=${SOLVE_STALL:-3600}; [ "$start" -gt 0 ] || start=${START_LIMIT:-1200}; }
        pick_net
        T_STEP=$(date +%s)
        : > "$log"                        # ">>": hlaseni pridana timhle skriptem by jinak Fluent prepsal
        (cd "$RUN_DIR" && fluent_solver) >> "$log" 2>&1 < /dev/null &
        CUR_PID=$!; monitor $CUR_PID "$log" "$2" "$stall" "$start"
        clean_helpers
        grep -q '"ok": true' "$RUN_DIR/results/summary.json" 2>/dev/null && return 0
        grep -q '^>> ' "$log" && return 1                    # skript bezel, chyba je v nem
        # na licence pro vic jader se ceka jen poprve, potom radsi hned mene uzlu
        if [ "$LIC_SPENT" -gt 0 ] && grep -qE "$LIC_ERR" "$log" && fewer_nodes; then
            echo ">> $(date '+%F %T') licence pro vic jader nejsou volne - dal jen na uzlech ${RUN_NODES[*]}"
            write_state "$STAGE"
            continue
        fi
        lic_wait "$log" && continue
        stopped && return 1
        [ ${#RUN_NODES[@]} -gt 1 ] || return 1
        if ! grep -qE "$LIC_ERR" "$log"; then
            cp -f "$log" "$OUT/log.spojeni$((MPI_WAY + 1))"
            echo ">> $(date '+%F %T') uzly ${RUN_NODES[*]} se nespojily (${MPI_WAYS[$MPI_WAY]})"
            MPI_WAY=$(((MPI_WAY + 1) % ${#MPI_WAYS[@]})); MPI_LEFT=$((MPI_LEFT - 1))
            [ "$MPI_LEFT" -ge 0 ] && continue
            MPI_WAY=0
        fi
        # zadny zpusob nefunguje, staci na to jeden vadny uzel: na polovine, naposled na jednom, dokud staci pamet
        fewer_nodes || return 1
        echo ">> $(date '+%F %T') dal jen na uzlech ${RUN_NODES[*]}"
        write_state "$STAGE"
    done
}
net_sent() {   # data odeslana sitovymi kartami uzlu (jmeno, rychlost [Mb/s], MB) - ktera nese provoz mezi uzly
    local c sent
    for c in /sys/class/net/*; do
        [ "${c##*/}" = lo ] && continue
        sent=$(cat "$c/statistics/tx_bytes" 2>/dev/null)
        echo "${c##*/} ($(cat "$c/speed" 2>/dev/null)) $((${sent:-0} / 1048576))"
    done | paste -sd, -
}
note_run() {   # predpona - pamet a uzly posledniho vypoctu do env.txt
    local h
    echo "$1spicka pameti vypocet: $MEM_PEAK MB"
    [ ${#RUN_NODES[@]} -gt 1 ] || return
    echo "$1uzly: ${RUN_NODES[*]}"
    for h in "${RUN_NODES[@]:1}"; do echo "$1spicka pameti $h: ${HELP_PEAK[$h]:-0} MB"; done
}

STAGE=solving
if [ -n "$CAST" ]; then                   # jen cast vypoctu pro uzel LEAD (start_part)
    [ -f "$CAST/solve.py" ] || exit 1
    echo "$ME $$" > "$CAST/pid"
    FREE=$(free_gb); FREE=${FREE:-999}; LOW=${LOW:-$FREE}
    RUN_NODES=("$ME" ${HELPERS:-})
    write_state $STAGE
    solve "$CAST" "$SOLVE_TIMEOUT"; rc=$?
    note_run "$CAST " >> "$CAST/env.txt"
    [ "$rc" = 0 ] || fail "$(last_error "$CAST/log.solve")"
    write_state done 0
    exit 0
fi

# ---------------------- DALSI RYCHLOSTI ZAROVEN -----------------------
new_part() {   # slozka rychlosti... - pripravi slozku pro cast vypoctu
    local dir=$1; shift
    rm -rf "$dir"; mkdir -p "$dir/results"; cp -f solve.py "$dir/"; echo "$*" > "$dir/pripady.txt"
}
time_left() { local s=$((SOLVE_TIMEOUT - ($(date +%s) - T_SOLVE))); echo $((s > 3600 ? s : 3600)); }
start_part() {   # slozka uzel [dalsi uzly] - spusti cast vypoctu na jinych uzlech; PART = "uzel pid", 1 = nenabehla
    local dir=$1 node=$2 i
    shift 2
    on_node "$node" "cd '$PWD' || exit 1
        for i in 1 2 3 4 5 6 7 8; do ls $dir > /dev/null 2>&1; [ -f $dir/solve.py ] && break; sleep 2; done
        CAST=$dir CAST_LIMIT=$(time_left) HELPERS='$*' LEAD='$ME $$' LOW=$LOW MPI_WAY=$MPI_WAY \
            STOP_FILE='${STOP_FILE:-}' nohup bash run_item.sh $NP > $dir/run.log 2>&1 < /dev/null &"
    for ((i = 0; i < 24; i++)); do
        ls "$dir" > /dev/null             # sdileny disk: soubory z jineho uzlu se jinak ukazou az za chvili
        PART=$(cat "$dir/pid" 2>/dev/null)
        [ -n "$PART" ] && return 0
        sleep 5
    done
    rm -f "$dir/solve.py"                 # kdyby se rozbehla pozdeji, hned skonci
    return 1
}
wait_part() {   # slozka - pocka, az cast na jinych uzlech skonci; 1 = prestala bezet bez vysledku
    local n=0 gone=0
    until grep -qE '"stage":"(done|failed|stopped)"' "$1/state.json" 2>/dev/null; do
        sleep 10
        n=$((n + 1)); [ $((n % 18)) = 0 ] || continue
        if on_node "${PART% *}" "kill -0 ${PART#* }"; then gone=0; else gone=$((gone + 1)); fi
        [ "$gone" -ge 3 ] && return 1
    done
}
merge_parts() {   # slozky... - vysledky casti do results/, zaznamy k ostatnim; MISSING = rychlosti bez vysledku
    local d out
    out=$("$PYX" - "$SPEEDS" "$@" 2>&1 << 'PY' | tail -1
import csv
import json
import os
import re
import sys
import time

order, folders = sys.argv[1].split(","), sys.argv[2:]
pos = {n: i for i, n in enumerate(order)}


def load(fn):
    try:
        with open(fn) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def table(fn):
    try:
        with open(fn, newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def turbulence(text):
    """Nastaveni turbulence ze zapsaneho stavu Fluentu. Cele texty se porovnat nedaji: po nacteni ulozeneho pripadu
    v nich Fluent uvadi i polozky, ktere predtim nevypsal."""
    keys = ("model", "k_omega_model", "transition_module")
    found = [re.search(r"'%s': [\"']*([^\"',}]*)" % k, str(text)) for k in keys]
    found.append(re.search(r"'curvature_correction': \{'enabled': (\w+)", str(text)))
    return [m and m.group(1) for m in found]


main, rows = load("results/summary.json"), table("results/forces.csv")
head = list(rows[0]) if rows else []
for d in folders:
    res = os.path.join(d, "results")
    part, have = load(os.path.join(res, "summary.json")), {c["name"] for c in main["cases"]}
    new = [c for c in part.get("cases") or [] if c["name"] not in have]
    for f in sorted({f for c in new for f in c.get("files") or []}):
        t = time.time()                       # soubory zapsal jiny uzel, na sdilenem disku se objevi az za chvili
        while not os.path.isfile(os.path.join(res, f)) and time.time() - t < 90:
            os.listdir(res)
            time.sleep(3)
    main["cases"] += new
    said = list(part.get("warnings") or [])
    if part.get("viscous") and turbulence(part["viscous"]) != turbulence(main.get("viscous")):
        said.append("%s: jiny model turbulence nez u prvni rychlosti" % d)
    main["warnings"] += [w for w in said if w not in main["warnings"]]
    main.setdefault("split", []).append({"dir": d, "cases": [c["name"] for c in new], "nodes": part.get("nodes"),
                                         "seconds": part.get("seconds"), "start": part.get("start"),
                                         "error": part.get("error")})
    own = table(os.path.join(res, "forces.csv"))
    head = head or (list(own[0]) if own else [])
    rows += [r for r in own if r["case"] in {c["name"] for c in new}]
    for f in sorted(os.listdir(res)) if os.path.isdir(res) else []:
        if f not in ("summary.json", "forces.csv") and not f.endswith(".tmp"):
            os.replace(os.path.join(res, f), os.path.join("results", f))
main["cases"].sort(key=lambda c: pos.get(c["name"], 99))
missing = [n for n in order if n not in {c["name"] for c in main["cases"]}]
main.pop("skipped", None)
if missing:
    main["skipped"] = missing
with open("results/summary.json.tmp", "w") as fh:
    json.dump(main, fh, indent=1)
os.replace("results/summary.json.tmp", "results/summary.json")
if head:
    with open("results/forces.csv.tmp", "w", newline="") as fh:
        w = csv.DictWriter(fh, head, restval="nan", extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: pos.get(r["case"], 99)))
    os.replace("results/forces.csv.tmp", "results/forces.csv")
print("SLOZENO " + " ".join(missing))
PY
)
    for d in "$@"; do
        [ -f "$d/log.solve" ] && \
            { echo; echo ">> ---------- $d: $(cat "$d/pripady.txt")"; cat "$d/log.solve"; } >> log.solve
        [ -s "$d/run.log" ] && sed "s/^/$d: /" "$d/run.log"
        cat "$d/pamet.log" >> pamet.log 2>/dev/null
        grep -E "^($d |spojeni )" "$d/env.txt" >> env.txt 2>/dev/null
        cp -n "$d"/log.spojeni* . 2>/dev/null
        grep -q "^>> CHYBA: sit nejde nacist" "$d/log.solve" 2>/dev/null && \
            rm -f "results/${SPEED[0]}.cas.h5"            # vadny soubor: opakovani zacne od site
    done
    case $out in
        SLOZENO*) MISSING=${out#SLOZENO}; MISSING=${MISSING# }; rm -rf "$@";;
        *) MISSING="${SPEED[*]:1}"; echo ">> POZOR: casti vypoctu nejde slozit: $out";;       # slozky zustanou
    esac
}
run_parts() {   # dalsi rychlosti zaroven: jedna na prvni polovine uzlu (tady), zbytek na druhe
    local all=("${RUN_NODES[@]}") half=$(((${#RUN_NODES[@]} + 1) / 2)) far=1
    ALL_NODES="${all[*]}"
    new_part cast_1 "${SPEED[1]}"
    new_part cast_2 "${SPEED[@]:2}"
    if start_part cast_2 "${all[@]:$half}"; then
        echo ">> $(date '+%F %T') zaroven ${SPEED[1]} na ${all[*]:0:$half} a ${SPEED[*]:2} na ${all[*]:$half}"
    else
        echo ">> $(date '+%F %T') na uzlech ${all[*]:$half} se vypocet nespustil - dalsi rychlosti budou po sobe"
        far=0; ALL_NODES=""; echo "${SPEED[*]:1}" > cast_1/pripady.txt
    fi
    RUN_NODES=("${all[@]:0:$half}")
    write_state $STAGE
    solve cast_1 "$(time_left)"
    note_run "cast_1 " >> env.txt
    [ "$far" = 1 ] && wait_part cast_2
    ALL_NODES=""
    merge_parts cast_1 cast_2
    # co jedna cast nespocitala, zkusi jeste jednou tahle polovina uzlu
    if [ -n "$MISSING" ] && [ ! -d cast_1 ] && ! stopped && \
            [ $(($(date +%s) - T_SOLVE + 3600)) -lt "$SOLVE_TIMEOUT" ]; then
        echo ">> $(date '+%F %T') znovu na uzlech ${RUN_NODES[*]}: $MISSING"
        write_state $STAGE
        new_part cast_3 $MISSING
        solve cast_3 "$(time_left)"
        note_run "cast_3 " >> env.txt
        merge_parts cast_3
    fi
    RUN_NODES=("${all[@]}")
    rm -f pripady.txt
}

[ -n "$MEM_PER_MFACE" ] && pick_nodes
write_state $STAGE
rm -rf results cast_* log.spojeni*; mkdir -p results
[ -f pamet.log ] && sed -i '/^mesh /!d' pamet.log      # hotova sit: radky z minuleho vypoctu
[ ${#RUN_NODES[@]} -gt 1 ] && echo "odeslano pred [MB]: $(net_sent)" >> env.txt
T_SOLVE=$(date +%s)
solve . "$SOLVE_TIMEOUT"
note_run "" >> env.txt
[ ${#RUN_NODES[@]} -gt 1 ] && echo "odeslano po [MB]: $(net_sent)" >> env.txt
if ! grep -q '"ok": true' results/summary.json 2>/dev/null; then
    why=$(last_error log.solve)
    if grep -qE "$LIC_ERR" log.solve && ! grep -q '^>> ' log.solve; then
        why="chybi volne licence ANSYS"
    elif [ ${#RUN_NODES[@]} -gt 1 ] && grep -qE "$MPI_ERR" log.solve; then
        why="spojeni uzlu ${RUN_NODES[*]} selhalo"
    fi
    fail "vypocet nedobehl: $why"
fi
MISSING=""
[ -f pripady.txt ] && run_parts
free_spares
if [ -n "$MISSING" ]; then
    stopped && fail "zastaveno uzivatelem"
    fail "bez vysledku zustaly rychlosti $MISSING: $(last_error log.solve)"
fi

# ---------------------- ZABALENI --------------------------------------
write_state packing
# objemova data (rychlosti v uzlech site) -> float32 .npz, jinak gzip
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
cp -f log.* mesh_info.json case.json env.txt pamet.log results/ 2>/dev/null
write_state done 0 "$(grep -c '"converged": true' results/summary.json) ustalenych pripadu"
echo ">> $(date '+%F %T') HOTOVO za $(( $(date +%s) - T0 )) s"
