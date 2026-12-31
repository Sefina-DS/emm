"""Schreiblimit je Wechselrichter: erlaubt nur bekannte Register und begrenzt, wie oft EEPROM-Register geschrieben werden dürfen.

Hintergrund: Einige Register der Wechselrichter landen im EEPROM, das laut Hersteller nur etwa 1.000.000 Schreibzyklen hält (und das MIC-Dokument
nennt nur wenige Register, die oft geschrieben werden dürfen). Darum hat jedes Gerät eine eigene Datei `konfig/schreiblimit_<gerät>.json`
(`hybrid`, `pro`, `mic`) mit den Registern, die der Pi überhaupt schreiben darf, und deren Grenzen. Alles, was nicht in der Datei steht,
ist VERBOTEN (Whitelist). Fehlt die Datei, wird sie mit den Standardwerten unten angelegt. Ist sie unlesbar oder fehlerhaft, ist alles verboten.

Registerarten:
  "eeprom": darf selten geschrieben werden. Grenzen: `max_pro_tag`, `min_abstand_s`, `max_gesamt` (Lebensdauer-Budget, bewusst weit unter den
            rund 1.000.000 Zyklen des Herstellers) und der Wertebereich `min` bis `max`. Jeder Versuch wird gezählt, BEVOR gesendet wird
            (auch ein abgebrochener Versuch kann geschrieben haben), und protokolliert (`bericht/schreiblog_<Tag>.jsonl`, Zähler in
            `bericht/schreibzaehler.json`).
  "dauer":  Register für die laufende Regelung (Fernsteuerung 0x007C bei PRO und Hybrid, Begrenzung 0x1800 beim MIC): kein EEPROM, nur eine
            Obergrenze `max_pro_minute` gegen Endlosschleifen. Gezählt wird nur im Speicher (nichts auf den Datenträger, der Stick soll
            nicht bei jedem Telegramm geschrieben werden).

Dieses Modul sendet selbst nichts. Wer ein Register schreiben will, ruft vorher `erlaube(...)`; bei einem Verstoß kommt `SchreibLimitFehler`
und es darf nichts gesendet werden. Nur Standardbibliothek (wird auch vom Werkzeug `rs485_schreiben.py` geladen).
"""
import collections
import datetime
import json
import os
import threading
import time

from emm.kern import speicherorte
from emm.kern import profilsuche

VERSION = 1
KONFIG_PRAEFIX = "schreiblimit_"
ZAEHLER_DATEI = "schreibzaehler.json"
LOG_PRAEFIX = "schreiblog_"
GERAETE = ("hybrid", "pro", "mic")
TAGE_BEHALTEN = 60

