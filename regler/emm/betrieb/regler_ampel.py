"""Tabelle der Oberfläche „Welche Geräte regelt EMM, und geht es?“: je Wechselrichter eine Ampel mit Klartext.

`bereit` sagt, ob der Regler an ein Gerät schreiben könnte (Dienst mit Schreibfreigabe und frischem Status); `zeilen` baut daraus und aus dem Status des Reglers die
Tabelle. Das Modul liest nur Dateien, es sendet nichts und kennt keinen Hersteller.
"""
import glob
import importlib
import json
import os
import time
import tomllib

from emm.betrieb import kommunikator as komm
from emm.betrieb import regler_dienst
from emm.kern import anlage, konfig, verbindungen

KOMM_ORDNER = verbindungen.KOMM_ORDNER
LAUF_BASIS = "/run/emm/kommunikator"
SCHALTER = "/etc/emm/verbindungen.json"
STATUS_MAX_ALTER_S = 60.0
EINRICHTEN_S = 90.0                                            # so lange nach dem Anhaken gilt eine fehlende Freigabe noch nicht als Fehler


def _automatik_an(schalter):
    try:
        with open(schalter, "r", encoding="utf-8") as f:
            return json.load(f).get("aktiv") is True
    except (OSError, ValueError, AttributeError):
        return False


