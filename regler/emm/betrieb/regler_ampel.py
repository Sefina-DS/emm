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

from emm.betrieb import folger_erzeuger
from emm.betrieb import kommunikator as komm
from emm.betrieb import regler_dienst
from emm.kern import anlage, konfig, netzleistung, verbindungen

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


def bereit(geraet, ordner=None, basis=None, jetzt=time.time, schalter=None, daten=None):
    """`(True, "")`, wenn der Regler an `geraet` schreiben kann, sonst `(False, Klartext)`."""
    if daten is not None:
        erzeuger = folger_erzeuger.bereit(daten, geraet, ordner, basis, jetzt)
        if erzeuger is not None:
            return erzeuger
    if len(_konfigs(geraet, ordner)) > 1:                   # zum Beispiel Kabel und WLAN-Stick: nie zwei, die an dasselbe Gerät senden
        return False, "Das Gerät ist über zwei Verbindungen angebunden. Es darf nur eine geben: erst die andere abschalten."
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
                return False, "Der Dienst für dieses Gerät meldet sich nicht mehr."
        except (OSError, ValueError, KeyError, TypeError):
            return False, "Der Dienst für dieses Gerät läuft nicht."
        if st.get("schreiben_erlaubt") is not True:
            return False, "Der Dienst läuft noch ohne Schreibfreigabe (er muss neu starten)."
        return True, ""
    return False, "Für dieses Gerät gibt es noch keinen Dienst."


