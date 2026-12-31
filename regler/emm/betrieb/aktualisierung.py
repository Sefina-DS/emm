"""Aktualisierung (Release-Plan R1.8): Einstellungen, Anforderungen der Oberfläche und der Hinweis für die Leiste am oberen Rand.

Die Oberfläche läuft als Benutzer `emm` und ändert selbst nichts am System. Sie schreibt nur
  * die Einstellungen nach `/var/lib/emm-update/gui/aktualisierung.json` (der Ordner gehört der Gruppe `emm`, damit die Oberfläche speichern kann; `/etc/emm` bleibt root vorbehalten),
  * Anforderungen („prüfen“, „einspielen“, „zurückrollen“) und Quittungen nach `/var/lib/emm-update/gui/`.
Der Dienst `emm-update` (root, `werkzeuge/update/emm_update_dienst.py`) liest beides und schreibt dort `status.json` (letzter Lauf), `verfuegbar.json`
(gefundene Version), `lauf.json` (läuft gerade) und `dienst.json` (Lebenszeichen). Alles in dieser Datei ist reines Lesen und Schreiben dieser Dateien.

Modi (Voreinstellung `melden`):
  aus          ignorieren: nichts prüfen, nichts anzeigen
  melden       prüfen und nur anzeigen (Kanal wählbar: stable oder beta)
  auto_stable  automatisch einspielen, nur Stable, nur im Zeitfenster
  auto_beta    automatisch einspielen, Beta und Stable, nur im Zeitfenster
"""
import json
import os
import re
import time

from emm import version
from emm.kern import speicherorte

PFAD = "/var/lib/emm-update/gui/aktualisierung.json"
PFAD_ALT = "/etc/emm/aktualisierung.json"                          # bis 0.1.0-beta.3; wird noch gelesen, wenn der neue Pfad fehlt
ZUSTANDSDIR = "/var/lib/emm-update"
MODI = ("aus", "melden", "auto_stable", "auto_beta")
ARTEN = ("pruefen", "einspielen", "zurueckrollen")
ZEIT = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
VORGABE = {"modus": "melden", "kanal": "stable", "fenster_von": "03:00", "fenster_bis": "05:00"}
LEBENSZEICHEN_MAX_S = 180
ERINNERUNG_STUNDEN = (1, 24, 72, 168)


class AktualisierungFehler(Exception):
    pass


def _pfade(zustand=None):
    z = zustand or ZUSTANDSDIR
    return {"status": z + "/status.json", "verfuegbar": z + "/verfuegbar.json", "lauf": z + "/lauf.json", "dienst": z + "/dienst.json", "pruefung": z + "/pruefung.json",
            "gui": z + "/gui", "anforderung": z + "/gui/anforderung.json", "erinnerung": z + "/gui/erinnerung.json", "quittung": z + "/gui/quittung.json"}


def _lies(pfad, vorgabe=None):
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else vorgabe
    except (OSError, ValueError):
        return vorgabe


def _schreibe(pfad, inhalt):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(inhalt, f, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)


# ---- Einstellungen ----

def pruefe(neu):
    """Gibt `(Einstellung, [Fehler])` zurück; unbekannte Schlüssel sind Fehler."""
    e, fehler = dict(VORGABE), []
    if not isinstance(neu, dict):
        return e, ["Ungültige Einstellung"]
    for k, v in neu.items():
        if k not in VORGABE:
            fehler.append("Unbekannte Einstellung: %s" % k)
        elif k == "modus" and v not in MODI:
            fehler.append("Modus: eine von %s" % ", ".join(MODI))
        elif k == "kanal" and v not in ("stable", "beta"):
            fehler.append("Kanal: stable oder beta")
        elif k in ("fenster_von", "fenster_bis") and not (isinstance(v, str) and ZEIT.match(v)):
            fehler.append("%s: Uhrzeit HH:MM" % ("Fenster von" if k == "fenster_von" else "Fenster bis"))
        else:
            e[k] = v
    return e, fehler


def lade(pfad=None):
    """Gültige Einstellung: fehlende oder ungültige Werte der Datei werden durch die Vorgabe ersetzt."""
    if pfad is None and not os.path.exists(PFAD) and os.path.exists(PFAD_ALT):
        pfad = PFAD_ALT
    roh = _lies(pfad or PFAD, {})
    e = dict(VORGABE)
    for k, v in roh.items():
        ok, fehler = pruefe({k: v})
        if not fehler:
            e[k] = ok[k]
    return e


