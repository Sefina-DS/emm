"""Akkupflege: den Akku regelmäßig ganz vollladen, damit das BMS angleichen und den Ladestand richtigstellen kann. Herstellerfrei: hier stehen nur die Regeln
(„voll“, „überfällig“, wann abgebrochen wird); geschaltet wird über den **Ladeschalter**, den der Treiber des Kommunikators für sein Gerät liefert. Aufgerufen vom Kommunikator
in jeder Leserunde, kein eigener Dienst.
Für Akkus ohne diese Verfolgung zeigt `laut_ladestand` nur an, wann das BMS zuletzt 100 % gemeldet hat (nichts wird geschaltet).

Ladeschalter (je Gerät, das laden kann):
    grenzen()  -> {"ladeschluss_v": V oder None, "zelle_max_v": V oder None}
    stand()    -> aktueller Schalterwert (zum Zurückstellen) oder None, wenn dieses Gerät so nicht laden kann
    ist_an()   -> True, wenn gerade „voll laden“ eingestellt ist
    an()       -> „voll laden“ einschalten
    aus(wert)  -> auf den vorher gelesenen Wert zurück
Zusätzlich, wenn das Gerät **nur das Entladen** sperren kann (sonst entfällt die Stufe „erst Sonne“):
    sperre_stand() -> Wert zum Zurückstellen oder None;  sperre_an();  sperre_aus(wert)

Ablauf in zwei Stufen: In den letzten `VORLAUF_S` vor der Fälligkeit wird nicht entladen, nur die Sonne lädt. Ist der Akku bis zur Fälligkeit nicht voll, wird aus dem Netz geladen.

Von Hand geht auch bei ausgeschalteter Automatik, direkt aus dem Netz („netz“) oder wie beim selbsttätigen Ablauf erst eine Woche über die Sonne und dann aus dem Netz („sonne“,
nur mit Entladesperre). Die Oberfläche legt dafür einen Auftrag mit Zeitstempel ab; 0 oder ein neuer Zeitstempel beendet ihn.

Einstellungen `konfig/akkupflege.json` (schreibt die Oberfläche): {"aktiv": false, "tage": 30, "auftrag": 0}. Zustand `bericht/akkupflege.json` (schreibt nur der Kommunikator); eine laufende
Ladung steht dort **vor** dem Umschalten, damit sie nach einem Neustart weiterläuft oder zurückgestellt wird."""
import json
import os
from emm.kern import speicherorte
from emm.kern import archivdb

TAG_S = 86400.0
TAGE_VORGABE, TAGE_MIN, TAGE_MAX = 30, 7, 180
VOLL_DAUER_S = 1800.0                 # so lange am Stück voll: erst dann zählt es
VOLL_UNTER_ABSCHLUSS_V = 0.3          # „an der Ladeschlussspannung“: höchstens so viel darunter
VOLL_STROM_C = 0.02                   # höchstens 2 % der Kapazität als Ladestrom (280 Ah: 5,6 A)
VOLL_STROM_OHNE_KAPAZITAET_A = 5.0
ZUVIEL_PACK_V = 0.8                   # über der Ladeschlussspannung: Abbruch
ZUVIEL_ZELLE_V = 0.15                 # über dem Zellanteil der Ladeschlussspannung: Abbruch
MAX_LADEN_S = 14 * 3600.0             # Notbremse beim Laden: mindestens so lange ...
MAX_LADEN_HOECHSTENS_S = 48 * 3600.0  # ... höchstens so lange; dazwischen Kapazität / Ladestrom mal Reserve plus Zeit fürs obere Ende
LADEZEIT_RESERVE = 1.5
LADEZEIT_OBEN_S = 2 * 3600.0
STROM_MESSEN_S = 2 * 3600.0           # aus dieser Anfangszeit stammt der Ladestrom
NICHT_LESBAR_S = 600.0
VORLAUF_S = 7 * TAG_S                 # so lange vor der Fälligkeit: erst die Sonne
ANLAUF_S = 60.0                       # so lange darf das Gerät brauchen, bis der Schalter zurückgelesen wird
SPERRE_ABBRUCH_S = 7 * TAG_S
SPERRE_LESEFEHLER_S = TAG_S
SPERRE_SCHREIBFEHLER_S = 3600.0
AUFTRAG_GILT_S = 3600.0               # kann ein Auftrag von Hand so lange nicht gestartet werden, verfällt er


