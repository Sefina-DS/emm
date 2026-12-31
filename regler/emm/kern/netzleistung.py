"""Der Netzwert, den EMM fremden Reglern vorgibt (heute: eine DTU, die selbst auf 0 W Netzbezug regelt). Nur aus den Abfragedateien, also unabhängig davon,
welcher Zähler und welcher Weg ihn liefert."""
import datetime
import json
import os
import time

from emm.kern import einspeisung, wiedergabe

PORT_BASIS = 18800                   # je DTU ein eigener Port: 18801, 18802 ... Kein üblicher Dienst, und unter dem Bereich, aus dem Linux ausgehende Ports nimmt
NETZ_MAX_ALTER_S = 10.0
OHNE_GRENZE_W = 10000.0              # keine Einspeisegrenze: so viel „Bezug“ melden, dass der fremde Regler seine Wechselrichter ganz aufmacht


def fuehrung(daten):
    """Die von EMM geführten DTUs: {IP: {"nummer", "url", "serials", "t"}} aus `konfig/dtu_fuehrung.json`."""
    try:
        with open(os.path.join(daten, "konfig", "dtu_fuehrung.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def weg(daten, ip):
    """Wie die Geräte hinter einem Gateway geregelt werden: "gateway" (das Gateway regelt selbst nach dem Wert von EMM) oder "einzeln" (der Regler von EMM sendet an jedes
    Gerät). Solange EMM das Gateway führt, gilt immer "gateway": So senden nie beide an dasselbe Gerät."""
    if ip in fuehrung(daten):
        return "gateway"
    try:
        with open(os.path.join(daten, "konfig", "regelweg.json"), encoding="utf-8") as f:
            return "gateway" if json.load(f).get(ip) == "gateway" else "einzeln"
    except (OSError, ValueError, AttributeError):
        return "einzeln"


def weg_setzen(daten, ip, neu):
    if neu not in ("gateway", "einzeln"):
        raise ValueError("Der Regelweg ist \"gateway\" oder \"einzeln\"")
    pfad = os.path.join(daten, "konfig", "regelweg.json")
    try:
        with open(pfad, encoding="utf-8") as f:
            d = json.load(f)
        d = d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        d = {}
    d[ip] = neu
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(pfad + ".tmp", pfad)


def nummer_fuer(daten, ip):
    """Die feste Nummer dieser DTU; eine neue bekommt die nächste nach der höchsten je vergebenen."""
    d = fuehrung(daten)
    return d.get(ip, {}).get("nummer") or 1 + max((e.get("nummer") or 0 for e in d.values()), default=0)


def adresse(nummer):
    """(Port, Pfad) der DTU mit dieser Nummer."""
    return PORT_BASIS + nummer, "/kommunikator/dtu-%02d" % nummer


def netz_bezug(daten, t, max_alter_s):
    """(Netzbezug in W, negativ = Einspeisung; Alter in s) am gewählten Netzzähler, oder None ohne frischen Wert."""
    v = wiedergabe.lade_tag(daten, datetime.date.fromtimestamp(t).isoformat(), ab=t - 120, tail=200_000)
    if wiedergabe.netzquelle(daten) == "extern":
        zeit, netz = v.zaehler[-1] if v.zaehler else (None, None)
    else:
        zeit, netz = next(((zeit, m.netz_w) for zeit, m in reversed(v.hybrid) if m.erreichbar), (None, None))
    if netz is None or t - zeit > max_alter_s:
        return None
    return -float(netz), max(0.0, t - zeit)                    # EMM zählt Einspeisung positiv


def wert(daten, t=None):
    """`power_w` = Netzbezug (positiv) plus erlaubte Einspeisung (fester Wert oder Steuerbox, es gilt der strengere). Zielt der fremde Regler auf 0, stellt sich am
    Netz genau die erlaubte Einspeisung ein; ohne Grenze meldet EMM viel „Bezug“, damit er nicht drosselt. `netz_w` ist der gemessene Bezug.
    None, wenn kein frischer Wert da ist: lieber keiner als ein alter."""
    t = time.time() if t is None else t
    n = netz_bezug(daten, t, NETZ_MAX_ALTER_S)
    if n is None:
        return None
    bezug, alter = n
    erlaubt = einspeisung.fuer_fremdregler_w(daten, t)
    frei = erlaubt >= einspeisung.KEINE_GRENZE_W
    return {"power_w": round(OHNE_GRENZE_W if frei else bezug + erlaubt, 1), "netz_w": round(bezug, 1), "erlaubt_w": None if frei else erlaubt, "alter_s": round(alter, 1)}
