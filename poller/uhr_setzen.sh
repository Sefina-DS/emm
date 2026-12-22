#!/bin/bash
# Uhr von PRO oder MIC setzen (Versuch). Hält den Abfrager des Geräts an (nur ein Master je Leitung), ruft rs485_uhr.py auf
# und startet den Abfrager danach IMMER wieder (auch bei Fehler oder Abbruch).
#   uhr_setzen.sh pro 60        nur Anzeige (Versatz +60 min), sendet nichts
#   uhr_setzen.sh pro 60 --go   sendet
#   uhr_setzen.sh pro 0 --go    zurück auf die richtige Zeit
set -u
GERAET="${1:?Gerät: pro oder mic}"
VERSATZ="${2:?Versatz in Minuten}"
shift 2
case "$GERAET" in
  pro) PORT=/dev/ttyUSB3; BAUD=19200 ;;
  mic) PORT=/dev/ttyUSB2; BAUD=9600 ;;
  *) echo "Gerät muss pro oder mic sein"; exit 2 ;;
esac
HIER="$(cd "$(dirname "$0")" && pwd)"
DIENST=$(python3 "$HIER/dienst_name.py" "$GERAET")   # Kommunikator, sonst Abfrager (neuer oder alter Name)
sudo systemctl stop "$DIENST"
trap 'sudo systemctl start "$DIENST"' EXIT
sleep 1
python3 "$HIER/rs485_uhr.py" --geraet "$GERAET" --port "$PORT" --baud "$BAUD" --versatz-min "$VERSATZ" "$@"
