"""Anmeldung an der Oberfläche: ohne Anmeldung nur lesen, mit Anmeldung einstellen und schalten.

Ein Benutzer (`emm`) mit einem Standardpasswort, das in der Oberfläche geändert werden kann. Solange nichts geändert wurde, gibt es keine Datei. Das geänderte Passwort
liegt nur als Prüfwert (PBKDF2 mit eigenem Salz) in `<Datenordner>/zugaenge/anmeldung.json` (Datei 600, nicht in der Sicherung). Passwort vergessen: diese Datei löschen,
dann gilt wieder das Standardpasswort.

Zwei Arten von Sitzungen: ohne „angemeldet bleiben“ nur im Speicher (endet nach 12 Stunden oder mit einem Neustart der Oberfläche); mit „angemeldet bleiben“ dauerhaft
in `zugaenge/sitzungen.json` (nur Prüfsummen der Kennzeichen, Datei 600). Diese übersteht Neustarts und Updates und verlängert sich bei jeder Nutzung. Das Gerät wird
am Cookie des Browsers erkannt, nicht an IP oder MAC (die ändern sich oder sind hinter Router und Tunnel nicht sichtbar).

Der Passwortschutz lässt sich bewusst abschalten (angemeldet, mit Rückfrage in der Oberfläche). Dann gilt die Datei `zugaenge/anmeldung_aus`: jeder im Netz darf ändern und schalten, bis er
wieder eingeschaltet wird. Das bleibt über Neustarts und Updates so."""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from emm.kern import speicherorte

BENUTZER = "emm"
STANDARD_PASSWORT = "emm@2026"
MIN_LAENGE = 8
RUNDEN = 200_000
SITZUNG_S = 12 * 3600
DAUER_S = 400 * 86400       # länger behalten Browser ein Cookie nicht; jede Nutzung verlängert wieder auf diese Dauer
DAUER_HOECHSTENS = 50       # gemerkte Browser
FEHLVERSUCHE = 5            # so viele falsche Versuche einer Adresse ...
SPERRE_S = 60.0             # ... dann so lange nichts mehr
COOKIE = "emm_sitzung"

_sitzungen = {}             # Kennzeichen -> Ablauf (monotone Uhr)
_fehler = {}                # Adresse -> (Anzahl, gesperrt bis)
_lock = threading.Lock()


class AnmeldeFehler(Exception):
    pass


def pfad_fuer(daten):
    return os.path.join(daten, "zugaenge", "anmeldung.json")


def _aus_pfad(daten):
    return os.path.join(daten, "zugaenge", "anmeldung_aus")


def abgeschaltet(daten):
    return os.path.isfile(_aus_pfad(daten))


def schutz_setzen(daten, aktiv):
    pfad = _aus_pfad(daten)
    if aktiv:
        try:
            os.remove(pfad)
        except FileNotFoundError:
            pass
    else:
        _schreiben(pfad, {"seit": time.strftime("%Y-%m-%d %H:%M")})


