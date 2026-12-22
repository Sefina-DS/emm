#!/bin/sh
# EMM-Startskript: holt das neueste Release von GitHub, prüft es und installiert EMM (ruft dafür `install_ems.sh` aus dem Archiv auf).
# Gedacht für ein frisches Debian oder Ubuntu (zum Beispiel Raspberry Pi OS Lite). Als root ausführen.
#
#   wget https://raw.githubusercontent.com/Sefina-DS/emm/main/installation/emm-start.sh
#   sudo sh emm-start.sh
#
# Das Skript zeigt zuerst, was es vorhat, und fragt einmal nach. Es lässt sich gefahrlos wiederholen (gleiche Version: nichts zu tun, Daten und Einstellungen bleiben).
# Keine Zugangsdaten, keine Adressen und keinen Tunnel: der Fernzugang für Betreuer ist ein eigener, bewusster Schritt in den Einstellungen von EMM.
#
# Aufrufe:   sh emm-start.sh            fragt vor dem Installieren nach
#            sh emm-start.sh --ja       ohne Rückfrage
#            sh emm-start.sh --pruefen  nur zeigen, was installiert würde; nichts wird verändert (nicht einmal Pakete)
#            sh emm-start.sh --hilfe
# Einstellungen (Umgebungsvariablen, alle freiwillig):
#   KANAL=auto|stable|beta   Welche Releases in Frage kommen (Vorgabe auto: das neueste stabile, gibt es keines, das neueste Beta)
#   VERSION=0.1.0-beta.27    genau diese Version statt der neuesten
#   PORT, ZEITZONE, WATCHDOG, SHELLY, DATENTRAEGER, LOG_AUF_DATENTRAEGER, WLAN_REGION, ZUSATZDIENSTE, WLAN_STABIL   werden an den Installer weitergegeben (siehe installation/LIESMICH.md)
#   EMM_REPO=besitzer/name   anderes Repository (Vorgabe Sefina-DS/emm)
#   GITHUB_TOKENDATEI=<Datei>   nur für ein privates Repository: Datei mit dem lesenden Token (Rechte 600, Inhalt {"token": "..."} oder nur der Token);
#                               er wird nie ausgegeben und nie in einer Befehlszeile übergeben
set -eu

REPO="${EMM_REPO:-Sefina-DS/emm}"
API="${EMM_API:-https://api.github.com}"
KANAL="${KANAL:-auto}"
VERSION="${VERSION:-}"
TOKENDATEI="${GITHUB_TOKENDATEI:-}"
W="${EMM_WURZEL:-}"                       # nur für Tests: Pakete, Benutzer und Systemprüfungen entfallen
JA=nein
NUR_PRUEFEN=nein

sag() { echo "$*"; }
fehler() { echo "" >&2; echo "FEHLER: $*" >&2; exit 1; }

for a in "$@"; do
  case "$a" in
    --ja) JA=ja ;;
    --pruefen) NUR_PRUEFEN=ja ;;
    --hilfe|-h) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) fehler "Unbekannte Angabe: $a (mit --hilfe sehen Sie, was möglich ist)" ;;
  esac
