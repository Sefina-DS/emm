"""Setzt eine Netzbegrenzung (§ 14a) an verknüpften Ein/Aus-Lasten um. Aus, solange `konfig/netzschalten.json` nicht `{"an": true}` sagt.
Ausgeschaltet wird, was die Rechnung `netzgrenze.rechne` mit „aus“ markiert, egal wer es eingeschaltet hat (Ziffer 4.6: die Begrenzung geht vor).
Zurück geschaltet wird nur, was EMM selbst ausgeschaltet hat und was vorher ohne Ausschalt-Timer lief."""
import datetime
import json
import os

from emm.kern import speicherorte
from emm.kern import lasten

LOG_PRAEFIX = "netzschalten_"
MIN_AUS_S = 60.0                    # so lange bleibt eine Last mindestens aus, damit sie nicht flattert
MESSEN_S = 60.0


def _pfad(daten, ordner, name):
    return os.path.join(daten, ordner, name)


def _lesen(pfad):
    try:
        with open(pfad, "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _schreiben(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    speicherorte.ersetze(pfad + ".tmp", pfad)


def eingeschaltet(daten):
    return _lesen(_pfad(daten, "konfig", "netzschalten.json")).get("an") is True


def schalten_setzen(daten, an):
    if not isinstance(an, bool):
        raise ValueError("an: Ja oder Nein erwartet")
    _schreiben(_pfad(daten, "konfig", "netzschalten.json"), {"an": an})


def gemerkt(daten):
    """{Schlüssel: {t, name, zurueck}} der Lasten, die wegen einer Begrenzung aus sind."""
    d = _lesen(_pfad(daten, "bericht", "netzschalten_zustand.json"))
    aus = d.get("aus")
    return aus if isinstance(aus, dict) else {}


def _protokoll(daten, t, **zeile):
    tag = datetime.datetime.fromtimestamp(t).date().isoformat()
    os.makedirs(os.path.join(daten, "bericht"), exist_ok=True)
    with open(_pfad(daten, "bericht", LOG_PRAEFIX + tag + ".jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(zeile, t=t), ensure_ascii=False) + "\n")


def protokoll(daten):
    """Alle Zeilen, älteste zuerst."""
    ordner, erg = os.path.join(daten, "bericht"), []
    try:
        namen = sorted(n for n in os.listdir(ordner) if n.startswith(LOG_PRAEFIX) and n.endswith(".jsonl"))
    except OSError:
        return erg
    for n in namen:
        try:
            with open(os.path.join(ordner, n), "r", encoding="utf-8") as f:
                for z in f:
                    try:
                        erg.append(json.loads(z))
                    except ValueError:
                        continue
        except OSError:
            continue
    return erg


def _timer_laeuft(last, hole):
    """Lief die Last mit Ausschalt-Timer? Im Zweifel ja: Dann schaltet EMM sie nicht von selbst wieder ein."""
    try:
        return bool(hole(last["ip"], "/rpc/Switch.GetStatus?id=%d" % int(last["ausgang"])).get("timer_duration"))
    except Exception:
        return True


def anwenden(daten, ent, live, t, eigen=(), wunsch=(), schalten=None, hole=None):
    """Ein Takt. `ent`: Entscheidung der Lastautomatik mit `netzgrenze`; `live`: Lasten mit Messwerten; `eigen`/`wunsch`: was die Automatik selbst hält
    bzw. will. Gibt die Schlüssel zurück, die die Automatik jetzt nicht einschalten darf."""
    schalten, hole = schalten or lasten._schalten, hole or lasten._hole
    an = eingeschaltet(daten)
    rechnung = (ent or {}).get("netzgrenze")
    if an and isinstance(rechnung, dict) and "fehler" in rechnung:
        return set(gemerkt(daten))                                      # Rechnung gestört: nichts verändern
    teile = rechnung.get("zuteilung", []) if an and isinstance(rechnung, dict) else []
    probe = isinstance(rechnung, dict) and any(q.get("quelle") == "probe" for q in rechnung.get("quellen") or [])
    marke = {"probe": True} if probe else {}
    sperre = {z["last"] for z in teile if z.get("last") and z.get("art") == "aus"}
    karte = {x["schluessel"]: x for x in lasten.lade(daten)["lasten"]}
    karte.update({x["schluessel"]: dict(karte.get(x["schluessel"], {}), **x) for x in live})
    alt = gemerkt(daten)
    aus = dict(alt)

    for k in sorted(sperre):
        x = karte.get(k)
        if x is None or (k in aus and not x.get("an")):
            continue
        if not x.get("an") and k not in eigen and k not in wunsch:
            continue                                                    # ist schon aus
        zurueck = k not in eigen and bool(x.get("an")) and not _timer_laeuft(x, hole)
        try:
            schalten(x["ip"], x["ausgang"], False)
            aus[k] = {"t": t, "name": x["name"], "zurueck": zurueck or aus.get(k, {}).get("zurueck", False)}
            _protokoll(daten, t, art="AUS", name=x["name"], ok=True, **marke)
        except Exception as ex:
            _protokoll(daten, t, art="AUS", name=x["name"], ok=False, fehler=str(ex), **marke)

    for k, m in list(aus.items()):                                      # höchstens eine Last je Takt zurück: schrittweise (Ziffer 4.3)
        if k in sperre or t - m.get("t", 0) < MIN_AUS_S and an:
            continue
        x = karte.get(k)
        if x is None or not m.get("zurueck") or k in wunsch:
            aus.pop(k)                                                  # die Automatik entscheidet selbst, oder vorher lief ein Timer
            continue
        try:
            schalten(x["ip"], x["ausgang"], True)
            aus.pop(k)
            _protokoll(daten, t, art="WIEDER_EIN", name=x["name"], ok=True)
        except Exception as ex:
            _protokoll(daten, t, art="WIEDER_EIN", name=x["name"], ok=False, fehler=str(ex))
        break

    if aus != alt:
        _schreiben(_pfad(daten, "bericht", "netzschalten_zustand.json"), {"aus": aus})
    if an and isinstance(rechnung, dict) and rechnung.get("grenze_w") is not None:
        _messen(daten, ent, live, teile, rechnung["grenze_w"], t, marke)
    return sperre


def _messen(daten, ent, live, teile, grenze_w, t, marke):
    """Nachweis: während einer Begrenzung jede Minute Netzbezug und Verbrauch der verknüpften Geräte."""
    pfad = _pfad(daten, "bericht", "netzschalten_messung.json")
    if t - _lesen(pfad).get("t", 0) < MESSEN_S:
        return
    netz = ent.get("netz_w")                                            # positiv = Einspeisung
    namen = {z.get("last") for z in teile}
    geraete_w = sum(float(x.get("leistung_w") or 0.0) for x in live if x.get("schluessel") in namen and x.get("an"))
    _protokoll(daten, t, art="MESSUNG", grenze_w=grenze_w, bezug_w=None if netz is None else round(max(0.0, -netz)), geraete_w=round(geraete_w), **marke)
    _schreiben(pfad, {"t": t})
