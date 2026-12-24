# Regler (Gerüst)

Python (nur Standardbibliothek, ab 3.11 wegen `tomllib`), getestet auf Python 3.13 (Pi) und lokal. In Tests und Simulation wird nichts an die Anlage gesendet. Die RS485-Treiber sind **nicht als Dienst installiert**.
Umsetzung der Rollenauswahl aus `REGELUNG_ENTWURF.md` (Abschnitte 10.5 bis 10.7) und der **RS485-Treiber** für Hybrid, PRO und MIC. Noch **kein Regelalgorithmus**.

## Aufbau (`emm/`)

| Datei | Inhalt |
|---|---|
| `konfig.py` | Konfiguration und Vorgaben für die Referenzanlage (Hybrid 8 kW, PRO 15 kW, MIC 5 kW), Laden aus TOML (`regler.beispiel.toml`) |
| `geraete.py` | `Messung`, `Rolle` (Hauptregler, Folger), `Aktion`, Basisklasse `Geraet` für Treiber |
| `rollen.py` | **Rollenmanager:** Auswahl nach Fähigkeiten (Akku **und** Netzmessung), Reihenfolge nach Nennleistung, Stabilitätszeit, Wechsel mit Prüfzeit und Rückfall, Ausfall des Hauptreglers, **Notzustand: alle Folger fahren herunter** |
| `waechter.py` | prüft jede Aktionsfolge: nie zwei Hauptregler, Vorgaben nur an Folger im erlaubten Bereich, nichts „herunter/freigeben“ am Hauptregler |
| `regler.py` | ein Regeltakt: messen, Rollenmanager, Wächter, ausführen (bei Verstoß wird nichts ausgeführt) |
| `sim.py` | Simulation mit einstellbaren Fähigkeiten (`referenzanlage(...)`) und Zeitablauf (`lauf(...)`) |
| `dongle.py` | **nur lesender** Treiber über die Dongles (Schreiben gesperrt), zum Probieren an der echten Anlage |
| `rs485.py` | RS485-Zugriff (`Bus`: nur FC3/FC4 zum Lesen, nur FC16-Rahmen zum Schreiben) und die **geprüften Telegramme** (Hybrid ±2000 W, PRO −5000 bis 0 W oder +30 W, MIC 0 bis 100 %) |
| `treiber.py` | **echte Treiber** `HybridRs485`, `ProRs485`, `MicRs485`: messen (Fähigkeiten, Netz, Akku), Rollen, Vorgaben halten (Auffrischung alle 2,5 s), herunterfahren, freigeben, stoppen |
| `prognose.py` | **PV-Prognose je Eingang** aus der Wetterprognose von Open-Meteo (Strahlung auf die geneigte Fläche für Neigung und Ausrichtung jedes Eingangs, ohne Schlüssel, nach außen nur der gerundete Standort), Leistung = kWp × Strahlung × 0,88 × Temperaturfaktor × (1 − Verschattung), je Wechselrichter auf die AC-Leistung begrenzt. Dienst (python -m emm prognose): Abruf alle 3 Stunden, Aufzeichnung in `bericht/prognose_<Tag>.jsonl` und `prognose_aktuell.json`, um 23:50 **Abgleich** gegen den gemessenen Ertrag in `prognose_abgleich.jsonl` (erste Prognose des Tages gegen Messung). |
| `lastautomatik.py` | **Lastautomatik im Schattenbetrieb (schaltet NICHTS, enthält keinen Schaltbefehl, ein Test prüft das).** Reine Entscheidungsfunktion entscheide plus Dienst (python -m emm lastautomatik, Takt 15 s): Akku hat Vorrang (Bedarf bis Sonnenuntergang), Überschuss für Lasten, Stufen mit Haltezeit (240 s ein, 90 s aus) und Mindest-An/Aus (300 s), Netzbezug durch Lasten schaltet sofort ab, Mittagsspitze (ab 80 % der Anlagengrenze 20,25 kW) schaltet ohne Wartezeit zu. Schreibt `bericht/last_schatten_status.json` und `last_schatten_<Tag>.jsonl`. |
| `sonne.py` | Sonnenstand ohne Internet (Aufgang, Untergang, Höhe), mit Sommerzeit-Rückfall ohne Zeitzonendaten. |
| `anlage.py` | **Einstellungen:** Standort (auf 0,01 Grad gerundet), Akkukapazität, **Suche der Wechselrichter über die Dongles (nur FC3 lesen: Seriennummer, Modell)**, je Wechselrichter die PV-Eingänge mit Modulzahl, Leistung je Modul, Dachneigung, Ausrichtung (Kompassgrad, 180 = Süd) und Verschattung, Plausibilitätsprüfung. Speichert in `<Daten>/konfig/anlage.json`. Seite `einstellungen_seite.html`. |
| `lasten.py` | **Lasten (Shelly):** Stufe 1 liest nur (Suchen im Netz (HTTP, ohne Cloud, ohne MQTT), Übernehmen anhand der Kennung, Umbenennen, Entfernen, Live-Werte), **Stufe 2 Analyse:** schaltet eine Last zur Zeit kurz ein (25 s, Auto-Aus im Shelly, Grenzen 3,5 kW, 15 A, 65 °C, Abbrechen), misst Leistung und Phase (Hybrid je Phase über den Dongle, sonst Zählermitschnitt). Speichert in `<Daten>/konfig/lasten.json`. **Stufe 3 Handschaltung:** Einschalten immer mit Auto-Aus im Shelly (1 bis 720 Minuten), Ausschalten immer möglich, Summe der gemessenen Nennleistungen höchstens 9000 W, nicht während einer Analyse, Gruppenschalter für Lasten mit gleichem Gruppennamen. Das sind die einzigen Stellen, die schalten. Seite `lasten_seite.html`, Routen in `gui.py` (`/lasten`, `/api/lasten*`). Die Oberfläche hat keinen Weg zu den Wechselrichtern. |

