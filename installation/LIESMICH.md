# Installation

`install_ems.sh` richtet EMM auf einem frischen Debian oder Ubuntu ein (als root, auf dem Zielsystem) oder spielt eine neuere Version ein. Es bereitet das System vor (Pakete, Benutzer `emm`, Ordner, `update.toml`) und lässt dann `emm-update` das Release-Archiv einspielen; ein Update ist derselbe Weg.

```
ARCHIV=emm-<version>.tar.gz SHA256=<Prüfsumme> sh install_ems.sh
```
Weitere Einstellungen als Umgebungsvariablen: `PORT` (Oberfläche, Vorgabe 80), `ZEITZONE`, `WATCHDOG`, `SHELLY`, `NACHWARTEN`; Vorgaben und Einzelheiten stehen am Anfang des Skripts und in `update/LIESMICH.md`.

Nach der Installation laufen nur Oberfläche, `emm-update`, der Shelly-Kommunikator (falls vorgesehen), der Energy-Watchdog und, wenn die Anlage einen Shelly-Netzzähler gewählt hat, dessen Aufzeichnung. Alles andere (RS485-Kommunikatoren, Sicherung, Log-Pflege, Prognose, Lastautomatik) wird bewusst erst nach der Einrichtung aktiviert.

**Rückweg:** `emm_update.py zurueckrollen` stellt den vorigen Stand wieder her; eine Neuinstallation lässt `/mnt/emmdata/data` und `/etc/emm` unberührt, es sei denn, man löscht sie selbst.

## Einfacher Weg: `emm-start.sh`

`emm-start.sh` holt das neueste Release von GitHub, prüft die Prüfsumme und ruft `install_ems.sh` aus dem Archiv auf. Für Einsteiger: siehe [ANLEITUNG.md](ANLEITUNG.md).

```
wget https://raw.githubusercontent.com/Sefina-DS/emm/main/installation/emm-start.sh
sudo sh emm-start.sh
```

Es fragt vor dem Installieren einmal nach (`--ja` ohne Rückfrage, `--pruefen` nur anzeigen). Einstellungen als Umgebungsvariablen: `KANAL` (`auto`, `stable`, `beta`), `VERSION`, `EMM_REPO`, `GITHUB_TOKENDATEI` (nur privates Repository) und die des Installers. Es installiert keinen Fernzugang. Test: `test_emm_start.py` (lokaler Ersatz für GitHub, nur Linux).
