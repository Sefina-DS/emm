#!/bin/bash
# Setzt den maximalen Ladestrom des Hybrid per RS485 (ein Befehl) und startet den Abfrager sicher wieder.
# Der Abfrager wird nur für wenige Sekunden angehalten (der Hybrid meldet erst nach etwa 60 s ohne Verkehr "DataHubComErr").
#   ./schreiben_ladestrom.sh 0        sperrt das Laden (0 A)
#   ./schreiben_ladestrom.sh 300      gibt es wieder frei (30,0 A)
#   ./schreiben_ladestrom.sh 0 --go   wirklich senden (ohne --go nur Anzeige)
set -u
WERT=${1:?Wert 0 oder 300 angeben}
GO=${2:-}
DIR=$(dirname "$(readlink -f "$0")")
PORT=${PORT:-/dev/ttyUSB1}
DIENST=$(python3 "$DIR/dienst_name.py" hybrid)   # Kommunikator, sonst Abfrager (neuer oder alter Name)

neu_starten() { sudo systemctl start "$DIENST"; }
trap neu_starten EXIT   # der Abfrager läuft nach dem Aufruf in JEDEM Fall wieder

START=$(date +%s)
sudo systemctl stop "$DIENST"
sleep 0.5
python3 "$DIR/rs485_schreiben.py" --port "$PORT" --baud 19200 --wert "$WERT" $GO
RC=$?
echo "Abfrager war $(( $(date +%s) - START )) s angehalten, Ergebnis-Code $RC"
exit $RC
