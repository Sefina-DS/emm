"""Einstellungen des Energy-Watchdogs: Vorgaben, Grenzen und Prüfung (gemeinsam für den Watchdog und die Oberfläche).

Der Watchdog (`werkzeuge/watchdog/energy_watchdog.py`) läuft unabhängig von der Oberfläche und liest `PFAD` bei jedem Durchlauf neu. Die
Oberfläche (Einstellungen -> Watchdog) schreibt die Datei. Weil eine falsche Einstellung den Pi in eine Neustart-Schleife schicken kann, gelten feste
Grenzen: `pruefe` lehnt ungültige Eingaben ab, `lade` ersetzt ungültige Werte in der Datei durch die Vorgabe. Die Datei liegt auf der SD-Karte,
nie auf dem Datenstick (der Watchdog muss auch bei Ausfall des Sticks arbeiten).
"""
import copy
import ipaddress
import json
import os
import re

from emm.kern import speicherorte

PFAD = "/etc/energy-watchdog/einstellungen.json"
ZUSTAND = "/var/lib/energy-watchdog/zustand.json"


def _f(typ, std, name, hilfe, mn=None, mx=None, einheit="", auto=False):
    """`auto`: wird nicht in der Oberfläche gefragt (Schnittstellen erkennt EMM selbst, Pfade stehen fest)."""
    return {"typ": typ, "std": std, "name": name, "hilfe": hilfe, "min": mn, "max": mx, "einheit": einheit, "auto": auto}


