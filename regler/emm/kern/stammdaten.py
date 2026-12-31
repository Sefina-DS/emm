"""Angaben zur Anlage, einmal unter Einstellungen > System eingetragen: `konfig/stammdaten.json`.
Daraus kommen der Kopf des Nachweis-PDF und der vorgeschlagene Name für Sicherung und Fernzugang."""
import json
import os
import re

from emm.kern import speicherorte
from emm.kern.fernzugang import NAME

FELDER = ("anlage", "name", "strasse", "ort", "zaehlernummer", "marktlokation")


def _pfad(daten):
    return os.path.join(daten, "konfig", "stammdaten.json")


def lesen(daten):
    """Immer alle Felder; fehlt die Datei oder ist sie kaputt, sind sie leer."""
    try:
        with open(_pfad(daten), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        d = d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        d = {}
    return {k: d[k] if isinstance(d.get(k), str) else "" for k in FELDER}


def speichern(daten, neu):
    if not isinstance(neu, dict):
        raise ValueError("Angaben erwartet")
    d = {}
    for k in FELDER:
        v = str(neu.get(k) or "").strip()
        if len(v) > 80 or any(ord(c) < 32 for c in v):
            raise ValueError("Eine Zeile mit höchstens 80 Zeichen je Feld")
        d[k] = v
    if d["anlage"] and not NAME.match(d["anlage"]):
        raise ValueError("Der Name der Anlage darf nur Buchstaben, Ziffern, Leerzeichen, Punkt, Binde- und Unterstrich enthalten (höchstens 40 Zeichen)")
    os.makedirs(os.path.dirname(_pfad(daten)), exist_ok=True)
    with open(_pfad(daten) + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    speicherorte.ersetze(_pfad(daten) + ".tmp", _pfad(daten))
    return d


def eebus_kennung(daten):
    """Seriennummer und SHIP-ID dieser Installation, wie im QR-Code; None, solange der EEBUS-Empfang nie an war.
    Die Datei schreibt der EEBUS-Dienst einmal, eintragen oder ändern lässt sie sich nicht."""
    try:
        with open(os.path.join(daten, "konfig", "eebus", "kennung"), "r", encoding="ascii") as f:
            s = f.read().strip()
    except (OSError, ValueError):
        return None
    return {"seriennummer": s, "ship_id": "EMM-emm-eebus-" + s} if re.fullmatch("[0-9a-f]{16}", s) else None


def ordnername(name):
    """Der Name, als Ordnername brauchbar; "" wenn nichts übrig bleibt."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name or "")[:40].strip("-_.")