STANDARD = {
    "hybrid": {
        "hinweis": "Hybrid (Adresse 1). 0x0024 (maximaler Ladestrom, 0,1 A) ist am 29.11.2026 mit 0 und 300 bestätigt, ob er im EEPROM landet, ist offen: "
                   "darum wie EEPROM behandelt. 0x007C (Fernsteuerung) ist ein Dauerregister mit Zeitüberwachung.",
        "register": [
            {"adresse": "0x0024", "name": "Maximaler Ladestrom (0,1 A, 0 = Laden gesperrt, 300 = 30 A)", "art": "eeprom", "erlaubt": True,
             "min": 0, "max": 300, "max_pro_tag": 6, "min_abstand_s": 300, "max_gesamt": 20000},
            {"adresse": "0x007C", "name": "Fernsteuerung (13 Register, Wirkleistungsziel)", "art": "dauer", "erlaubt": True, "max_pro_minute": 40},
            {"adresse": "0x00A0", "name": "Akkuleistung direkt (VPP-Modus 4, nur FC16; mit FC6 wäre es eine Zählereinstellung)", "art": "dauer", "erlaubt": True, "max_pro_minute": 40},
            {"adresse": "0x0025", "name": "Maximaler Entladestrom (nicht getestet)", "art": "eeprom", "erlaubt": False},
            {"adresse": "0x0061", "name": "Self Use: Min SOC (%), Schreibadresse laut SolaX-Protokoll, nur von Hand über rs485_einstellung.py",
             "art": "eeprom", "erlaubt": True, "min": 10, "max": 100, "max_pro_tag": 10, "min_abstand_s": 30, "max_gesamt": 500},
            {"adresse": "0x0062", "name": "Self Use: Laden aus dem Netz (0/1), nur von Hand über rs485_einstellung.py",
             "art": "eeprom", "erlaubt": True, "min": 0, "max": 1, "max_pro_tag": 10, "min_abstand_s": 30, "max_gesamt": 500},
            {"adresse": "0x0063", "name": "Self Use: Laden aus dem Netz bis (%), nur von Hand über rs485_einstellung.py",
             "art": "eeprom", "erlaubt": True, "min": 10, "max": 100, "max_pro_tag": 10, "min_abstand_s": 30, "max_gesamt": 500},
            {"adresse": "0x0093", "name": "Leseadresse (Min SOC/Netzladen), laut Protokoll nicht beschreibbar (am 16.12.2026 abgelehnt)", "art": "eeprom", "erlaubt": False},
            {"adresse": "0x0094", "name": "Leseadresse (Laden bis), laut Protokoll nicht beschreibbar (am 16.12.2026 nur Echo ohne Wirkung)", "art": "eeprom", "erlaubt": False},
            {"adresse": "0x008F", "name": "Ausfallschutz: RS485-Funktion (0 Modbus, 2 DataHub)", "art": "eeprom", "erlaubt": True,
             "min": 0, "max": 2, "max_pro_tag": 4, "min_abstand_s": 300, "max_gesamt": 100},
            {"adresse": "0x0000", "name": "Uhrzeit setzen (FC16, 6 Register: Sekunde, Minute, Stunde, Tag, Monat, Jahr; Ortszeit)", "art": "eeprom", "erlaubt": True,
             "max_pro_tag": 6, "min_abstand_s": 30, "max_gesamt": 500},
            {"adresse": "0x10000", "name": "Entsperren vor dem Uhr-Setzen (FC6 auf 0x0000 mit 0x1AD4, am DataHub-Mitschnitt beobachtet; Schlüssel 0x10000 nur für die Zählung)",
             "art": "eeprom", "erlaubt": True, "min": 6868, "max": 6868, "max_pro_tag": 4, "min_abstand_s": 0, "max_gesamt": 200},
        ],
    },
    "pro": {
        "hinweis": "PRO (Adresse 1). 0x007C (Fernsteuerung) ist ein Dauerregister mit Zeitüberwachung (fällt nach 5 bis 6 s frei).",
        "register": [
            {"adresse": "0x007C", "name": "Fernsteuerung (13 Register, Wirkleistungsziel)", "art": "dauer", "erlaubt": True, "max_pro_minute": 40},
            {"adresse": "0x008F", "name": "Ausfallschutz: RS485-Funktion (0 Modbus, 2 DataHub)", "art": "eeprom", "erlaubt": True,
             "min": 0, "max": 2, "max_pro_tag": 4, "min_abstand_s": 300, "max_gesamt": 100},
            {"adresse": "0x0000", "name": "Uhrzeit setzen (FC16, 6 Register: Sekunde, Minute, Stunde, Tag, Monat, Jahr; Ortszeit)", "art": "eeprom", "erlaubt": True,
             "max_pro_tag": 6, "min_abstand_s": 30, "max_gesamt": 500},
            {"adresse": "0x10000", "name": "Entsperren vor dem Uhr-Setzen (FC6 auf 0x0000 mit 0x1AD4, am DataHub-Mitschnitt beobachtet; Schlüssel 0x10000 nur für die Zählung)",
             "art": "eeprom", "erlaubt": True, "min": 6868, "max": 6868, "max_pro_tag": 4, "min_abstand_s": 0, "max_gesamt": 200},
        ],
    },
    "mic": {
        "hinweis": "MIC (Adresse 1). Laut MIC-Dokument darf nur 0x0669, 0x066A, 0x0640, 0x0641 und 0x0674 häufig geschrieben werden. "
                   "0x1800/0x1801 (DataLoggerPowerRatioLimit) nutzt auch der DataHub alle 2 s. Keine Zeitüberwachung: die Begrenzung bleibt, bis 100 % kommt.",
        "register": [
            {"adresse": "0x1800", "name": "Leistungsbegrenzung in 0,001 % (100000 = frei)", "art": "dauer", "erlaubt": True, "min": 0, "max": 100000,
             "max_pro_minute": 40},
            {"adresse": "0x060F", "name": "PowerLimitsPercent (EEPROM)", "art": "eeprom", "erlaubt": False},
            {"adresse": "0x1808", "name": "Ausfallschutz: abschalten bei Kommunikationsverlust (0/1)", "art": "eeprom", "erlaubt": True,
             "min": 0, "max": 1, "max_pro_tag": 4, "min_abstand_s": 300, "max_gesamt": 100},
            {"adresse": "0x1809", "name": "Ausfallschutz: wieder starten nach Verbindung (0/1)", "art": "eeprom", "erlaubt": True,
             "min": 0, "max": 1, "max_pro_tag": 4, "min_abstand_s": 300, "max_gesamt": 100},
            {"adresse": "0x1015", "name": "Uhrzeit setzen (FC16, 6 Register: Sekunde, Minute, Stunde, Tag, Monat, Jahr; Ortszeit)", "art": "eeprom", "erlaubt": True,
             "max_pro_tag": 6, "min_abstand_s": 30, "max_gesamt": 500},
            {"adresse": "0x10600", "name": "Entsperren vor dem Uhr-Setzen (FC6 auf 0x0600 mit 0x1AD4, am DataHub-Mitschnitt beobachtet; Schlüssel 0x10600 nur für die Zählung)",
             "art": "eeprom", "erlaubt": True, "min": 6868, "max": 6868, "max_pro_tag": 4, "min_abstand_s": 0, "max_gesamt": 200},
        ],
    },
}


