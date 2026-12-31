"""Treiber `anker` des HTTP-Kommunikators: PV-Leistung (Speicher als Erzeuger) und Akkuwerte (Speicher mit aktivem Akku) aus der Anker-Cloud. Nur Lesen.

Zeile in `poll/anker_<Tag>.jsonl` im Format der Erzeuger-Einträge (`w` = PV-Leistung), dazu `soc` (Ladestand in %) und `akku_w` (+ lädt, − entlädt). Die Akkus stehen zusätzlich in
`poll/akku_<Tag>.jsonl` im Format der Akkus hinter einem Gateway (`akkus`, `w` + lädt); daraus zeigt die Übersicht Ladestand und Akkuleistung."""
import datetime
import json
import os
import time

from emm.kern import cloudkonto, geraeteregister

DEV = "anker"


def geraete(quellen):
    pfad = quellen.get("anlage") or ""
    try:
        with open(pfad, encoding="utf-8") as f:
            a = json.load(f)
    except (OSError, ValueError):
        return []
    daten = os.path.dirname(os.path.dirname(os.path.abspath(pfad)))
    erg = [{"schluessel": w["schluessel"], "art": "erzeuger", "name": w.get("name"), "ip": None, "sn": str(w["seriennr"]), "daten": daten}
           for w in a.get("wechselrichter", []) if isinstance(w, dict) and w.get("art") == "anker-cloud" and w.get("seriennr")]
    namen = geraeteregister.cloud_namen(daten)
    for k, x in geraeteregister.lade(daten)["geraete"].items():
        if k.startswith(cloudkonto.ZUGANG + ":") and (x.get("akku") or {}).get("zustand") == "aktiv":
            erg.append({"schluessel": k + "#akku", "art": "akku", "name": geraeteregister.anzeigename(namen, k, x), "ip": None, "sn": k.rsplit(":", 1)[1], "daten": daten})
    return erg


def lese_eintrag(g, timeout, jetzt=time.time):
    """(Eintrag, Fehlerart oder None)."""
    akku = g.get("art") == "akku"
    e = {"schluessel": g["schluessel"], "name": g["name"], "w": None, "v": None, "wh": None, "rueck_wh": None, "heute_wh": None, "temp_c": None,
         "erreichbar": None, "eingaenge": [], "soc": None, "akku_w": None}
    stand = cloudkonto.werte(g["daten"], jetzt=jetzt, timeout=timeout)
    x = (stand.get("geraete") or {}).get(g["sn"])
    if not stand.get("ts") or jetzt() - stand["ts"] > cloudkonto.ZU_ALT_S:
        fehler = stand.get("fehler") or "keine aktuellen Werte aus der Cloud"
    elif x is None:
        fehler = "Gerät nicht in der Antwort der Cloud"
    else:
        if akku:
            return {"name": g["name"], "w": x.get("akku_w"), "soc": x.get("soc"), "v": None, "a": None, "temp_c": None}, None
        e.update(w=x.get("pv_w"), soc=x.get("soc"), akku_w=x.get("akku_w"), erreichbar=True, eingaenge=[{"w": w} for w in x.get("eingaenge_w") or []])
        return e, None
    if akku:
        e = {"name": g["name"], "w": None, "soc": None, "v": None, "a": None, "temp_c": None}
    e["fehler"] = fehler
    return e, "Cloud"


def akku_zeile(akkus, jetzt):
    return {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": "akku", "akkus": akkus}


def zeile(lasten, erzeuger, jetzt):
    return {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": DEV, "erzeuger": erzeuger}
