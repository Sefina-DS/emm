# EMM – Hinweise für Entwickler

## Aufbau

| Ordner | Inhalt |
|---|---|
| `regler/emm/kern` | Kern: Modell, Rollen, Regelung, Lastautomatik, Prognose, Treiber-Register. Kennt keinen Hersteller. |
| `regler/emm/hersteller/<name>` | Treiber je Hersteller (`solax`, `chint`, `shelly`, `gavazzi`, `victron`, `hoymiles`); melden sich über `TREIBER` und `DIENSTE` im Register an |
| `regler/emm/transport` | Zugriff auf die Leitung (RS485/Modbus RTU), ohne Register |
| `regler/emm/oberflaeche` | Weboberfläche (nur Standardbibliothek) |
| `geraeteschicht/profile` | Geräteprofile (TOML): Register und Bedeutung je Gerät |
| `eebus` | EEBUS-Dienst (Go): nimmt Begrenzungen nach §14a und §9 entgegen; `python eebus/bauen.py --ziel regler/emm/bin` |
| `poller`, `watchdog`, `sicherung`, `logpflege`, `installation` | Abfrager, Überwachung, Datensicherung, Log-Pflege, Installationsskript |
| `update` | Aktualisierung: prüfen, einspielen, zurückrollen ([update/LIESMICH.md](update/LIESMICH.md)) |
| `regler/tests` | Tests (`python -m unittest discover` im Ordner `regler/tests`) |

Weitere Entwicklungsnotizen zum Regler stehen in [regler/README.md](regler/README.md) (teilweise älterer Stand).

## Neues Gerät anbinden

Ein Hersteller braucht ein Geräteprofil (TOML) und einen kleinen Treiber (`hersteller/<name>/__init__.py` mit `TREIBER`). Der Kern wird dafür nicht geändert; ein Architekturtest
(`tests/test_architektur.py`) stellt das sicher, `tests/test_fake_hersteller.py` zeigt es an einem erfundenen Hersteller.

## Beispiele und Konfiguration

Alle Adressen in Beispielen und Tests sind Dokumentationsadressen (`192.0.2.x`, `198.51.100.x`, `203.0.113.x`). Eigene Werte gehören in eine eigene Konfigurationsdatei
(siehe `regler/regler.beispiel.toml`), nie in den Code. Keine Passwörter, Schlüssel oder Seriennummern in das Repository eintragen.