def _konfigs(geraet, ordner=None):
    """Alle Verbindungen (Dateien), in denen das Gerät steht."""
    erg = []
    for pfad in sorted(glob.glob(os.path.join(ordner or KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                if any(g.get("name") == geraet for g in tomllib.load(f).get("geraet", [])):
                    erg.append(pfad)
        except (OSError, ValueError, AttributeError):
            continue
    return erg


def _verbindung(geraet, ordner=None, basis=None):
    """(Laufordner, Treiber, Bauart, über das Netz) des Dienstes, der das Gerät führt, sonst None."""
    for pfad in sorted(glob.glob(os.path.join(ordner or KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
            g = next((x for x in d.get("geraet", []) if x.get("name") == geraet), None)
        except (OSError, ValueError, AttributeError):
            continue
        if g:
            return d.get("lauf") or os.path.join(basis or LAUF_BASIS, os.path.splitext(os.path.basename(pfad))[0]), g.get("treiber"), g.get("art"), d.get("transport") == komm.TCP_REGISTER
    return None


TOTZEIT_NETZ_S = 25.0          # über den Netzwerkstick sind Messwerte bis zu dieser Zeit alt: so lange nach einem Eingriff nicht neu rechnen


def totzeit_s(geraet, ordner=None):
    v = _verbindung(geraet, ordner)
    return TOTZEIT_NETZ_S if v and v[3] else 0.0


def _schutz_pfad(daten, geraet):
    return os.path.join(daten, "bericht", "schutz_%s.json" % geraet)


def _schutz_gemerkt(daten, geraet):
    """Der zuletzt am Gerät gelesene Stand: ist der Schutz eingeschaltet?"""
    try:
        with open(_schutz_pfad(daten, geraet), "r", encoding="utf-8") as f:
            return json.load(f).get("an") is True
    except (OSError, ValueError, AttributeError):
        return False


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
            if art and v[3] and not _schutz_gemerkt(daten, geraet):   # über den Netzwerkstick wird die RS485-Buchse nicht angesprochen
                art, hinweis = None, "Nur mit RS485-Kabel. Über den WLAN-Stick würde der Schutz das Gerät abschalten."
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


# ---- Überwachung im Gerätefenster: derselbe Ausfallschutz, ohne das Gerät zum Regeln freizugeben ----

FREIGABE_WARTEN_S = 75.0


def _ueberwachung_name(daten, schluessel):
    """Name, unter dem der Dienst dieses Gerät führt; `None`, wenn es nicht darüber erreichbar ist."""
    liste = anlage.lade(daten).get("wechselrichter") or []
    for w, z in zip(liste, wechselrichter(daten)):
        if w.get("schluessel") == schluessel:
            return None if z.get("erzeuger") else z["geraet"]
    return None


def _ueberwachung_freigabe(daten, geraet, an):
    pfad = os.path.join(daten, "konfig", "ueberwachung.json")
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            liste = set(json.load(f).get("geraete") or [])
    except (OSError, ValueError, AttributeError, TypeError):
        liste = set()
    neu = liste | {geraet} if an else liste - {geraet}
    if neu != liste:
        with open(pfad + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"geraete": sorted(neu)}, f)
        os.replace(pfad + ".tmp", pfad)


def ueberwachung_stand(daten, schluessel, ordner=None):
    """`{"art", "an", "hinweis"}` wie `schutz_stand`, zum Gerät mit diesem Schlüssel."""
    geraet = _ueberwachung_name(daten, schluessel)
    return schutz_stand(daten, geraet, ordner) if geraet else {"art": None, "an": None, "hinweis": ""}


def ueberwachung_setzen(daten, schluessel, an=None, ordner=None, warten_s=FREIGABE_WARTEN_S, schlaf=time.sleep, bereit_fn=None, senden=None):
    """Liest (`an=None`) oder schaltet den Ausfallschutz. Fehlt die Schreibfreigabe, wird sie angefordert und abgewartet; bleibt der Schutz aus, wird sie
    wieder zurückgenommen."""
    geraet = _ueberwachung_name(daten, schluessel)
    if not geraet or schutz_stand(daten, geraet, ordner)["art"] != "einstellbar":
        return {"ok": False, "fehler": "Für dieses Gerät ist keine Überwachung einzustellen"}
    pruefen = bereit_fn or (lambda n: bereit(n, ordner, daten=daten))
    _ueberwachung_freigabe(daten, geraet, True)
    gewartet = 0.0
    while not pruefen(geraet)[0] and gewartet < warten_s:
        schlaf(3.0)
        gewartet += 3.0
    erg = schutz_setzen(daten, geraet, an, ordner, senden=senden, bereit_fn=pruefen)
    if schutz_stand(daten, geraet, ordner)["an"] is not True:
        _ueberwachung_freigabe(daten, geraet, False)
    return erg


def _leitung(w):
    """Woran das Gerät hängt (Adapter oder Netzadresse), None ohne einen Weg, den ein Kommunikator bedient."""
    t = anlage.transport_von(w)
    if not t.get("aktiv", True):
        return None
    if t.get("art") == "rs485" and t.get("adapter"):
        return t["adapter"]
    if t.get("art") == "modbus-tcp" and t.get("host"):
        return "tcp-%s-%s" % (t["host"], t.get("port") or 502)
    return None


def wechselrichter(daten):
    """Die Wechselrichter der Anlage mit dem Namen, unter dem Dienst und Regler sie führen (None: kein Kommunikator bedient sie)."""
    erzeuger = {w["schluessel"] for w, _ in folger_erzeuger.eintraege(daten)}
    liste = anlage.lade(daten).get("wechselrichter") or []
    gruppen = {}
    for w in liste:
        if _leitung(w):
            gruppen.setdefault(_leitung(w), []).append(w.get("art"))
    erg = []
    for w in liste:
        t = anlage.transport_von(w)
        name = None
        if _leitung(w):
            art = w.get("art")
            name = art if gruppen[_leitung(w)].count(art) == 1 else "%s%d" % (art, int(t.get("adresse") or 1))
        z = {"geraet": name, "anzeige": w.get("name") or w.get("art") or "Gerät"}
        if w.get("schluessel") in erzeuger:
            z.update(geraet=w["schluessel"], erzeuger=True)
        if w.get("ip") and netzleistung.weg(daten, w["ip"]) == "gateway":
            z["gateway"] = w["ip"]
        erg.append(z)
    return erg


def zeilen(daten, cfg=None, jetzt=time.time, bereit_fn=None, schutz_fn=None):
    cfg = cfg or konfig.standard_konfig()
    bereit_fn = bereit_fn or (lambda n: bereit(n, jetzt=jetzt, daten=daten))
    bekannt = {g.name: g for g in cfg.geraete}
    e = regler_dienst.lade(daten)
    st = regler_dienst.status_lesen(daten, jetzt())
    geraete = [g for g in wechselrichter(daten) if not g.get("gateway")]          # die stehen als ein Eintrag des Gateways in der Tabelle
    zusatz = {g["geraet"] for g in geraete if g.get("erzeuger")}
    stand = {g["geraet"]: bereit_fn(g["geraet"]) for g in geraete if g["geraet"] in bekannt or g["geraet"] in zusatz}
    wahl = e.get("geraete")
    if wahl is None:                                           # noch nie ausgewählt: es gilt, was schon eine Freigabe hat
        wahl = [n for n, (ok, _) in stand.items() if ok and n not in zusatz]      # Erzeuger nur auf ausdrückliche Auswahl
    fuehrt = any(n in bekannt and konfig.kann_auswahl_fuehren(bekannt[n]) and stand.get(n, (False, ""))[0] for n in wahl)
    frisch = jetzt() - regler_dienst.wahl_zeit(daten) < EINRICHTEN_S
    erg = []
    for g in geraete:
        n = g["geraet"]
        waehlbar = n in bekannt or n in zusatz
        z = {"geraet": n, "anzeige": g["anzeige"], "waehlbar": waehlbar, "gewaehlt": waehlbar and n in wahl}
        z["ampel"], z["text"] = _ampel(z, stand.get(n), e["an"], st, fuehrt, frisch)
        z["haupt"] = n in bekannt and konfig.kann_auswahl_fuehren(bekannt[n])          # regelt selbst gegen das Netz, wird nicht angehakt
        if n in zusatz and not z["gewaehlt"] and stand.get(n) and not stand[n][0]:       # nicht anhakbar: der Grund steht dabei
            z["waehlbar"], z["text"] = False, stand[n][1]
        z["schutz"] = (schutz_fn or (lambda x: schutz_stand(daten, x)))(n) if n in bekannt else {"art": None, "an": None}
        v = _verbindung(n) if n in bekannt else None
        if v and v[3] and _schutz_gemerkt(daten, n):            # vom Kabel auf den Stick gewechselt, der Schutz am Gerät steht noch
            z["ampel"], z["text"] = "rot", "Der Schutz bei Ausfall ist noch eingeschaltet. Über den WLAN-Stick geht das Gerät damit auf Störung: bitte ausschalten."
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
