# werkzeuge/poller: was ist aktiv, was ist Rückfall (Stand 2026-12-19)

Seit der Umstellung auf den Kommunikator (`regler/emm/betrieb/kommunikator.py`, `PLAN_KOMMUNIKATOR.md`) fragt kein Programm in diesem Ordner mehr Geräte ab. Die Dateien bleiben, weil sie Rückfall oder Werkzeug sind. Nichts hier wird verschoben, solange Tests und Units auf die Pfade zeigen.

## Aktiv (läuft am Pi)

| Datei | Wofür |
|---|---|
| `uhr_taeglich.py`, `emm-solax-uhr.service`, `emm-solax-uhr.timer` | täglicher Uhrenabgleich 03:30, per Auftrag an den Kommunikator |
| `kommunikator_auftrag.py` | Client für Aufträge an den Kommunikator (nur Standardbibliothek) |
| `einstellung_auftrag.py`, `einstellung.sh` | Hybrid-Einstellungen (Min SOC, Netzladen, Laden bis) per Auftrag, nur von Hand mit Go |
| `konfig_waechter.py`, `emm-solax-konfig-waechter.service` | Einstellungs-Wächter aus den Abfragedateien |
| `dienst_name.py` | Name des Kommunikator-Dienstes zu einem Gerät |

## Rückfall (nicht aktiv, frühestens Ende Januar 2027 entfernen, Phase 6c)

| Datei | Rückfall für |
|---|---|
| `rs485_poller.py`, `emm-poller@.service` | die Kommunikatoren `solax-rs485-0x`, `chint-rs485-01` |
| `shelly_spannung.py`, `emm-shelly-spannung.service` | `emm-kommunikator@shelly-http-01` |
| `shelly_zaehler.py`, `emm-shelly-zaehler.service` (Netzzähler Shelly 3EM, entfernt 2026-12-20) | `emm-kommunikator@shelly-zaehler-01` (Treiber `shelly`, `quellen.nur = "zaehler"`, Takt 3 s) |
| `rs485_uhr.py`, `uhr_setzen.sh` | Uhr-Lauf, wenn der Kommunikator nicht antwortet |
| `rs485_einstellung.py` | `einstellung.sh`, wenn der Kommunikator nicht antwortet (nur bei Code 10) |

## Werkzeuge von Hand (nur mit Go, Kommunikator der Leitung vorher stoppen)

`rs485_schreiben.py`, `rs485_hybrid_regeln.py`, `rs485_pro_regeln.py`, `rs485_mic_regeln.py`, `hybrid_regeln.sh`, `schreiben_ladestrom.sh`.

## Sonstiges

`testdaten/` und `test_*.py` (Tests der obigen Dateien).
