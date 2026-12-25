"""Hoymiles-Wechselrichter über eine OpenDTU (HTTP-Schnittstelle, ohne MQTT), Lesen und Begrenzen. Die Kennungsprobe (`opendtu.py`) meldet sich bei den HTTP-Proben der Netzsuche an,
`lesen.py` ist der Treiber `hoymiles` des HTTP-Kommunikators (Werte je Wechselrichter und Eingang), `schreibweg.py` begrenzt die Leistung."""
from emm.hersteller.hoymiles import abschaltung, firmware, lesen, opendtu, ueberwachung, zaehler
from emm.kern import modbus_suche

DIENSTE = {"opendtu-http": opendtu, "opendtu-zaehler": zaehler, "opendtu-firmware": firmware, "opendtu-abschaltung": abschaltung, "opendtu-ueberwachung": ueberwachung}                       # Hilfsmodul für die Oberfläche (Anmeldung prüfen), über `treiberregister.dienst`

if opendtu.erkennen not in modbus_suche.HTTP_PROBEN:
    modbus_suche.HTTP_PROBEN.append(opendtu.erkennen)