class SchreibLimitFehler(Exception):
    """Das Schreiben ist nicht erlaubt (unbekanntes oder gesperrtes Register, Grenze erreicht, Datei fehlerhaft). Es darf nichts gesendet werden."""


_schloss = threading.RLock()
_dauer = collections.defaultdict(lambda: collections.deque(maxlen=200))        # (gerät, adresse) -> Zeiten der letzten Schreibvorgänge


def _adr(a):
    """Adresse als Zahl aus 0x0024, '0x0024' oder 36."""
    if isinstance(a, str):
        return int(a, 0)
    return int(a)


def _hex(a):
    return "0x%04X" % _adr(a)


def _pfad_konfig(daten, geraet):
    return os.path.join(daten, "konfig", "%s%s.json" % (KONFIG_PRAEFIX, geraet))


def _pfad_zaehler(daten):
    return os.path.join(daten, "bericht", ZAEHLER_DATEI)


def _atomar(pfad, obj):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)


# Standardwerte aus der Schreib-Whitelist des Geräteprofils (Geräte-Schicht, Schritt 4). Die Datei `<profil>.schreiben.toml` liegt neben dem lesenden Profil
# (absichtlich getrennt, siehe dort). Fehlt sie oder ist sie fehlerhaft, gelten die eingebauten `STANDARD`-Werte oben (ein Hinweis auf die Fehlerausgabe).
PROFIL_DATEI = {"hybrid": "solax-x3-hybrid-g4.schreiben.toml", "pro": "solax-x3-hyb-g4-pro.schreiben.toml", "mic": "solax-x3-mic-g2.schreiben.toml"}
_PROFIL_SUCHE = profilsuche.SUCHE                       # gemeinsame Liste (emm.kern.profilsuche)
_profil_cache = {}


def _standard_aus_profil(geraet):
    """Liest die Whitelist aus dem Profil und gibt {"hinweis", "register"} zurück oder None (dann gilt STANDARD). Prüft mit denselben Regeln wie die Limit-Datei."""
    for ordner in _PROFIL_SUCHE:
        pfad = os.path.join(ordner, PROFIL_DATEI[geraet]) if ordner else None
        if not (pfad and os.path.exists(pfad)):
            continue
        try:
            import tomllib
            with open(pfad, "rb") as f:
                t = tomllib.load(f).get("schreiben") or {}
            if t.get("geraet") != geraet or not t.get("register") or not isinstance(t.get("hinweis"), str):
                raise SchreibLimitFehler("Gerät, Registerliste oder Hinweis fehlen")
            pruefe_datei({"geraet": geraet, "register": t["register"]}, geraet)
            return {"hinweis": t["hinweis"], "register": [dict(r) for r in t["register"]]}
        except Exception as ex:                                   # fehlerhafte Datei: nicht benutzen, eingebaute Werte gelten
            import sys
            print("Schreib-Whitelist %s unbrauchbar (%s), eingebaute Standardwerte" % (pfad, ex), file=sys.stderr)
            return None
    return None


