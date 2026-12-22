"""Erzeuger abschalten, wenn die Regelung nicht mehr kompensieren kann (Haken je Shelly-Erzeuger in der Anlage: `abschalten`).

Bedingung: Die Einspeisung am Netzpunkt liegt dauerhaft (HALTE_S) über Anlagengrenze minus Puffer. Dann soll die Steckdose des Erzeugers ausgehen
und aus bleiben („fertig“): Es gibt kein automatisches Wiedereinschalten. Dieses Modul entscheidet nur; es schaltet nichts. Die Lastautomatik
läuft im Schattenbetrieb und protokolliert die Entscheidung; geschaltet wird erst im Echtbetrieb und nur mit Go des Eigentümers.
"""
HALTE_S = 60.0
PUFFER_W = 1000.0


def neuer_zustand():
    return {"seit": None, "abgeschaltet": []}


def schalt_url(eintrag):
    """Schaltbefehl (Pfad) des Erzeugers oder None, wenn das Gerät nichts schalten kann (reines Messgerät `pm1`)."""
    ab = eintrag.get("abfrage") or ""
    if "Switch.GetStatus" not in ab:
        return None
    return ab.replace("Switch.GetStatus", "Switch.Set") + "&on=false"


def entscheide(z, t, netz_w, grenze_w, erzeuger):
    """(Zustand, [Namen, die abzuschalten sind]). `erzeuger` = Anlagen-Einträge mit art "shelly"."""
    if netz_w is None or netz_w <= grenze_w - PUFFER_W:
        z["seit"] = None
        return z, []
    if z["seit"] is None:
        z["seit"] = t
    if t - z["seit"] < HALTE_S:
        return z, []
    namen = [e["name"] for e in erzeuger if e.get("abschalten") and schalt_url(e) and e["name"] not in z["abgeschaltet"]]
    z["abgeschaltet"].extend(namen)
    return z, namen
