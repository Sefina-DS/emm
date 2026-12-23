#!/bin/sh
# Installiert EMM auf einem frischen Debian/Ubuntu (als root, auf dem Zielsystem) oder spielt eine neuere Version ein.
# Dieselben Schritte wie ein Update: Der Installer bereitet das System vor (Pakete, Benutzer, Ordner) und lässt dann `emm-update` das Release-Archiv
# einspielen (Archiv und Prüfsummen prüfen, Code, Hilfsdateien, Units, Migrationen). Danach werden nur die Grunddienste aktiviert.
# Keine Adressen und keine Zugangsdaten in diesem Skript. Mehrfaches Ausführen ist unschädlich (gleiche Version: nichts zu tun; Daten und Konfiguration bleiben).
#
#   ARCHIV=/root/emm-0.2.0.tar.gz [SHA256=<Summe>] sh install_ems.sh        Release-Archiv (Prüfsumme dringend empfohlen)
#   QUELLE=/root/exportordner sh install_ems.sh                              Exportordner aus werkzeuge/export (baut das Archiv selbst)
# Weitere Einstellungen (Umgebungsvariablen): PORT=80, ZEITZONE=Europe/Berlin, WATCHDOG=ja|nein, SHELLY=ja|nein (Kommunikator für Shelly-Geräte im LAN,
# ohne Geräte untätig), ENTWICKLUNG=ja (auch einen -dev-Stand einspielen).
# Festes Layout: Daten unter /mnt/emmdata/data (ein Datenträger dort eingehängt oder einfach ein Ordner), Programme unter /opt, Konfiguration unter /etc/emm.
# Alle Dienste laufen als Benutzer `emm` (kein Betriebsbenutzer `solax` mehr). Die Units `emm-sicherung`, `emm-log-pflege`, `emm-solax-*` und `emm-poller@` werden hier nur
# angelegt, nicht aktiviert; die Uhr der Wechselrichter und die Beobachtung ihrer Einstellungen übernimmt der Kommunikator (siehe ANLEITUNG, RS485-Adapter).
# Datenträger (empfohlen: USB-Stick oder Festplatte statt SD-Karte): DATENTRAEGER=/dev/sda1 oder DATENTRAEGER=UUID=<uuid>, ein BEREITS formatierter Datenträger (es wird nie
# formatiert). Er wird per UUID mit `nofail` nach /mnt/emmdata eingehängt, /var/log liegt per Bind-Mount darauf (LOG_AUF_DATENTRAEGER=nein schaltet das ab).
# ZUSATZDIENSTE=ja (Vorgabe) startet Prognose, Lastautomatik, Sicherung, Log-Pflege und den EEBUS-Dienst (Empfang aus). Alle sind im Ausgangszustand untätig: die Prognose wartet auf den Standort, die Lastautomatik
# schaltet nichts ohne `aktiv` und freigegebene Lasten, die Sicherung überträgt erst mit „Sicherung aktiv“ und NAS-Angaben. ZUSATZDIENSTE=nein lässt sie aus.
# WLAN_REGION=DE setzt die WLAN-Region (Vorgabe: aus der Zeitzone, nur für Europe/Berlin und ähnliche; sonst nichts).
# WLAN_STABIL=ja (Vorgabe, nur mit WLAN-Gerät): unbegrenzt neu verbinden, Stromsparen aus, beim Raspberry-Pi-WLAN (brcmfmac) kein Funkzellenwechsel durch die
# Firmware und kein WPA-Handshake in der Firmware. Wirkt nach dem nächsten Start. Läuft der Netzzugang über WLAN, prüft eine frische Installation das WLAN auch im Watchdog.
set -eu
ARCHIV="${ARCHIV:-}"
QUELLE="${QUELLE:-}"
SHA256="${SHA256:-}"
PORT="${PORT:-80}"
ZEITZONE="${ZEITZONE:-Europe/Berlin}"        # Tageswechsel, Sonnenstand und Zeiten in den Aufzeichnungen folgen der Ortszeit
WATCHDOG="${WATCHDOG:-ja}"
SHELLY="${SHELLY:-ja}"
ENTWICKLUNG="${ENTWICKLUNG:-nein}"
DATENTRAEGER="${DATENTRAEGER:-}"
ZUSATZDIENSTE="${ZUSATZDIENSTE:-ja}"
LOG_AUF_DATENTRAEGER="${LOG_AUF_DATENTRAEGER:-ja}"
WLAN_STABIL="${WLAN_STABIL:-ja}"
case "$ZEITZONE" in Europe/Berlin|Europe/Vienna|Europe/Zurich) WLAN_REGION_VORGABE=DE;; *) WLAN_REGION_VORGABE="";; esac
WLAN_REGION="${WLAN_REGION:-$WLAN_REGION_VORGABE}"
BENUTZER=emm
W="${EMM_WURZEL:-}"                          # nur für Tests: alle Pfade liegen unter diesem Ordner, Pakete/Benutzer/Zeitzone werden nicht angefasst
ETC="$W/etc/emm"
DATEN="$W/mnt/emmdata/data"
UNITS="$W/etc/systemd/system"
OPT="$W/opt"