def _gespeichert(daten):
    """Der gespeicherte Eintrag, None wenn es keinen gibt. Eine unlesbare oder kaputte Datei lässt NICHT das Standardpasswort gelten."""
    try:
        with open(pfad_fuer(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
        return {"salz": bytes.fromhex(d["salz"]), "wert": bytes.fromhex(d["wert"]), "runden": int(d["runden"])}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        raise AnmeldeFehler("Die Anmeldedatei ist nicht lesbar. Zum Zurücksetzen die Datei zugaenge/anmeldung.json im Datenordner löschen.")


def ist_standard(daten):
    return _gespeichert(daten) is None


def passwort_richtig(daten, passwort):
    g = _gespeichert(daten)
    p = str(passwort or "").encode("utf-8")
    if g is None:
        return hmac.compare_digest(p, STANDARD_PASSWORT.encode("utf-8"))
    return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", p, g["salz"], g["runden"]), g["wert"])


def _sitzungen_pfad(daten):
    return os.path.join(daten, "zugaenge", "sitzungen.json")


def _dauer_lesen(daten):
    try:
        with open(_sitzungen_pfad(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
        return {k: float(v) for k, v in d.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}                                   # unlesbar: dann ist eben niemand gemerkt


def _schreiben(pfad, inhalt):
    os.makedirs(os.path.dirname(pfad), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(pfad + ".neu", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(inhalt, f)
    speicherorte.ersetze(pfad + ".neu", pfad)


def _marke(kennzeichen):
    return hashlib.sha256(kennzeichen.encode("utf-8")).hexdigest()


def anmelden(daten, benutzer, passwort, adresse="", bleiben=False, uhr=time.monotonic):
    """Gibt das Sitzungskennzeichen zurück oder wirft AnmeldeFehler."""
    with _lock:
        anzahl, bis = _fehler.get(adresse, (0, 0.0))
        if uhr() < bis:
            raise AnmeldeFehler("Zu viele falsche Versuche. Bitte eine Minute warten.")
    if str(benutzer or "").strip().lower() != BENUTZER or not passwort_richtig(daten, passwort):
        with _lock:
            anzahl, _ = _fehler.get(adresse, (0, 0.0))
            anzahl += 1
            _fehler[adresse] = (0, uhr() + SPERRE_S) if anzahl >= FEHLVERSUCHE else (anzahl, 0.0)
        raise AnmeldeFehler("Benutzer oder Passwort ist falsch.")
    kennzeichen = secrets.token_urlsafe(32)
    with _lock:
        _fehler.pop(adresse, None)
        for k, ablauf in list(_sitzungen.items()):
            if ablauf < uhr():
                del _sitzungen[k]
        if bleiben:
            d = {k: v for k, v in _dauer_lesen(daten).items() if v > time.time()}
            d[_marke(kennzeichen)] = time.time() + DAUER_S
            _schreiben(_sitzungen_pfad(daten), dict(sorted(d.items(), key=lambda x: x[1])[-DAUER_HOECHSTENS:]))
        else:
            _sitzungen[kennzeichen] = uhr() + SITZUNG_S
    return kennzeichen


def gueltig(daten, kennzeichen, uhr=time.monotonic):
    if not kennzeichen:
        return False
    with _lock:
        if _sitzungen.get(kennzeichen, 0.0) > uhr():
            return True
        return _dauer_lesen(daten).get(_marke(kennzeichen), 0.0) > time.time()


def verlaengern(daten, kennzeichen):
    """Bei Nutzung: eine gemerkte Anmeldung läuft wieder die volle Dauer (geschrieben höchstens einmal am Tag). True, wenn das Cookie erneuert werden soll."""
    with _lock:
        d = _dauer_lesen(daten)
        m = _marke(kennzeichen)
        if d.get(m, 0.0) <= time.time():
            return False
        if d[m] < time.time() + DAUER_S - 86400:
            d[m] = time.time() + DAUER_S
            try:
                _schreiben(_sitzungen_pfad(daten), d)
            except OSError:
                pass
        return True


def abmelden(daten, kennzeichen):
    with _lock:
        _sitzungen.pop(kennzeichen, None)
        d = _dauer_lesen(daten)
        if kennzeichen and d.pop(_marke(kennzeichen), None) is not None:
            _schreiben(_sitzungen_pfad(daten), d)


def aendern(daten, alt, neu, behalten=None):
    """Neues Passwort setzen. Alle anderen Sitzungen enden."""
    if not passwort_richtig(daten, alt):
        raise AnmeldeFehler("Das bisherige Passwort ist falsch.")
    neu = str(neu or "")
    if len(neu) < MIN_LAENGE or len(neu) > 200:
        raise AnmeldeFehler("Das neue Passwort braucht mindestens %d Zeichen." % MIN_LAENGE)
    if neu == STANDARD_PASSWORT:
        raise AnmeldeFehler("Bitte ein anderes Passwort als das Standardpasswort wählen.")
    salz = secrets.token_bytes(16)
    eintrag = {"salz": salz.hex(), "runden": RUNDEN, "wert": hashlib.pbkdf2_hmac("sha256", neu.encode("utf-8"), salz, RUNDEN).hex()}
    _schreiben(pfad_fuer(daten), eintrag)
    with _lock:
        for k in list(_sitzungen):
            if k != behalten:
                del _sitzungen[k]
        d = _dauer_lesen(daten)
        if d:
            m = _marke(behalten or "")
            _schreiben(_sitzungen_pfad(daten), {m: d[m]} if m in d else {})
