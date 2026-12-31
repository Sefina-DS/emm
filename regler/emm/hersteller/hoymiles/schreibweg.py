"""Leistung eines Hoymiles-Wechselrichters über die OpenDTU begrenzen, in Prozent und nicht dauerhaft.

Quelle: Dokumentation der OpenDTU (Web-API) und Quelltext `WebApi_limit.cpp`, `ActivePowerControlCommand.h` (gelesen am 24.12.2026): `POST /api/limit/config` mit Anmeldung,
Formularfeld `data` = `{"serial", "limit_type", "limit_value"}`; `limit_type` 1 = relativ, nicht dauerhaft. Die Antwort „success“ heißt nur, dass der Befehl angenommen ist.
Ob er wirkt, steht danach in `GET /api/limit/status` (`limit_set_status` "Pending", dann "Ok"). Ob eine Grenze von selbst abläuft, ist nicht dokumentiert. An einem Gerät ist
das Schreiben noch nicht erprobt.

Sicherheit (wie beim Growatt-Stick):
  * nur Geräte, für die der Betreiber das Begrenzen freigegeben hat (`regelbar` in `anlage.json`, Vorgabe aus)
  * jede Begrenzung hat eine Dauer; danach, beim Entzug der Freigabe und beim Neustart des Dienstes wird wieder auf 100 % gestellt (`nachlauf`)
  * jeder Befehl steht in `bericht/begrenzen_<Tag>.jsonl`; das Passwort steht in keiner Meldung"""
import base64
import datetime
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from emm.kern import speicherorte
from emm.kern import zugaenge

ARTEN = ("einstellung",)
REGLER = True                       # darf der Regler als Folger führen
TOTZEIT_S = 30.0                    # so lange wartet der Regler nach einem Eingriff (Annahme, an keinem Gerät gemessen)
DATEI = "begrenzung_opendtu.json"
NICHT_DAUERHAFT_PROZENT = 1
DAUER_MIN_S, DAUER_MAX_S = 60, 86400
PRUEFUNGEN = 10
PRUEF_PAUSE_S = 1.0
PORT = 80
NEUER_VERSUCH_S = 60.0               # nach einem misslungenen Aufheben: nicht jede Runde neu (jeder Versuch hält die anderen Wechselrichter auf)
# Wechselrichter-Firmware, die keine vorübergehende Grenze kann (`fw_build_version`; Tabelle „Inverter Firmware Compatibility“ der Projektseite von OpenDTU-OnBattery, 24.12.2026).
# Die Zahl zu 2.0.4 ist aus der Schreibweise der DTU abgeleitet (10109 = 1.1.9), an keinem Gerät mit 2.0.4 gesehen. Dauerhaft schreiben wäre Verschleiß: nicht tun.
KANN_NICHT = {20004: "2.0.4"}
FIRMWARE_TEXT = "hat die Firmware %s: Sie nimmt keine vorübergehende Grenze an, EMM kann diesen Wechselrichter nicht regeln."
DTU_REGELT = "Die DTU regelt selbst (Dynamic Power Limiter). Dort ausschalten, sonst regeln zwei am selben Wechselrichter."
_gestartet = set()


class OpenDtuFehler(Exception):
    pass


def zugang_schluessel(ip):
    """Die Anmeldung wird am Gateway gespeichert (Fund `http-geraet:<ip>`), nicht je Wechselrichter."""
    return "http-geraet:%s" % ip


def _zugang(daten, ip):
    return zugaenge.lesen(zugang_schluessel(ip), zugaenge.pfad_fuer(daten))


