# EMM-Sicherung

**Zweck:** Schiebt die Daten einer Anlage täglich auf eine Synology-NAS (File Station Web-API). Das Skript `emm_sicherung.py` ist der Dienst `emm-sicherung`, der Code liegt im Paket (`emm/betrieb/sicherung.py`, `sicherung_konfig.py`).
Andere Ziele (Netzlaufwerk, S3, SFTP) gibt es nicht. Wer eines braucht, ergänzt in `sicherung.py` eine eigene Klasse mit denselben Methoden wie `Nas` (Ordner anlegen, Datei hochladen, Größe prüfen); gebaut ist das nicht.

## Konfiguration (Oberfläche: Einstellungen, Reiter „Sicherung“)
* Datei `<Datenordner>/konfig/sicherung.json`: Anlagen-ID (Unterordner auf der NAS, je Installation eine eigene), Uhrzeit (Vorgabe 04:00; NAS nicht erreichbar: neu nach 30 min, dann doppelt so lange, höchstens 6 h; Anmeldung abgelehnt: Pause, bis die Angaben neu gespeichert werden), Ordner (`poll,bericht,konfig`), Datenpfad.
* NAS: entweder **QuickConnect-ID** (Systemsteuerung, Externer Zugang, QuickConnect) oder eine **eigene Adresse** (`https://name:5001`); Benutzer, Zielordner (gemeinsamer Ordner mit Unterordner), Zertifikat prüfen (nur ausschalten bei selbst signiertem Zertifikat).
* Die Vorgaben für Benutzer (`emm-standart`) und Zielordner (`/EMM-Sicherung/EMM-Standart`) sind die Standardwerte der Entwicklerin oder des Entwicklers; wer eine eigene NAS hat, trägt in der Oberfläche eigene Werte ein.
* Das **Passwort** steht nie in dieser Datei, sondern allein in `<Datenordner>/zugaenge/nas.json` (Rechte 600, im geschützten Ordner, wird nie angezeigt, protokolliert oder mitgesichert). Es wird in der Oberfläche eingegeben.
* Ein Tester für die Verbindung („Verbindung testen“) legt `_verbindungstest.txt` im Ziel an.

## Dateien
`<Datenordner>/konfig/sicherung.json`, `<Datenordner>/zugaenge/nas.json` (ältere Stände: `/etc/emm/`), Zustand `/var/lib/emm-sicherung/zustand.json` (Rückmeldung an Oberfläche, Tagesbericht und Watchdog), Sofort-Auslöser `/var/lib/emm-sicherung/jetzt`.
Auf der NAS: `<Zielordner>/<Anlagen-ID>/{poll,bericht,konfig}/…`; unveränderte Dateien werden nicht erneut übertragen, abgeschlossene Tagesdateien (auch `.gz`) nach Größenvergleich übersprungen.

## Rückweg
`sudo systemctl disable --now emm-sicherung`. Auf der NAS bleibt alles liegen, es wird nie etwas dort gelöscht. Die Sicherung ist im Auslieferungsstand **nicht aktiv**: Sie wird erst durch „Sicherung aktiv“ in der Oberfläche wirksam und braucht den Dienst (`systemctl enable --now emm-sicherung`).

## Prüfung
`regler/tests/test_sicherung.py` läuft gegen eine Attrappe der File Station; es gibt keinen Netzzugriff in den Tests.

**Zugangscode:** `python zugangscode.py` (oder Oberfläche) erzeugt eine Zeile `EMM1:…` mit allen Angaben. Wird sie eingefügt, speichert der Pi nur diese Zeile und packt sie erst zur Übertragung aus. Das ist eine Verpackung, keine sichere Verschlüsselung; der NAS-Benutzer darin soll deshalb nur schreiben dürfen.

**Zwei Ziele:** „An den Entwickler senden“ (Zugangscode und Anlagenname, täglich 4:00, `zugaenge/entwickler.json`) und die private Sicherung laufen unabhängig voneinander, mit eigenem Manifest und eigenem Zustand.
