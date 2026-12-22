#!/bin/bash
# Setzt eine Hybrid-Einstellung (Self Use) per RS485 (ein Befehl).
# Führt ein Kommunikator mit Schreibfreigabe die Leitung, geht die Einstellung als Auftrag an ihn (kein Anhalten, keine eigene Schnittstelle, Schreiblimit im Dienst).
# Sonst (Rückfall) wird der Abfrager kurz angehalten, der Befehl selbst gesendet und der Abfrager sicher wieder gestartet.
#   ./einstellung.sh --netzladen 0 --go     Laden aus dem Netz aus (Min SOC bleibt)
#   ./einstellung.sh --min-soc 26 --go      Min SOC 26 % (Netzladen bleibt)
#   ./einstellung.sh --laden-bis 22 --go    "Charge battery to" 22 %
# Ohne --go wird nichts gesendet (nur Anzeige).
set -u
DIR=$(dirname "$(readlink -f "$0")")
python3 "$DIR/einstellung_auftrag.py" "$@"
RC=$?
if [ "$RC" != "10" ]; then
    exit $RC                          # über den Kommunikator erledigt (auch Fehler: kein zweiter Versuch auf anderem Weg)
fi
PORT=${PORT:-/dev/ttyUSB1}
DIENST=$(python3 "$DIR/dienst_name.py" hybrid)   # Abfrager (neuer oder alter Name)

neu_starten() { sudo systemctl start "$DIENST"; }
trap neu_starten EXIT   # der Abfrager läuft nach dem Aufruf in JEDEM Fall wieder

START=$(date +%s)
sudo systemctl stop "$DIENST"
sleep 0.5
python3 "$DIR/rs485_einstellung.py" --port "$PORT" --baud 19200 "$@"
RC=$?
echo "Abfrager war $(( $(date +%s) - START )) s angehalten, Ergebnis-Code $RC"
exit $RC
