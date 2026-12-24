"""Migration 4: Bestehende Anlagen bekommen die Register für den Ausfallschutz in ihre Freigabelisten (MIC 0x1808/0x1809, Hybrid und PRO 0x008F).

Nur diese Einträge; alles andere bleibt. Es wird nichts an ein Gerät gesendet: eingeschaltet wird der Schutz erst in der Oberfläche.
"""
import json
import os

from emm.kern import schreiblimit

NR = 4
NEU = {"mic": ("0x1808", "0x1809"), "hybrid": ("0x008F",), "pro": ("0x008F",)}


def _datei(daten_ordner, geraet, ausgabe):
    pfad = os.path.join(daten_ordner, "konfig", "schreiblimit_%s.json" % geraet)
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            d = json.load(f)
        schreiblimit.pruefe_datei(d, geraet)
        besitzer = os.stat(pfad)
    except (OSError, ValueError, schreiblimit.SchreibLimitFehler):
        return False                                            # keine Datei (wird später vollständig angelegt) oder von Hand verändert: nicht anfassen
    geaendert = []
    for soll in (r for r in schreiblimit.STANDARD[geraet]["register"] if r["adresse"] in NEU[geraet]):
        alt = next((r for r in d["register"] if int(r["adresse"], 0) == int(soll["adresse"], 0)), None)
        if alt is None:
            d["register"].append(dict(soll))
        elif soll["adresse"] == "0x008F" and alt.get("erlaubt") is False:      # war bisher gesperrt vorgesehen
            alt.clear()
            alt.update(soll)
        else:
            continue
        geaendert.append(soll["adresse"])
    if not geaendert:
        return False
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, pfad)
    if hasattr(os, "chown"):
        try:
            os.chown(pfad, besitzer.st_uid, besitzer.st_gid)
            os.chmod(pfad, besitzer.st_mode & 0o777)
        except OSError:
            pass
    ausgabe("  Freigabeliste %s: %s ergänzt" % (geraet, ", ".join(geaendert)))
    return True


def schritt(konfig_ordner, daten_ordner, ausgabe=print):
    return any([_datei(daten_ordner, g, ausgabe) for g in NEU])