def _anfrage(ip, pfad, zugang, daten=None, timeout=8.0):
    """GET (ohne `daten`) oder POST an die OpenDTU, mit Anmeldung. Gibt das gelesene JSON zurück."""
    kopf = {"Authorization": "Basic " + base64.b64encode(("%s:%s" % zugang).encode("utf-8")).decode("ascii")}
    koerper = None if daten is None else urllib.parse.urlencode({"data": json.dumps(daten)}).encode("ascii")
    req = urllib.request.Request("http://%s:%d%s" % (ip, PORT, pfad), data=koerper, headers=kopf, method="GET" if daten is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(200000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise OpenDtuFehler("Anmeldung abgelehnt" if e.code in (401, 403) else "Antwort %s der OpenDTU" % e.code)
    except (OSError, ValueError):
        raise OpenDtuFehler("Die OpenDTU antwortet nicht")


def setzen(ip, serial, prozent, zugang, schlaf, anfrage=None, typ=NICHT_DAUERHAFT_PROZENT):
    """Stellt die Grenze und wartet, bis die OpenDTU sie als gesetzt meldet. Gibt None oder den Fehlertext zurück."""
    anfrage = anfrage or _anfrage
    try:
        a = anfrage(ip, "/api/limit/config", zugang, {"serial": serial, "limit_type": typ, "limit_value": prozent})
        if not isinstance(a, dict) or a.get("type") != "success":
            return "Die OpenDTU hat den Befehl nicht angenommen"
        for _ in range(PRUEFUNGEN):
            schlaf(PRUEF_PAUSE_S)
            e = (anfrage(ip, "/api/limit/status", zugang) or {}).get(serial) or {}
            ist = e.get("limit_relative")
            if e.get("limit_set_status") == "Ok" and isinstance(ist, (int, float)) and abs(ist - prozent) <= (3 if prozent == 0 else 1):       # manche Wechselrichter melden bei 0 % ihr Minimum
                return None
            if e.get("limit_set_status") == "Failure":
                return "Der Wechselrichter hat die Vorgabe abgewiesen"
    except OpenDtuFehler as ex:
        return str(ex)
    return "Der Wechselrichter hat die Vorgabe nicht bestätigt"


def dtu_regelt_selbst(ip, zugang, anfrage=None):
    """Ist der eigene Leistungsregler der DTU eingeschaltet? Den hat nur die Variante OpenDTU-OnBattery (`GET /api/powerlimiter/status`, Feld `enabled`, am Gerät gelesen
    am 24.12.2026); ohne ihn antwortet die DTU mit 404."""
    try:
        a = (anfrage or _anfrage)(ip, "/api/powerlimiter/status", zugang)
    except OpenDtuFehler:
        return False                                           # nicht vorhanden; ist die DTU nicht erreichbar, scheitert gleich darauf auch der Befehl
    return isinstance(a, dict) and a.get("enabled") is True


def firmware_fehler(ip, serial, zugang, anfrage=None):
    """(Version, die nicht geregelt werden kann, oder None; bekannt ja/nein). Unbekannt heißt: die DTU hat sie noch nicht gelesen oder antwortet nicht."""
    try:
        a = (anfrage or _anfrage)(ip, "/api/devinfo/status?inv=%s" % serial, zugang)
        if not a.get("valid_data"):
            return None, False
        return KANN_NICHT.get(int(a["fw_build_version"])), True
    except (OpenDtuFehler, KeyError, TypeError, ValueError, AttributeError):
        return None, False


def _pfad(daten):
    return os.path.join(daten, "bericht", DATEI)


def stand(daten):
    """{Schlüssel: {"ip", "serial", "prozent", "bis"}} der Begrenzungen, die EMM gerade gesetzt hat."""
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
    zugang = _zugang(k.daten, g["ip"])
    if zugang is None:
        return {"ok": False, "fehler": "Zum Begrenzen fehlt die Anmeldung an der OpenDTU"}
    version = firmware_fehler(g["ip"], g["serial"], zugang)[0] if p < 100 else None
    if version:
        return {"ok": False, "fehler": "%s %s" % (g["name"], FIRMWARE_TEXT % version)}
    if p < 100 and dtu_regelt_selbst(g["ip"], zugang):
        return {"ok": False, "fehler": DTU_REGELT}
    d = stand(k.daten)
    if p < 100:                                               # vor dem Schreiben merken: bricht es ab, stellt der Nachlauf zurück
        d[g["schluessel"]] = {"ip": g["ip"], "serial": g["serial"], "prozent": p, "bis": round(k.jetzt() + dauer)}
        _speichere(k.daten, d)
    fehler = setzen(g["ip"], g["serial"], p, zugang, k.schlaf)
    _protokoll(k.daten, k.jetzt(), g["name"], p, fehler is None, k.von)
    if fehler is None and p == 100 and d.pop(g["schluessel"], None) is not None:
        _speichere(k.daten, d)
    return {"ok": True, "ergebnis": "Grenze %d %%" % p} if fehler is None else {"ok": False, "fehler": fehler}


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
        if k.jetzt() < e.get("naechster", 0) or k.jetzt() < e.get("bis", 0) and (g is None or g.get("regelbar")):
            continue
        zugang = _zugang(k.daten, g["ip"] if g else e["ip"])
        if zugang is None:
            continue
        ip = g["ip"] if g else e["ip"]
        if dtu_regelt_selbst(ip, zugang):                      # ihr Regler setzt die Grenzen jetzt selbst: nicht dazwischenschreiben
            d.pop(s)
            _speichere(k.daten, d)
            continue
        fehler = setzen(ip, g["serial"] if g else e["serial"], 100, zugang, k.schlaf)
        _protokoll(k.daten, k.jetzt(), g["name"] if g else s, 100, fehler is None, "nachlauf")
        if fehler is None:
            d.pop(s)
        else:
            e["naechster"] = k.jetzt() + NEUER_VERSUCH_S
        _speichere(k.daten, d)

    _abschalten(k)


def _abschalten(k):
    from emm.hersteller.hoymiles import abschaltung, ueberwachung          # bauen auf diesem Modul auf
    abschaltung.schritt(k)
    ueberwachung.schritt(k)
