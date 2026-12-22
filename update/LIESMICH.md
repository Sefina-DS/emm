# werkzeuge/update: Release-Archiv und Update-Programm (Stand 2026-12-19, Release-Plan R1.1 bis R1.3)

| Datei | Aufgabe |
|---|---|
| `paket.py` | baut aus dem **Exportordner** (`werkzeuge/export/export_repo.py`) das Archiv `emm-<version>.tar.gz` mit `MANIFEST` (Prüfsumme und Größe je Datei) und `.sha256`; reproduzierbar |
| `emm_update.py` | läuft als root auf dem Zielsystem: `einspielen ARCHIV`, `zurueckrollen`, `stand`; nur Standardbibliothek |
| `test_emm_update.py` | Tests mit Temp-Ordnern und einer Attrappe für `systemctl` |

Version: Datei `emm/VERSION`, Schema `MAJOR.MINOR.PATCH`, `-beta.N` (Kanal Beta), `-dev` (Entwicklungsstand, wird nie eingespielt). `python -m emm version` zeigt sie.

## Ablauf `einspielen`

1. Archiv entpacken (nur normale Dateien, keine Pfade nach außen), `MANIFEST` prüfen.
2. Vorprüfung: Version neuer, `compileall`, Schnelltests des Pakets (Architektur, Version). `--trocken` hört hier auf.
3. Zustand merken (welche `emm-*`-Dienste aktiv sind), alten Stand sichern nach `/opt/emm-releases/<Zeit>-<alte Version>` (höchstens drei).
4. Code atomar tauschen, Hilfsdateien nur bei Unterschied, Units nur, wenn sie nicht lokal geändert wurden (sonst Warnung; `--units-erzwingen`).
5. Konfigurationsmigration (`emm/migration/m<nr>_*.py`, Stand in `/etc/emm/schema`), jede sichert ihre Datei vorher.
6. Neustart nur der vorher aktiven Dienste, deren Code oder Unit sich geändert hat: Oberfläche und Auswertung zuerst, Kommunikatoren, Lastautomatik zuletzt.
7. Nachprüfung (Dienste aktiv, nichts neu fehlgeschlagen, Status der Kommunikatoren frisch und mit neuer Version, Daten frisch, Oberfläche antwortet). Sonst **automatischer Rückweg**.

Konfiguration und Daten bleiben unberührt. Neue Dienste, die ein Update mitbringt, werden angelegt, aber nicht aktiviert.

Erste Installation durch dieses Programm: Eine Unit, die vom Paket abweicht und noch nie von `emm-update` installiert wurde, gilt als lokal geändert und wird nicht überschrieben (Warnung). Einmalig `--units-erzwingen`, wenn die Fassung aus dem Paket gewollt ist.

Noch nicht enthalten: nichts aus R1; offen sind nur echte Läufe auf einer frischen Maschine und mit echtem GitHub.

## Einstellungen und Erfahrungen aus dem echten Lauf (2026-12-19, Container)

- Datenordner und Port der Oberfläche: `--daten`, `--gui-port` oder `/etc/emm/update.toml` (`daten = "/var/lib/emm/data"`, `gui_port = 80`); Vorgabe ist der Pi (`/mnt/emmdata/data`).
- Der Watchdog wird bei reiner Code-Änderung von `emm` nicht neu gestartet, nur wenn seine eigenen Dateien oder Unit sich ändern.
- Ein Zurückrollen von Hand (`zurueckrollen`) stellt Code, Hilfsdateien und Units des gesicherten Standes wieder her, **löscht aber keine Dateien oder Units, die das Update neu angelegt hat** (der automatische Rückweg nach einem Fehlschlag entfernt neu angelegte Units).

## Dienst `emm-update` und Oberfläche (R1.8, 2026-12-19, nur Projekt und Tests)

