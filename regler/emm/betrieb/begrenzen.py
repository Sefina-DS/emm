"""Auftrag „Leistung begrenzen“ der Oberfläche an den HTTP-Kommunikator, der das Gerät abfragt und schreiben darf. Schreibt selbst nichts an Geräte."""
import glob
import json
import os
import time
import tomllib

from emm.betrieb import kommunikator as komm
from emm.betrieb import lastschalter

WARTE_S = 45.0                                                 # Schreiben mit Zurücklesen und Wiederholungen dauert einige Sekunden


def lauf_fuer(schluessel, ordner=None, basis=None, jetzt=time.time):
    """Laufordner des Kommunikators mit Schreibfreigabe und frischem Status, der dieses Gerät führt, sonst None."""
    for pfad in sorted(glob.glob(os.path.join(ordner or lastschalter.KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
            lauf = d.get("lauf") or os.path.join(basis or lastschalter.LAUF_BASIS, os.path.splitext(os.path.basename(pfad))[0])
            with open(os.path.join(lauf, "status.json")) as f:
                st = json.load(f)
            if st.get("schreiben_erlaubt") is True and schluessel in (st.get("geraete") or {}) and jetzt() - float(st["ts"]) <= 60.0:
                return lauf
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def senden(schluessel, prozent, dauer_s, **kw):
    lauf = lauf_fuer(schluessel, **kw)
    if lauf is None:
        return {"ok": False, "fehler": "Der Dienst für dieses Gerät läuft nicht oder darf nicht schreiben. Bitte einen Augenblick warten."}
    auftrag = {"art": "einstellung", "geraet": schluessel, "parameter": {"grenze_prozent": prozent, "dauer_s": dauer_s}, "von": "oberflaeche", "frist_s": WARTE_S}
    try:
        return komm.auftrag_senden(lauf, "grenze-%d" % (int(time.time() * 1000) % 10**10), auftrag, warte_s=WARTE_S)
    except TimeoutError:
        return {"ok": False, "fehler": "Keine Antwort vom Dienst"}