def schreibabschnitt(geraet):
    """Der ganze Abschnitt `[schreiben]` aus der Profildatei (Dict) oder None. Nur Lesen der Datei, ohne Prüfung der Einzelteile (die prüfen ihre Nutzer)."""
    if geraet not in PROFIL_DATEI:
        return None
    if ("abschnitt", geraet) not in _profil_cache:
        erg = None
        for ordner in _PROFIL_SUCHE:
            pfad = os.path.join(ordner, PROFIL_DATEI[geraet]) if ordner else None
            if pfad and os.path.exists(pfad):
                try:
                    import tomllib
                    with open(pfad, "rb") as f:
                        t = tomllib.load(f).get("schreiben")
                    if isinstance(t, dict) and t.get("geraet") == geraet:
                        erg = t
                except Exception as ex:
                    import sys
                    print("Schreib-Whitelist %s unlesbar (%s)" % (pfad, ex), file=sys.stderr)
                break
        _profil_cache[("abschnitt", geraet)] = erg
    return _profil_cache[("abschnitt", geraet)]


def standard(geraet):
    """Die Standardwerte eines Geräts: aus dem Profil, sonst eingebaut. Einmal je Prozess gelesen."""
    if geraet not in _profil_cache:
        _profil_cache[geraet] = _standard_aus_profil(geraet) or STANDARD[geraet]
    return _profil_cache[geraet]


def standard_datei(geraet):
    s = standard(geraet)
    return {"version": VERSION, "geraet": geraet, "hinweis": s["hinweis"], "register": [dict(r) for r in s["register"]]}


def pruefe_datei(d, geraet):
    """Prüft den Aufbau einer Limit-Datei und gibt {Adresse als Zahl: Eintrag} zurück. Wirft SchreibLimitFehler bei Fehlern."""
    if not isinstance(d, dict) or d.get("geraet") != geraet or not isinstance(d.get("register"), list):
        raise SchreibLimitFehler("Schreiblimit-Datei für %s ist fehlerhaft (Gerät oder Registerliste)" % geraet)
    out = {}
    for r in d["register"]:
        try:
            a = _adr(r["adresse"])
        except (KeyError, ValueError, TypeError):
            raise SchreibLimitFehler("Schreiblimit %s: ungültige Adresse in %r" % (geraet, r))
        if r.get("art") not in ("eeprom", "dauer"):
            raise SchreibLimitFehler("Schreiblimit %s %s: art muss eeprom oder dauer sein" % (geraet, _hex(a)))
        if not isinstance(r.get("erlaubt"), bool):
            raise SchreibLimitFehler("Schreiblimit %s %s: erlaubt muss wahr oder falsch sein" % (geraet, _hex(a)))
        if r["erlaubt"]:
            felder = ("max_pro_tag", "min_abstand_s", "max_gesamt") if r["art"] == "eeprom" else ("max_pro_minute",)
            for k in felder:
                if not isinstance(r.get(k), (int, float)) or isinstance(r.get(k), bool) or r[k] < 0:
                    raise SchreibLimitFehler("Schreiblimit %s %s: %s fehlt oder ist ungültig" % (geraet, _hex(a), k))
        if a in out:
            raise SchreibLimitFehler("Schreiblimit %s: Adresse %s doppelt" % (geraet, _hex(a)))
        out[a] = r
    return out


def lade(daten, geraet, anlegen=True):
    """Liest die Limit-Datei eines Geräts (legt sie bei Bedarf mit den Standardwerten an). Gibt {Adresse: Eintrag} zurück."""
    if geraet not in GERAETE:
        raise SchreibLimitFehler("Unbekanntes Gerät %r" % (geraet,))
    pfad = _pfad_konfig(daten, geraet)
    if not os.path.exists(pfad):
        if not anlegen:
            raise SchreibLimitFehler("Schreiblimit-Datei fehlt: %s" % pfad)
        _atomar(pfad, standard_datei(geraet))
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as ex:
        raise SchreibLimitFehler("Schreiblimit-Datei %s nicht lesbar: %s" % (pfad, ex))
    return pruefe_datei(d, geraet)