# Reihenfolge = Reihenfolge in der Oberfläche
SCHEMA = [
    {"id": "allgemein", "titel": "Allgemein", "felder": [
        ("neustart_erlaubt", _f("bool", True, "Neustart des Pi erlaubt", "Aus: Der Watchdog greift weiter in Dienste ein, startet den Pi aber nie neu (nur Protokoll).")),
        ("trockenlauf", _f("bool", False, "Trockenlauf", "Ein: Es wird nur protokolliert, was getan würde. Nichts wird ausgeführt, nichts neu gestartet.")),
        ("max_neustarts", _f("int", 3, "Höchstens Neustarts hintereinander", "So viele Neustarts ohne zwischenzeitlichen Erfolg, danach nur noch Protokoll (Schutz vor Neustart-Schleife).", 1, 5, "")),
        ("karenz_s", _f("int", 240, "Wartezeit nach dem Booten", "So lange nach dem Start des Pi wird nichts geprüft (WLAN und Datenstick brauchen Zeit).", 60, 900, "s")),
        ("ok_reset_s", _f("int", 1800, "Zähler zurücksetzen nach", "So lange müssen alle Prüfungen in Ordnung sein, bis der Neustart-Zähler auf 0 geht.", 300, 7200, "s")),
    ]},
    {"id": "daten", "titel": "Datenträger (USB-Stick)", "felder": [
        ("aktiv", _f("bool", True, "Prüfung aktiv", "Eingehängt, nicht nur lesbar, Schreib- und Lesetest gelingt.")),
        ("pfad", _f("pfad", "/mnt/emmdata", "Einhängepunkt", "Pfad, unter dem der Datenträger eingehängt ist.", auto=True)),
        ("pruef_s", _f("int", 15, "Prüfabstand", "", 5, 120, "s")),
        ("ausfall_s", _f("int", 90, "Neustart, wenn so lange defekt", "Der Pi wird neu gestartet, wenn der Datenträger so lange ununterbrochen defekt ist.", 30, 900, "s")),
    ]},
    {"id": "daten2", "titel": "Weiterer Datenträger", "felder": [
        ("aktiv", _f("bool", False, "Prüfung aktiv", "Wie der erste Datenträger (eingehängt, nicht nur lesbar, Schreib- und Lesetest), zum Beispiel für eine zweite Platte oder eine Netzfreigabe. Standard: aus.")),
        ("pfad", _f("pfad", "/mnt/daten2", "Einhängepunkt", "Pfad, unter dem der Datenträger eingehängt ist.", auto=True)),
        ("pruef_s", _f("int", 15, "Prüfabstand", "", 5, 120, "s")),
        ("ausfall_s", _f("int", 90, "Neustart, wenn so lange defekt", "Der Pi wird neu gestartet, wenn der Datenträger so lange ununterbrochen defekt ist.", 30, 900, "s")),
    ]},
    {"id": "sd", "titel": "Systemlaufwerk (SD-Karte)", "felder": [
        ("aktiv", _f("bool", False, "Prüfung aktiv", "Nicht nur lesbar, Schreib- und Lesetest im angegebenen Ordner. Knapper Platz wird nur gemeldet, ein Neustart hilft dagegen nicht. Standard: aus.")),
        ("pfad", _f("pfad", "/var/lib/energy-watchdog", "Prüfordner", "Ordner auf dem Systemlaufwerk, in dem getestet wird (muss existieren).", auto=True)),
        ("pruef_s", _f("int", 30, "Prüfabstand", "", 10, 300, "s")),
        ("ausfall_s", _f("int", 90, "Neustart, wenn so lange defekt", "Der Pi wird neu gestartet, wenn das Systemlaufwerk so lange nur lesbar ist oder der Test scheitert.", 30, 900, "s")),
        ("min_frei_mb", _f("int", 500, "Warnung bei weniger freiem Platz", "Nur Protokoll und Anzeige, kein Neustart.", 50, 100000, "MB")),
    ]},
    {"id": "wlan", "titel": "WLAN / Netzwerk", "felder": [
        ("aktiv", _f("bool", True, "Prüfung aktiv", "Prüft, ob das Gateway antwortet. Stufen: WLAN neu verbinden, NetworkManager neu starten, Neustart.")),
        ("schnittstelle", _f("text", "wlan0", "Schnittstelle", "Name der WLAN-Schnittstelle.", auto=True)),
        ("ziel", _f("ip", "", "Ping-Ziel", "Leer = Gateway der Standardroute.")),
        ("pruef_s", _f("int", 5, "Prüfabstand", "", 2, 60, "s")),
        ("schritt1_s", _f("int", 20, "Stufe 1: WLAN neu verbinden nach", "", 10, 300, "s")),
        ("schritt2_s", _f("int", 40, "Stufe 2: NetworkManager neu starten nach", "", 20, 600, "s")),
        ("wiederholung_s", _f("int", 300, "Stufen wiederholen alle", "", 60, 1800, "s")),
        ("neustart_nach_s", _f("int", 3600, "Neustart, wenn so lange kein Netz", "", 600, 28800, "s")),
    ]},
    {"id": "lan", "titel": "LAN-Kabel / Netzwerk", "felder": [
        ("aktiv", _f("bool", False, "Prüfung aktiv", "Wie WLAN, nur für die Kabel-Schnittstelle. Stufen: Verbindung neu aufbauen, NetworkManager neu starten, Neustart. Standard: aus.")),
        ("schnittstelle", _f("text", "eth0", "Schnittstelle", "Name der Netzwerk-Schnittstelle.", auto=True)),
        ("ziel", _f("ip", "", "Ping-Ziel", "Leer = Gateway der Standardroute.")),
        ("pruef_s", _f("int", 5, "Prüfabstand", "", 2, 60, "s")),
        ("schritt1_s", _f("int", 20, "Stufe 1: Verbindung neu aufbauen nach", "", 10, 300, "s")),
        ("schritt2_s", _f("int", 40, "Stufe 2: NetworkManager neu starten nach", "", 20, 600, "s")),
        ("wiederholung_s", _f("int", 300, "Stufen wiederholen alle", "", 60, 1800, "s")),
        ("neustart_nach_s", _f("int", 3600, "Neustart, wenn so lange kein Netz", "", 600, 28800, "s")),
    ]},
    {"id": "tunnel", "titel": "Fernzugang (WireGuard-Tunnel)", "felder": [
        ("aktiv", _f("bool", True, "Prüfung aktiv", "Aus, wenn kein Tunnel verwendet wird. Greift nur ein, wenn das WLAN in Ordnung ist.")),
        ("schnittstelle", _f("text", "wg0", "Schnittstelle", "Name der WireGuard-Schnittstelle.", auto=True)),
        ("pruef_s", _f("int", 30, "Prüfabstand", "", 10, 300, "s")),
        ("dns_s", _f("int", 240, "Stufe 1: DynDNS neu auflösen ab Handshake-Alter", "Normal liegt der Abstand bei etwa 2 Minuten.", 60, 1800, "s")),
        ("wg_neu_s", _f("int", 600, "Stufe 2: Tunnel neu starten ab", "", 120, 7200, "s")),
        ("neustart_nach_s", _f("int", 7200, "Stufe 3: Neustart ab", "", 1800, 43200, "s")),
    ]},
]

REGELN = [          # (Gruppe, kleiner, größer): `kleiner` muss kleiner sein als `größer`
    ("wlan", "schritt1_s", "schritt2_s"), ("wlan", "schritt2_s", "neustart_nach_s"),
    ("lan", "schritt1_s", "schritt2_s"), ("lan", "schritt2_s", "neustart_nach_s"),
    ("tunnel", "dns_s", "wg_neu_s"), ("tunnel", "wg_neu_s", "neustart_nach_s"),
]
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
_PFAD = re.compile(r"^/[A-Za-z0-9_./-]{0,100}$")


def vorgaben():
    return {g["id"]: {k: f["std"] for k, f in g["felder"]} for g in SCHEMA}


