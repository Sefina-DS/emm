# Kommunikator

**Zweck:** Ein Dienst je Verbindung: `emm-kommunikator@<verbindung>` liest (und nur dort, wo erlaubt: schaltet oder regelt) die Geräte einer Verbindung (RS485-Bus, HTTP-Geräte wie Shelly) und schreibt Abfragedateien nach `<Daten>/poll/`. Verbraucher (Oberfläche, Regler, Prognose) lesen nur diese Dateien. Es gibt immer nur **einen** Master je Verbindung.

## Konfiguration
`/etc/emm/kommunikator/<verbindung>.toml` (Beispiele und Vorlagen: Ordner `konfig/` hier, im System unter `/etc/emm/kommunikator.vorlagen`). Wichtige Felder: Art (`lesen`, `schalten`, `regel`), Port (Schnittstelle oder `http-rpc`), Takt, Geräte mit Treiber. Die Vorlagen enthalten Dokumentationsadressen (`192.0.2.x`) und keine echten Seriennummern: Adressen und Geräte trägt man selbst ein. Die Konfiguration prüft die Oberfläche (Einstellungen, Hinweisleiste) auf Dienste ohne Konfiguration und Konfigurationen ohne Dienst.

## Dateien und Zustand
Unit `emm-kommunikator@.service`; Konfiguration wie oben; Lebenszeichen `/run/emm/kommunikator/<verbindung>/status.json` (Version, letzte Runde, Fehler); Daten `<Daten>/poll/<gerät>_<Tag>.jsonl`.

## Rückweg
`umstellen.sh <gerät> <verbindung>` stellt einen alten Abfrager (`emm-poller@<gerät>`) auf den Kommunikator um, `umstellen.sh --zurueck …` zurück; schlägt die Prüfung fehl, startet der alte Dienst wieder. Ein Kommunikator wird allein mit `systemctl disable --now emm-kommunikator@<verbindung>` abgeschaltet.
