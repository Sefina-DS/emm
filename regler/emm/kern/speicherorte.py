"""Wo die Rohwerte (Abfragedateien) und die Datenbank liegen. Nur diese Stelle baut Pfade dafür (plaene/PLAN_SPEICHERUNG.md).

Ohne weitere Angabe liegen die Rohwerte wie bisher in `<daten>/poll`, eine Datei je Gerät und Tag. Liegt für den Standard-Datenordner eine Statusdatei
`/run/emm/speicher.json` vor (`{"roh": <Ordner>, "stunden": true|false}`), wird dorthin geschrieben, mit `stunden` eine Datei je Gerät und Stunde.
Gelesen wird immer aus beiden Orten, mit und ohne Stunde, gepackt und ungepackt."""
import datetime
import fnmatch
import json
import os
import re
import time

DATEN = "/mnt/emmdata/data"
STATUS = "/run/emm/speicher.json"
STATUS_RAM = "/run/emm/status"          # flüchtige Statusdateien der Dienste (Benutzer emm); legt tmpfiles an, dazu systemd für Regler und Lastautomatik
STATUS_ROOT = "/run/emm/status-root"    # dasselbe für die Dienste, die als root laufen (eigener Ordner, damit emm dort nichts unterschieben kann)
MERKEN_HOECHSTENS_S = 3600.0            # so selten kommt ein sonst unveränderter Stand zusätzlich auf die Karte
_NAME = re.compile(r"^(?P<art>.+)_(?P<tag>\d{4}-\d{2}-\d{2})(?:_(?P<stunde>\d{2}))?\.jsonl(?P<gz>\.gz)?$")
_status = {"stand": None, "wert": None}


def status():
    """Inhalt der Statusdatei oder None; neu gelesen nur, wenn sie sich geändert hat."""
    try:
        st = os.stat(STATUS)
        stand = (STATUS, st.st_mtime_ns, st.st_size)
        if _status["stand"] != stand:
            with open(STATUS, encoding="utf-8") as f:
                wert = json.load(f)
            _status["stand"], _status["wert"] = stand, wert if isinstance(wert, dict) else None
        return _status["wert"]
    except (OSError, ValueError):
        return None


def _standard(daten):
    return os.path.normpath(daten) == os.path.normpath(DATEN)


def status_schreibpfad(daten, name):
    """Wohin eine Statusdatei geschrieben wird: in den Arbeitsspeicher, damit die Karte nicht alle paar Sekunden beschrieben wird.
    Ohne diesen Ordner (anderer Datenordner, Dienst noch mit alter Unit) wie bisher nach `<daten>/bericht`."""
    if _standard(daten) and os.path.isdir(STATUS_RAM) and os.access(STATUS_RAM, os.W_OK):
        return os.path.join(STATUS_RAM, name)
    return os.path.join(daten, "bericht", name)


def status_lesepfad(daten, name):
    """Die Statusdatei im Arbeitsspeicher, sonst die unter `<daten>/bericht`. Fragt nicht nach Schreibrecht: Leser dürfen nur lesen."""
    ram = os.path.join(STATUS_RAM, name)
    return ram if _standard(daten) and os.path.isfile(ram) else os.path.join(daten, "bericht", name)


def ist_standard(daten):
    return _standard(daten)


def root_schreibpfad(name, sonst, ordner=None):
    """Statusdatei eines root-Dienstes: im Arbeitsspeicher, wenn sich der Ordner dort anlegen lässt, sonst `sonst` (Karte)."""
    ordner = ordner or STATUS_ROOT
    try:
        if os.name == "posix":
            os.makedirs(ordner, mode=0o755, exist_ok=True)
        if os.name == "posix" and os.access(ordner, os.W_OK):
            return os.path.join(ordner, name)
    except OSError:
        pass
    return sonst


def neuere(*pfade):
    """Von mehreren Kopien die zuletzt geschriebene vorhandene; gibt es keine, die letzte genannte."""
    erg, stand = pfade[-1], None
    for p in pfade:
        try:
            m = os.stat(p).st_mtime
        except OSError:
            continue
        if stand is None or m > stand:
            erg, stand = p, m
    return erg


