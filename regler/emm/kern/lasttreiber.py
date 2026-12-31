"""Treiber der Lastautomatik (ECHTBETRIEB): setzt die Entscheidung der Automatik (`lastautomatik.py`, rechnet nur) an den Shellys um.

STANDARD IST AUS. Geschaltet wird nur, wenn in `konfig/lasttreiber.json` `aktiv` gesetzt ist (Einstellungen → Lasten) und die jeweilige
Last freigegeben ist. Ohne beides läuft die Automatik wie bisher nur im Schatten.

Sicherheit:
- Jedes Einschalten trägt ein Auto-Aus im Gerät (`toggle_after`, 15 Minuten). Solange die Last an bleiben soll, wird alle 5 Minuten
  nachgetriggert (derselbe Einschaltbefehl setzt den Timer neu, am 2.12. an einem Shelly Plus 1 und an L1 geprüft). Fällt der Pi aus, geht
  jede Last spätestens nach 15 Minuten von selbst aus.
- Soll eine Last aus sein, wird sofort ausgeschaltet. Schlägt das fehl, wird jeden Takt neu versucht, das Auto-Aus läuft ohnehin ab.
- Nur Lasten, die der Treiber selbst eingeschaltet hat („eigen“), werden von ihm ausgeschaltet. Was von außen läuft (App, Hand-Schaltung der Oberfläche),
  fasst er nicht an.
- Nach einem Neustart sind die „eigenen“ Lasten der Automatik unbekannt: Sie werden ausgeschaltet und nach der Haltezeit neu zugeschaltet.
"""
import datetime
import json
import os
import time

from emm.kern import netzschalten
from emm.kern import speicherorte
from emm.kern import lastautomatik, lasten

KONFIG_DATEI = "lasttreiber.json"
ZUSTAND_DATEI = "last_treiber_zustand.json"
LOG_PRAEFIX = "last_treiber_"
STANDARD = {"aktiv": False, "freigegeben": [], "retrigger_s": 300.0, "timer_s": 900}


def _konfig_pfad(daten):
    return os.path.join(daten, "konfig", KONFIG_DATEI)


def konfig_lesen(daten):
    """Konfiguration mit Standardwerten. Fehlt die Datei oder ist sie kaputt, ist der Treiber AUS."""
    k = dict(STANDARD, freigegeben=[])
    try:
        with open(_konfig_pfad(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            k["aktiv"] = d.get("aktiv") is True
            if isinstance(d.get("freigegeben"), list):
                k["freigegeben"] = [x for x in d["freigegeben"] if isinstance(x, str)]
            for name, lo, hi in (("timer_s", 60, 3600), ("retrigger_s", 10, 1800)):
                if isinstance(d.get(name), (int, float)) and not isinstance(d.get(name), bool):
                    k[name] = max(lo, min(hi, d[name]))
    except (OSError, ValueError):
        pass
    k["timer_s"] = int(k["timer_s"])
    k["retrigger_s"] = min(float(k["retrigger_s"]), k["timer_s"] / 2.0)       # mindestens zwei Versuche je Timer
    return k


def _zahl_pruefen(name, wert, lo, hi, einheit):
    if isinstance(wert, bool) or not isinstance(wert, (int, float)) or wert != wert:
        raise lasten.LastenFehler("%s: Zahl erwartet" % name)
    if not lo <= wert <= hi:
        raise lasten.LastenFehler("%s: zwischen %d und %d %s" % (name, lo, hi, einheit))
    return wert


def konfig_speichern(daten, aktiv, freigegeben, timer_s=None, retrigger_s=None):
    """Speichert Betriebsart, Freigabeliste und (optional) Auto-Aus-Timer und Nachtriggern. Ungültige Werte sind Fehler, nichts wird geschrieben."""
    if not isinstance(aktiv, bool):
        raise lasten.LastenFehler("aktiv muss wahr oder falsch sein")
    if not isinstance(freigegeben, list) or not all(isinstance(x, str) for x in freigegeben):
        raise lasten.LastenFehler("Ungültige Freigabeliste")
    bekannt = {x["schluessel"] for x in lasten.lade(daten)["lasten"]}
    if any(x not in bekannt for x in freigegeben):
        raise lasten.LastenFehler("Unbekannte Last in der Freigabe")
    alt = konfig_lesen(daten)
    timer = alt["timer_s"] if timer_s is None else int(_zahl_pruefen("Auto-Aus", timer_s, 60, 3600, "Sekunden"))
    retrigger = alt["retrigger_s"] if retrigger_s is None else float(_zahl_pruefen("Nachtriggern", retrigger_s, 10, 1800, "Sekunden"))
    if retrigger > timer / 2.0:
        raise lasten.LastenFehler("Nachtriggern muss höchstens die Hälfte des Auto-Aus sein (mindestens zwei Versuche je Timer)")
    d = {"aktiv": aktiv, "freigegeben": sorted(set(freigegeben)), "timer_s": timer, "retrigger_s": retrigger}
    pfad = _konfig_pfad(daten)
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)


def _zustand_pfad(daten):
    return os.path.join(daten, "bericht", ZUSTAND_DATEI)


def zustand_lesen(daten):
    try:
        with open(_zustand_pfad(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("eigen"), dict):
            return {"eigen": d["eigen"]}
    except (OSError, ValueError):
        pass
    return {"eigen": {}}


def _zustand_schreiben(daten, zt):
    if zustand_lesen(daten)["eigen"] == zt["eigen"] and os.path.isfile(_zustand_pfad(daten)):
        return                                          # unverändert: die Karte nicht beschreiben
    os.makedirs(os.path.join(daten, "bericht"), exist_ok=True)
    pfad = _zustand_pfad(daten)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"eigen": zt["eigen"], "stand": time.time()}, f, ensure_ascii=False)
    speicherorte.ersetze(tmp, pfad)


