"""Shelly-Geräteprofile (Gen2 bis Gen4, RPC über HTTP): erkennen, was ein Shelly kann, und seine Messwerte einheitlich benennen (Geräte-Schicht).

Profile liegen neben den Modbus-Profilen (`shelly-*.toml`, `protokoll = "shelly-rpc-http"`). Erkannt wird an den Komponenten in `Shelly.GetStatus`
(Schlüssel wie "switch:0", "pm1:0", "em:0"), nicht am Modellnamen: ein Schlüssel passt, wenn sein Präfix der `komponente` des Profils entspricht und das
`pflichtfeld` vorhanden ist. Das Modell steht im Profil nur zur Anzeige (`geprueft` = am Gerät bestätigt).
Dieses Modul sendet nichts; die Antworten bringt der Aufrufer (nur GET-Abfragen).
"""
import glob
import os
import tomllib

from emm.kern import profilsuche

PROTOKOLL = "shelly-rpc-http"


def _ordner():
    return [o for o in profilsuche.SUCHE if o and os.path.isdir(o) and glob.glob(os.path.join(o, "shelly-*.toml"))]


def pruefe(p):
    pr = p.get("profil") or {}
    if pr.get("protokoll") != PROTOKOLL or not pr.get("name"):
        raise ValueError("kein Shelly-Profil")
    e = p.get("erkennung") or {}
    if not (isinstance(e.get("komponente"), str) and e["komponente"] and isinstance(e.get("pflichtfeld"), str) and e["pflichtfeld"]):
        raise ValueError("erkennung braucht komponente und pflichtfeld")
    komps = p.get("komponente")
    if not isinstance(komps, list) or not komps:
        raise ValueError("keine Komponente")
    for k in komps:
        if not (isinstance(k.get("abfrage"), str) and k["abfrage"].endswith(".GetStatus")):
            raise ValueError("abfrage muss eine GetStatus-Abfrage sein (nur lesen)")
        if not k.get("feld"):
            raise ValueError("Komponente ohne Felder")
        for f in k["feld"]:
            if not (f.get("messpunkt") and f.get("pfad")):
                raise ValueError("Feld braucht messpunkt und pfad")


def lade_profile(ordner=None):
    """{Name: Profil} aller Shelly-Profile (ohne Angabe: der erste Profilordner, der welche enthält)."""
    if ordner is None:
        for o in _ordner():
            erg = lade_profile(o)
            if erg:
                return erg
        return {}
    erg = {}
    for pfad in sorted(glob.glob(os.path.join(ordner, "shelly-*.toml"))):
        with open(pfad, "rb") as f:
            p = tomllib.load(f)
        pruefe(p)
        erg[p["profil"]["name"]] = p
    return erg


def _pfad(daten, pfad):
    for teil in pfad.split("."):
        if not isinstance(daten, dict) or teil not in daten:
            return None
        daten = daten[teil]
    return daten


def komponenten(profile, status):
    """Was der Shelly laut `Shelly.GetStatus` kann: [{"profil", "komponente" ("switch:0"), "id", "typ"}], nach Komponente sortiert."""
    erg = []
    if not isinstance(status, dict):
        return erg
    for schluessel in sorted(status):
        wert = status[schluessel]
        typ, _, nr = schluessel.partition(":")
        if not nr.isdigit() or not isinstance(wert, dict):
            continue
        for name, p in profile.items():
            e = p["erkennung"]
            if typ == e["komponente"] and e["pflichtfeld"] in wert:
                erg.append({"profil": name, "komponente": schluessel, "id": int(nr), "typ": typ})
                break
    return erg


def messwerte(profil, status_komponente):
    """Die Messpunkte des Profils aus dem Status einer Komponente: {messpunkt: Wert}; fehlende Felder fehlen."""
    out = {}
    k = profil["komponente"][0]
    for f in k["feld"]:
        w = _pfad(status_komponente, f["pfad"])
        if w is not None:
            out[f["messpunkt"]] = w * f.get("faktor", 1.0) if isinstance(w, (int, float)) and not isinstance(w, bool) and "faktor" in f else w
    return out


def modell_info(profil, modell_id):
    """{"name", "geprueft"} des Modells im Profil oder None, wenn es dort nicht steht."""
    for m in profil.get("modell", []):
        if m.get("id") == modell_id:
            return {"name": m.get("name"), "geprueft": bool(m.get("geprueft"))}
    return None
