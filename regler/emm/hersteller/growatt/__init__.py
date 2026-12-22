"""Growatt-Wechselrichter über einen WLAN-Stick mit der freien Firmware OpenInverterGateway (HTTP). Die Kennungsprobe (`stick.py`) meldet sich bei den
HTTP-Proben der Netzsuche an, `lesen.py` ist der Treiber `growatt` des HTTP-Kommunikators (Werte je Wechselrichter und Eingang); `schreibweg.py` begrenzt die Leistung (nur mit Freigabe je Gerät).
Firmware: https://github.com/OpenInverterGateway/OpenInverterGateway"""
from emm.hersteller.growatt import lesen, stick
from emm.kern import modbus_suche

if stick.erkennen not in modbus_suche.HTTP_PROBEN:
    modbus_suche.HTTP_PROBEN.append(stick.erkennen)