def anwenden(daten, wunsch, live, zt, t, cfg=None, schalten=None):
    """Setzt `wunsch` (Schlüssel der Lasten, die an sein sollen) um. `live`: Lasten mit Messwerten (`lasten.live`), `zt`: Zustand des Treibers
    (`{"eigen": {schluessel: {"t_trigger": ..., "t_ein": ...}}}`, wird verändert). Gibt die Liste der Aktionen zurück."""
    cfg = cfg or konfig_lesen(daten)
    schalten = schalten or lasten._schalten
    karte = {x["schluessel"]: x for x in live}
    soll = set(k for k in wunsch if cfg["aktiv"] and k in cfg["freigegeben"])
    eigen = zt["eigen"]
    aktionen = []

    def melde(art, x, ok=True, fehler=None):
        a = {"t": t, "art": art, "last": x["name"], "schluessel": x["schluessel"], "ok": ok}
        if fehler:
            a["fehler"] = fehler
        aktionen.append(a)

    # 1. Ausschalten: eigene Lasten, die nicht mehr an sein sollen. Sofort, jeden Takt neu, bis es klappt.
    for k in list(eigen):
        if k in soll:
            continue
        x = karte.get(k)
        if x is None:                                       # Last wurde entfernt
            eigen.pop(k)
            continue
        try:
            schalten(x["ip"], x["ausgang"], False)
            eigen.pop(k)
            melde("AUS", x)
        except Exception as ex:
            melde("AUS", x, ok=False, fehler=str(ex))
    # 2. Einschalten und Nachtriggern
    for k in sorted(soll):
        x = karte.get(k)
        if x is None or x.get("hand_rest_s"):               # Handschaltung der Oberfläche hat Vorrang
            continue
        e = eigen.get(k)
        if e is None:
            if x.get("an") or not x.get("erreichbar", True):
                continue                                    # läuft von außen oder ist nicht erreichbar: nicht übernehmen
            art = "EIN"
        elif t - e["t_trigger"] >= cfg["retrigger_s"]:
            art = "NACHTRIGGER"
        elif x.get("erreichbar") and not x.get("an") and t - e["t_trigger"] > 30:
            art = "EIN"                                     # von außen ausgeschaltet oder Timer abgelaufen: wieder einschalten (Automatik will sie an)
        else:
            continue
        try:
            schalten(x["ip"], x["ausgang"], True, auto_aus_s=cfg["timer_s"])
            if e is None or art == "EIN":
                eigen[k] = {"t_trigger": t, "t_ein": t}
            else:
                e["t_trigger"] = t
            melde(art, x)
        except Exception as ex:
            melde(art, x, ok=False, fehler=str(ex))
    _zustand_schreiben(daten, zt)
    if aktionen:
        os.makedirs(os.path.join(daten, "bericht"), exist_ok=True)
        tag = datetime.datetime.fromtimestamp(t).date().isoformat()
        with open(os.path.join(daten, "bericht", LOG_PRAEFIX + tag + ".jsonl"), "a", encoding="utf-8") as f:
            for a in aktionen:
                f.write(json.dumps(a, ensure_ascii=False) + "\n")
    return aktionen