def bereit(geraet, ordner=None, basis=None, jetzt=time.time, schalter=None):
    """`(True, "")`, wenn der Regler an `geraet` schreiben kann, sonst `(False, Klartext)`."""
    for pfad in sorted(glob.glob(os.path.join(ordner or KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
            if not any(g.get("name") == geraet for g in d.get("geraet", [])):
                continue
        except (OSError, ValueError, AttributeError):
            continue
        if d.get("schreiben") is not True:
            if not _automatik_an(schalter or SCHALTER):
                return False, "Schreibfreigabe fehlt, und die automatische Einrichtung der Verbindungen ist an diesem Gerät abgeschaltet."
            return False, "Schreibfreigabe fehlt."
        lauf = d.get("lauf") or os.path.join(basis or LAUF_BASIS, os.path.splitext(os.path.basename(pfad))[0])
        try:
            with open(os.path.join(lauf, "status.json"), "r", encoding="utf-8") as f:
                st = json.load(f)
            if jetzt() - float(st["ts"]) > STATUS_MAX_ALTER_S:
                return False, "Der RS485-Dienst meldet sich nicht mehr."
        except (OSError, ValueError, KeyError, TypeError):
            return False, "Der RS485-Dienst läuft nicht."
        if st.get("schreiben_erlaubt") is not True:
            return False, "Der RS485-Dienst läuft noch ohne Schreibfreigabe (er muss neu starten)."
        return True, ""
    return False, "Für dieses Gerät gibt es noch keinen RS485-Dienst."


def _verbindung(geraet, ordner=None, basis=None):
    """(Laufordner, Treiber, Bauart) des RS485-Dienstes, der das Gerät führt, sonst None."""
    for pfad in sorted(glob.glob(os.path.join(ordner or KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
            g = next((x for x in d.get("geraet", []) if x.get("name") == geraet), None)
        except (OSError, ValueError, AttributeError):
            continue
        if g:
            return d.get("lauf") or os.path.join(basis or LAUF_BASIS, os.path.splitext(os.path.basename(pfad))[0]), g.get("treiber"), g.get("art")
    return None


def _schutz_pfad(daten, geraet):
    return os.path.join(daten, "bericht", "schutz_%s.json" % geraet)


def schutz_stand(daten, geraet, ordner=None):
    """`{"art": "eingebaut"|"einstellbar"|None, "an": True|False|None}`; `an` ist der zuletzt am Gerät gelesene Stand."""
    v = _verbindung(geraet, ordner)
    art, hinweis = None, ""
    if v and v[1]:
        try:
            modul = importlib.import_module("emm.hersteller.%s.schreibweg" % v[1])
            f, h = getattr(modul, "ausfallschutz", None), getattr(modul, "ausfallschutz_hinweis", None)
            art = f(v[2]) if f else None
            hinweis = h(v[2]) if art and h else ""
        except ImportError:
            pass
    an = None
    if art == "einstellbar":
        try:
            with open(_schutz_pfad(daten, geraet), "r", encoding="utf-8") as f:
                an = json.load(f).get("an")
        except (OSError, ValueError, AttributeError):
            pass
    return {"art": art, "an": an if isinstance(an, bool) else None, "hinweis": hinweis}


def schutz_setzen(daten, geraet, an=None, ordner=None, senden=None, jetzt=time.time, bereit_fn=None):
    """Auftrag an den RS485-Dienst: Ausfallschutz lesen (`an=None`) oder schalten. Merkt sich den gelesenen Stand."""
    ok, grund = (bereit_fn or bereit)(geraet)
    v = _verbindung(geraet, ordner)
    if not ok or not v:
        return {"ok": False, "fehler": "Erst das Gerät zum Regeln anhaken. %s" % grund}
    auftrag = {"art": "schutz", "geraet": geraet, "parameter": {} if an is None else {"an": an}, "von": "oberflaeche", "frist_s": 45}
    try:
        erg = (senden or komm.auftrag_senden)(v[0], "schutz-%d" % (int(jetzt() * 1000) % 10**10), auftrag, warte_s=45)
    except TimeoutError:
        return {"ok": False, "fehler": "Keine Antwort vom Dienst"}
    if erg.get("ok") and isinstance(erg.get("an"), bool):
        os.makedirs(os.path.dirname(_schutz_pfad(daten, geraet)), exist_ok=True)
        with open(_schutz_pfad(daten, geraet), "w", encoding="utf-8") as f:
            json.dump({"an": erg["an"], "t": round(jetzt())}, f)
    return erg


def wechselrichter(daten):
    """Die Wechselrichter der Anlage mit dem Namen, unter dem Dienst und Regler sie führen (None: nicht über RS485 angebunden)."""
    liste = anlage.lade(daten).get("wechselrichter") or []
    gruppen = {}
    for w in liste:
        t = anlage.transport_von(w)
        if t.get("art") == "rs485" and t.get("aktiv", True) and t.get("adapter"):
            gruppen.setdefault(t["adapter"], []).append(w.get("art"))
    erg = []
    for w in liste:
        t = anlage.transport_von(w)
        name = None
        if t.get("art") == "rs485" and t.get("aktiv", True) and t.get("adapter"):
            art = w.get("art")
            name = art if gruppen[t["adapter"]].count(art) == 1 else "%s%d" % (art, int(t.get("adresse") or 1))
        erg.append({"geraet": name, "anzeige": w.get("name") or w.get("art") or "Gerät"})
    return erg


def zeilen(daten, cfg=None, jetzt=time.time, bereit_fn=None, schutz_fn=None):
    cfg = cfg or konfig.standard_konfig()
    bereit_fn = bereit_fn or (lambda n: bereit(n, jetzt=jetzt))
    bekannt = {g.name: g for g in cfg.geraete}
    e = regler_dienst.lade(daten)
    st = regler_dienst.status_lesen(daten, jetzt())
    geraete = wechselrichter(daten)
    stand = {g["geraet"]: bereit_fn(g["geraet"]) for g in geraete if g["geraet"] in bekannt}
    wahl = e.get("geraete")
    if wahl is None:                                           # noch nie ausgewählt: es gilt, was schon eine Freigabe hat
        wahl = [n for n, (ok, _) in stand.items() if ok]
    fuehrt = any(n in bekannt and bekannt[n].kann_hauptregler and stand.get(n, (False, ""))[0] for n in wahl)
    frisch = jetzt() - regler_dienst.wahl_zeit(daten) < EINRICHTEN_S
    erg = []
    for g in geraete:
        n = g["geraet"]
        z = {"geraet": n, "anzeige": g["anzeige"], "waehlbar": n in bekannt, "gewaehlt": n in bekannt and n in wahl}
        z["ampel"], z["text"] = _ampel(z, stand.get(n), e["an"], st, fuehrt, frisch)
        z["schutz"] = (schutz_fn or (lambda x: schutz_stand(daten, x)))(n) if z["waehlbar"] else {"art": None, "an": None}
        if z["ampel"] == "gruen" and z["schutz"]["art"] == "einstellbar" and z["schutz"]["an"] is not True:
            z["ampel"], z["text"] = "gelb", z["text"] + " Der Schutz bei Ausfall ist nicht eingeschaltet."
        erg.append(z)
    return erg


def _ampel(z, stand, an, st, fuehrt, frisch):
    n = z["geraet"]
    if not z["waehlbar"]:
        return "grau", "Für dieses Gerät gibt es noch keine Regelung."
    if not z["gewaehlt"]:
        return "grau", "Wird nicht geregelt."
    ok, grund = stand
    if not ok:
        if frisch:
            return "gelb", "Wird eingerichtet (bis zu 1 Minute)."
        return "rot", grund
    if not st or not st.get("lebt"):
        return "rot", "Der Regler-Dienst läuft nicht."
    if not fuehrt:
        return "rot", "Es fehlt ein Gerät, das führen kann: Hybrid oder PRO mit anhaken."
    if not an:
        return "gelb", "Bereit. Der Regler ist aus."
    if st.get("fehler"):
        return "rot", st["fehler"]
    fehler = (st.get("fehler_geraete") or {}).get(n)
    if fehler:
        return "rot", fehler
    if (st.get("erreichbar") or {}).get(n) is False:
        return "rot", "Das Gerät antwortet nicht."
    if n not in (st.get("geraete") or []):
        return "gelb", "Wird gestartet."
    if st.get("zustand") == "notzustand":
        return "rot", "Notzustand: Kein Gerät erfüllt die Bedingungen zum Führen (Akku und Netzmessung). Die Geräte werden heruntergefahren."
    if st.get("zustand") in (None, "start"):
        return "gelb", "Wird beobachtet, die Regelung beginnt gleich."
    return "gruen", "Wird geregelt (führt)." if st.get("haupt") == n else "Wird geregelt (folgt)."