done
case "$KANAL" in auto|stable|beta) ;; *) fehler "KANAL muss auto, stable oder beta sein" ;; esac
case "$REPO" in */*) ;; *) fehler "EMM_REPO muss die Form besitzer/name haben" ;; esac

sag "EMM-Startskript"
sag "Quelle: $REPO ($API)"

# --- Voraussetzungen ---------------------------------------------------------------------------------------------------------------------
if [ -z "$W" ]; then
  [ "$(id -u)" = 0 ] || fehler "Bitte als root ausführen, zum Beispiel: sudo sh emm-start.sh"
  [ -r /etc/os-release ] || fehler "Dieses System wird nicht erkannt (/etc/os-release fehlt). EMM braucht Debian 12 oder neuer oder Ubuntu 22.04 oder neuer."
  # in einer Untershell lesen: os-release setzt selbst VERSION und würde die gesuchte Version überschreiben
  # shellcheck disable=SC1091
  os_art="$(. /etc/os-release; echo "${ID:-} ${ID_LIKE:-}")"
  # shellcheck disable=SC1091
  os_name="$(. /etc/os-release; echo "${PRETTY_NAME:-unbekannt}")"
  case " $os_art " in
    *" debian "*|*" ubuntu "*) ;;
    *) fehler "Dieses System ($os_name) ist weder Debian noch Ubuntu. Dafür ist das Skript nicht gedacht." ;;
  esac
  [ -d /run/systemd/system ] || fehler "systemd läuft nicht. EMM startet seine Dienste über systemd."
  frei="$(df -Pk /opt 2>/dev/null | awk 'NR==2 {print $4}')"
  [ -z "$frei" ] || [ "$frei" -ge 500000 ] || fehler "Zu wenig freier Platz unter /opt (mindestens 500 MB nötig)."
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# curl und python3 braucht dieses Skript selbst (der Installer installiert den Rest)
if [ -z "$W" ] && { ! command -v curl >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; }; then
  if [ "$NUR_PRUEFEN" = ja ]; then
    fehler "curl und python3 fehlen. Installieren mit: sudo apt-get install -y curl python3 ca-certificates"
  fi
  sag "== Grundpakete (curl, python3) werden installiert"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq || fehler "Paketlisten lassen sich nicht laden. Ist das Netzwerk (Internet) eingerichtet?"
  apt-get install -y -qq curl python3 ca-certificates >/dev/null || fehler "curl und python3 lassen sich nicht installieren."
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || fehler "Python 3.11 oder neuer ist nötig (Debian 12 oder neuer). Dieses System hat $(python3 -V 2>&1)."

# --- Zugang für ein privates Repository (freiwillig) -------------------------------------------------------------------------------------
KOPF=""
if [ -n "$TOKENDATEI" ]; then
  [ -f "$TOKENDATEI" ] || fehler "GITHUB_TOKENDATEI nicht gefunden: $TOKENDATEI"
  rechte="$(stat -c %a "$TOKENDATEI" 2>/dev/null || echo "")"
  case "$rechte" in 600|400) ;; *) fehler "Die Token-Datei darf nur für den Besitzer lesbar sein (chmod 600 $TOKENDATEI)." ;; esac
  python3 - "$TOKENDATEI" "$TMP/kopf" <<'PY' || fehler "In der Token-Datei steht kein Token."
import json, sys
t = open(sys.argv[1], encoding="utf-8").read().strip()
try:
    d = json.loads(t)
    t = str(d.get("token", "")) if isinstance(d, dict) else t
except ValueError:
    pass
t = t.strip()
if not t or any(c.isspace() for c in t):
    sys.exit(1)
open(sys.argv[2], "w", encoding="utf-8").write("Authorization: Bearer %s\n" % t)
PY
  chmod 600 "$TMP/kopf"
  KOPF="@$TMP/kopf"
fi

hole() {   # hole <Adresse> <Ziel> [Accept]  (der Token steht nur in einer Datei, nie in der Befehlszeile)
  if [ -n "$KOPF" ]; then
    curl -fsSL --retry 3 -m 600 -H "$KOPF" -H "Accept: ${3:-application/vnd.github+json}" -o "$2" "$1"
  else
    curl -fsSL --retry 3 -m 600 -H "Accept: ${3:-application/vnd.github+json}" -o "$2" "$1"
  fi
}

# --- Release suchen ----------------------------------------------------------------------------------------------------------------------
sag "== Neuestes Release suchen"
hole "$API/repos/$REPO/releases?per_page=100" "$TMP/releases.json" || fehler "Die Release-Liste lässt sich nicht laden. Prüfen Sie die Internetverbindung. Bei einem privaten Repository braucht es GITHUB_TOKENDATEI."
AUSWAHL="$(python3 - "$TMP/releases.json" "$KANAL" "$VERSION" "$([ -n "$KOPF" ] && echo api || echo web)" <<'PY'
import json, re, sys
datei, kanal, wunsch, weg = sys.argv[1:5]
try:
    rel = json.load(open(datei, encoding="utf-8"))
except ValueError:
    sys.exit(2)
if not isinstance(rel, list):
    sys.exit(2)
VER = re.compile(r"^emm-(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?\.tar\.gz$")
kandidaten = []
for r in rel:
    if not isinstance(r, dict) or r.get("draft"):
        continue
    assets = {a.get("name"): a for a in r.get("assets") or [] if isinstance(a, dict)}
    for name, a in assets.items():
        m = VER.match(str(name))
        s = assets.get(str(name) + ".sha256")
        if not m or not s:
            continue
        ist_beta = m.group(4) is not None
        if bool(r.get("prerelease")) != ist_beta:
            continue                                    # Beta nur als Vorabversion, Stable nur als normales Release
        v = "%s.%s.%s" % m.group(1, 2, 3) + ("-beta.%s" % m.group(4) if ist_beta else "")
        rang = (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if ist_beta else 1, int(m.group(4) or 0))
        kandidaten.append((rang, v, ist_beta, a, s))
if wunsch:
    kandidaten = [k for k in kandidaten if k[1] == wunsch]
else:
    if kanal == "stable":
        kandidaten = [k for k in kandidaten if not k[2]]
    elif kanal == "beta":
        kandidaten = [k for k in kandidaten if k[2]]
    elif any(not k[2] for k in kandidaten):
        kandidaten = [k for k in kandidaten if not k[2]]
if not kandidaten:
    sys.exit(3)
rang, v, ist_beta, a, s = max(kandidaten, key=lambda k: k[0])
adr = (lambda x: x.get("url") if weg == "api" else x.get("browser_download_url"))
print("\t".join([v, "Beta (Vorabversion)" if ist_beta else "Stabil", adr(a) or "", adr(s) or "", a.get("name")]))
PY
)" || {
  rc=$?
  [ "$rc" = 3 ] && fehler "Es gibt kein passendes Release${VERSION:+ (gesucht: $VERSION)} im Kanal $KANAL. Für Vorabversionen: KANAL=beta sh emm-start.sh"
  fehler "Die Antwort von GitHub ist nicht lesbar."
}
NEU="$(printf '%s' "$AUSWAHL" | cut -f1)"
ART="$(printf '%s' "$AUSWAHL" | cut -f2)"
URL_ARCHIV="$(printf '%s' "$AUSWAHL" | cut -f3)"
URL_SHA="$(printf '%s' "$AUSWAHL" | cut -f4)"
NAME_ARCHIV="$(printf '%s' "$AUSWAHL" | cut -f5)"
[ -n "$URL_ARCHIV" ] && [ -n "$URL_SHA" ] || fehler "Das Release hat keine herunterladbaren Anhänge."
ALT="$(cat "$W/opt/emm/emm/VERSION" 2>/dev/null || echo "")"

sag ""
sag "Gefunden: EMM $NEU ($ART)"
sag "Installiert: ${ALT:-nichts}"
sag ""
if [ "$ALT" = "$NEU" ]; then
  sag "Diese Version ist schon installiert. Es gibt nichts zu tun."
  exit 0
fi
sag "Das Skript wird jetzt:"
sag "  1. das Archiv herunterladen und mit der Prüfsumme des Releases vergleichen,"
sag "  2. Systempakete installieren (python3, sudo, curl) und den Benutzer „emm“ und die Ordner anlegen,"
sag "  3. EMM einspielen und die Grunddienste (Oberfläche, Update-Dienst, Regler, Watchdog) starten."
sag "Es werden keine Geräte geschaltet, und der Regler bleibt aus, bis Sie ihn in der Oberfläche einschalten."
if [ "$NUR_PRUEFEN" = ja ]; then
  sag ""
  sag "Nur geprüft (--pruefen): es wurde nichts verändert."
  exit 0
fi
if [ "$JA" != ja ]; then
  [ -t 0 ] || fehler "Keine Eingabe möglich. Starten Sie mit --ja, wenn das Skript ohne Rückfrage laufen soll."
  printf 'Fortfahren? [j/N] '
  read -r antwort
  case "$antwort" in j|J|ja|Ja|JA) ;; *) sag "Abgebrochen. Es wurde nichts verändert."; exit 0 ;; esac
fi

# --- Herunterladen und prüfen ------------------------------------------------------------------------------------------------------------
sag "== Herunterladen"
hole "$URL_ARCHIV" "$TMP/$NAME_ARCHIV" "application/octet-stream" || fehler "Das Archiv lässt sich nicht herunterladen."
hole "$URL_SHA" "$TMP/$NAME_ARCHIV.sha256" "application/octet-stream" || fehler "Die Prüfsumme lässt sich nicht herunterladen."
SUMME="$(cut -d' ' -f1 "$TMP/$NAME_ARCHIV.sha256" | tr 'A-F' 'a-f')"
case "$SUMME" in
  *[!0-9a-f]*|"") fehler "Die Prüfsummen-Datei ist ungültig." ;;
esac
[ "${#SUMME}" = 64 ] || fehler "Die Prüfsummen-Datei ist ungültig."
echo "$SUMME  $TMP/$NAME_ARCHIV" | sha256sum -c --status - || fehler "Die Prüfsumme des Archivs stimmt nicht. Das Archiv wird nicht installiert. Bitte später noch einmal versuchen."
sag "Prüfsumme in Ordnung: $SUMME"

TOP="$(tar -tzf "$TMP/$NAME_ARCHIV" | head -1 | cut -d/ -f1)"
[ "$TOP" = "emm-$NEU" ] || fehler "Das Archiv hat nicht die erwartete Form."
tar -xzf "$TMP/$NAME_ARCHIV" -C "$TMP" "$TOP/installation/install_ems.sh" || fehler "Das Archiv enthält den Installer nicht."

# --- Installieren ------------------------------------------------------------------------------------------------------------------------
sag "== Installieren (install_ems.sh)"
ARCHIV="$TMP/$NAME_ARCHIV" SHA256="$SUMME" sh "$TMP/$TOP/installation/install_ems.sh" || fehler "Die Installation ist fehlgeschlagen. Die Meldungen davor zeigen, wo. Das Skript lässt sich gefahrlos erneut starten."

sag ""
sag "Fertig: EMM $NEU ist installiert."
sag "Nächste Schritte:"
sag "  1. Die Oberfläche im Browser öffnen (Adresse steht oben bei „Oberfläche“)."
sag "  2. Unter Einstellungen, Reiter „Anlage“ den Standort eintragen und unter „Geräte“ mit „Gerät hinzufügen“ und „Geräte suchen“ die Anlage einrichten."
sag "  3. Der Regler ist aus; er wird erst nach Ihrer Einrichtung eingeschaltet."