def _json(pfad):
    try:
        with open(pfad, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _schreiben(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    speicherorte.ersetze(pfad + ".tmp", pfad)


def einstellungen(daten):
    d = _json(os.path.join(daten, "konfig", "akkupflege.json"))
    tage = d.get("tage")
    if type(tage) is not int or not TAGE_MIN <= tage <= TAGE_MAX:
        tage = TAGE_VORGABE
    auftrag = d.get("auftrag")
    return {"aktiv": d.get("aktiv") is True, "tage": tage, "auftrag": auftrag if _zahl(auftrag) else 0, "art": "sonne" if d.get("art") == "sonne" else "netz"}


def einstellungen_speichern(daten, neu):
    """Prüft und speichert; ValueError mit verständlichem Text bei falschen Werten."""
    aktiv, tage = neu.get("aktiv"), neu.get("tage")
    if not isinstance(aktiv, bool):
        raise ValueError("aktiv muss wahr oder falsch sein")
    if type(tage) is not int or not TAGE_MIN <= tage <= TAGE_MAX:
        raise ValueError("Der Abstand muss zwischen %d und %d Tagen liegen" % (TAGE_MIN, TAGE_MAX))
    _schreiben(os.path.join(daten, "konfig", "akkupflege.json"), dict(einstellungen(daten), aktiv=aktiv, tage=tage))
    return einstellungen(daten)


def auftrag(daten, an, jetzt, art="netz"):
    """Von Hand: `an` wahr = vollladen (`art` „netz“ oder „sonne“), falsch = den Auftrag zurücknehmen."""
    if not isinstance(an, bool):
        raise ValueError("an muss wahr oder falsch sein")
    akkus = zustand(daten)["akkus"].values()
    if art not in ("netz", "sonne"):
        raise ValueError("art muss netz oder sonne sein")
    if an and not any(a.get("schaltbar") for a in akkus):
        raise ValueError("Kein Akku, den EMM laden kann")
    if an and art == "sonne" and not any(a.get("sperrbar") for a in akkus):
        raise ValueError("Bei diesem Akku kann EMM das Entladen nicht sperren")
    e = einstellungen(daten)
    _schreiben(os.path.join(daten, "konfig", "akkupflege.json"), dict(e, auftrag=jetzt if an else 0, art=art))


def zustand(daten):
    d = _json(os.path.join(daten, "bericht", "akkupflege.json"))
    return {k: d.get(k) if isinstance(d.get(k), dict) else {} for k in ("akkus", "ladungen", "sperren", "letzte", "entladesperren", "auftraege", "nachladen")}


def _zahl(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def voll_jetzt(werte, abschluss_v):
    """Ist der Akku in diesem Augenblick voll? Nach Spannung und Strom, nie nach Prozent."""
    v, a = werte.get("v"), werte.get("a")
    if not (_zahl(v) and _zahl(a) and _zahl(abschluss_v)) or abschluss_v <= 0:
        return False
    ah = werte.get("installiert_ah") or werte.get("kapazitaet_ah")
    strom = VOLL_STROM_C * ah if _zahl(ah) and ah > 0 else VOLL_STROM_OHNE_KAPAZITAET_A
    return v >= abschluss_v - VOLL_UNTER_ABSCHLUSS_V and -1.0 <= a <= strom


def _zu_hoch(akku):
    w, g = akku["werte"], akku["grenzen"]
    abschluss = g.get("ladeschluss_v")
    if not (_zahl(abschluss) and abschluss > 0):
        return False
    if _zahl(w.get("v")) and w["v"] > abschluss + ZUVIEL_PACK_V:
        return True
    zellen, hoechste = w.get("zellen"), g.get("zelle_max_v") or w.get("zelle_max_v")
    return bool(_zahl(zellen) and zellen > 0 and _zahl(hoechste) and hoechste > abschluss / zellen + ZUVIEL_ZELLE_V)


def _merke_voll(z, akku, jetzt):
    """Führt je Akku „seit wann voll“ und „zuletzt voll“ (auch wenn die Sonne ihn ganz allein vollgemacht hat)."""
    a = z["akkus"].setdefault(akku["schluessel"], {})
    a["name"], a["schaltbar"], a["gruppe"] = akku["name"], akku["schalter"] is not None, akku["gruppe"]
    a["sperrbar"] = hasattr(akku["schalter"], "sperre_an")
    abschluss = akku["grenzen"].get("ladeschluss_v")
    if _zahl(abschluss) and abschluss > 0:          # manche BMS senken die Spannung nach dem Vollwerden ab: maßgeblich ist die höchste gemeldete
        a["ladeschluss_v"] = max(abschluss, a.get("ladeschluss_v") or 0)
    if voll_jetzt(akku["werte"], a.get("ladeschluss_v")):
        a.setdefault("voll_seit", jetzt)
        if jetzt - a["voll_seit"] >= VOLL_DAUER_S:
            a["zuletzt_voll"] = jetzt
    else:
        a.pop("voll_seit", None)


def _ladegrenze_s(ladung, mitglieder, jetzt):
    """Wie lange darf diese Ladung dauern? Ein großer Akku an einem kleinen Ladegerät braucht länger; aus dem anfangs gemessenen Strom berechnet und gemerkt."""
    strom = ladung.setdefault("strom", {})
    for a in mitglieder:
        w = a["werte"]
        ah, i = w.get("installiert_ah") or w.get("kapazitaet_ah"), w.get("a")
        m = strom.setdefault(a["schluessel"], [0.0, 0])
        if jetzt - ladung["seit"] <= STROM_MESSEN_S and _zahl(i) and i > 1.0:
            m[0], m[1] = m[0] + i, m[1] + 1
        if _zahl(ah) and ah > 0 and m[1]:
            brauch = ah / (m[0] / m[1]) * LADEZEIT_RESERVE * 3600.0 + LADEZEIT_OBEN_S
            ladung["grenze_s"] = min(MAX_LADEN_HOECHSTENS_S, max(ladung.get("grenze_s") or MAX_LADEN_S, brauch))
    return ladung.get("grenze_s") or MAX_LADEN_S


def _beenden(z, gruppe, jetzt, grund, sperre_s=0.0, melde=print):
    z["ladungen"].pop(gruppe, None)
    z["letzte"][gruppe] = {"ende": jetzt, "grund": grund}
    if sperre_s:
        z["sperren"][gruppe] = {"bis": jetzt + sperre_s, "grund": grund}
    melde("Akkupflege: Laden beendet (%s)" % grund)


def _faellig(a, tage, kann_sperren, jetzt):
    """Zeitpunkt, ab dem aus dem Netz geladen wird. Ist noch keine Vollladung bekannt: nach dem Vorlauf für die Sonne, ohne diese Stufe sofort."""
    if a.get("zuletzt_voll"):
        a.pop("unbekannt_seit", None)
        return a["zuletzt_voll"] + tage * TAG_S
    a.setdefault("unbekannt_seit", jetzt)
    return a["unbekannt_seit"] + (VORLAUF_S if kann_sperren else 0.0)


def _von_hand(z, e, gruppe, jetzt):
    """Soll diese Gruppe jetzt auf Auftrag von Hand aus dem Netz laden? Ein neuer Auftrag „netz“ oder „sonne“, dessen Woche ohne Vollladung vorbei ist."""
    if not e["auftrag"]:
        return False
    neu = e["art"] == "netz" and z["auftraege"].get(gruppe) != e["auftrag"] and jetzt - e["auftrag"] < AUFTRAG_GILT_S
    return neu or z["nachladen"].get(gruppe) == e["auftrag"]


def _sonne_von_hand(z, e, gruppe, mitglieder, jetzt):
    """Läuft oder beginnt für diese Gruppe die Woche „über die Sonne“ auf Auftrag? Gibt ihr Ende zurück, sonst None."""
    if not e["auftrag"] or e["art"] != "sonne" or gruppe in z["ladungen"]:
        return None
    sperre = z["entladesperren"].get(gruppe) or {}
    if sperre.get("auftrag") == e["auftrag"]:
        seit = sperre["seit"]
    elif z["auftraege"].get(gruppe) != e["auftrag"] and jetzt - e["auftrag"] < AUFTRAG_GILT_S:
        seit = jetzt
    else:
        return None
    if all(z["akkus"][a["schluessel"]].get("zuletzt_voll", 0) >= seit for a in mitglieder):
        return None
    if jetzt >= seit + VORLAUF_S:
        z["nachladen"][gruppe] = e["auftrag"]
        return None
    return seit + VORLAUF_S


def _entladesperren(z, e, gruppen, jetzt, schalter_fuer, pfad, melde):
    """Stufe „erst Sonne“: Entladen sperren, solange die Fälligkeit naht; lösen, sobald voll, fällig, ausgeschaltet oder der Akku nicht mehr lesbar ist."""
    bald, hand = {}, set()
    for gruppe, mitglieder in gruppen.items():
        kann = hasattr(mitglieder[0]["schalter"], "sperre_an")
        lesbar = all("fehler" not in a["werte"] for a in mitglieder)
        ende = _sonne_von_hand(z, e, gruppe, mitglieder, jetzt) if kann else None
        if ende:
            if lesbar:
                bald[gruppe] = ende
                hand.add(gruppe)
            continue
        if not e["aktiv"]:                          # ohne Automatik beginnt keine Frist
            for a in mitglieder:
                z["akkus"][a["schluessel"]].pop("unbekannt_seit", None)
            continue
        zeiten = [_faellig(z["akkus"][a["schluessel"]], e["tage"], kann, jetzt) for a in mitglieder]
        von_hand = _von_hand(z, e, gruppe, jetzt) or (z["ladungen"].get(gruppe) or {}).get("auftrag")
        if kann and not von_hand and min(zeiten) - VORLAUF_S <= jetzt < min(zeiten) and lesbar:
            bald[gruppe] = min(zeiten)
    for gruppe, sperre in list(z["entladesperren"].items()):
        von_hand = bool(e["auftrag"]) and sperre.get("auftrag") == e["auftrag"]
        zurueckgenommen = sperre.get("auftrag") and not von_hand
        if gruppe in bald and not zurueckgenommen:
            sperre["bis"] = bald[gruppe]
            sperre.pop("gestoert_seit", None)
            continue
        gestoert = gruppe not in gruppen or any("fehler" in a["werte"] for a in gruppen[gruppe])
        if gestoert and (von_hand or e["aktiv"] and not sperre.get("auftrag")):
            if jetzt - sperre.setdefault("gestoert_seit", jetzt) < NICHT_LESBAR_S:
                continue
        try:
            schalter_fuer(sperre["zugang"]).sperre_aus(sperre["vorher"])
            z["entladesperren"].pop(gruppe)
            melde("Akkupflege: Entladen wieder freigegeben")
        except Exception as ex:
            melde("Akkupflege: Schalter nicht erreichbar (%s)" % ex)
    for gruppe, bis in bald.items():
        if gruppe in z["entladesperren"] or gruppe in z["ladungen"]:
            continue
        schalter = gruppen[gruppe][0]["schalter"]
        try:
            vorher = schalter.sperre_stand()
            if vorher is None:
                continue
            z["entladesperren"][gruppe] = {"seit": jetzt, "bis": bis, "vorher": vorher, "zugang": gruppen[gruppe][0]["zugang"]}
            if gruppe in hand:
                z["entladesperren"][gruppe]["auftrag"] = z["auftraege"][gruppe] = e["auftrag"]
            _schreiben(pfad, z)                     # erst merken, dann umschalten
            schalter.sperre_an()
            melde("Akkupflege: Entladen gesperrt, nur die Sonne lädt")
        except Exception as ex:
            melde("Akkupflege: Umschalten fehlgeschlagen (%s)" % ex)


def runde(daten, akkus, jetzt, schalter_fuer, melde=print):
    """Eine Leserunde. `akkus`: [{"schluessel", "name", "gruppe" (ein Schalter je Gruppe), "werte" (gelesener Eintrag), "grenzen", "schalter" oder None, "zugang" (dict)}].
    `schalter_fuer(zugang)` baut den Schalter auch für ein Gerät, das nicht mehr in der Liste steht. Gibt den gespeicherten Zustand zurück."""
    e, z = einstellungen(daten), zustand(daten)
    pfad = os.path.join(daten, "bericht", "akkupflege.json")
    gruppen = {}
    for a in akkus:
        _merke_voll(z, a, jetzt)
        gruppen.setdefault(a["gruppe"], []).append(a)

    _entladesperren(z, e, gruppen, jetzt, schalter_fuer, pfad, melde)

    for gruppe, ladung in list(z["ladungen"].items()):
        mitglieder = gruppen.get(gruppe) or []
        lesbar = bool(mitglieder) and all("fehler" not in a["werte"] and _zahl(a["werte"].get("v")) for a in mitglieder)
        if lesbar:
            ladung.pop("gestoert_seit", None)
        else:
            ladung.setdefault("gestoert_seit", jetzt)
        grund, sperre = None, 0.0
        grenze_s = _ladegrenze_s(ladung, mitglieder if lesbar else [], jetzt)
        try:
            schalter = schalter_fuer(ladung["zugang"])
            if ladung.get("auftrag") and ladung["auftrag"] != e["auftrag"]:
                grund = "von Hand beendet"
            elif not ladung.get("auftrag") and not e["aktiv"]:
                grund = "ausgeschaltet"
            elif jetzt - ladung["seit"] >= ANLAUF_S and not schalter.ist_an():
                _beenden(z, gruppe, jetzt, "am Gerät von Hand geändert", SPERRE_ABBRUCH_S, melde)
                continue
            elif lesbar and all((z["akkus"].get(a["schluessel"]) or {}).get("zuletzt_voll", 0) >= ladung["seit"] for a in mitglieder):
                grund = "voll"
            elif any(_zu_hoch(a) for a in mitglieder):
                grund, sperre = "Spannung zu hoch", SPERRE_ABBRUCH_S
            elif jetzt - ladung["seit"] >= grenze_s:
                grund, sperre = "nach %d Stunden nicht voll" % round(grenze_s / 3600.0), SPERRE_ABBRUCH_S
            elif not lesbar and jetzt - ladung["gestoert_seit"] >= NICHT_LESBAR_S:
                grund, sperre = "Akku 10 Minuten nicht lesbar", SPERRE_LESEFEHLER_S
            if grund:
                schalter.aus(ladung["vorher"])
                _beenden(z, gruppe, jetzt, grund, sperre, melde)
        except Exception as ex:                     # Gerät nicht erreichbar: die Ladung bleibt gemerkt und wird in der nächsten Runde wieder versucht
            melde("Akkupflege: Schalter nicht erreichbar (%s)" % ex)

    if e["aktiv"] or e["auftrag"]:                  # Automatik oder Auftrag von Hand
        for gruppe, mitglieder in gruppen.items():
            schalter = mitglieder[0]["schalter"]
            von_hand = _von_hand(z, e, gruppe, jetzt)
            if gruppe in z["ladungen"] or schalter is None or not von_hand and (not e["aktiv"] or (z["sperren"].get(gruppe) or {}).get("bis", 0) > jetzt):
                continue
            if any("fehler" in a["werte"] or not _zahl(a["werte"].get("v")) or not (z["akkus"][a["schluessel"]].get("ladeschluss_v")) or _zu_hoch(a) for a in mitglieder):
                continue
            if gruppe in z["entladesperren"] or not von_hand and not any(jetzt >= _faellig(z["akkus"][a["schluessel"]], e["tage"], hasattr(schalter, "sperre_an"), jetzt) for a in mitglieder):
                continue
            try:
                if schalter.ist_an():               # von Hand eingeschaltet: nicht anfassen
                    continue
                vorher = schalter.stand()
                if vorher is None:
                    continue
                z["ladungen"][gruppe] = {"seit": jetzt, "vorher": vorher, "zugang": mitglieder[0]["zugang"]}
                if von_hand:
                    z["ladungen"][gruppe]["auftrag"] = z["auftraege"][gruppe] = e["auftrag"]
                    z["sperren"].pop(gruppe, None)
                    z["nachladen"].pop(gruppe, None)
                _schreiben(pfad, z)                 # erst merken, dann umschalten
                schalter.an()
                melde("Akkupflege: Vollladen gestartet")
            except Exception as ex:
                melde("Akkupflege: Umschalten fehlgeschlagen (%s)" % ex)
                if gruppe in z["ladungen"]:
                    try:
                        schalter.aus(z["ladungen"][gruppe]["vorher"])
                        _beenden(z, gruppe, jetzt, "Umschalten fehlgeschlagen", SPERRE_SCHREIBFEHLER_S, melde)
                    except Exception:               # Stand unklar: Ladung bleibt gemerkt, die nächste Runde prüft und stellt zurück
                        pass
    _schreiben(pfad, z)
    return z


_tagesfund = {}                        # Pfad -> (Änderungszeit, letzter Zeitpunkt mit 100 % oder None, hat Ladestandwerte)


def _tag_auswerten(pfad):
    stand = os.path.getmtime(pfad)
    if _tagesfund.get(pfad, (None,))[0] != stand:
        d = _json(pfad)
        zuletzt, werte = None, False
        try:
            t, soc = d["spalten"].index("t"), d["spalten"].index("soc")
            for zeile in d["daten"]:
                if _zahl(zeile[soc]):
                    werte = True
                    if zeile[soc] >= 99.5:
                        zuletzt = zeile[t]
        except (KeyError, ValueError, IndexError, TypeError):
            pass
        _tagesfund[pfad] = (stand, zuletzt, werte)
    return _tagesfund[pfad]


def laut_ladestand(daten):
    """Für Akkus, die kein Kommunikator selbst verfolgt: wann stand der vom BMS gemeldete Ladestand zuletzt auf 100 %? Aus den abgelegten Tageskurven (`statistik/`),
    also rückwirkend und bis gestern. `None`, wenn es keine Ladestandwerte gibt, sonst {"zuletzt": Zeit oder None, "seit_tag": erster ausgewerteter Tag}."""
    aus_archiv, seit = archivdb.letzter_ladestand(daten, 99.5)
    if aus_archiv is not None:
        return {"zuletzt": aus_archiv, "seit_tag": seit}
    ordner = os.path.join(daten, "statistik")
    try:
        namen = sorted(n for n in os.listdir(ordner) if n.startswith("tag_") and n.endswith(".json"))
    except OSError:
        return None if seit is None else {"zuletzt": None, "seit_tag": seit}
    erster = None
    for name in reversed(namen):
        try:
            _, zuletzt, werte = _tag_auswerten(os.path.join(ordner, name))
        except OSError:
            continue
        if werte:
            erster = name[4:14]
            if zuletzt is not None:
                return {"zuletzt": zuletzt, "seit_tag": erster}
    erster = min((t for t in (erster, seit) if t), default=None)
    return None if erster is None else {"zuletzt": None, "seit_tag": erster}


def zeichen(daten, jetzt):
    """Für das Zeichen am Akku in der Übersicht: {"laedt": bool, "gesperrt_bis": Zeit oder None, "abgebrochen": Grund oder None}."""
    z = zustand(daten)
    sperren = [s.get("bis") for s in z["entladesperren"].values() if _zahl(s.get("bis"))]
    abbruch = [s.get("grund") for s in z["sperren"].values() if s.get("bis", 0) > jetzt]
    e = einstellungen(daten)
    wartet = bool(e["auftrag"]) and jetzt - e["auftrag"] < AUFTRAG_GILT_S and e["auftrag"] not in z["auftraege"].values()
    laufend = [*z["ladungen"].values(), *z["entladesperren"].values()]
    return {"schaltbar": any(a.get("schaltbar") for a in z["akkus"].values()), "sperrbar": any(a.get("sperrbar") for a in z["akkus"].values()),
            "von_hand": wartet or bool(e["auftrag"]) and any(x.get("auftrag") == e["auftrag"] for x in laufend),
            "laedt": bool(z["ladungen"]), "gesperrt_bis": min(sperren) if sperren else None, "abgebrochen": abbruch[0] if abbruch else None}


def anzeige(daten, jetzt):
    """Für die Oberfläche: Einstellungen, je Akku „zuletzt voll“ und laufende Ladung."""
    e, z = einstellungen(daten), zustand(daten)
    akkus = []
    for k, a in sorted(z["akkus"].items()):
        gruppe = a.get("gruppe")
        ladung, sperre = z["ladungen"].get(gruppe), z["sperren"].get(gruppe) or {}
        akkus.append({"name": a.get("name") or k, "schaltbar": bool(a.get("schaltbar")), "zuletzt_voll": a.get("zuletzt_voll"), "laedt_seit": ladung and ladung.get("seit"),
                      "gesperrt_bis": sperre["bis"] if sperre.get("bis", 0) > jetzt else None, "letzter_grund": (z["letzte"].get(gruppe) or {}).get("grund")})
    return {"aktiv": e["aktiv"], "tage": e["tage"], "akkus": akkus, "sperrbar": any(a.get("sperrbar") for a in z["akkus"].values()), "laut_ladestand": None if akkus else laut_ladestand(daten)}
