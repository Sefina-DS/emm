"""Hoymiles-Wechselrichter über eine OpenDTU (HTTP-Schnittstelle, ohne MQTT), bisher nur lesend. Die Kennungsprobe (`opendtu.py`) meldet sich bei den HTTP-Proben der Netzsuche an,
`lesen.py` ist der Treiber `hoymiles` des HTTP-Kommunikators (Werte je Wechselrichter und Eingang); Schreiben (Begrenzen) gibt es noch nicht."""
from emm.hersteller.hoymiles import lesen, opendtu
from emm.kern import modbus_suche

DIENSTE = {"opendtu-http": opendtu}                       # Hilfsmodul für die Oberfläche (Anmeldung prüfen), über `treiberregister.dienst`

if opendtu.erkennen not in modbus_suche.HTTP_PROBEN:
    modbus_suche.HTTP_PROBEN.append(opendtu.erkennen)
