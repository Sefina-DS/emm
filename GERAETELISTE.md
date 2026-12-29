# Unterstützte Geräte

Stand: 29.12.2026

**Zeichen:** **ja** = am echten Gerät geprüft · *ungeprüft* = gebaut, aber nicht am Gerät nachgewiesen · – = geht in EMM nicht

Ein Gerät steht in mehreren Zeilen, wenn sich Lesen oder Schreiben je nach Weg unterscheidet.

## Wechselrichter

| Gerät | Weg | Lesen | Schreiben |
|---|---|---|---|
| SolaX X3-Hybrid G4 (8 kW, mit Akku) | USB-RS485 (Kabel) oder WLAN-Dongle (Modbus TCP) | **ja** | **ja:** Leistung vorgeben, Uhr stellen · Akku laden, entladen, halten: am Gerät gemessen, im Betrieb noch nicht genutzt |
| SolaX X3 PRO (15 kW) | USB-RS485 oder WLAN-Dongle | **ja** | **ja:** Leistung begrenzen, Uhr stellen, Schutz bei Ausfall (nur Kabel) |
| SolaX X3-MIC G2 (5 kW) | USB-RS485 (9600 Baud) oder WLAN-Dongle | **ja** | **ja:** Leistung begrenzen, Uhr stellen |
| Growatt mit WLAN-Stick ([OpenInverterGateway](https://github.com/OpenInverterGateway/OpenInverterGateway), geprüft mit ShineWiFi-X) | WLAN (HTTP) | **ja** | **ja:** Leistung 0 bis 100 % begrenzen, von Hand mit Dauer |
| Hoymiles (geprüft: HMS-800-2T) | OpenDTU über WLAN (HTTP) | **ja** | *ungeprüft:* Leistung direkt begrenzen |
| Hoymiles hinter OpenDTU-OnBattery (geprüft mit 2026.07.23) | EMM als Stromzähler, die DTU regelt selbst | **ja** | **ja:** herunter- und wieder heraufregeln, bisher nur bei kleiner Leistung · DTU sichern und auf diese Fassung aktualisieren |
| Victron und andere PV-Wechselrichter hinter einem GX | Victron GX (Modbus TCP) | **ja** | – |
| Jeder Wechselrichter, nur seine Leistung | Shelly oder Carlo Gavazzi EM24 als Zähler davor | **ja** | – |

Hinweise zum Schreiben bei SolaX:

- **Kabel oder Dongle** sind dieselben Befehle. Der Dongle verträgt nur alle paar Sekunden eine Anfrage, die Werte kommen dort seltener (etwa alle 20 bis 30 Sekunden statt alle 10). Am Gerät geprüft ist über den Dongle bisher nur, dass er Befehle zum Vorgeben und Begrenzen der Leistung annimmt; aus EMM heraus ist das Schreiben über den Dongle noch nicht erprobt, Uhr und Akku auch nicht. Der Schutz bei Ausfall geht nur über das Kabel.
- Hybrid und PRO fallen von selbst zurück, wenn kein neuer Befehl kommt. Der **MIC bleibt begrenzt**, bis er wieder freigegeben wird.
- **Schutz bei Ausfall** (ab Werk aus): Beim PRO geprüft, er geht ohne Abfrage auf Störung und erholt sich selbst. Beim MIC schaltet er ab, blieb im Versuch nach einer Begrenzung aber stehen. Beim Hybrid blieb er im Versuch ohne Wirkung. Hängt das Haus am Ersatzstrom-Ausgang (EPS/UPS) eines Wechselrichters, den Schutz dort nicht einschalten.

## Netzzähler

| Gerät | Weg | Lesen |
|---|---|---|
| Chint DTSU666 | USB-RS485 | **ja** |
| Shelly 3EM | WLAN | **ja** |
| Shelly Pro 3EM | WLAN | *ungeprüft* |
| Carlo Gavazzi EM24 (Ethernet) | Modbus TCP | **ja** |
| Zähler hinter einem Victron GX | Modbus TCP | **ja** |
| Messung eines SolaX-Hybrid (Stromwandler) | USB-RS485 | **ja** |
| Anker SOLIX Smart Meter Gen 2 | Modbus TCP (lokal) | **ja** |

## Schaltbare Verbraucher

| Gerät | Weg | Lesen | Schalten |
|---|---|---|---|
| Shelly 1PM Gen4 | WLAN | **ja** | **ja** |
| Shelly Plug M Gen3 | WLAN | **ja** | **ja** |
| Shelly Plug S Gen3 | WLAN | *ungeprüft* | *ungeprüft* |
| Andere Shelly ab Gen2 mit Schalter **und** Leistungsmessung | WLAN | *ungeprüft* | *ungeprüft* |

Nur zum Messen: Shelly Plus PM Mini und PM Mini Gen3 (*ungeprüft*).

## Akku und Werte über Victron

| Gerät | Weg | Lesen | Schreiben |
|---|---|---|---|
| Victron GX (Cerbo, Venus OS): Batterie, Multi, AC-Last, Temperatur | Modbus TCP | **ja** | – |
| Victron GX: Akku regelmäßig vollladen (Akkupflege: Betriebsart „Akkus geladen halten“, Entladesperre) | Modbus TCP, schreibt nur diese beiden Schalter | **ja** | Ladebefehl und Entladesperre geprüft, selbsttätiger Ablauf noch nicht; ab Werk aus |
| Victron GX: installierte Kapazität, Zellspannungen und Temperaturen eines LiFePO4-Akkus | MQTT (auf dem GX eingeschaltet) | **ja** | – |

## Speicher über eine Hersteller-Cloud

| Gerät | Weg | Lesen | Schreiben |
|---|---|---|---|
| Anker SOLIX Solarbank 4 E5000 Pro und Solarbank 2 E1600 Pro (Ladestand, Batterieleistung, PV) | **Cloud** (Anker-Konto, Internet nötig) | **ja** | – |

Die Cloud-Schnittstelle von Anker ist nicht offiziell und kann sich ändern. Sie liefert die Werte verzögert und taugt nur zur Anzeige, nicht zum Regeln.

## Netzbetreiber

| Was | Weg | Stand |
|---|---|---|
| Steuerbox nach §14a (EEBUS) | Netzwerk | nur gegen eine simulierte Steuerbox geprüft, nicht zertifiziert |

## Nicht unterstützt

- Shelly ohne Leistungsmessung (zum Beispiel Shelly 1)
- Shelly der ersten Generation als schaltbarer Verbraucher
- alle hier nicht genannten Hersteller

Als USB-RS485-Adapter ist der Waveshare „USB TO RS485 (C)“ (isoliert, FT232) geprüft.
