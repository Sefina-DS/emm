#!/bin/bash
# Eine Verbindung vom Abfrager `emm-poller@<gerät>` auf den Kommunikator `emm-kommunikator@<verbindung>` umstellen, mit Rückfall.
#   ./umstellen.sh <gerät> <verbindung>            z. B.  ./umstellen.sh zaehler chint-rs485-01
#   ./umstellen.sh --zurueck <gerät> <verbindung>  Kommunikator wieder aus, Abfrager wieder an
# Läuft als Benutzer `solax` mit sudo. Vorher: Unit und `/etc/emm/kommunikator/<verbindung>.toml` installiert, Paket mit `emm kommunikator` unter /opt/emm.
# Es gibt immer nur EINEN Master: der alte Dienst wird vor dem neuen gestoppt. Schlägt die Prüfung fehl, startet der alte Dienst wieder.
# Beim Umstellen entsteht eine Datenlücke von wenigen Sekunden dieser einen Verbindung.
set -u
POLL=/mnt/emmdata/data/poll
if [ "${1:-}" = "--zurueck" ]; then
  G=$2; V=$3
  sudo systemctl stop "emm-kommunikator@$V"; sudo systemctl disable "emm-kommunikator@$V" 2>/dev/null
  sudo systemctl enable "emm-poller@$G" && sudo systemctl start "emm-poller@$G"
  echo "Zurück auf emm-poller@$G"; exit 0
fi
G=${1:?Gerät}; V=${2:?Verbindung}
ALT="emm-poller@$G"; NEU="emm-kommunikator@$V"
KONF=/etc/emm/kommunikator/$V.toml
[ -f "$KONF" ] || { echo "Konfiguration fehlt: $KONF"; exit 1; }
systemctl cat "$NEU" >/dev/null 2>&1 || { echo "Unit fehlt: $NEU"; exit 1; }
systemctl is-active --quiet "$ALT" || { echo "$ALT läuft nicht, nichts umzustellen"; exit 1; }
(cd /opt/emm && python3 -c "from emm.betrieb import kommunikator as k; c = k.konfig_laden('$KONF'); print('Konfiguration ok:', c.port, c.baud, [g.name for g in c.geraete], sum(len(g.bloecke) for g in c.geraete), 'Blöcke')") || { echo "Konfiguration fehlerhaft, nichts geändert"; exit 1; }
rueckfall() { echo "FEHLER: $1, Rückfall auf $ALT"; sudo systemctl stop "$NEU"; sudo systemctl start "$ALT"; exit 1; }
START=$(date +%s)
sudo systemctl stop "$ALT" || rueckfall "Stoppen von $ALT"
sudo systemctl start "$NEU" || rueckfall "Start von $NEU"
sleep 40
systemctl is-active --quiet "$NEU" || rueckfall "$NEU läuft nicht"
python3 - "$POLL/${G}_$(date +%F).jsonl" "$START" <<'PY' || rueckfall "Daten der neuen Zeilen unbrauchbar"
import json, sys, time
pfad, start = sys.argv[1], float(sys.argv[2])
neu = ok = fehler = 0
with open(pfad) as f:
    for z in f.readlines()[-400:]:
        try:
            d = json.loads(z)
        except ValueError:
            continue
        if d.get("ts", 0) > start:
            neu += 1
            ok += "regs" in d
            fehler += "fehler" in d
alter = time.time() - max(json.loads(l).get("ts", 0) for l in open(pfad).readlines()[-3:])
print("neue Zeilen: %d, ok: %d, Fehler: %d, Alter der letzten: %.1f s" % (neu, ok, fehler, alter))
sys.exit(0 if neu >= 2 and ok >= neu * 0.8 and alter < 30 else 1)
PY
sudo systemctl disable "$ALT" 2>/dev/null; sudo systemctl enable "$NEU" 2>/dev/null
echo "Umgestellt: $G läuft jetzt über $NEU (alter Dienst $ALT ausgeschaltet, nicht gelöscht)."