- `emm_update_dienst.py` + `emm-update.service` (root): alle 5 s ein Durchlauf. Nimmt Anforderungen der Oberfläche aus `/var/lib/emm-update/gui/anforderung.json` (prüfen, einspielen, zurückrollen), prüft alle 6 h (außer Modus „aus“), spielt im Modus `auto_stable`/`auto_beta` nur im Zeitfenster und ohne Sperre ein. Schreibt `status.json`, `verfuegbar.json`, `lauf.json`, `dienst.json` (Lebenszeichen).
- Quelle: der Ordner `/var/lib/emm-update/bereit` (Archiv `emm-<version>.tar.gz` + `.sha256`, von Hand abgelegt) und, wenn eingerichtet, GitHub (siehe unten); es gilt die neueste Version.
- Oberfläche: Einstellungen, Reiter **Aktualisierung** (4 Modi, Kanal, Zeitfenster, Jetzt prüfen, Einspielen, Zurückrollen) und eine **Leiste am oberen Rand jeder Seite** (`/leiste.js`) für neue Version, laufende Aktualisierung und Fehlschlag (mit „Verstanden“). Einstellungen: `/var/lib/emm-update/gui/aktualisierung.json`, Voreinstellung „nur melden“, Kanal Stable.
- Der Dienst startet sich nach einem Update, das seine eigenen Dateien ersetzt, nicht mitten im Lauf neu, sondern beendet sich danach (systemd startet ihn).
- Sperren: Dateien `/run/emm/sperre/<name>.json` (`grund`, `ts`, höchstens 120 s alt). Die Oberfläche sperrt außerdem bei laufender Lastanalyse. **Noch kein Schreiber** für Schreibvorgang und Handschaltung; solange fehlen diese Sperren.
- Nicht am Pi und nicht im Container installiert; dafür braucht es noch den Installer (R1.5) und die Freigabe des Betreibers.

## Abruf von GitHub-Releases (R1.7, 2026-12-19, nur Projekt und Tests mit lokaler Attrappe)

`quelle_github.py`. **Einrichten** (nur auf der Instanz, nichts davon im Repository oder Projektordner):
1. `/etc/emm/update.toml`: `repo = "besitzer/name"` (optional `api = "https://api.github.com"`).
2. Privates Repository: `/etc/emm/zugang_github.json` mit `{"token": "..."}`, Eigentümer root, Rechte 600 (nur lesender, feingranularer Token, nur dieses Repository, nur Inhalte lesen). Öffentlich: keine Datei.
3. Dienst `emm-update` neu starten.
Die Datei heißt bewusst **nicht** `zugang.json`: Diese schreibt die Oberfläche (Benutzer `emm`) für das Sicherungs-Passwort und würde den Token überschreiben oder ihn für die Oberfläche lesbar machen. So kann die Oberfläche den Token weder lesen noch ändern.

Verhalten:
- **Prüfen** fragt nur die Versionsliste ab (`GET /repos/<repo>/releases`), lädt nichts. **Einspielen** lädt dann erst Prüfsummendatei und Archiv, prüft die Prüfsumme, legt beides in `bereit` ab; danach prüft `emm_update` noch `MANIFEST`, Ordnername und `VERSION` und, dass die Version im Archiv die angekündigte ist.
- Kanal: Pre-release = `beta`, normales Release = `stable`. Übergangen werden Entwürfe, `dev`-Versionen, Tags mit ungültiger Version, Pre-release mit Stable-Version (und umgekehrt) und Releases ohne `emm-<version>.tar.gz` plus `.sha256`.
- Änderungsliste: die Aufzählungspunkte (`- ` oder `* `) aus dem Text des Releases (höchstens 10, je 200 Zeichen), nur als Anzeigetext.
- Der Token geht nur an den API-Host und wird bei einer Weiterleitung auf einen anderen Host (Speicher der Anhänge) entfernt; er steht in keiner Meldung und keinem Protokoll. Eine Token-Datei mit weiteren Rechten als 600 wird nicht benutzt.
- Fehler (kein Netz, 401/403/404, Abruflimit) landen in `pruefung.json` und werden in den Einstellungen („Letzte Prüfung“) angezeigt; die zuletzt gefundene Version bleibt stehen. Eine ausgefallene Quelle blockiert die andere nicht.
- Grenzen: Archiv höchstens 200 MB, Versionsliste 8 MB, Zeitlimit 30 s je Anfrage.
- **Nicht geprüft:** echter Zugriff auf GitHub (es gibt noch kein Repository und keinen Token), das Verhalten der echten Weiterleitung auf den GitHub-Speicher und die Abruflimits.

## Installer `werkzeuge/installation/install_ems.sh` (R1.5, 2026-12-19)