def merken(ram, karte, inhalt, kern=None, hoechstens_s=MERKEN_HOECHSTENS_S, **json_kw):
    """Ein Stand, der oft erneuert wird: immer in den Arbeitsspeicher, auf die Karte nur, wenn sich sein `kern` geändert hat oder die Kopie dort älter als
    `hoechstens_s` ist. `ram` = None oder nicht beschreibbar: wie bisher immer auf die Karte. `kern(inhalt)`: was als Änderung zählt (ohne Zeitstempel)."""
    kern = kern or (lambda d: d)
    im_ram = False
    if ram:
        try:
            _ablegen(ram, inhalt, json_kw)
            im_ram = True
        except OSError:
            pass
    if im_ram:
        try:
            with open(karte, encoding="utf-8") as f:
                alt = json.load(f)
            if kern(alt) == kern(json.loads(json.dumps(inhalt))) and time.time() - os.stat(karte).st_mtime < hoechstens_s:
                return False
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    _ablegen(karte, inhalt, json_kw)
    return True


def _ablegen(pfad, inhalt, json_kw):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = "%s.%d.tmp" % (pfad, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(inhalt, f, **json_kw)
    os.replace(tmp, pfad)


def ersetze(tmp, ziel):
    """`os.replace` mit vorherigem Durchschreiben auf den Datenträger: für Einstellungen und Zustände, die einen Stromausfall überstehen müssen (die Karte
    schreibt sonst nur noch alle paar Minuten). Nicht für häufig erneuerte Dateien."""
    try:
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())
    except OSError:
        pass
    os.replace(tmp, ziel)


def poll_ordner(daten):
    return os.path.join(daten, "poll")


def db_ordner(daten):
    return os.path.join(daten, "db")


def roh_ordner(daten):
    """Ordner mit Rohwerten: zuerst der, in den gerade geschrieben wird, dahinter `<daten>/poll`, falls das ein anderer ist."""
    s = status() if _standard(daten) else None
    erg = [s["roh"]] if s and s.get("roh") else []
    if not erg or os.path.normpath(erg[0]) != os.path.normpath(poll_ordner(daten)):
        erg.append(poll_ordner(daten))
    return erg


def teile(name):
    """(Gerät, Tag, Stunde oder None) eines Dateinamens oder None, wenn es keine Rohdatei ist."""
    m = _NAME.match(name)
    return (m.group("art"), m.group("tag"), m.group("stunde")) if m else None


def dateien(daten, art, tag):
    """Vorhandene Rohdateien eines Geräts an einem Tag, älteste zuerst. `art` darf Platzhalter wie `*` enthalten."""
    erg = []
    for ordner in roh_ordner(daten):
        try:
            namen = os.listdir(ordner)
        except OSError:
            continue
        for n in namen:
            m = _NAME.match(n)
            if m and m.group("tag") == tag and fnmatch.fnmatchcase(m.group("art"), art):
                erg.append((m.group("art"), m.group("stunde") or "", n, os.path.join(ordner, n)))
    return [e[3] for e in sorted(erg)]


def datei(daten, art, tag):
    """Jüngste ungepackte Datei eines Geräts an einem Tag (für „nur das Ende lesen“). Gibt es keine, der übliche Pfad, auch wenn er fehlt."""
    offen = [p for p in dateien(daten, art, tag) if not p.endswith(".gz")]
    return offen[-1] if offen else os.path.join(poll_ordner(daten), "%s_%s.jsonl" % (art, tag))


def tage(daten, art):
    """Tage, zu denen es Rohdateien eines Geräts gibt."""
    erg = set()
    for ordner in roh_ordner(daten):
        try:
            namen = os.listdir(ordner)
        except OSError:
            continue
        for n in namen:
            m = _NAME.match(n)
            if m and m.group("art") == art:
                erg.add(m.group("tag"))
    return erg


def schreib_datei(out, art, zeit):
    """Datei, an die ein Kommunikator eine Zeile anhängt. `out` ist sein Zielordner; beim Standardziel entscheidet die Statusdatei über Ordner und
    Stundenteilung. `zeit`: Sekunden seit 1970 oder ISO-Text `JJJJ-MM-TTThh:...`."""
    text = zeit if isinstance(zeit, str) else datetime.datetime.fromtimestamp(zeit).isoformat()
    s = status() if os.path.normpath(out) == os.path.normpath(poll_ordner(DATEN)) else None
    if not s or not s.get("roh"):
        return os.path.join(out, "%s_%s.jsonl" % (art, text[:10]))
    stunde = "_" + text[11:13] if s.get("stunden") else ""
    return os.path.join(s["roh"], "%s_%s%s.jsonl" % (art, text[:10], stunde))
