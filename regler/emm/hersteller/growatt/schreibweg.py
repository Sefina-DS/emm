"""Leistung eines Wechselrichters am WLAN-Stick begrenzen (Holding-Register 3, 0 bis 100 %; Growatt Modbus RTU Protocol II V1.24), über die Schreibseite der Firmware.

Am echten Gerät erprobt am 22.12.2026: Ein Befehl kann abgewiesen werden und klappt beim zweiten Mal; die Leistung kommt nach dem Aufheben erst nach etwa 30 s wieder.
Darum: Zurücklesen nach jedem Befehl, bis zu `VERSUCHE` Versuche, mindestens `PAUSE_S` zwischen zwei Befehlen.

Sicherheit (im Code festgelegt):
  * nur Geräte, für die der Betreiber das Begrenzen freigegeben hat (`regelbar` in `anlage.json`, Vorgabe aus); geschrieben wird nur Register 3
  * jede Begrenzung hat eine Dauer; danach, beim Entzug der Freigabe und beim Neustart des Dienstes wird wieder auf 100 % gestellt (`nachlauf`)
  * jeder Befehl steht in `bericht/begrenzen_<Tag>.jsonl`
Ob der Wechselrichter die Vorgabe über einen eigenen Neustart behält, ist nicht belegt."""
import datetime
import json
import os
import re
import urllib.parse
import urllib.request

from emm.kern import speicherorte
from emm.hersteller.growatt import stick

ARTEN = ("einstellung",)
REGISTER = 3
VERSUCHE = 3
PAUSE_S = 1.5
DAUER_MIN_S, DAUER_MAX_S = 60, 86400
_gestartet = set()                                            # Datenordner, deren Altlasten nach dem Dienststart schon zurückgestellt wurden


def _sende(ip, op, wert):
    d = urllib.parse.urlencode({"reg": REGISTER, "val": wert, "type": "16b", "operation": op, "registerType": "H"}).encode()
    with urllib.request.urlopen("http://%s:%d/postCommunicationModbus_p" % (ip, stick.PORT), d, timeout=10) as r:
        return r.read(2000).decode("utf-8", "replace")


def _lies(ip, schlaf):
    for _ in range(VERSUCHE):
        schlaf(PAUSE_S)
        try:
            m = re.search(r"with value (\d+)", _sende(ip, "R", 0))
        except OSError:
            continue
        if m:
            return int(m.group(1))
    return None


def setzen(ip, prozent, schlaf):
    """Stellt Register 3 und liest zurück. True nur, wenn der zurückgelesene Wert stimmt."""
    for _ in range(VERSUCHE):
        schlaf(PAUSE_S)
        try:
            _sende(ip, "W", prozent)
        except OSError:
            continue
        if _lies(ip, schlaf) == prozent:
            return True
    return False


def _pfad(daten):
    return os.path.join(daten, "bericht", "begrenzung.json")


def stand(daten):
    """{Schlüssel: {"ip", "prozent", "bis"}} der Begrenzungen, die EMM gerade gesetzt hat."""
    try:
        with open(_pfad(daten), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _speichere(daten, d):
    os.makedirs(os.path.dirname(_pfad(daten)), exist_ok=True)
    with open(_pfad(daten) + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    speicherorte.ersetze(_pfad(daten) + ".tmp", _pfad(daten))


def _protokoll(daten, t, name, prozent, ok, von):
    try:
        z = {"t": datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds"), "geraet": name, "prozent": prozent, "ok": ok, "von": str(von)}
        os.makedirs(os.path.join(daten, "bericht"), exist_ok=True)
        with open(os.path.join(daten, "bericht", "begrenzen_%s.jsonl" % z["t"][:10]), "a", encoding="utf-8") as f:
            f.write(json.dumps(z, ensure_ascii=False) + "\n")
    except OSError:
        pass                                                  # das Protokoll darf das Aufheben nicht verhindern


def auftrag(art, parameter, k):
    g = k.geraet
    p, dauer = parameter.get("grenze_prozent"), parameter.get("dauer_s")
    if art != "einstellung" or isinstance(p, bool) or not isinstance(p, int) or not 0 <= p <= 100:
        return {"ok": False, "fehler": "grenze_prozent muss eine ganze Zahl von 0 bis 100 sein"}
    if p < 100 and not g.get("regelbar"):
        return {"ok": False, "fehler": "Das Begrenzen ist für dieses Gerät nicht freigegeben"}
    if p < 100 and (isinstance(dauer, bool) or not isinstance(dauer, int) or not DAUER_MIN_S <= dauer <= DAUER_MAX_S):
        return {"ok": False, "fehler": "dauer_s muss zwischen %d und %d liegen" % (DAUER_MIN_S, DAUER_MAX_S)}
    d = stand(k.daten)
    if p < 100:                                               # vor dem Schreiben merken: bricht es ab, stellt der Nachlauf zurück
        d[g["schluessel"]] = {"ip": g["ip"], "prozent": p, "bis": round(k.jetzt() + dauer)}
        _speichere(k.daten, d)
    ok = setzen(g["ip"], p, k.schlaf)
    _protokoll(k.daten, k.jetzt(), g["name"], p, ok, k.von)
    if ok and p == 100 and d.pop(g["schluessel"], None) is not None:
        _speichere(k.daten, d)
    return {"ok": True, "ergebnis": "Grenze %d %%" % p} if ok else {"ok": False, "fehler": "Der Wechselrichter hat die Vorgabe nicht bestätigt"}


def nachlauf(k):
    """Jede Runde: abgelaufene Begrenzungen, entzogene Freigaben und (einmal nach dem Start) alles Offene auf 100 % stellen. Misslingt es, bleibt der Eintrag stehen."""
    d = stand(k.daten)
    erster = k.daten not in _gestartet
    _gestartet.add(k.daten)
    if erster and d:
        for e in d.values():
            e["bis"] = 0
        _speichere(k.daten, d)
    for s, e in list(d.items()):
        g = k.geraete.get(s)
        if k.jetzt() < e.get("bis", 0) and (g is None or g.get("regelbar")):
            continue
        ip = g["ip"] if g else e["ip"]
        ok = setzen(ip, 100, k.schlaf)
        _protokoll(k.daten, k.jetzt(), g["name"] if g else s, 100, ok, "nachlauf")
        if ok:
            d.pop(s)
            _speichere(k.daten, d)
