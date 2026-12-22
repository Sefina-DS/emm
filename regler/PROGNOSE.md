# PV-Prognose

**Zweck:** `python -m emm prognose` (Dienst `emm-prognose`) ruft alle 3 Stunden die Wetterprognose von **Open-Meteo** ab, berechnet daraus die erwartete Leistung je Eingang und je Wechselrichter, zeichnet sie auf und gleicht sie jeden Tag mit dem echten Ertrag ab (`--einmal`: ein einzelner Abruf). Der Abruf ist rein lesend; an die Anlage wird nichts gesendet.

## Konfiguration
* Alles kommt aus `<Daten>/konfig/anlage.json`: Standort (`breite`, `laenge`), Wechselrichter mit Eingängen (Neigung, Ausrichtung, Leistung, Verschattung). **Es gibt keinen eingebauten Standort.** Ohne Standort bricht der Abruf mit „Der Standort fehlt in den Einstellungen“ ab und ruft nichts ab.
* Nach außen gehen nur Breite und Länge, auf 0,01 Grad gerundet (rund 1 km), sowie Neigung und Ausrichtung der Flächen. Keine Anlagen-ID, kein Name, keine Adresse.

## Wetterdienst und Nutzungsbedingungen
Open-Meteo (`api.open-meteo.com`) ist ohne Schlüssel nutzbar, aber **nach seinen eigenen Bedingungen**: Die Daten stehen unter einer Creative-Commons-Lizenz mit Namensnennung (CC BY 4.0), der kostenlose Zugang ist für nicht-kommerzielle Nutzung und mit Mengenbegrenzung gedacht. Bedingungen und Preise siehe `https://open-meteo.com/en/terms` und `https://open-meteo.com/en/pricing`; wer EMM kommerziell betreibt oder viele Anlagen hat, braucht einen eigenen Zugang. Der Abruf läuft alle 3 Stunden je Anlage, weit unter den Grenzen.

## Dateien
`<Daten>/bericht/prognose_aktuell.json` (letzter Abruf), `prognose_<Tag>.jsonl` (jeder Abruf des Tages), `prognose_abgleich.jsonl` (je Tag erwarteter und gemessener Ertrag je Wechselrichter).

## Rückweg
`sudo systemctl disable --now emm-prognose`. Die Aufzeichnungen bleiben liegen; nichts in der Anlage hängt von der Prognose ab (sie dient der Anzeige und später der Lastautomatik).

## Prüfung
`regler/tests/test_prognose.py` setzt den Abruf als Funktion ein (`abruf_fn`) beziehungsweise ändert `BASIS_URL`; die Tests brauchen kein Netz.
