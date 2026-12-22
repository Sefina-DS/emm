"""WLAN-Stick mit OpenInverterGateway erkennen: `GET /status` liefert ein JSON-Objekt mit den Messwerten des Wechselrichters. Nur GET; die Schreibseite des Sticks wird nie aufgerufen.
Feldnamen an einem echten Stick (ShineWiFi-X) und im Quelltext der Firmware gelesen, 22.12.2026."""
import json
import socket
import urllib.request

PORT = 80
FIRMWARE_LINK = "https://github.com/OpenInverterGateway/OpenInverterGateway"
ERWARTET = ("InverterStatus", "InputPower", "OutputPower", "Mac")


def eingaenge(s):
    """Nummern der PV-Eingänge, die der Stick meldet (`PV1Voltage`, `PV2Voltage`, ...)."""
    return [n for n in range(1, 9) if "PV%dVoltage" % n in s]


def erkennen(ip, faktor=1.0):
    """Fund `{"ip", "typ", "erkannt", "art": "stick", "mac", "eingaenge"}` oder `None`, wenn die Antwort nicht nach diesem Stick aussieht."""
    try:
        socket.create_connection((ip, PORT), timeout=0.6 * faktor).close()
        with urllib.request.urlopen("http://%s:%d/status" % (ip, PORT), timeout=2.0 * faktor) as r:
            s = json.loads(r.read(65536).decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(s, dict) or not all(k in s for k in ERWARTET):
        return None
    return {"ip": ip, "typ": "Growatt-Wechselrichter (WLAN-Stick)", "erkannt": True, "art": "stick", "mac": str(s["Mac"]), "eingaenge": len(eingaenge(s)) or 1,
            "hostname": s.get("Hostname") if isinstance(s.get("Hostname"), str) else None, "link": FIRMWARE_LINK}