fehler() { echo "FEHLER: $*" >&2; exit 1; }
nur_system() { [ -n "$W" ] || "$@"; }
eigner() { [ -n "$W" ] || chown "$@"; }

[ -n "$W" ] || [ "$(id -u)" = 0 ] || fehler "Bitte als root ausführen"
case "$PORT" in ''|*[!0-9]*) fehler "PORT muss eine Zahl sein";; esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || fehler "PORT außerhalb 1 bis 65535"
case "$LOG_AUF_DATENTRAEGER" in ja|nein) ;; *) fehler "LOG_AUF_DATENTRAEGER: ja oder nein";; esac
case "$WLAN_REGION" in ''|[A-Z][A-Z]) ;; *) fehler "WLAN_REGION: zwei Großbuchstaben (zum Beispiel DE)";; esac
case "$WLAN_STABIL" in ja|nein) ;; *) fehler "WLAN_STABIL: ja oder nein";; esac
case "$WATCHDOG$SHELLY$ENTWICKLUNG$ZUSATZDIENSTE" in *[!a-z]*) fehler "WATCHDOG, SHELLY, ENTWICKLUNG und ZUSATZDIENSTE: ja oder nein";; esac

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "== Paket"
if [ -z "$ARCHIV" ]; then
  [ -n "$QUELLE" ] || fehler "ARCHIV=<emm-version.tar.gz> oder QUELLE=<Exportordner> angeben"
  [ -f "$QUELLE/update/paket.py" ] || fehler "Kein Exportordner: $QUELLE/update/paket.py fehlt"
  python3 "$QUELLE/update/paket.py" --export "$QUELLE" --ziel "$TMP/archiv" >/dev/null
  ARCHIV="$(ls "$TMP"/archiv/emm-*.tar.gz | head -1)"
  SHA256="$(cut -d' ' -f1 "$ARCHIV.sha256")"
fi
[ -f "$ARCHIV" ] || fehler "Archiv nicht gefunden: $ARCHIV"
if [ -n "$SHA256" ]; then
  echo "$SHA256  $ARCHIV" | sha256sum -c --status - || fehler "Prüfsumme des Archivs stimmt nicht"
else
  echo "Hinweis: keine Prüfsumme (SHA256=...) angegeben; geprüft wird nur die Stimmigkeit des Archivs (MANIFEST), nicht seine Herkunft"
