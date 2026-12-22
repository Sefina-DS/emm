"""Transport für Geräte mit HTTP-RPC im Heimnetz (zum Beispiel Shelly Gen2 und neuer). Kennt keinen Hersteller und importiert nichts aus `emm`.

Jedes Gerät hat seine eigene Verbindung, es gibt keinen gemeinsamen Bus (anders als `rs485.py`). Darum ist `get` ohne Sperre und darf aus mehreren Fäden
gleichzeitig laufen. Nur Lesen: ein GET auf einen Pfad, die Antwort ist JSON. Schreiben kommt später und getrennt (Plan, Abschnitt 8).

Fehler sind immer `HttpFehler` mit einem kurzen Text und dem Klassennamen der Ursache in `art` (zum Beispiel `TimeoutError`, `URLError`, `JSONDecodeError`);
die Aufzeichnung schreibt `art` wie bisher als `fehler`.
"""
import json
import re
import urllib.error
import urllib.request

_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:[0-9]{1,5})?$")
_PFAD = re.compile(r"^/[A-Za-z0-9_./?=&:-]{0,200}$")
MAX_BYTES = 256 * 1024


class HttpFehler(Exception):
    def __init__(self, text, art=None):
        super().__init__(text)
        self.art = art or "HttpFehler"


def get(host, pfad, timeout=1.5):
    """GET `http://<host><pfad>`, Rückgabe die ausgewertete JSON-Antwort. Host nur Name oder IP-Adresse, optional mit `:Port` (kein Pfad), Pfad beginnt mit `/`."""
    if not isinstance(host, str) or not _HOST.match(host):
        raise HttpFehler("ungültiger Host %r" % (host,), "ValueError")
    if not isinstance(pfad, str) or not _PFAD.match(pfad) or ".." in pfad:
        raise HttpFehler("ungültiger Pfad %r" % (pfad,), "ValueError")
    try:
        with urllib.request.urlopen("http://%s%s" % (host, pfad), timeout=timeout) as r:
            roh = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise HttpFehler("HTTP %d" % e.code, "HTTPError") from e
    except Exception as e:                                   # Zeitüberschreitung, Verbindung abgelehnt, keine Route, ...
        raise HttpFehler(str(e) or type(e).__name__, type(e).__name__) from e
    if len(roh) > MAX_BYTES:
        raise HttpFehler("Antwort zu groß", "ValueError")
    try:
        return json.loads(roh.decode("utf-8"))
    except ValueError as e:
        raise HttpFehler("keine gültige JSON-Antwort", type(e).__name__) from e