## Benutzen

```
cd werkzeuge/regler
python -m unittest discover -s tests -v      # 138 Tests (Simulation, Schein-Bus, Lasten-Verwaltung mit simuliertem Shelly, auf dem Pi zusätzlich Pseudo-Terminal)
python -m emm probe                 # liest die Fähigkeiten der drei Geräte über die Dongles (nur lesend) und zeigt die Entscheidung
```

## Regeln, die der Code erzwingt

1. Genau ein Hauptregler. Beim Wechsel wird **zuerst der alte Folger, dann der neue Hauptregler** (nie zwei gleichzeitig).
2. Hauptregler nur mit **Akku und Netzmessung**, gesund, über die Stabilitätszeit. Heute erfüllt nur der Hybrid beides.
3. Ein kurzer Aussetzer des Hauptreglers löst keinen Wechsel aus (Wartezeit 30 s). Ein **kleineres** Gerät übernimmt nie nur wegen eines Aussetzers (Vorrang des aktuellen Hauptreglers).
4. Aufstieg eines größeren Geräts nur nach `bestaetige()` (einstellbar). Nach jedem Wechsel Prüfzeit, bei Schwingen der Netzleistung zurück und Sperre für den neuen.
5. **Notzustand** (kein Hauptregler möglich): alle Geräte werden Folger und **fahren herunter**, in jedem Takt erneuert (der PRO fällt sonst nach 5 s frei, der MIC bleibt dagegen begrenzt).

## RS485-Treiber: Regeln und Grenzen

- **Ein Master pro Schnittstelle.** Der DataHub-Port des Geräts muss deaktiviert sein, der Abfrager `emm-poller@hybrid` und die Mitschnitt-Dienste dieser Schnittstelle müssen gestoppt sein.
- Die Telegramme sind **byte-gleich** zu den an der Anlage geprüften (Goldwerte im Test, dazu 26 Hybrid-, 58 PRO- und 245 MIC-Rahmen des DataHub) und haben feste Wertebereiche. Andere Register oder Funktionscodes zum Schreiben gibt es nicht.
- Der Treiber ändert die **RS485-Betriebsart nicht** („Modbus 485“ oder „Hub/Smart Ctrl“). Die Umstellung bleibt Handarbeit (Display) bis Test T4.
- **Hauptregler:** der Treiber sendet nichts außer zweimal „aus“ beim Übergang. **Folger:** PRO frei (keine Fernsteuerung), MIC 100 %, Hybrid 0 W am AC-Anschluss (sonst würde er per CT mitregeln). **Notzustand:** PRO 0 W, MIC 0 %, Hybrid 0 W am AC-Anschluss, in jedem Takt erneuert.
- Bei fehlender Antwort eine Wiederholung, bei einer Ausnahme des Geräts keine. Drei Fehler in Folge: `kommunikation_ok` ist falsch.
- Beim Beenden `stoppen()` aufrufen: Der MIC behält sonst seine letzte Begrenzung (kein Rückfall).
- Geprüft an der echten Anlage (nur lesend): `HybridRs485.messen` über RS485 lieferte die richtigen Werte (SOC 87 %, Nennleistung 8000 W, Akku und Netzmessung erkannt, 0,1 s).

## Noch nicht enthalten (nächste Schritte)