fi
TOP="$(tar -tzf "$ARCHIV" | head -1 | cut -d/ -f1)"
case "$TOP" in emm-?*) ;; *) fehler "Das Archiv hat nicht die Form emm-<version>/";; esac
case "$TOP" in */*|*..*) fehler "Ungültiger Ordnername im Archiv";; esac
NEU="${TOP#emm-}"
tar -xzf "$ARCHIV" -C "$TMP" "$TOP/update/emm_update.py" "$TOP/watchdog/energy-watchdog.logrotate" 2>/dev/null || tar -xzf "$ARCHIV" -C "$TMP" "$TOP/update/emm_update.py"
tar -xzf "$ARCHIV" -C "$TMP" --wildcards "$TOP/kommunikator/konfig/*.toml" 2>/dev/null || true
ALT="$(cat "$OPT/emm/emm/VERSION" 2>/dev/null || echo "")"
echo "Version im Archiv: $NEU, installiert: ${ALT:-keine}"

echo "== Systempakete"
if [ -z "$W" ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq python3 python3-serial sudo curl ca-certificates tzdata >/dev/null
fi
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11 oder neuer nötig"'

echo "== Zeitzone $ZEITZONE"
if [ -z "$W" ]; then
  [ -f "/usr/share/zoneinfo/$ZEITZONE" ] || fehler "Zeitzone unbekannt: $ZEITZONE"
  ln -sf "/usr/share/zoneinfo/$ZEITZONE" /etc/localtime
  echo "$ZEITZONE" > /etc/timezone
fi

echo "== Datenträger"
FSTAB="$W/etc/fstab"
if [ -z "$DATENTRAEGER" ]; then
  echo "Kein Datenträger angegeben (DATENTRAEGER=...). Daten und Logs liegen auf dem Systemlaufwerk; empfohlen ist ein USB-Stick oder eine Festplatte."
else
  case "$DATENTRAEGER" in
    UUID=*) UUID="${DATENTRAEGER#UUID=}";;
    /dev/*) UUID="$(nur_system blkid -s UUID -o value "$DATENTRAEGER" 2>/dev/null || true)";;
    *) fehler "DATENTRAEGER: /dev/<gerät> oder UUID=<uuid>";;
  esac
  case "$UUID" in ''|*[!A-Za-z0-9-]*) fehler "Von $DATENTRAEGER ließ sich keine UUID lesen (ist der Datenträger formatiert? Es wird nie formatiert)";; esac
  if [ -n "$W" ]; then DSYS="${DATENTRAEGER_DATEISYSTEM:-ext4}"; else DSYS="$(blkid -s TYPE -o value "/dev/disk/by-uuid/$UUID" 2>/dev/null || true)"; fi
  [ -n "$DSYS" ] || fehler "Datenträger mit UUID $UUID nicht gefunden oder ohne Dateisystem (es wird nie formatiert)"
  mkdir -p "$W/etc"
  touch "$FSTAB"
  if grep -q "[[:space:]]$W/mnt/emmdata[[:space:]]" "$FSTAB" 2>/dev/null || grep -q "[[:space:]]/mnt/emmdata[[:space:]]" "$FSTAB" 2>/dev/null; then
    echo "/mnt/emmdata ist schon in der fstab eingetragen: unverändert"
  else
    if [ -z "$W" ] && [ -d /mnt/emmdata ] && [ -n "$(ls -A /mnt/emmdata 2>/dev/null)" ] && ! mountpoint -q /mnt/emmdata; then
      fehler "/mnt/emmdata ist nicht leer und kein Einhängepunkt: Der Datenträger würde die vorhandenen Daten verdecken. Erst sichern oder leeren."
    fi
    mkdir -p "$W/mnt/emmdata"
    printf 'UUID=%s /mnt/emmdata %s defaults,nofail 0 2\n' "$UUID" "$DSYS" >> "$FSTAB"
    echo "Datenträger UUID=$UUID ($DSYS) nach /mnt/emmdata eingetragen (nofail)"
    nur_system systemctl daemon-reload
    nur_system mount /mnt/emmdata || fehler "Der Datenträger ließ sich nicht einhängen"
  fi
  if [ "$LOG_AUF_DATENTRAEGER" = ja ] && ! grep -q "[[:space:]]/var/log[[:space:]]" "$FSTAB" 2>/dev/null; then
    mkdir -p "$W/mnt/emmdata/var-log" "$W/var/log"
    [ -n "$W" ] || cp -a /var/log/. /mnt/emmdata/var-log/ 2>/dev/null || true
    printf '/mnt/emmdata/var-log /var/log none bind,nofail 0 0\n' >> "$FSTAB"
    nur_system systemctl daemon-reload
    nur_system mount /var/log || echo "Hinweis: /var/log ließ sich nicht per Bind-Mount einhängen (wirkt nach dem nächsten Start)"
    nur_system systemctl restart systemd-journald >/dev/null 2>&1 || true
    echo "/var/log liegt auf dem Datenträger (Bind-Mount, nofail)"
  fi
fi

echo "== Journal und WLAN-Region"
mkdir -p "$W/etc/systemd/journald.conf.d"
[ -f "$W/etc/systemd/journald.conf.d/emm.conf" ] || {
  printf '%s\n' '# EMM: Journal begrenzen (bleibt über Neustarts erhalten, höchstens 1 GB, drei Monate).' '[Journal]' 'Storage=persistent' 'SystemMaxUse=1G' 'SystemMaxFileSize=64M' 'MaxRetentionSec=3month' > "$W/etc/systemd/journald.conf.d/emm.conf"
  nur_system systemctl restart systemd-journald >/dev/null 2>&1 || true
}
if [ -n "$WLAN_REGION" ]; then
  if [ -n "$W" ] || ls /sys/class/net/*/wireless >/dev/null 2>&1; then
    mkdir -p "$W/etc/modprobe.d"
    printf '%s\n' '# EMM: WLAN-Region (erlaubte Kanäle und Sendeleistung)' "options cfg80211 ieee80211_regdom=$WLAN_REGION" > "$W/etc/modprobe.d/emm-wlan-region.conf"
    echo "WLAN-Region $WLAN_REGION (wirkt nach dem nächsten Start)"
  else
    echo "Kein WLAN-Gerät gefunden: Region nicht gesetzt"
  fi