def _feld(g, k):
    return dict(next(g2 for g2 in SCHEMA if g2["id"] == g)["felder"])[k]


def _wert(f, v):
    """Prüft einen Wert gegen das Feld; gibt den bereinigten Wert zurück oder wirft ValueError mit der Meldung."""
    t = f["typ"]
    if t == "bool":
        if not isinstance(v, bool):
            raise ValueError("Ja oder Nein erwartet")
        return v
    if t == "int":
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise ValueError("Zahl erwartet")
        try:
            z = int(float(v))
        except ValueError:
            raise ValueError("Zahl erwartet")
        if not f["min"] <= z <= f["max"]:
            raise ValueError("muss zwischen %d und %d %s liegen" % (f["min"], f["max"], f["einheit"]))
        return z
    s = str(v).strip() if v is not None else ""
    if t == "ip":
        if s:
            try:
                ipaddress.IPv4Address(s)
            except ValueError:
                raise ValueError("keine gültige IPv4-Adresse")
        return s
    if t == "pfad":
        if not _PFAD.match(s) or ".." in s:
            raise ValueError("kein gültiger Pfad")
    elif not _NAME.match(s):
        raise ValueError("nur Buchstaben, Ziffern, _ . - (höchstens 15 Zeichen)")
    return s


def zusammenfuehren(basis, neu):
    """Legt `neu` (teilweise erlaubt) über `basis`. Rückgabe: (Konfiguration, [Fehlertexte]); bei Fehlern gilt die Konfiguration nicht."""
    k, fehler = copy.deepcopy(basis), []
    for gid, werte in (neu or {}).items():
        if gid not in k or not isinstance(werte, dict):
            fehler.append("Unbekannter Bereich: %s" % gid)
            continue
        for key, v in werte.items():
            if key not in k[gid]:
                fehler.append("Unbekannte Einstellung: %s.%s" % (gid, key))
                continue
            f = _feld(gid, key)
            try:
                k[gid][key] = _wert(f, v)
            except ValueError as e:
                fehler.append("%s – %s: %s" % (next(g["titel"] for g in SCHEMA if g["id"] == gid), f["name"], e))
    for gid, klein, gross in REGELN:
        if k[gid][klein] >= k[gid][gross]:
            fehler.append("%s: „%s“ muss kleiner sein als „%s“" % (next(g["titel"] for g in SCHEMA if g["id"] == gid), _feld(gid, klein)["name"], _feld(gid, gross)["name"]))
    return k, fehler


def lade(pfad=None):
    """Vollständige, gültige Konfiguration: fehlende oder ungültige Werte der Datei werden durch die Vorgabe ersetzt."""
    k = vorgaben()
    try:
        with open(pfad or PFAD, "r", encoding="utf-8") as fh:
            roh = json.load(fh)
    except (OSError, ValueError):
        return k
    if not isinstance(roh, dict):
        return k
    for g in SCHEMA:
        werte = roh.get(g["id"])
        if not isinstance(werte, dict):
            continue
        for key, f in g["felder"]:
            if key in werte:
                try:
                    k[g["id"]][key] = _wert(f, werte[key])
                except ValueError:
                    pass
    for gid, klein, gross in REGELN:                     # widersprüchliche Stufen: Vorgabe für die ganze Gruppe
        if k[gid][klein] >= k[gid][gross]:
            k[gid] = vorgaben()[gid]
    return erkennen(k)


_ART = {"wlan": "wlan", "lan": "lan", "tunnel": "tunnel"}


def erkennen(k, vorhanden=None):
    """Setzt je Netz-Prüfung die wirklich vorhandene Schnittstelle ein. Gibt es die eingetragene, bleibt sie; fehlt sie ganz (Tunnel gerade unten), bleibt der Eintrag."""
    if vorhanden is None:
        from emm.kern import systemstatus
        vorhanden = systemstatus.schnittstellen()
    for gid, a in _ART.items():
        namen = vorhanden.get(a) or []
        if namen and k[gid]["schnittstelle"] not in namen:
            k[gid]["schnittstelle"] = namen[0]
    return k


def speichern(neu, pfad=None):
    """Prüft und speichert. Rückgabe: (Konfiguration, [Fehler]); bei Fehlern wird nichts geschrieben."""
    pfad = pfad or PFAD
    k, fehler = zusammenfuehren(lade(pfad), neu)
    if fehler:
        return k, fehler
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(k, fh, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)
    return k, []


def schema_json():
    """Schema für die Oberfläche."""
    return [{"id": g["id"], "titel": g["titel"], "felder": [dict(f, key=k) for k, f in g["felder"]]} for g in SCHEMA]


def zustand_lesen(pfad=None):
    try:
        with open(pfad or speicherorte.neuere(os.path.join(speicherorte.STATUS_ROOT, "watchdog.json"), ZUSTAND), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None