def _zaehler_lesen(daten):
    try:
        with open(_pfad_zaehler(daten), "r", encoding="utf-8") as f:
            z = json.load(f)
        if isinstance(z, dict):
            return z
    except (OSError, ValueError):
        pass
    return {}


def _tag(t):
    return datetime.datetime.fromtimestamp(t).date().isoformat()


def _log(daten, t, geraet, adresse, wert, ok, grund, quelle):
    pfad = os.path.join(daten, "bericht", "%s%s.jsonl" % (LOG_PRAEFIX, _tag(t)))
    try:
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(t, 3), "geraet": geraet, "adresse": _hex(adresse), "wert": wert, "ok": ok, "grund": grund, "quelle": quelle},
                               ensure_ascii=False) + "\n")
    except OSError:
        pass                                    # das Protokoll darf das Schreiben nicht verhindern, die Zählung steht im Zähler


def erlaube(daten, geraet, adresse, wert=None, t=None, quelle=""):
    """Prüft einen geplanten Schreibvorgang und zählt ihn. Wirft `SchreibLimitFehler`, wenn er nicht erlaubt ist (dann nichts senden).
    Bei erlaubten EEPROM-Registern ist der Vorgang beim Rückkehren schon gezählt. Gibt ein Dict mit dem Stand zurück."""
    t = time.time() if t is None else t
    a = _adr(adresse)
    with _schloss:
        try:
            limits = lade(daten, geraet)
            r = limits.get(a)
            if r is None:
                raise SchreibLimitFehler("%s %s steht nicht in der Schreiblimit-Datei (verboten)" % (geraet, _hex(a)))
            if not r["erlaubt"]:
                raise SchreibLimitFehler("%s %s ist gesperrt (%s)" % (geraet, _hex(a), r.get("name", "")))
            if wert is not None and "min" in r and "max" in r and not (r["min"] <= wert <= r["max"]):
                raise SchreibLimitFehler("%s %s: Wert %r außerhalb %s bis %s" % (geraet, _hex(a), wert, r["min"], r["max"]))
            if r["art"] == "dauer":
                zeiten = _dauer[(geraet, a)]
                jung = [x for x in zeiten if t - x < 60.0]
                if len(jung) >= r["max_pro_minute"]:
                    ex = SchreibLimitFehler("%s %s: mehr als %d Schreibvorgänge pro Minute" % (geraet, _hex(a), r["max_pro_minute"]))
                    ex.still = True                    # kein Protokoll, sonst läuft das Log bei einer Endlosschleife voll
                    raise ex
                zeiten.append(t)
                return {"art": "dauer", "letzte_minute": len(jung) + 1}
            z = _zaehler_lesen(daten)
            e = z.setdefault(geraet, {}).setdefault(_hex(a), {"gesamt": 0, "tage": {}, "letzter": None, "letzter_wert": None})
            heute = _tag(t)
            n_heute = int(e["tage"].get(heute, 0))
            if e["letzter"] is not None and t - e["letzter"] < r["min_abstand_s"]:
                raise SchreibLimitFehler("%s %s: letzter Schreibvorgang vor %d s, Mindestabstand %d s" % (geraet, _hex(a), t - e["letzter"], r["min_abstand_s"]))
            if n_heute >= r["max_pro_tag"]:
                raise SchreibLimitFehler("%s %s: heute schon %d von %d erlaubten Schreibvorgängen" % (geraet, _hex(a), n_heute, r["max_pro_tag"]))
            if e["gesamt"] >= r["max_gesamt"]:
                raise SchreibLimitFehler("%s %s: Lebensdauer-Budget von %d Schreibvorgängen verbraucht" % (geraet, _hex(a), r["max_gesamt"]))
            e["gesamt"] += 1
            e["tage"][heute] = n_heute + 1
            e["letzter"], e["letzter_wert"] = t, wert
            for alt in sorted(e["tage"])[:-TAGE_BEHALTEN]:
                e["tage"].pop(alt)
            _atomar(_pfad_zaehler(daten), z)                 # vor dem Senden gespeichert
            _log(daten, t, geraet, a, wert, True, "erlaubt", quelle)
            return {"art": "eeprom", "heute": n_heute + 1, "max_pro_tag": r["max_pro_tag"], "gesamt": e["gesamt"], "max_gesamt": r["max_gesamt"]}
        except SchreibLimitFehler as ex:
            if not getattr(ex, "still", False):
                _log(daten, t, geraet, a, wert, False, str(ex), quelle)
            raise