def speichern(neu, pfad=None):
    """Prüft und speichert (auch teilweise Angaben). Gibt `(Einstellung, [Fehler])` zurück; bei Fehlern wird nichts geschrieben."""
    pfad = pfad or PFAD
    if not isinstance(neu, dict):
        return lade(pfad), ["Ungültige Einstellung"]
    _, fehler = pruefe(neu)
    if fehler:
        return lade(pfad), fehler
    e = lade(pfad)
    e.update(neu)
    _schreibe(pfad, e)
    return e, []


def kanal_wirksam(e):
    """Der Kanal, nach dem gesucht wird, oder None bei „aus“."""
    return {"aus": None, "melden": e["kanal"], "auto_stable": "stable", "auto_beta": "beta"}[e["modus"]]


def im_fenster(e, jetzt=None):
    """Liegt `jetzt` im Zeitfenster der Einstellung (auch über Mitternacht)? Von = bis bedeutet ganztägig."""
    t = time.localtime(jetzt if jetzt is not None else time.time())
    m = t.tm_hour * 60 + t.tm_min
    von, bis = (int(e["fenster_von"][:2]) * 60 + int(e["fenster_von"][3:]), int(e["fenster_bis"][:2]) * 60 + int(e["fenster_bis"][3:]))
    if von == bis:
        return True
    return von <= m < bis if von < bis else (m >= von or m < bis)


def dienst_lesepfad(karte):
    """Lebenszeichen des Update-Dienstes: die Kopie im Arbeitsspeicher, wenn es um den echten Zustandsordner geht."""
    if os.path.dirname(karte) != ZUSTANDSDIR:
        return karte
    return speicherorte.neuere(os.path.join(speicherorte.STATUS_ROOT, "update_dienst.json"), karte)


def dienst_schreibpfad(karte):
    if os.path.dirname(karte) != ZUSTANDSDIR:
        return karte
    return speicherorte.root_schreibpfad("update_dienst.json", karte)


# ---- Zustand lesen ----

def zustand(zustand_dir=None, jetzt=None):
    p = _pfade(zustand_dir)
    t = jetzt if jetzt is not None else time.time()
    dienst = _lies(dienst_lesepfad(p["dienst"]), None)
    return {"status": _lies(p["status"], None), "verfuegbar": _lies(p["verfuegbar"], None), "lauf": _lies(p["lauf"], None),
            "pruefung": _lies(p["pruefung"], None), "erinnerung": _lies(p["erinnerung"], None), "quittung": _lies(p["quittung"], None),
            "dienst_lebt": bool(dienst and t - float(dienst.get("ts", 0)) <= LEBENSZEICHEN_MAX_S)}


def hinweis(e, z, aktuell, jetzt=None, konfig_hinweise=None):
    """Der Hinweis für die Leiste oder None: `{"stufe": "info"|"warn"|"fehler", "text", "aktionen": [...]}` (Aktionen: einspielen, erinnern, quittieren, einstellungen)."""
    t = jetzt if jetzt is not None else time.time()
    lauf = z.get("lauf")
    if lauf and lauf.get("laeuft") and t - float(lauf.get("ts", lauf.get("seit", 0))) < 1800:
        return {"stufe": "info", "text": "Aktualisierung läuft. Dienste werden dabei kurz neu gestartet.", "aktionen": []}
    st, qu = z.get("status"), z.get("quittung")
    if st and st.get("ergebnis") in ("zurueckgerollt", "rueckweg_fehlgeschlagen") and not (qu and qu.get("zeit") == st.get("zeit")):
        if st["ergebnis"] == "rueckweg_fehlgeschlagen":
            text = "Die Aktualisierung auf %s ist fehlgeschlagen und der Rückweg ebenfalls. Bitte das System prüfen." % (st.get("nach") or "?")
        else:
            text = "Die Aktualisierung auf %s ist fehlgeschlagen. Es läuft wieder der alte Stand (%s)." % (st.get("nach") or "?", aktuell)
        return {"stufe": "fehler", "text": text, "aktionen": ["quittieren", "einstellungen"]}
    nur_konfig = None
    if konfig_hinweise:
        n = len(konfig_hinweise)
        nur_konfig = {"stufe": "warn", "aktionen": ["einstellungen"], "text": "%s zur Konfiguration: %s%s" % (
            "1 Hinweis" if n == 1 else "%d Hinweise" % n, konfig_hinweise[0], " (und weitere)" if n > 1 else "")}
    if e["modus"] == "aus":
        return nur_konfig
    v = z.get("verfuegbar")
    if not v or not v.get("version"):
        return nur_konfig
    try:
        neuer = version.ist_neuer(v["version"], aktuell) and version.kanal_erlaubt(v["version"], kanal_wirksam(e))
    except ValueError:
        return nur_konfig
    if not neuer:
        return nur_konfig
    er = z.get("erinnerung")
    if er and er.get("version") == v["version"] and t < float(er.get("bis", 0)):
        return nur_konfig
    auto = e["modus"].startswith("auto_")
    text = "Neue Version %s verfügbar (installiert: %s)." % (v["version"], aktuell)
    if auto:
        text += " Sie wird automatisch zwischen %s und %s Uhr eingespielt." % (e["fenster_von"], e["fenster_bis"])
    if konfig_hinweise:
        text += " Außerdem: %d Hinweis%s zur Konfiguration." % (len(konfig_hinweise), "" if len(konfig_hinweise) == 1 else "e")
    return {"stufe": "info", "text": text, "aktionen": ["einspielen", "erinnern", "einstellungen"], "version": v["version"]}


