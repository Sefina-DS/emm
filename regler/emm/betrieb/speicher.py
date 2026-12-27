"""USB-Sticks (Daten-Stick, Sicherungs-Stick): Die Oberfläche schreibt nur eine Anforderung; ausgeführt wird sie vom Aktualisierungsdienst als root
(`werkzeuge/update/emm_speicher.py`), der alles noch einmal prüft."""
import json
import os
import re
import time

from emm.betrieb import aktualisierung

UUID = re.compile(r"^[0-9A-Fa-f-]{4,36}$")


class SpeicherFehler(Exception):
    pass


def _pfade(zustand_dir=None):
    z = zustand_dir or aktualisierung.ZUSTANDSDIR
    return z + "/gui/speicher.json", z + "/speicher.json"


ARTEN = ("einrichten", "entfernen", "einspielen")
ROLLEN = ("daten", "sicherung")


def anfordern(uuid, laufwerke, zustand_dir=None, jetzt=None, art="einrichten", rolle="daten"):
    if art not in ARTEN or rolle not in ROLLEN:
        raise SpeicherFehler("Unbekannte Anforderung")
    if art == "einrichten" and (not isinstance(uuid, str) or not UUID.match(uuid) or not any(l.get("uuid") == uuid and l.get("verwendbar") for l in laufwerke)):
        raise SpeicherFehler("Dieses Laufwerk kann nicht verwendet werden")
    anforderung = _pfade(zustand_dir)[0]
    if not os.path.isdir(os.path.dirname(anforderung)):
        raise SpeicherFehler("Der Dienst emm-update läuft nicht oder ist noch nicht eingerichtet")
    with open(anforderung + ".neu", "w", encoding="utf-8") as f:
        json.dump({"art": art, "rolle": rolle, "uuid": uuid, "zeit": jetzt or time.time()}, f)
    os.replace(anforderung + ".neu", anforderung)


def status(zustand_dir=None):
    try:
        with open(_pfade(zustand_dir)[1], encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None
