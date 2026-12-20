#!/bin/bash
# =====================================================================
#  worker.sh  -  davka chladicich soustav na jednom uzlu Chronosu
#  Vygenerovano programem Aero Challenge Designer
#
#  Spousti aplikace:  ssh nXX "nohup bash ~/SKODA/_batch/<id>/worker.sh <id> <jader> > log 2>&1 &"
#  Chronos nema planovac: kazdy uzel bere modely z items.txt postupne; model si zabere atomickym
#  mkdir claims/<model> (prevzato z HotWing Traineru). Kazdy model bezi na vsech jadrech uzlu.
#  STOP soubor ve slozce davky = nebrat dalsi modely a ukoncit bezici Fluent.
# =====================================================================
BATCH_DIR="$(cd "$(dirname "$0")" && pwd)"
NP=${2:-12}
NODE=$(hostname -s)
cd "$BATCH_DIR" || exit 1
mkdir -p claims workers
echo "{\"node\":\"$NODE\",\"pid\":$$,\"start\":$(date +%s),\"np\":$NP}" > "workers/$NODE.json"
export STOP_FILE="$BATCH_DIR/STOP"
while read -r item dir; do
    [ -z "$item" ] && continue
    [ -f "$STOP_FILE" ] && break
    mkdir "claims/$item" 2>/dev/null || continue
    echo "$NODE" > "claims/$item/node"
    echo ">> $(date '+%F %T') $NODE bere $item"
    bash "$dir/run_item.sh" "$NP" > "$dir/run.log" 2>&1 < /dev/null
    rc=$?
    echo ">> $(date '+%F %T') $NODE $item konec (kod $rc)"
done < items.txt
echo "{\"node\":\"$NODE\",\"pid\":$$,\"start\":0,\"end\":$(date +%s),\"np\":$NP}" > "workers/$NODE.json"
echo ">> $(date '+%F %T') $NODE hotovo"
