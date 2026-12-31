"""Netzgrenze: Vorgaben des Netzbetreibers (§14a EnWG) lesen und auf die steuerbaren Geräte verteilen. SIE SCHALTET NICHTS.

Die Grenze gilt nur für den Bezug der steuerbaren Verbrauchseinrichtungen AUS DEM NETZ. Eigener Strom (PV, Akku-Entladung), den der übrige
Haushalt nicht braucht, kommt hinzu. Was im Haus damit passiert, bleibt Sache der Lastverteilung.

Aufbau:
- Quellen: je ein eigener Dienst, der eine Statusdatei schreibt (`bericht/…`). Ob eine Quelle aktiv ist, steht in `konfig/<quelle>.json`.
  Dieses Modul kennt weder ihr Protokoll noch einen Hersteller.
- Gerätebeschreibung `konfig/netzgeraete.json`: was jedes Gerät ist und wie es sich stellen lässt.
- Zuteilung: die strengste Grenze, verteilt nach Priorität (kleine Zahl = wichtiger).

Ohne eingerichtete Quelle und ohne Gerätebeschreibung tut das Modul nichts.
"""
import datetime
import json
import math
import os
import time

from emm.kern import netzprobe, speicherorte

QUELLEN = {"eebus": "eebus_lpc.json"}                # Name (= konfig/<name>.json) -> Statusdatei in bericht/
ERSATZ_W = 4200.0
MAX_ALTER_S = 30.0
GERAETE_DATEI = "netzgeraete.json"
LOG_PRAEFIX = "netzgrenze_"
KATEGORIEN = ("wallbox", "waermepumpe", "kuehlung", "speicher", "sonstiges")
STELLWEGE = ("ein_aus", "stufen", "leistung", "keiner")