- Die Folger-Planung (Einspeisebegrenzung, Spielraum für den Hauptregler, Zusatzlasten), die Wächter-Erweiterungen (Stellrate, Wiederholrate, Messwert-Plausibilität).
- Wiedergabe der Aufzeichnungen, Dienst auf dem Pi (Journal, Parameter-Neuladen), Weboberfläche.

## Folger-Regelung (Stand 2026-11-29)
`regelung.py`: ein Regler für die Summe der Folger (PRO, MIC). Sie laufen frei, bis die Einspeisung am Hauptregler über `einspeise_grenze_w - einspeise_puffer_w` steigt (Vorgabe 20000/1000 W, einstellbar). Dann werden sie gleichzeitig im Verhältnis der Nennleistung zurückgenommen; Freigabe erst bei `regel_fenster_w` (500 W) unter dem Sollwert, in Rampen von `regel_rampe_w`, nach `regel_totzeit_s` (10 s). PRO ist nur bis 5 kW begrenzbar, darüber nimmt der MIC zurück. Akku und Entladegrenze regelt der Hybrid selbst. Tests: `tests/test_regelung.py` mit dem Anlagenmodell `sim.Anlage`.
Wiedergabe-Rand um unsaubere Zeiträume: 90 s (`wiedergabe.RAND_S`).

## Regler-Dienst (`emm-regler`): aus oder an
`python -m emm regler` (Unit `systemd/emm-regler.service`, Benutzer `emm`). **Nur zwei Betriebsarten:** *aus* (Voreinstellung, ausgeliefert so: der Dienst läuft, liest und sendet nichts) und *an* (er darf schreiben). Einstellen in der Oberfläche (Einstellungen, Reiter **Regler**; Einschalten verlangt eine Bestätigung) oder in `<Daten>/konfig/regler.json` (`{"an": true}`). Es gibt **keinen Schattenbetrieb** mehr (Entscheidung R-E10): Der frühere Timer `emm-schatten` ist entfernt, Migration 1 räumt ihn auf Instanzen weg (alte Berichte `bericht/schatten.jsonl` bleiben liegen).

* **Schreibweg:** nur über Kommunikatoren mit `schreiben = true` (Auftrag `regel`); ohne einen solchen bricht der Dienst mit einer Fehlermeldung ab und sendet nichts. Nie eine zweite Schnittstelle neben dem Kommunikator.
* **Akkuleistung direkt (nur Hybrid, ausführlich in [AKKUSTEUERUNG.md](AKKUSTEUERUNG.md)):** `regel` mit `akku_w` (positiv = laden, negativ = entladen, mehr als Gerät und Batterie zulassen wird gekürzt: Nennleistung, BMS-Strom, eingestellter Strom mal Batteriespannung; beim Entladen abzüglich PV, damit Akku und PV zusammen die Nennleistung nicht übersteigen), optional `soc_min`; unabhängig von der PV (VPP-Modus 4, `0x00A0`). Entladen nur über dem höheren Wert aus Min SOC am Gerät und `soc_min`. Noch nutzt kein Dienst diesen Weg. Auf bestehenden Anlagen einmal `python -m emm schreiblimit ergaenze`, sonst lehnt die Freigabeliste `0x00A0` ab.
* **Schutz:** Wächter, Schreiblimit, Schreibfrist, Halten mit TTL (der Kommunikator gibt ohne neuen Auftrag nach `ttl_s` selbst frei). Jeder Fehler (Wächter, Treiber, fehlender Kommunikator) gibt alle Geräte frei; nach 30 s Pause beginnt der Dienst neu. Beim Ausschalten und beim Beenden des Dienstes werden alle Vorgaben freigegeben.
* **Dateien:** Status `<Daten>/bericht/regler_status.json` (auch für die Oberfläche; älter als 60 s = Dienst läuft nicht), Protokoll `<Daten>/bericht/regler_<Tag>.jsonl` (nur Takte mit Aktionen).
* **Abnahme ohne Schatten:** Wiedergabe-Tests mit aufgezeichneten Tagen (`python -m emm wiedergabe --tag JJJJ-MM-TT`), Simulation, Tests mit Attrappen (`tests/test_regler_dienst.py`). Der Hybrid regelt das Netz auf 0 über den Akku: Es gibt keinen Live-Test ohne ausdrücklichen Plan und Freigabe.
* **Rückweg:** Betriebsart *aus* (oder `systemctl stop emm-regler`: gibt frei). Das Einschalten im Echtbetrieb ist ein eigener Entscheid je Gerät (Plan R3.4).

## Oberfläche
`python -m emm gui` (Dienst `systemd/emm-gui.service`, Port 8080): Anzeige wie die SolaX-Cloud, hell/dunkel. Stufe 2 (Einstellungen) folgt.
