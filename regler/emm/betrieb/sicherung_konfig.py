"""Einstellungen der EMM-Sicherung (Energy Management Monitor): Vorgaben, Prüfung, Zugangsdaten und Zustand.

Die Sicherung schiebt die Daten einer Anlage nachts auf eine Synology-NAS (File Station über QuickConnect oder eigene Adresse). Der Dienst
(`werkzeuge/sicherung/emm_sicherung.py`) und die Oberfläche (Einstellungen -> Sicherung) teilen sich diese Datei. Das Passwort steht NICHT in der
Konfiguration, sondern allein in `ZUGANG` (Rechte 600): Es wird nie angezeigt, nie protokolliert und nie mitgesichert (die Datei liegt außerhalb
des Datenordners). Konfiguration, Zugang und Zustand liegen auf der SD-Karte, nicht auf dem Datenstick.
"""
import copy
import ipaddress
import json
import os
import re

PFAD = "/etc/emm/sicherung.json"
ZUGANG = "/etc/emm/zugang.json"
ZUSTANDSDIR = "/var/lib/emm-sicherung"
ZUSTAND = ZUSTANDSDIR + "/zustand.json"
JETZT = ZUSTANDSDIR + "/jetzt"


def _f(typ, std, name, hilfe):
    return {"typ": typ, "std": std, "name": name, "hilfe": hilfe, "min": None, "max": None, "einheit": ""}


SCHEMA = [
    {"id": "allgemein", "titel": "Allgemein", "felder": [
        ("aktiv", _f("bool", False, "Sicherung aktiv", "Aus: Es wird nichts übertragen. „Jetzt sichern“ geht trotzdem, sobald die NAS-Angaben stimmen.")),
        ("anlage", _f("name", "anlage", "Anlagen-ID", "Name des Unterordners auf der NAS, z. B. anlage1. Jede Installation braucht eine eigene ID.")),
        ("uhrzeit", _f("zeit", "04:00", "Uhrzeit", "Täglich ab dieser Uhrzeit (HH:MM). Schlägt der Versuch fehl, wird er alle 30 Minuten wiederholt.")),
        ("ordner", _f("liste", "poll,bericht,konfig", "Ordner", "Unterordner des Datenordners, durch Komma getrennt.")),
        ("datenpfad", _f("pfad", "/mnt/emmdata/data", "Datenordner", "Ordner auf dem Pi, der die oben genannten Unterordner enthält.")),
    ]},
    {"id": "nas", "titel": "Synology-NAS", "felder": [
        ("quickconnect_id", _f("qc", "", "QuickConnect-ID", "Die ID aus Systemsteuerung -> Externer Zugang -> QuickConnect.")),
        ("adresse", _f("adresse", "", "Eigene Adresse (optional)", "Statt QuickConnect, z. B. https://name.synology.me:5001. Leer lassen für QuickConnect.")),
        ("benutzer", _f("benutzer", "emm-standart", "Benutzer", "Standard: emm-standart. Für eine Anlage mit eigenem Zugang hier einen anderen Benutzer eintragen. Das Passwort steht unten.")),
        ("zielordner", _f("pfad", "/EMM-Sicherung/EMM-Standart", "Zielordner", "Gemeinsamer Ordner und Unterordner auf der NAS. Darunter legt der Pi den Ordner der Anlagen-ID an.")),
        ("zertifikat_pruefen", _f("bool", True, "Zertifikat prüfen", "Nur ausschalten, wenn die NAS ein selbst signiertes Zertifikat hat und die Verbindung sonst scheitert.")),
    ]},
]

_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_PFAD = re.compile(r"^/[A-Za-z0-9_./ -]{0,150}$")
_QC = re.compile(r"^[A-Za-z0-9-]{0,40}$")
_ZEIT = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_HOST = re.compile(r"^(https?)://([A-Za-z0-9.-]{1,100})(:(\d{1,5}))?$")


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
    s = str(v).strip() if v is not None else ""
    if t in ("name", "benutzer"):
        if not _NAME.match(s):
            raise ValueError("nur Buchstaben, Ziffern, _ . - (höchstens 40 Zeichen)")
    elif t == "zeit":
        if not _ZEIT.match(s):
            raise ValueError("Uhrzeit im Format HH:MM erwartet")
    elif t == "qc":
        if not _QC.match(s):
            raise ValueError("nur Buchstaben, Ziffern und Bindestrich")
    elif t == "pfad":
        if not _PFAD.match(s) or ".." in s or s.endswith("/") and len(s) > 1:
            raise ValueError("kein gültiger Pfad (beginnt mit /, ohne .. und ohne Schrägstrich am Ende)")
    elif t == "liste":
        teile = [x.strip() for x in s.split(",") if x.strip()]
        if not teile or len(teile) > 20 or not all(_NAME.match(x) for x in teile):
            raise ValueError("Ordnernamen durch Komma getrennt (nur Buchstaben, Ziffern, _ . -)")
        return ",".join(teile)
    elif t == "adresse":
        if s:
            m = _HOST.match(s)
            if not m or (m.group(4) and not 1 <= int(m.group(4)) <= 65535):
                raise ValueError("Adresse im Format https://name:port erwartet")
            if m.group(1) == "http":
                try:
                    if not ipaddress.ip_address(m.group(2)).is_loopback:
                        raise ValueError("")
                except ValueError:
                    raise ValueError("ohne Verschlüsselung (http) ist nur die eigene Adresse 127.0.0.1 erlaubt")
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
    return k


def _schreiben(pfad, inhalt, modus=0o644):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, modus)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(inhalt, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, pfad)


def speichern(neu, pfad=None):
    """Prüft und speichert. Rückgabe: (Konfiguration, [Fehler]); bei Fehlern wird nichts geschrieben."""
    pfad = pfad or PFAD
    k, fehler = zusammenfuehren(lade(pfad), neu)
    if fehler:
        return k, fehler
    _schreiben(pfad, k)
    return k, []


def schema_json():
    return [{"id": g["id"], "titel": g["titel"], "felder": [dict(f, key=k) for k, f in g["felder"]]} for g in SCHEMA]


# ---- Zugangsdaten (Passwort) ----

def zugang_setzen(passwort, pfad=None):
    """Speichert das Passwort in einer Datei mit Rechten 600. Wirft ValueError bei ungültigem Passwort."""
    if not isinstance(passwort, str) or not 1 <= len(passwort) <= 200 or any(ord(c) < 32 for c in passwort):
        raise ValueError("Passwort: 1 bis 200 Zeichen, keine Steuerzeichen")
    _schreiben(pfad or ZUGANG, {"passwort": passwort}, 0o600)


def zugang_lesen(pfad=None):
    """Das Passwort oder None. Nur für den Dienst; die Oberfläche gibt es nie weiter."""
    try:
        with open(pfad or ZUGANG, "r", encoding="utf-8") as fh:
            p = json.load(fh).get("passwort")
    except (OSError, ValueError, AttributeError):
        return None
    return p if isinstance(p, str) and p else None


def zugang_gesetzt(pfad=None):
    return zugang_lesen(pfad) is not None


# ---- Zustand und Auslöser ----

def zustand_lesen(pfad=None):
    try:
        with open(pfad or ZUSTAND, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def jetzt_anfordern(pfad=None):
    pfad = pfad or JETZT
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as fh:
        fh.write("1")