def stand(daten, geraet=None, t=None):
    """Übersicht für die Anzeige: je Gerät und Register Art, erlaubt, Grenzen und Zähler (heute, gesamt, letzter Schreibvorgang)."""
    t = time.time() if t is None else t
    z = _zaehler_lesen(daten)
    out = {}
    for g in ([geraet] if geraet else GERAETE):
        try:
            limits = lade(daten, g, anlegen=False)
        except SchreibLimitFehler as ex:
            out[g] = {"fehler": str(ex), "register": []}
            continue
        reg = []
        for a, r in sorted(limits.items()):
            e = z.get(g, {}).get(_hex(a), {})
            reg.append({"adresse": _hex(a), "name": r.get("name", ""), "art": r["art"], "erlaubt": r["erlaubt"],
                        "heute": int(e.get("tage", {}).get(_tag(t), 0)), "gesamt": int(e.get("gesamt", 0)), "letzter": e.get("letzter"),
                        "max_pro_tag": r.get("max_pro_tag"), "min_abstand_s": r.get("min_abstand_s"), "max_gesamt": r.get("max_gesamt"),
                        "max_pro_minute": r.get("max_pro_minute")})
        out[g] = {"register": reg}
    return out


def anlegen(daten):
    """Legt fehlende Limit-Dateien mit den Standardwerten an (bestehende bleiben unverändert). Gibt die Liste der neu angelegten Geräte zurück."""
    neu = []
    for g in GERAETE:
        if not os.path.exists(_pfad_konfig(daten, g)):
            _atomar(_pfad_konfig(daten, g), standard_datei(g))
            neu.append(g)
    return neu


def ergaenze(daten):
    """Trägt in BESTEHENDE Limit-Dateien die Standardregister nach, die dort noch fehlen (z. B. Uhr-Register nach einem Update).
    Vorhandene Einträge bleiben unverändert. Gibt {Gerät: [nachgetragene Adressen]} zurück."""
    neu = {}
    for g in GERAETE:
        pfad = _pfad_konfig(daten, g)
        if not os.path.exists(pfad):
            continue
        with open(pfad, "r", encoding="utf-8") as f:
            d = json.load(f)
        pruefe_datei(d, g)                                    # kaputte Dateien nicht anfassen
        vorhanden = {_adr(r["adresse"]) for r in d["register"]}
        fehlend = [dict(r) for r in standard(g)["register"] if _adr(r["adresse"]) not in vorhanden]
        if fehlend:
            d["register"].extend(fehlend)
            pruefe_datei(d, g)
            _atomar(pfad, d)
            neu[g] = [_hex(r["adresse"]) for r in fehlend]
    return neu


def main(args):
    import argparse
    ap = argparse.ArgumentParser(prog="emm schreiblimit")
    ap.add_argument("befehl", choices=("zeige", "anlegen", "ergaenze"), nargs="?", default="zeige")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    a = ap.parse_args(args)
    if a.befehl == "anlegen":
        neu = anlegen(a.daten)
        print("Neu angelegt:", ", ".join(neu) if neu else "nichts (alle Dateien sind vorhanden)")
        return 0
    if a.befehl == "ergaenze":
        neu = ergaenze(a.daten)
        print("Nachgetragen:", "; ".join("%s: %s" % (g, ", ".join(x)) for g, x in neu.items()) if neu else "nichts (alle Standardregister sind vorhanden)")
        return 0
    for g, d in stand(a.daten).items():
        print("== %s" % g)
        if d.get("fehler"):
            print("  FEHLER:", d["fehler"])
            continue
        for r in d["register"]:
            if not r["erlaubt"]:
                print("  %s  GESPERRT        %s" % (r["adresse"], r["name"]))
            elif r["art"] == "eeprom":
                print("  %s  EEPROM  heute %d/%s, gesamt %d/%s, Abstand mind. %s s   %s" % (r["adresse"], r["heute"], r["max_pro_tag"], r["gesamt"], r["max_gesamt"], r["min_abstand_s"], r["name"]))
            else:
                print("  %s  Dauer   höchstens %s je Minute (nur im Speicher gezählt)   %s" % (r["adresse"], r["max_pro_minute"], r["name"]))
    return 0