def _zahl(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0


def _json_lesen(pfad):
    with open(pfad, "r", encoding="utf-8-sig") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError("kein Objekt")
    return d


# --- Quellen ------------------------------------------------------------------------------------------------------------

def _quelle_lesen(daten, name, datei, t):
    """None, wenn die Quelle nicht aktiviert ist, sonst {"quelle", "grenze_w" (None = unbegrenzt), "grund"}.
    Eine aktivierte Quelle ohne brauchbare Daten liefert den Ersatzwert, nie „unbegrenzt“."""
    pfad = os.path.join(daten, "konfig", name + ".json")
    if not os.path.exists(pfad):
        return None
    try:
        k = _json_lesen(pfad)
        if not isinstance(k.get("an"), bool):
            raise ValueError
    except (OSError, ValueError):
        return {"quelle": name, "grenze_w": ersatz_w(daten), "grund": "Einstellung ungültig"}
    if not k["an"]:
        return None
    ersatz = k["failsafe_w"] if _zahl(k.get("failsafe_w")) else ersatz_w(daten)
    try:
        s = _json_lesen(speicherorte.status_lesepfad(daten, datei))
        stand, grenze, failsafe, bis = s["stand"], s["grenze_w"], s["failsafe_w"], s["gueltig_bis"]
        if not (_zahl(stand) and _zahl(failsafe) and (grenze is None or _zahl(grenze)) and (bis is None or _zahl(bis))):
            raise ValueError
    except (OSError, ValueError, KeyError):
        return {"quelle": name, "grenze_w": ersatz, "grund": "Statusdatei fehlt oder ist ungültig"}
    if not -5.0 <= t - stand <= MAX_ALTER_S:
        return {"quelle": name, "grenze_w": failsafe if grenze is None else min(grenze, failsafe), "grund": "Statusdatei veraltet"}
    if bis is not None and t >= bis:
        return {"quelle": name, "grenze_w": None, "grund": "Grenze abgelaufen"}
    return {"quelle": name, "grenze_w": grenze, "grund": str(s.get("zustand", ""))}


def grenze_lesen(daten, t=None):
    """(strengste Grenze in W oder None, Liste der aktiven Quellen)."""
    t = time.time() if t is None else t
    quellen = [q for q in (_quelle_lesen(daten, n, d, t) for n, d in sorted(QUELLEN.items())) if q]
    probe = netzprobe.stand(daten, t)
    if probe:
        quellen.append({"quelle": "probe", "grenze_w": probe["grenze_w"], "grund": "Probe"})
    werte = [q["grenze_w"] for q in quellen if q["grenze_w"] is not None]
    return (min(werte) if werte else None), quellen


# --- Mindestleistung ---------------------------------------------------------------------------------------------------
# BK6-22-300 Anlage 1, Ziffern 2.4 und 4.5.2 (Steuerung mittels Energiemanagement).

GZF = {2: 0.8, 3: 0.75, 4: 0.7, 5: 0.65, 6: 0.6, 7: 0.55, 8: 0.5}      # ab 9: 0,45
SCHWELLE_W = 4200.0
GROSS_W = 11000.0
SKALIERUNG = 0.4
GEBUENDELT = ("waermepumpe", "kuehlung")                               # je Art zählt die Summe als eine Einrichtung
EINZELN = ("wallbox", "speicher")


def mindestleistung(geraete):
    """{"w": Mindestbezug aus dem Netz oder None ohne betroffene Einrichtung, "einheiten": [{art, anschluss_w, anzahl}], "nicht_gezaehlt": [Namen]}."""
    einheiten, summen, rest = [], {}, []
    steuve = [g for g in geraete if g["steuve"]]
    for art in GEBUENDELT:
        teil = [g for g in steuve if g["kategorie"] == art]
        summe = sum(g["anschluss_w"] for g in teil)
        if summe > SCHWELLE_W:
            einheiten.append({"art": art, "anschluss_w": summe, "anzahl": len(teil)})
            summen[art] = summe
        else:
            rest += [g["name"] for g in teil]
    for g in steuve:
        if g["kategorie"] in EINZELN and g["anschluss_w"] > SCHWELLE_W:
            einheiten.append({"art": g["kategorie"], "anschluss_w": g["anschluss_w"], "anzahl": 1})
        elif g["kategorie"] not in GEBUENDELT:
            rest.append(g["name"])
    n = len(einheiten)
    if not n:
        return {"w": None, "einheiten": [], "nicht_gezaehlt": rest}
    sockel = SCHWELLE_W
    if any(x > GROSS_W for x in summen.values()):
        sockel = max(SKALIERUNG * x for x in summen.values())
    w = sockel + (n - 1) * GZF.get(n, 0.45) * SCHWELLE_W if n > 1 else sockel
    return {"w": round(w), "einheiten": einheiten, "nicht_gezaehlt": rest}


def ersatz_w(daten):
    """Wert, der ohne Vorgabe der Steuerbox gilt: die Mindestleistung laut Geräteliste, ohne Liste 4,2 kW."""
    geraete, fehler = geraete_lesen(daten)
    w = None if fehler else mindestleistung(geraete)["w"]
    return ERSATZ_W if w is None else w


# --- Gerätebeschreibung -------------------------------------------------------------------------------------------------

def geraet_pruefen(g):
    """Gültige Beschreibung als neues Wörterbuch oder ValueError mit Begründung."""
    if not isinstance(g, dict):
        raise ValueError("Gerät ist kein Objekt")
    name = g.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Gerät ohne Namen")

    def fehler(text):
        raise ValueError("%s: %s" % (name, text))

    if g.get("kategorie") not in KATEGORIEN:
        fehler("kategorie muss eine von %s sein" % ", ".join(KATEGORIEN))
    if g.get("stellweg") not in STELLWEGE:
        fehler("stellweg muss einer von %s sein" % ", ".join(STELLWEGE))
    if not isinstance(g.get("steuve"), bool):
        fehler("steuve muss wahr oder falsch sein")
    if not _zahl(g.get("anschluss_w")) or g["anschluss_w"] <= 0:
        fehler("anschluss_w fehlt")
    erg = {"name": name.strip(), "kategorie": g["kategorie"], "stellweg": g["stellweg"], "steuve": g["steuve"],
           "anschluss_w": float(g["anschluss_w"]), "prioritaet": g["prioritaet"] if _zahl(g.get("prioritaet")) else 1000,
           "last": g["last"] if isinstance(g.get("last"), str) else None}
    if g["stellweg"] == "leistung":
        lo, hi = g.get("min_w", 0), g.get("max_w", g["anschluss_w"])
        if not (_zahl(lo) and _zahl(hi) and lo <= hi):
            fehler("min_w und max_w ungültig")
        erg.update(min_w=float(lo), max_w=float(hi))
    if g["stellweg"] == "stufen":
        st = g.get("stufen_w")
        if not isinstance(st, list) or not st or not all(_zahl(x) and x > 0 for x in st):
            fehler("stufen_w muss eine Liste von Leistungen sein")
        erg["stufen_w"] = sorted(float(x) for x in st)
    return erg


def geraete_lesen(daten):
    """(gültige Geräte, Fehlertexte). Ein fehlerhaftes Gerät wird gemeldet, nicht stillschweigend übergangen."""
    pfad = os.path.join(daten, "konfig", GERAETE_DATEI)
    if not os.path.exists(pfad):
        return [], []
    try:
        liste = _json_lesen(pfad)["geraete"]
        if not isinstance(liste, list):
            raise ValueError
    except (OSError, ValueError, KeyError):
        return [], ["%s ist nicht lesbar" % GERAETE_DATEI]
    geraete, fehler = [], []
    for g in liste:
        try:
            geraete.append(geraet_pruefen(g))
        except ValueError as ex:
            fehler.append(str(ex))
    return geraete, fehler


def _rohliste(daten):
    pfad = os.path.join(daten, "konfig", GERAETE_DATEI)
    if not os.path.exists(pfad):
        return []
    try:
        liste = _json_lesen(pfad)["geraete"]
        if not isinstance(liste, list):
            raise ValueError
    except (OSError, ValueError, KeyError):
        raise ValueError("%s ist nicht lesbar und wird nicht überschrieben" % GERAETE_DATEI)
    return liste


def _rohliste_schreiben(daten, liste):
    pfad = os.path.join(daten, "konfig", GERAETE_DATEI)
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"geraete": liste}, f, ensure_ascii=False, indent=1)
    os.replace(pfad + ".tmp", pfad)


