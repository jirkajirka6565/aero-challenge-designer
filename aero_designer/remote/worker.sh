#!/bin/bash
# =====================================================================
#  worker.sh  -  davka navrhu (chladici soustavy nebo cela auta) na jednom uzlu Chronosu
#  Vygenerovano programem Aero Challenge Designer
#
#  Spousti aplikace:  ssh nXX "nohup bash ~/SKODA/_batch/<id>/worker.sh <id> <jader> > log 2>&1 &"
#  Chronos nema planovac: kazdy uzel bere modely z items.txt postupne; model si zabere atomickym
#  mkdir claims/<model> (prevzato z HotWing Traineru). Kazdy model bezi na vsech jadrech uzlu.
#  STOP soubor ve slozce davky = nebrat dalsi modely a ukoncit bezici Fluent.
#  Navrh s MEM_GB v item.env (cele auto) vezme jen uzel s dost pameti; vynechane se pocitaji do "small" ve workers/.
#
#  Skupina uzlu, ktere pocitaji jeden navrh spolecne:  worker.sh <id> <jader> n03,n04 <znacka>  spusteny se stejnymi
#  argumenty na kazdem z nich. Prvni skupinu vede: bere navrhy, ktere se do pameti jednoho uzlu nevejdou (NODES nebo
#  NODES_TEST v item.env), s GROUP_ALL=1 vsechny, a run_item.sh k vypoctu pouzije i ostatni uzly; ty do te doby jen
#  cekaji. Potom skupinu rozpusti (soubor claims/.<prvni>.<znacka>) a zbyle navrhy si uz bere kazdy uzel sam. Navrhy,
#  ktere na konci zbyly, protoze potrebuji vetsi skupinu, se pocitaji do "few".
#  HOLD=1 (davky aut): uzel zustane pro ostatni obsazeny po celou dobu, co worker bezi (hold).
# =====================================================================
BATCH_DIR="$(cd "$(dirname "$0")" && pwd)"
NP=${2:-12}
NODE=$(hostname -s)
IFS=, read -ra GROUP <<< "${3:-$NODE}"
FREE_FILE="claims/.${GROUP[0]}.${4:-0}"
T0=$(date +%s)
cd "$BATCH_DIR" || exit 1
mkdir -p claims workers
export STOP_FILE="$BATCH_DIR/STOP"
export SPARE_FILE="$BATCH_DIR/spare.txt"         # dalsi volne uzly: nahrada za obsazeny uzel skupiny (run_item.sh)
MEM=$(awk '/^MemTotal:/ {printf "%d", $2 / 1048576 + 0.5}' /proc/meminfo 2>/dev/null)
SMALL=0

say() { echo ">> $(date '+%F %T') $NODE $1"; }
note() {   # start [dalsi polozky] - stav workeru pro aplikaci
    echo "{\"node\":\"$NODE\",\"pid\":$$,\"start\":$1,\"np\":$NP${2:-}}" > "workers/$NODE.tmp"
    mv -f "workers/$NODE.tmp" "workers/$NODE.json"
}
hold() {   # Chronos hlasi uzel, na kterem zrovna nic nebezi, jako volny a nekdo si ho muze vzit: pomocny uzel, ktery
           # ceka na sit, nebo uzel bez licence. Worker se proto na svuj uzel prihlasi s terminalem - ostatni pak vidi
           # "<uzivatel> is connected". Prazdny radek kazdych 30 s drzi prihlaseni cinne; bez nej se samo ukonci.
    local t fails=0
    while [ "$fails" -lt 5 ] && kill -0 $$ 2>/dev/null; do
        t=$SECONDS
        while kill -0 $$ 2>/dev/null; do echo; sleep 30; done | \
            ssh -tt -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10 "$NODE" \
                "bash -c 'while read -r -t 150 x; do :; done'" > /dev/null 2>&1
        if [ $((SECONDS - t)) -lt 300 ]; then fails=$((fails + 1)); else fails=0; fi
        sleep 30
    done
}
val() { sed -n "s/^$2=\([0-9][0-9]*\).*/\1/p" "$1/item.env" 2>/dev/null | head -1; }      # slozka jmeno

take() {   # spocita navrhy, ktere jeste nikdo nema; $1 = kolik uzlu dostanou (1 = jen tenhle)
    local size=$1 item dir nodes need rc         # navrhy pro vetsi skupinu se preskoci
    while read -r item dir; do
        [ -z "$item" ] && continue
        [ -f "$STOP_FILE" ] && break
        nodes=$(val "$dir" NODES); nodes=${nodes:-1}
        need=$(val "$dir" MEM_GB)
        [ "$nodes" -gt "$size" ] && continue
        [ "$size" -gt 1 ] && [ "$nodes" = 1 ] && [ "${GROUP_ALL:-0}" != 1 ] && \
            [ "$(val "$dir" NODES_TEST)" != 1 ] && continue
        if [ -n "$need" ] && [ -n "$MEM" ] && [ "$MEM" -lt "$need" ]; then
            say "ma $MEM GB pameti, $item potrebuje $need GB - vynechava"
            SMALL=$((SMALL + 1)); continue
        fi
        mkdir "claims/$item" 2>/dev/null || continue
        echo "$NODE" > "claims/$item/node"
        say "bere $item"
        bash "$dir/run_item.sh" "$NP" > "$dir/run.log" 2>&1 < /dev/null
        rc=$?
        say "$item konec (kod $rc)"
    done < items.txt
}

few() {   # kolik navrhu nikdo nevzal, protoze potrebuji vic uzlu, nez ma skupina
    local item dir nodes n=0
    while read -r item dir; do
        nodes=$(val "$dir" NODES)
        [ -n "$item" ] && [ ! -d "claims/$item" ] && [ "${nodes:-1}" -gt ${#GROUP[@]} ] && n=$((n + 1))
    done < items.txt
    echo $n
}

wait_lead() {   # pomocny uzel: ceka, az prvni uzel skupinu rozpusti (nebo az tam prestane bezet worker)
    local n=0 gone=0 pid
    while [ ! -f "$FREE_FILE" ] && [ ! -f "$STOP_FILE" ]; do
        sleep 15
        n=$((n + 1)); [ $((n % 20)) = 0 ] || continue
        touch "workers/$NODE.json"                   # uzel je porad drzeny, i kdyz na nem nic nebezi
        pid=$(sed -n 's/.*"pid":\([0-9]*\).*/\1/p' "workers/${GROUP[0]}.json" 2>/dev/null)
        if [ -n "$pid" ] && timeout 30 ssh -n -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10 \
                "${GROUP[0]}" "kill -0 $pid" 2>/dev/null; then
            gone=0
        elif gone=$((gone + 1)); [ "$gone" -ge 3 ]; then
            say "- uzel ${GROUP[0]} prestal odpovidat"; break
        fi
    done
}

if [ "${HOLD:-0}" = 1 ]; then
    hold &
    HOLD_PID=$!
    trap 'kill "$HOLD_PID" $(pgrep -P "$HOLD_PID") 2>/dev/null' EXIT
fi
if [ ${#GROUP[@]} -gt 1 ]; then
    if [ "$NODE" = "${GROUP[0]}" ]; then
        export HELPERS="${GROUP[*]:1}"
        note "$T0" ",\"helpers\":\"$HELPERS\""
        take ${#GROUP[@]}
        unset HELPERS
        : > "$FREE_FILE"
    else
        note "$T0" ",\"helps\":\"${GROUP[0]}\""
        wait_lead
    fi
fi
note "$T0"
take 1
note 0 ",\"end\":$(date +%s),\"small\":$SMALL,\"few\":$(few)"
say "hotovo"