def status_ergaenzen(daten, cfg, zt, aktionen, liste):
    """Schreibt den Betrieb („echt“ oder „schatten“) und die letzten Aktionen in die Statusdatei der Automatik."""
    pfad = lastautomatik._pfad_status(daten)
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return
    liste.extend(aktionen)
    del liste[:-30]
    s["betrieb"] = "echt" if cfg["aktiv"] else "schatten"
    s["treiber"] = {"aktiv": cfg["aktiv"], "freigegeben": cfg["freigegeben"], "eigen": sorted(zt["eigen"]), "aktionen": list(liste)}
    s["hinweis"] = ("Echtbetrieb: Die Automatik schaltet die freigegebenen Lasten (Auto-Aus im Gerät, Nachtriggern alle %d s)." % cfg["retrigger_s"]
                    if cfg["aktiv"] else "Schattenbetrieb: Es wird nichts geschaltet.")
    pfad = speicherorte.status_schreibpfad(daten, lastautomatik.STATUS_DATEI)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False)
    os.replace(tmp, pfad)


def durchlauf(daten, z, ereignisse, letzte, zt, liste, live_fn=None, jetzt_fn=None, t=None, schalten=None):
    """Ein Takt: Automatik rechnen (mit Treiber-Zustand), Ergebnis umsetzen, Status ergänzen. Gibt (z, letzte, aktionen) zurück."""
    t = t if t is not None else time.time()
    cfg = konfig_lesen(daten)
    live_fn = live_fn or (lambda d: lasten.live(d, max_alter=5.0))
    gesperrt = set()
    if cfg["aktiv"]:
        gesperrt = {x["schluessel"] for x in lasten.lade(daten)["lasten"] if x["schluessel"] not in cfg["freigegeben"]}
    z, letzte = lastautomatik.schritt(daten, z, ereignisse, letzte, jetzt_fn=jetzt_fn, live_fn=live_fn, t=t, eigen=set(zt["eigen"]), gesperrt=gesperrt)
    try:
        live = live_fn(daten)
    except Exception:
        live = []
    sperre = set()
    try:                                                    # Netzbegrenzung geht vor (eigener Schalter, unabhängig vom Betrieb der Automatik)
        sperre = netzschalten.anwenden(daten, (lastautomatik.status_lesen(daten) or {}).get("entscheidung"), live, t,
                                       eigen=set(zt["eigen"]), wunsch=set(z["virt_an"]) if cfg["aktiv"] else set(), schalten=schalten)
    except Exception as ex:
        print("Fehler beim Umsetzen der Netzbegrenzung:", ex, flush=True)
    aktionen = anwenden(daten, [k for k in z["virt_an"] if k not in sperre], live, zt, t, cfg=cfg, schalten=schalten) if live or zt["eigen"] else []
    status_ergaenzen(daten, cfg, zt, aktionen, liste)
    return z, letzte, aktionen


def main(args):
    import argparse
    ap = argparse.ArgumentParser(prog="emm lasttreiber")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--takt", type=float, default=15.0)
    a = ap.parse_args(args)
    z, letzte, ereignisse, liste = lastautomatik.neuer_zustand(), 0.0, [], []
    lastautomatik.tageszaehler_laden(a.daten, z)          # PV-Energie heute nach einem Neustart nicht verlieren
    zt = zustand_lesen(a.daten)
    aktiv_alt = konfig_lesen(a.daten)["aktiv"]
    print("Lastautomatik mit Treiber (schaltet nur bei aktiv=true und freigegebenen Lasten), Takt %.0f s, Betrieb: %s" % (a.takt, "ECHT" if aktiv_alt else "Schatten"), flush=True)
    while True:
        t0 = time.time()
        try:
            aktiv = konfig_lesen(a.daten)["aktiv"]
            if aktiv != aktiv_alt:                       # Wechsel zwischen Schatten und Echt: ohne die virtuellen Lasten des anderen Betriebs neu beginnen
                z = lastautomatik.neuer_zustand()
                lastautomatik.tageszaehler_laden(a.daten, z)
                aktiv_alt = aktiv
            z, letzte, akt = durchlauf(a.daten, z, ereignisse, letzte, zt, liste)
            for x in akt:
                print("%s %s%s" % (x["art"], x["last"], "" if x["ok"] else " FEHLER: " + x.get("fehler", "")), flush=True)
        except Exception as ex:
            print("Fehler im Durchlauf:", ex, flush=True)
        time.sleep(max(1.0, a.takt - (time.time() - t0)))