Gleicher Weg für Erstinstallation und Update: Der Installer bereitet das System vor (Pakete, Zeitzone, Benutzer `emm`, Ordner) und lässt `emm_update.py einspielen` das Archiv einspielen. Aufruf als root: `ARCHIV=/root/emm-0.2.0.tar.gz SHA256=<Summe> sh install_ems.sh` oder `QUELLE=<Exportordner> sh install_ems.sh`. Einstellungen: `PORT`, `ZEITZONE`, `WATCHDOG=ja|nein`, `SHELLY=ja|nein`, `ENTWICKLUNG=ja`.
Aktiviert werden nur Oberfläche, `emm-update`, auf Wunsch der Shelly-Kommunikator (ohne Geräte untätig) und der Watchdog (nur das Systemlaufwerk wird geprüft). Alle anderen Units werden angelegt, aber nicht aktiviert; Kommunikator-Konfigurationen liegen nur als Vorlagen unter `/etc/emm/kommunikator.vorlagen`. Zweiter Lauf mit gleicher Version ändert nichts; Konfiguration und Daten bleiben.
Festes Layout: Daten `/mnt/emmdata/data` (Datenträger oder einfacher Ordner), Programme `/opt`, Konfiguration `/etc/emm`.
**Bekannte Altlast:** Units wie `emm-sicherung` und `emm-log-pflege` laufen als Benutzer `solax` (so am Pi) und gehen auf einem frischen System erst, wenn dieser Benutzer vereinheitlicht ist (offen). Das bestehende Container-System des Betreibers (`/var/lib/emm/data`, eigene Units) ist nicht dieses Layout und wird davon nicht angefasst.
Test: `werkzeuge/installation/test_installer.py` (Wegwerf-Wurzel `EMM_WURZEL`, Attrappe für `systemctl`, nur unter Linux). Mit dem echten Export in einer Wegwerf-Wurzel im Container durchgespielt; **Echter Lauf am 2026-12-19 im Container „EMM“** (alles entfernt, dann frisch installiert, danach als Update auf die nächste Beta): apt, Benutzer, echtes systemd, Nachprüfung bestanden. Dabei gefunden und behoben: Für den Shelly-Netzzähler fehlte im Paket die Unit `emm-shelly-zaehler.service` (das alte Skript legte sie inline an); sie liegt jetzt in `poller/`, und der Installer aktiviert sie, wenn die Anlage `netzzaehler.quelle = "shelly:<ip>"` gewählt hat. Noch nicht auf einer Maschine ohne Vorinstallation geprüft, die keine Verbindung zu Debian-Paketquellen hat.

## Warnhinweise zur Konfiguration (R1.4, 2026-12-19)

`emm/betrieb/konsistenz.py` vergleicht, was eingestellt ist, mit dem, was läuft, und **ändert nie etwas**. Gemeldet werden: Kommunikator-Verbindung konfiguriert, Dienst läuft nicht; Kommunikator-Dienst läuft ohne Konfiguration; unlesbare Konfiguration; unbekannte Felder in den Konfigurationen (Tippfehler oder nach einem Update umbenannte Felder); Lastautomatik im Echtbetrieb ohne laufenden Dienst; Sicherung eingeschaltet ohne Dienst; unbekannte Felder in den Einstellungen der Aktualisierung. Dazu der vorhandene Abgleich der Abfrager-Dienste je Gerät (`dienste_abgleich`).
Anzeige: Leiste am oberen Rand (Warnstufe, wenn sonst nichts zu melden ist; bei einer neuen Version als Zusatz im selben Text) und Liste im Reiter Aktualisierung. Berechnet beim Abruf der Oberfläche, 20 s zwischengespeichert. Nicht Feststellbares (zum Beispiel ohne systemd) wird nie gemeldet. Lastautomatik-Dienst an bei Echtbetrieb aus ist **kein** Hinweis (gewollt, Benachrichtigungsmodus).
Bewusst nicht gemeldet: „Gerät in `anlage.json` ohne Kommunikator“ (deckt `dienste_abgleich` teilweise ab) und Lasten ohne Shelly-Kommunikator; falls das im Betrieb fehlt, nachziehen. Neue Felder eines späteren Updates müssen in `OBEN`, `GERAET`, `QUELLEN` in `konsistenz.py` aufgenommen werden, sonst meldet die Prüfung sie als unbekannt (ein Test prüft die mitgelieferten Vorlagen).
