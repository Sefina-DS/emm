#!/bin/bash
# Hält den Abfrager des Hybrid für die Dauer eines Versuchs an (nur ein Master auf der Leitung), führt rs485_hybrid_regeln.py aus
# und startet den Abfrager in JEDEM Fall wieder (auch bei Fehler oder Abbruch).
#   ./hybrid_regeln.sh --schritte=800:30,0:30,-800:30,x:30          (nur Anzeige, der Abfrager bleibt an)
#   ./hybrid_regeln.sh --schritte=800:30,0:30,-800:30,x:30 --go     (sendet)
set -u
DIR=$(dirname "$(readlink -f "$0")")
PORT=${PORT:-/dev/ttyUSB1}
DIENST=$(python3 "$DIR/dienst_name.py" hybrid)   # Kommunikator, sonst Abfrager (neuer oder alter Name)
GO=0
for a in "$@"; do [ "$a" = "--go" ] && GO=1; done
if [ "$GO" = "0" ]; then
    exec python3 "$DIR/rs485_hybrid_regeln.py" --port "$PORT" --baud 19200 "$@"
fi
neu_starten() { sudo systemctl start "$DIENST"; }
trap neu_starten EXIT
START=$(date +%s)
sudo systemctl stop "$DIENST"
sleep 0.5
python3 "$DIR/rs485_hybrid_regeln.py" --port "$PORT" --baud 19200 "$@"
RC=$?
echo "Abfrager war $(( $(date +%s) - START )) s angehalten, Ergebnis-Code $RC"
exit $RC
