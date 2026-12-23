"""Probe-Begrenzung: EMM tut für ein paar Minuten so, als käme eine Vorgabe des Netzbetreibers, damit man Verkabelung und Schalten prüfen kann.
Sie läuft von selbst ab und kann nur strenger machen: Eine echte Vorgabe gilt daneben weiter (die kleinere Grenze zählt)."""
import json
import math
import os
import time

DATEI = "netzprobe.json"
MAX_MIN = 15
MAX_W = 100000.0


def _pfad(daten):
    return os.path.join(daten, "konfig", DATEI)


def stand(daten, t=None):
    """{"grenze_w", "bis"} solange die Probe läuft, sonst None. Eine unlesbare oder unsinnige Datei zählt als keine Probe."""
    t = time.time() if t is None else t
    try:
        with open(_pfad(daten), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        w, bis = float(d["grenze_w"]), float(d["bis"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not (math.isfinite(w) and 0 <= w <= MAX_W and t < bis <= t + MAX_MIN * 60 + 5):
        return None
    return {"grenze_w": w, "bis": bis}


def starten(daten, grenze_w, minuten, t=None):
    t = time.time() if t is None else t
    for wert in (grenze_w, minuten):
        if isinstance(wert, bool) or not isinstance(wert, (int, float)) or not math.isfinite(wert):
            raise ValueError("Grenze und Dauer als Zahl angeben")
    if not 0 <= grenze_w <= MAX_W:
        raise ValueError("Grenze: 0 bis %d Watt" % MAX_W)
    if not 1 <= minuten <= MAX_MIN:
        raise ValueError("Dauer: 1 bis %d Minuten" % MAX_MIN)
    os.makedirs(os.path.dirname(_pfad(daten)), exist_ok=True)
    with open(_pfad(daten) + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"grenze_w": float(grenze_w), "bis": t + minuten * 60}, f)
    os.replace(_pfad(daten) + ".tmp", _pfad(daten))


def beenden(daten):
    try:
        os.remove(_pfad(daten))
    except FileNotFoundError:
        pass