def _name_von(g):
    return str(g.get("name", "")).strip().lower() if isinstance(g, dict) else ""


def geraet_setzen(daten, geraet, alt=None):
    """Legt ein Gerät an oder ersetzt das mit dem Namen `alt`. Ungültige Angaben: ValueError, nichts wird geschrieben."""
    neu = geraet_pruefen(geraet)
    if neu["last"] is None:
        del neu["last"]
    liste = _rohliste(daten)
    alt_n = str(alt or "").strip().lower()
    stelle = next((i for i, g in enumerate(liste) if alt_n and _name_von(g) == alt_n), None)
    if alt_n and stelle is None:
        raise ValueError("Gerät nicht gefunden")
    if any(_name_von(g) == neu["name"].lower() for i, g in enumerate(liste) if i != stelle):
        raise ValueError("Der Name ist schon vergeben")
    if neu.get("last") and any(isinstance(g, dict) and g.get("last") == neu["last"] for i, g in enumerate(liste) if i != stelle):
        raise ValueError("Diese Last ist schon einem anderen Gerät zugeordnet")
    if stelle is None:
        liste.append(neu)
    else:
        liste[stelle] = neu
    _rohliste_schreiben(daten, liste)


def geraet_entfernen(daten, name):
    liste = _rohliste(daten)
    rest = [g for g in liste if _name_von(g) != str(name or "").strip().lower()]
    if len(rest) == len(liste):
        raise ValueError("Gerät nicht gefunden")
    _rohliste_schreiben(daten, rest)


def nachweis(daten, anzahl=None):
    """Protokollierte Änderungen, älteste zuerst; `anzahl`: nur die letzten."""
    erg = []
    ordner = os.path.join(daten, "bericht")
    try:
        namen = sorted(n for n in os.listdir(ordner) if n.startswith(LOG_PRAEFIX) and n.endswith(".jsonl"))
    except OSError:
        return erg
    for n in reversed(namen):
        teil = []
        try:
            with open(os.path.join(ordner, n), "r", encoding="utf-8") as f:
                for zeile in f:
                    try:
                        teil.append(json.loads(zeile))
                    except ValueError:
                        continue
        except OSError:
            continue
        erg = teil + erg
        if anzahl and len(erg) >= anzahl:
            return erg[-anzahl:]
    return erg


# --- Budget und Zuteilung -----------------------------------------------------------------------------------------------

def eigenstrom_w(pv_w, akku_w, haus_w, steuve_ist_w):
    """Eigener Strom, der für die begrenzten Geräte übrig ist. `akku_w` positiv = laden. Fehlt ein Messwert: 0 (vorsichtig)."""
    if pv_w is None or akku_w is None or haus_w is None:
        return 0.0
    sonstiger = max(0.0, haus_w - steuve_ist_w)
    return max(0.0, max(0.0, pv_w) + max(0.0, -akku_w) - sonstiger)


