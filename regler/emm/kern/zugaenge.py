"""Zugangsdaten (Benutzer und Passwort) für Geräte, die sich anmelden müssen (zum Beispiel OpenDTU, Shelly mit Passwort), je Gerät (Schlüssel des Geräteregisters).

Bewusst NICHT in den gesicherten Ordnern: Die Sicherung (NAS) nimmt `poll`, `bericht` und `konfig`; die Zugangsdaten liegen in einem eigenen Unterordner des Datenordners
(`<Datenordner>/zugaenge/geraetezugaenge.json`, Ordner 700, Datei 600), den der Dienst der Oberfläche beschreiben kann (`/etc/emm` gehört root und geht nicht). Die Oberfläche kann Zugangsdaten setzen, prüfen lassen und löschen, aber nie lesen: `gesetzt` liefert nur Benutzername und „gesetzt“,
das Passwort bekommt allein ein Dienst über `lesen`. Das Passwort steht nie in einer Antwort, einem Protokoll oder einer Fehlermeldung."""
import json
import os
import threading

from emm.kern import speicherorte

UNTERORDNER = "zugaenge"
DATEI = "geraetezugaenge.json"
_lock = threading.Lock()


class ZugangFehler(Exception):
    pass


def pfad_fuer(daten):
    """Pfad der Datei zu einem Datenordner."""
    return os.path.join(daten, UNTERORDNER, DATEI)


def _lade(pfad):
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _speichere(d, pfad):
    os.makedirs(os.path.dirname(pfad), mode=0o700, exist_ok=True)
    tmp = pfad + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)


def _text(wert, name, mx):
    if not isinstance(wert, str) or not 1 <= len(wert) <= mx or any(ord(c) < 32 for c in wert):
        raise ZugangFehler("%s: 1 bis %d Zeichen, keine Steuerzeichen" % (name, mx))
    return wert


def setzen(schluessel, benutzer, passwort, pfad):
    schluessel = _text(schluessel, "Gerät", 200)
    benutzer, passwort = _text(benutzer, "Benutzer", 64), _text(passwort, "Passwort", 200)
    with _lock:
        d = _lade(pfad)
        d[schluessel] = {"benutzer": benutzer, "passwort": passwort}
        _speichere(d, pfad)


def gesetzt(schluessel, pfad):
    """`{"gesetzt": bool, "benutzer": Name oder None}`; nie das Passwort."""
    e = _lade(pfad).get(schluessel)
    if isinstance(e, dict) and e.get("benutzer") and e.get("passwort"):
        return {"gesetzt": True, "benutzer": e["benutzer"]}
    return {"gesetzt": False, "benutzer": None}


def lesen(schluessel, pfad):
    """(Benutzer, Passwort) oder `None`. Nur für Dienste, die sich am Gerät anmelden."""
    e = _lade(pfad).get(schluessel)
    if isinstance(e, dict) and e.get("benutzer") and e.get("passwort"):
        return e["benutzer"], e["passwort"]
    return None


def loeschen(schluessel, pfad):
    with _lock:
        d = _lade(pfad)
        if d.pop(schluessel, None) is not None:
            _speichere(d, pfad)
