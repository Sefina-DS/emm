"""Vom Gerät gelesene Akkuwerte (`bericht/akku_gelesen.json`): der zuletzt gelesene Stand je Akku, damit er auch nach Mitternacht oder bei kurzem Ausfall gilt.
Liefert die wirksame Akkugröße und den Hinweis, wenn Ladestand und entnommene Amperestunden nicht zusammenpassen. Geschrieben wird nur vom lesenden Dienst."""
import json
import os
import time

from emm.kern import geraeteregister

ABWEICHUNG_PROZENT = 15.0
HINWEIS_MAX_ALTER_S = 900.0
FELDER = ("installiert_kwh", "installiert_ah", "entnommen_ah", "soc_bms", "zellen", "zelle_min_v", "zelle_max_v", "zelle_min", "zelle_max", "temp_min_c", "temp_max_c",
          "sperrt_laden", "sperrt_entladen")


def _pfad(daten):
    return os.path.join(daten, "bericht", "akku_gelesen.json")


def lesen(daten):
    try:
        with open(_pfad(daten), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def merke(daten, akkus, jetzt):
    """`akkus` = Einträge der Akkuzeile; übernommen werden nur Akkus, die eine installierte Kapazität liefern."""
    neu = {a["name"]: dict({k: a.get(k) for k in FELDER}, soc=a.get("soc"), t=round(jetzt)) for a in akkus if a.get("installiert_ah")}
    if not neu:
        return
    d = dict(lesen(daten), **neu)
    os.makedirs(os.path.dirname(_pfad(daten)), exist_ok=True)
    tmp = _pfad(daten) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, _pfad(daten))


def kapazitaet_kwh(daten):
    """Summe der gelesenen Kapazität, wenn sie für **jeden** aktiven Akku des Registers vorliegt; sonst `None` (dann gilt die eingetragene)."""
    try:
        paket = geraeteregister.akku_paket(daten)
    except Exception:
        return None
    aktiv = [a for a in paket["akkus"] if a["zustand"] == geraeteregister.AKTIV]
    if not aktiv or any(a["kapazitaet_quelle"] != "geraet" for a in aktiv):
        return None
    return paket["kapazitaet_kwh"] or None


def _frisch(daten, t):
    for name, a in sorted(lesen(daten).items()):
        if isinstance(a, dict) and isinstance(a.get("t"), (int, float)) and t - a["t"] <= HINWEIS_MAX_ALTER_S:
            yield name, a


def _rest_prozent(a):
    try:
        return 100.0 * (a["installiert_ah"] - abs(a["entnommen_ah"])) / a["installiert_ah"]
    except (KeyError, TypeError, ZeroDivisionError):
        return None


def hinweise(daten, t=None):
    """Nur was der Betreiber wissen muss, als kurze Sätze; die Zahlen stehen in `details`."""
    erg = []
    for name, a in _frisch(daten, time.time() if t is None else t):
        rest, soc = _rest_prozent(a), a.get("soc")
        if rest is not None and isinstance(soc, (int, float)) and abs(soc - rest) > ABWEICHUNG_PROZENT:
            erg.append("Akku %s: Ladestand unsicher. Einmal ganz vollladen." % name)
        if a.get("sperrt_laden"):
            erg.append("Akku %s: Das BMS sperrt gerade das Laden." % name)
        if a.get("sperrt_entladen"):
            erg.append("Akku %s: Das BMS sperrt gerade das Entladen." % name)
    return erg


def details(daten, t=None):
    """Alles Gelesene je Akku für die zugeklappte Ansicht: `[{"name", ...FELDER, "soc", "soc_nach_ah"}]`."""
    erg = []
    for name, a in _frisch(daten, time.time() if t is None else t):
        rest = _rest_prozent(a)
        erg.append(dict({k: a.get(k) for k in FELDER + ("soc",)}, name=name, soc_nach_ah=None if rest is None else round(rest)))
    return erg