def verteile(erlaubt_w, geraete):
    """Zuteilung je steuerbarem Gerät. `geraete`: Beschreibungen mit `wunsch_w` (was es nach der Lastverteilung bekommen soll).
    Zugeteilt wird höchstens der Wunsch und zusammen höchstens `erlaubt_w` (None = keine Grenze). Nicht stellbare Geräte zählen zuerst und
    werden als Lücke gemeldet."""
    rest = math.inf if erlaubt_w is None else float(erlaubt_w)
    erg = []
    for g in sorted((g for g in geraete if g["steuve"]), key=lambda g: (g["stellweg"] != "keiner", g["prioritaet"], g["name"])):
        wunsch = float(g["wunsch_w"])
        if g["stellweg"] == "keiner":
            w = wunsch
        elif g["stellweg"] == "ein_aus":
            w = wunsch if wunsch <= rest else 0.0
        elif g["stellweg"] == "stufen":
            w = max([s for s in g["stufen_w"] if s <= min(wunsch, rest)] or [0.0])
        else:
            w = min(wunsch, rest, g["max_w"])
            if w < g["min_w"]:
                w = 0.0
        if erlaubt_w is None:
            w, art = wunsch, "frei"
        elif g["stellweg"] == "keiner":
            art = "nicht_stellbar"
        else:
            art = "frei" if w >= wunsch else ("aus" if w == 0 else "begrenzt")
        erg.append({"name": g["name"], "last": g["last"], "wunsch_w": round(wunsch), "zugeteilt_w": round(w), "art": art})
        rest = max(0.0, rest - w)
    return erg


def _mit_wunsch(g, lasten, soll_an):
    """Ergänzt `wunsch_w` und `ist_w`. Verknüpfte Last: Nennleistung, wenn sie läuft oder laufen soll. Ohne Messung: die volle Leistung (vorsichtig)."""
    l = next((x for x in lasten if x["schluessel"] == g["last"]), None) if g["last"] else None
    if l is None:
        return dict(g, wunsch_w=g.get("max_w", max(g.get("stufen_w", [g["anschluss_w"]]))), ist_w=0.0, gemessen=False)
    ist = float(l.get("leistung_w") or 0.0) if l.get("an_real") else 0.0
    an = l.get("an_real") or g["last"] in soll_an
    return dict(g, wunsch_w=max(ist, float(l.get("nennleistung_w") or g["anschluss_w"])) if an else 0.0, ist_w=ist, gemessen=True)


def rechne(daten, e, lasten, soll_an, max_alter_s=60.0):
    """Ein Durchlauf ohne Wirkung. `e`, `lasten`: Eingaben der Lastautomatik, `soll_an`: Schlüssel, die sie einschalten würde.
    None, wenn weder eine Quelle noch Geräte eingerichtet sind."""
    t = e["t"]
    grenze, quellen = grenze_lesen(daten, t)
    geraete, fehler = geraete_lesen(daten)
    if not quellen and not geraete and not fehler:
        return None
    mit = [_mit_wunsch(g, lasten, soll_an) for g in geraete]
    steuve_ist = sum(g["ist_w"] for g in mit if g["steuve"])
    aktuell = e.get("ok") and e.get("alter_s") is not None and e["alter_s"] <= max_alter_s
    eigen = eigenstrom_w(e.get("pv_w"), e.get("akku_w"), e.get("haus_w"), steuve_ist) if aktuell else 0.0
    erlaubt = None if grenze is None else grenze + eigen
    hinweise = list(fehler)
    hinweise += ["%s: nicht stellbar, die Grenze kann dort nicht durchgesetzt werden." % g["name"] for g in mit if g["steuve"] and g["stellweg"] == "keiner"]
    hinweise += ["%s: ohne Messwert, gerechnet mit voller Leistung." % g["name"] for g in mit if g["steuve"] and not g["gemessen"]]
    if grenze is not None and not any(g["steuve"] for g in mit):
        hinweise.append("Es liegt eine Grenze vor, aber kein Gerät ist als steuerbare Verbrauchseinrichtung beschrieben.")
    return {"grenze_w": grenze, "eigenstrom_w": round(eigen), "erlaubt_w": None if erlaubt is None else round(erlaubt), "quellen": quellen,
            "zuteilung": verteile(erlaubt, mit), "hinweise": hinweise, "schaltet": False}


def protokolliere(daten, erg, t, zustand):
    """Nachweis: Grenze, Quellen und Zuteilung bei jeder Änderung nach `bericht/netzgrenze_<Tag>.jsonl`. `zustand`: bleibt zwischen den Aufrufen."""
    kern = json.dumps([erg["grenze_w"], erg["quellen"], [(z["name"], z["art"]) for z in erg["zuteilung"]], erg["hinweise"]], sort_keys=True)
    if zustand.get("netzgrenze_stand") == kern:
        return False
    os.makedirs(os.path.join(daten, "bericht"), exist_ok=True)
    tag = datetime.datetime.fromtimestamp(t).date().isoformat()
    with open(os.path.join(daten, "bericht", LOG_PRAEFIX + tag + ".jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(erg, t=t), ensure_ascii=False) + "\n")
    zustand["netzgrenze_stand"] = kern
    return True
