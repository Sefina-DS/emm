"""Victron GX (Cerbo GX und andere mit Venus OS): Modbus TCP, lesend; geschrieben wird nur der Ladeschalter der Akkupflege (`laden.py`). Die Register stehen im Profil `victron-gx.toml` (`geraeteschicht/profile`).
Die Kennungsprobe meldet sich bei der Modbus-Suche an, der Leser beim Treiber `gavazzi` des Modbus-Kommunikators (er liest alle Modbus-Zähler)."""
from emm.hersteller.victron import gx
from emm.kern import modbus_suche

if gx.erkennen not in modbus_suche.PROBEN:
    modbus_suche.PROBEN.append(gx.erkennen)
