"""Vom Gerät gelesene Akkuwerte (`bericht/akku_gelesen.json`): der zuletzt gelesene Stand je Akku, damit er auch nach Mitternacht oder bei kurzem Ausfall gilt.
Liefert die wirksame Akkugröße und die Hinweise, wenn das BMS das Laden oder Entladen sperrt. Der Ladestand des Geräts gilt. Geschrieben wird nur vom lesenden Dienst."""
import json
import os
import time

from emm.kern import geraeteregister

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


def geraete_vorgaben(daten, art):
    """{"ladestrom_a", "kapazitaet_kwh"}, wie das Gerät selbst sie meldet; was nicht aufgezeichnet ist oder 0 ist, fehlt."""
    from emm.kern import geraetedaten, netzzaehler
    profil, erg = netzzaehler._profil(art), {}
    if profil is None:
        return erg
    mod, p = profil
    for ziel, fc, start, name, faktor in (("ladestrom_a", 3, 0x0090, "akku_ladestrom_einst_a", 1.0),
                                          ("kapazitaet_kwh", 4, 0x0026, "akku_kapazitaet_wh", 0.001)):
        b = mod.finde_block(p, fc, start)
        zeilen = geraetedaten.letzte_zeilen(daten, art, fc, start, b["anzahl"]) if b else []
        wert = (mod.dekodiere(p, fc, start, zeilen[0]["regs"], nur=(name,)) or {}).get(name) if zeilen else None
        if wert:
            erg[ziel] = round(wert * faktor, 2)
    return erg


ERKENNEN_FENSTER_S, ERKENNEN_FRISCH_S = 180.0, 600.0
_erkannt = {}


def akku_erkannt(daten, art):
    """Meldet das Gerät einen Akku? True, sobald eine der jüngsten Messungen einen zeigt; False erst, wenn über mindestens 90 s keine einen zeigt;
    None ohne ausreichende Daten (Gerät nicht lesbar, Bauart ohne Erkennung). Das Ergebnis gilt 30 s."""
    from emm.kern import geraetedaten, treiberregister
    t = treiberregister.treiber_fuer(art)
    block = getattr(t, "akku_block", None)
    if block is None:
        return None
    jetzt = time.time()
    alt = _erkannt.get((daten, art))
    if alt and jetzt - alt[0] < 30:
        return alt[1]
    zeilen = geraetedaten.letzte_zeilen(daten, art, block[0], block[1], block[2], n=60)
    erg = None
    if zeilen and jetzt - zeilen[0].get("ts", 0) <= ERKENNEN_FRISCH_S:
        fenster = [z for z in zeilen if zeilen[0]["ts"] - z.get("ts", 0) <= ERKENNEN_FENSTER_S]
        if any(t.akku_da(z["regs"]) for z in fenster):
            erg = True
        elif len(fenster) >= 5 and fenster[0]["ts"] - fenster[-1]["ts"] >= 90:
            erg = False
    _erkannt[(daten, art)] = (jetzt, erg)
    return erg


def wechselrichter_werte(daten, max_alter=120.0):
    """[{"name", "soc", "w", "online"}] der eingebundenen Akkus, die an einem Wechselrichter hängen, aus dessen letzter Messung (laden positiv)."""
    from emm.kern import anlage, geraetedaten, geraeteregister, treiberregister
    arten = {w.get("schluessel"): w.get("art") for w in anlage.lade(daten).get("wechselrichter") or []}
    erg = []
    for a in geraeteregister.akku_paket(daten)["akkus"]:
        art = arten.get(a["schluessel"])
        t = treiberregister.treiber_fuer(art) if art and a["zustand"] == geraeteregister.AKTIV else None
        if getattr(t, "akku_block", None) is None:
            continue
        zeilen = geraetedaten.letzte_zeilen(daten, art, *t.akku_block)
        frisch = bool(zeilen) and time.time() - zeilen[0].get("ts", 0) <= max_alter and t.akku_da(zeilen[0]["regs"])
        soc, w = t.akku_werte(zeilen[0]["regs"]) if frisch else (None, None)
        erg.append({"name": a["name"], "soc": soc, "w": w, "online": frisch})
    return erg
