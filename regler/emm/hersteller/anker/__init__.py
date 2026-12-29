"""Anker SOLIX: Smart Meter Gen 2 über Modbus TCP, nur lesend, und die Anker-Cloud (`cloud.py`, Treiber `lesen.py`). Die Kennungsprobe meldet sich bei der Modbus-Suche an; gelesen wird über den Treiber `gavazzi` des
Modbus-Kommunikators (er liest alle Modbus-Zähler)."""
from emm.hersteller.anker import cloud, lesen, zaehler
from emm.kern import modbus_suche

DIENSTE = {"anker-cloud": cloud}                       # für die Oberfläche (Konto anbinden), über `treiberregister.dienst`

# Der Zähler weist nach fremden Abfragen rund 30 s lang neue Verbindungen ab (am Gerät gemessen), deshalb muss seine Probe die erste sein.
if zaehler.erkennen not in modbus_suche.PROBEN_ZUERST:
    modbus_suche.PROBEN_ZUERST.append(zaehler.erkennen)
