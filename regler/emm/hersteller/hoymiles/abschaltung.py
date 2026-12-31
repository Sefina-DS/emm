"""Wechselrichter, die keine vorübergehende Grenze können (`schreibweg.KANN_NICHT`), ganz abschalten, wenn die Einspeisegrenze sonst nicht zu halten ist.

Dafür wird die dauerhafte Grenze 0 % geschrieben und später wieder 100 %. Weil jeder dieser Befehle in den Speicher des Wechselrichters geht, gelten Bremsen:
  * aus erst, wenn minutenlang mehr eingespeist wird als erlaubt (die regelbaren Wechselrichter haben dann nichts mehr auszugleichen)
  * an erst bei deutlichem Bedarf und frühestens nach `MIN_AUS_S`; ohne Einspeisegrenze sofort
  * höchstens `ABSCHALTUNGEN_JE_TAG` am Tag, danach bleibt er bis zum nächsten Tag aus
  * ohne frischen Netzwert wird nichts geschaltet
Der Stand steht in `bericht/abschaltung_opendtu.json` und übersteht einen Neustart. Meldet die DTU 0 %, ohne dass EMM davon weiß, übernimmt EMM diesen Stand. Ein
gemeldetes 100 % widerlegt nichts (Firmware 2.0.4 meldet das nach 4 Minuten von selbst). An einem Gerät nicht erprobt."""
import datetime
import json
import os

from emm.kern import speicherorte
from emm.hersteller.hoymiles import schreibweg
from emm.kern import einspeisung, netzleistung

DAUERHAFT_PROZENT = 3           # limit_type: relativ, dauerhaft
DATEI = "abschaltung_opendtu.json"
UEBER_W = 50.0                  # so viel über der Grenze zählt
UEBER_S = 300.0
BEDARF_ANTEIL = 0.5             # an erst, wenn die halbe Nennleistung Platz hat
BEDARF_S = 300.0
MIN_AUS_S = 900.0
ABSCHALTUNGEN_JE_TAG = 3
NETZ_MAX_ALTER_S = 30.0
FIRMWARE_NEU_S = 3600.0
_firmware = {}                  # (Datenordner, Schlüssel) -> (Version oder None, gilt bis)


def netz_bezug(daten, t):
    """Netzbezug in W (negativ = Einspeisung) am gewählten Netzzähler, oder None ohne frischen Wert."""
    n = netzleistung.netz_bezug(daten, t, NETZ_MAX_ALTER_S)
    return None if n is None else n[0]


def stand(daten):
    try:
        with open(os.path.join(daten, "bericht", DATEI), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _speichere(daten, d):
    pfad = os.path.join(daten, "bericht", DATEI)
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f)
    speicherorte.ersetze(pfad + ".tmp", pfad)


def _kann_nicht(k, s, g, zugang, t):
    version, bis = _firmware.get((k.daten, s), (None, 0))
    if t >= bis:
        neu, bekannt = schreibweg.firmware_fehler(g["ip"], g["serial"], zugang)
        version = neu if bekannt else version                  # nachts nicht lesbar: beim letzten Wissen bleiben
        _firmware[(k.daten, s)] = (version, t + (FIRMWARE_NEU_S if bekannt else 600.0))
    return version


def _schalte(k, g, zugang, prozent, warum):
    fehler = schreibweg.setzen(g["ip"], g["serial"], prozent, zugang, k.schlaf, typ=DAUERHAFT_PROZENT)
    schreibweg._protokoll(k.daten, k.jetzt(), g["name"], prozent, fehler is None, warum)
    return fehler is None


def schritt(k, netz=netz_bezug):
    d, vorher = stand(k.daten), None
    vorher = json.dumps(d, sort_keys=True)
    t = k.jetzt()
    tag = datetime.date.fromtimestamp(t).isoformat()
    gemessen = []

    def messen():                     # nur lesen, wenn es etwas zu entscheiden gibt
        if not gemessen:
            gemessen.append(netz(k.daten, t))
        return gemessen[0]
    erlaubt = einspeisung.wirksam_w(k.daten, t)
    ohne_grenze = erlaubt >= einspeisung.KEINE_GRENZE_W
    for s, g in k.geraete.items():
        zugang = schreibweg._zugang(k.daten, g["ip"])
        e = d.get(s)
        if zugang is None or (e is None and (not g.get("regelbar") or not _kann_nicht(k, s, g, zugang, t))):
            continue
        if e is None:
            e = d[s] = {"aus": _meldet_null(g, zugang), "seit": t, "tag": tag, "anzahl": 0}
        if e.get("tag") != tag:
            e.update(tag=tag, anzahl=0)
        if not g.get("regelbar"):                                # Freigabe entzogen: wieder an und vergessen
            if not e["aus"] or _schalte(k, g, zugang, 100, "freigabe entzogen"):
                d.pop(s)
            continue
        nenn = float(g.get("nennleistung_w") or 0)
        bezug = messen()
        if e["aus"]:
            platz = ohne_grenze or (bezug is not None and nenn and bezug + erlaubt >= BEDARF_ANTEIL * nenn)
            e["bedarf_seit"] = (e.get("bedarf_seit") or t) if platz else None
            faellig = ohne_grenze or (platz and t - e["bedarf_seit"] >= BEDARF_S and t - e["seit"] >= MIN_AUS_S and e["anzahl"] < ABSCHALTUNGEN_JE_TAG)
            if faellig and t >= e.get("naechster", 0):
                if _schalte(k, g, zugang, 100, "wieder an"):
                    e.update(aus=False, seit=t, bedarf_seit=None)
                else:
                    e["naechster"] = t + 60
        else:
            zu_hoch = not ohne_grenze and bezug is not None and -bezug > erlaubt + UEBER_W
            e["zu_hoch_seit"] = (e.get("zu_hoch_seit") or t) if zu_hoch else None
            if zu_hoch and t - e["zu_hoch_seit"] >= UEBER_S and t >= e.get("naechster", 0):
                if _schalte(k, g, zugang, 0, "einspeisegrenze"):
                    e.update(aus=True, seit=t, anzahl=e["anzahl"] + 1, zu_hoch_seit=None)
                else:
                    e["naechster"] = t + 60
    if json.dumps(d, sort_keys=True) != vorher:
        _speichere(k.daten, d)


def _meldet_null(g, zugang):
    try:
        e = schreibweg._anfrage(g["ip"], "/api/limit/status", zugang).get(g["serial"]) or {}
        return isinstance(e.get("limit_relative"), (int, float)) and e["limit_relative"] <= 1
    except (schreibweg.OpenDtuFehler, AttributeError):
        return False


def text(daten, schluessel):
    """Ein Satz für die Oberfläche, leer, wenn es nichts zu sagen gibt."""
    e = stand(daten).get(schluessel)
    if not e or not e.get("aus"):
        return ""
    seit = datetime.datetime.fromtimestamp(e["seit"]).strftime("%H:%M")
    rest = " Heute nicht mehr an (%d Abschaltungen erreicht)." % ABSCHALTUNGEN_JE_TAG if e.get("anzahl", 0) >= ABSCHALTUNGEN_JE_TAG else ""
    return "Von EMM seit %s abgeschaltet (Einspeisegrenze, Firmware ohne vorübergehende Grenze).%s" % (seit, rest)