def uebersicht(e=None, zustand_dir=None, jetzt=None, pfad=None, konfig_hinweise=None):
    """Alles, was die Oberfläche braucht."""
    e = e or lade(pfad)
    z = zustand(zustand_dir, jetzt)
    aktuell = version.lese()
    return {"einstellungen": e, "version": aktuell, "kanal": version.kanal(aktuell), "zustand": z, "hinweis": hinweis(e, z, aktuell, jetzt, konfig_hinweise), "konfig_hinweise": list(konfig_hinweise or []),
            "jetzt": jetzt if jetzt is not None else time.time()}


# ---- Anforderungen der Oberfläche ----

def anfordern(art, e, zustand_dir=None, gesperrt=None, jetzt=None):
    """Schreibt eine Anforderung für den Dienst. `gesperrt`: Text des Sperrgrundes oder None. Wirft `AktualisierungFehler`."""
    if art not in ARTEN:
        raise AktualisierungFehler("Unbekannte Anforderung")
    p = _pfade(zustand_dir)
    t = jetzt if jetzt is not None else time.time()
    z = zustand(zustand_dir, t)
    if not z["dienst_lebt"]:
        raise AktualisierungFehler("Der Aktualisierungsdienst (emm-update) läuft nicht oder ist noch nicht eingerichtet")
    if z["lauf"] and z["lauf"].get("laeuft") and t - float(z["lauf"].get("ts", z["lauf"].get("seit", 0))) < 1800:
        raise AktualisierungFehler("Es läuft schon eine Aktualisierung")
    if art == "pruefen" and e["modus"] == "aus":
        raise AktualisierungFehler("Die Aktualisierung ist ausgeschaltet (Modus „aus“)")
    if art in ("einspielen", "zurueckrollen") and gesperrt:
        raise AktualisierungFehler("Gesperrt: %s" % gesperrt)
    ziel = None
    if art == "einspielen":
        v = z["verfuegbar"]
        if not v or not v.get("version"):
            raise AktualisierungFehler("Es ist keine neue Version bekannt (erst prüfen)")
        ziel = v["version"]
    _schreibe(p["anforderung"], {"art": art, "zeit": t, "version": ziel})
    return {"ok": True}


def erinnern(stunden, zustand_dir=None, jetzt=None):
    """„Später erinnern“: Der Hinweis für die jetzt bekannte Version verschwindet für `stunden`."""
    if stunden not in ERINNERUNG_STUNDEN:
        raise AktualisierungFehler("Ungültige Dauer")
    p = _pfade(zustand_dir)
    v = (_lies(p["verfuegbar"], None) or {}).get("version")
    if not v:
        raise AktualisierungFehler("Es ist keine neue Version bekannt")
    t = jetzt if jetzt is not None else time.time()
    _schreibe(p["erinnerung"], {"version": v, "bis": t + stunden * 3600})
    return {"ok": True}


def quittieren(zustand_dir=None):
    p = _pfade(zustand_dir)
    st = _lies(p["status"], None)
    if not st:
        raise AktualisierungFehler("Nichts zu quittieren")
    _schreibe(p["quittung"], {"zeit": st.get("zeit")})
    return {"ok": True}


def anforderung_nehmen(zustand_dir=None):
    """Für den Dienst: liest und löscht die Anforderung der Oberfläche. Gibt das Wörterbuch oder None zurück."""
    p = _pfade(zustand_dir)
    a = _lies(p["anforderung"], None)
    if a is None:
        return None
    try:
        os.remove(p["anforderung"])
    except OSError:
        pass
    return a if a.get("art") in ARTEN else None