fi

if [ "$WLAN_STABIL" = ja ] && { [ -n "$W" ] || ls /sys/class/net/*/wireless >/dev/null 2>&1; }; then
  mkdir -p "$W/etc/NetworkManager/conf.d" "$W/etc/modprobe.d"
  [ -f "$W/etc/NetworkManager/conf.d/90-emm-wlan.conf" ] ||
    printf '%s\n' '# EMM: WLAN unbegrenzt neu verbinden (Standard sind 4 Versuche), Stromsparen aus.' '[connection]' 'connection.autoconnect-retries=0' 'wifi.powersave=2' > "$W/etc/NetworkManager/conf.d/90-emm-wlan.conf"
  [ -f "$W/etc/modprobe.d/emm-wlan-stabil.conf" ] ||
    printf '%s\n' '# EMM: Raspberry-Pi-WLAN: kein Funkzellenwechsel durch die Firmware, Anmeldung (Handshake) im Betriebssystem. Zum Abschalten diese Datei entfernen.' 'options brcmfmac roamoff=1 feature_disable=0x82000' > "$W/etc/modprobe.d/emm-wlan-stabil.conf"
  echo "WLAN stabil: unbegrenzt neu verbinden, kein Stromsparen (wirkt nach dem nächsten Start)"
fi

echo "== Benutzer und Ordner"
if [ -z "$W" ]; then
  if id "$BENUTZER" >/dev/null 2>&1; then
    echo "Benutzer $BENUTZER vorhanden"
  else
    echo "Benutzer $BENUTZER wird angelegt"
    useradd --system --create-home --home-dir /var/lib/emm --shell /usr/sbin/nologin "$BENUTZER"
  fi
  getent group dialout >/dev/null && usermod -aG dialout "$BENUTZER"
fi
mkdir -p "$ETC/kommunikator" "$DATEN/konfig" "$DATEN/poll" "$DATEN/zugaenge" "$UNITS" "$OPT"
chmod 700 "$DATEN/zugaenge"          # Anmeldung und Gerätezugänge: nur der Dienst selbst
eigner -R "$BENUTZER:$BENUTZER" "$W/mnt/emmdata" 2>/dev/null || true
chmod 755 "$ETC"

echo "== RS485-Adapter (kurze Latenz, Verbindungen aus der Oberfläche)"
# Eine allgemeine Regel ohne Seriennummern: gilt für jeden USB-Seriell-Adapter mit FTDI-Chip. Die Anschlüsse der Geräte tragen den festen Namen des Adapters (/dev/serial/by-id);
# der Helfer im Update-Dienst legt die Konfiguration an, sobald in der Oberfläche ein RS485-Gerät eingerichtet wird. Eine Anlage mit eigener Hand-Konfiguration bleibt unberührt.
mkdir -p "$W/etc/udev/rules.d"
printf '%s\n' '# EMM: kurze Latenz fuer USB-Seriell-Adapter mit FTDI-Chip (Modbus RTU braucht schnelle Antworten).' 'ACTION=="add", SUBSYSTEM=="usb-serial", DRIVER=="ftdi_sio", ATTR{latency_timer}="1"' > "$W/etc/udev/rules.d/99-emm-rs485.rules"
if [ -z "$W" ]; then
  udevadm control --reload-rules >/dev/null 2>&1 || true
  udevadm trigger --subsystem-match=usb-serial >/dev/null 2>&1 || true
fi
ls "$ETC/kommunikator/"*rs485*.toml >/dev/null 2>&1 || [ -f "$ETC/verbindungen.json" ] || printf '{"aktiv": true}\n' > "$ETC/verbindungen.json"
[ -f "$ETC/update.toml" ] || printf 'daten = "%s"\ngui_port = %s\nrepo = "%s"\n' "$DATEN" "$PORT" "${EMM_REPO:-Sefina-DS/emm}" > "$ETC/update.toml"
# Eine frische Installation beginnt mit einer absichtlich leeren Anlage (keine Geräte); ohne Datei würde die Standardausstattung der Referenzanlage gelten.
[ -f "$DATEN/konfig/anlage.json" ] || {
  printf '%s\n' '{"version": 1, "standort": {"breite": null, "laenge": null}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": []}' > "$DATEN/konfig/anlage.json"
  eigner "$BENUTZER:$BENUTZER" "$DATEN/konfig/anlage.json"
}

echo "== Einspielen (emm-update)"
if [ "$ALT" = "$NEU" ]; then
  echo "Version $NEU ist schon installiert: nichts einzuspielen"
else
  OPTIONEN=""
  [ "$ENTWICKLUNG" = ja ] && OPTIONEN="--erzwingen"
  [ -n "$SHA256" ] && OPTIONEN="$OPTIONEN --sha256 $SHA256"
  # shellcheck disable=SC2086
  python3 "$TMP/$TOP/update/emm_update.py" einspielen "$ARCHIV" $OPTIONEN || fehler "Einspielen fehlgeschlagen (Einzelheiten oben; bei einem Fehler nach dem Tausch wurde der alte Stand wiederhergestellt)"
fi

echo "== Vorlagen für Kommunikatoren (nur Vorlagen, nichts davon ist aktiv)"
if [ -d "$TMP/$TOP/kommunikator/konfig" ]; then
  mkdir -p "$ETC/kommunikator.vorlagen"
  cp -f "$TMP/$TOP/kommunikator/konfig/"*.toml "$ETC/kommunikator.vorlagen/"
fi
KOMM_DIENSTE=""
if [ "$SHELLY" = ja ] && [ -f "$ETC/kommunikator.vorlagen/shelly-http-01.toml" ]; then
  [ -f "$ETC/kommunikator/shelly-http-01.toml" ] || cp "$ETC/kommunikator.vorlagen/shelly-http-01.toml" "$ETC/kommunikator/shelly-http-01.toml"
  KOMM_DIENSTE="emm-kommunikator@shelly-http-01.service"
fi

if [ "$PORT" != 80 ]; then
  mkdir -p "$UNITS/emm-gui.service.d"
  printf '[Service]\nExecStart=\nExecStart=/usr/bin/python3 -m emm gui --port %s\n' "$PORT" > "$UNITS/emm-gui.service.d/port.conf"
fi

WATCHDOG_DIENST=""
if [ "$WATCHDOG" = ja ] && [ -f "$UNITS/energy-watchdog.service" ]; then
  echo "== Energy-Watchdog (läuft als root, Einstellungen in der Oberfläche)"
  mkdir -p "$W/etc/energy-watchdog" "$W/var/lib/energy-watchdog"
  # Die Oberfläche (Benutzer emm) schreibt die Einstellungen, der Watchdog (root) liest sie.
  eigner "$BENUTZER:$BENUTZER" "$W/etc/energy-watchdog"; chmod 775 "$W/etc/energy-watchdog"
  # Frische Installation: nur das Systemlaufwerk wird geprüft. Datenträger, WLAN, LAN und Tunnel schaltet man in der Oberfläche ein, wenn es sie gibt.
  STANDARD_NETZ="${STANDARD_SCHNITTSTELLE:-}"
  [ -n "$STANDARD_NETZ" ] || [ -n "$W" ] || STANDARD_NETZ="$(ip route show default 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n 1)"
  WD_WLAN='{"aktiv": false}'
  if [ -n "$STANDARD_NETZ" ] && { [ -n "$W" ] || [ -d "/sys/class/net/$STANDARD_NETZ/wireless" ]; }; then
    case "$STANDARD_NETZ" in *[!a-zA-Z0-9_-]*) ;; *) WD_WLAN="{\"aktiv\": true, \"schnittstelle\": \"$STANDARD_NETZ\"}";; esac
  fi
  [ -f "$W/etc/energy-watchdog/einstellungen.json" ] || {
    printf '%s%s%s\n' '{"daten": {"aktiv": false}, "wlan": ' "$WD_WLAN" ', "lan": {"aktiv": false}, "tunnel": {"aktiv": false}, "sd": {"aktiv": true}}' > "$W/etc/energy-watchdog/einstellungen.json"
    eigner "$BENUTZER:$BENUTZER" "$W/etc/energy-watchdog/einstellungen.json"; chmod 664 "$W/etc/energy-watchdog/einstellungen.json"
  }
  if [ -f "$TMP/$TOP/watchdog/energy-watchdog.logrotate" ]; then
    install -D -m 644 "$TMP/$TOP/watchdog/energy-watchdog.logrotate" "$W/etc/logrotate.d/energy-watchdog"
  fi
  WATCHDOG_DIENST="energy-watchdog.service"
fi

# Ein Shelly-Netzzähler, den die Anlage als Zählerquelle gewählt hat (`netzzaehler.quelle = "shelly:<ip>"`), wird von einem eigenen Kommunikator gelesen
# (`shelly-zaehler-01`, kurzer Takt). Der frühere Einzeldienst `emm-shelly-zaehler` ist abgelöst und wird abgeschaltet.
ZAEHLER_DIENST=""
if [ -f "$DATEN/konfig/anlage.json" ] && python3 - "$DATEN/konfig/anlage.json" <<'PY'
import json, sys
try:
    q = (json.load(open(sys.argv[1], encoding="utf-8")).get("netzzaehler") or {}).get("quelle") or ""
except (OSError, ValueError, AttributeError):
    q = ""
sys.exit(0 if str(q).startswith("shelly:") else 1)
PY
then
  if [ -f "$ETC/kommunikator.vorlagen/shelly-zaehler-01.toml" ]; then
    [ -f "$ETC/kommunikator/shelly-zaehler-01.toml" ] || cp "$ETC/kommunikator.vorlagen/shelly-zaehler-01.toml" "$ETC/kommunikator/shelly-zaehler-01.toml"
    ZAEHLER_DIENST="emm-kommunikator@shelly-zaehler-01.service"
  fi
fi
if [ -f "$UNITS/emm-shelly-zaehler.service" ]; then
  systemctl disable --now emm-shelly-zaehler.service >/dev/null 2>&1 || true
  rm -f "$UNITS/emm-shelly-zaehler.service"
fi

ZUSATZ=""
[ "$ZUSATZDIENSTE" = ja ] && ZUSATZ="emm-prognose.service emm-lastautomatik.service emm-sicherung.service emm-log-pflege.timer emm-eebus.service"

echo "== Dienste aktivieren"
systemctl daemon-reload
# Zusatzdienste: nur einschalten und starten, wo sie nicht schon laufen (kein Neustart: die Lastautomatik schaltet beim Neustart Lasten aus).
for d in $ZUSATZ; do
  [ -f "$UNITS/$d" ] || { echo "Unit fehlt, übersprungen: $d"; continue; }
  systemctl enable --now "$d" >/dev/null 2>&1 || echo "Hinweis: $d ließ sich nicht starten"
done
for d in emm-gui.service emm-update.service emm-regler.service $KOMM_DIENSTE $ZAEHLER_DIENST $WATCHDOG_DIENST; do
  [ -f "$UNITS/$(echo "$d" | sed 's/@[^.]*\./@./')" ] || { echo "Unit fehlt, übersprungen: $d"; continue; }
  systemctl enable "$d" >/dev/null 2>&1 || true
  systemctl restart "$d"
done
sleep "${NACHWARTEN:-3}"
for d in emm-gui.service emm-update.service emm-regler.service $KOMM_DIENSTE $ZAEHLER_DIENST $WATCHDOG_DIENST $ZUSATZ; do
  echo "$d: $(systemctl is-active "$d" 2>/dev/null || true)"
done
echo "Fertig. Version $NEU."
[ -n "$W" ] || echo "Oberfläche: http://$(hostname -I | awk '{print $1}'):$PORT/"
echo "Nicht aktiviert (Vorlagen unter /etc/emm/kommunikator.vorlagen, Geräte-Konfigurationen gehören nach /etc/emm/kommunikator): RS485-Kommunikatoren (legt die Oberfläche an, sobald Geräte eingerichtet sind). Prognose, Lastautomatik, Sicherung und Log-Pflege laufen, tun aber nichts, bis Standort, Lasten bzw. NAS-Angaben eingetragen sind (ZUSATZDIENSTE=nein schaltet sie aus). Der Regler läuft, ist aber AUS (Einstellungen, Reiter Regler) und sendet nichts."
echo "Updates kommen von GitHub (repo in /etc/emm/update.toml); siehe werkzeuge/update/LIESMICH.md."
