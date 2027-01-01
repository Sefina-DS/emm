"""Prüft laufend, ob eine von EMM geführte DTU wirklich regelt. Die DTU selbst meldet einen fehlenden Zähler nicht (Quelltext 2026.07.23: sie nimmt still den
Ersatzwert und zeigt den letzten Netzwert weiter an). Nur lesen.

Geprüft wird nur, was EMM eingerichtet hat (`konfig/dtu_fuehrung.json`). Ergebnis: `bericht/meldungen_dtu.json`, die Störungsleiste der Oberfläche zeigt es."""
import json
import os

from emm.hersteller.hoymiles import abschaltung, schreibweg
from emm.hersteller.hoymiles.schreibweg import OpenDtuFehler
from emm.kern import einspeisung, speicherorte

TAKT_S = 30.0
ABRUF_MAX_S = 60.0              # die DTU fragt alle 2 s; eine Minute ohne Abruf ist eine Störung
UEBER_W = 100.0
UEBER_S = 300.0
ERREICHBAR_S = 300.0            # in der Dämmerung wachen Wechselrichter flackernd auf; erst nach so langer Erreichbarkeit zählt eine abgelehnte Grenze
_zuletzt = {}                   # Datenordner -> Zeit der letzten Prüfung
_zu_hoch = {}                   # (Datenordner, IP) -> seit wann
_abgelehnt = {}                 # (Datenordner, IP, Seriennummer) -> seit wann abgelehnt und durchgehend erreichbar


def _lies(daten, ordner, name):
    try:
        with open(os.path.join(daten, ordner, name), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _speichere(daten, ordner, name, d):
    pfad = os.path.join(daten, ordner, name)
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(pfad + ".tmp", pfad)


def merke_fuehrung(daten, ip, url, serials, t, nummer):
    d = _lies(daten, "konfig", "dtu_fuehrung.json")
    d[ip] = {"nummer": nummer, "url": url, "serials": list(serials), "t": t}
    _speichere(daten, "konfig", "dtu_fuehrung.json", d)


def vergiss_fuehrung(daten, ip, vorher):
    """Misslungenes Einrichten: den Stand von davor wiederherstellen."""
    d = _lies(daten, "konfig", "dtu_fuehrung.json")
    if vorher is None:
        d.pop(ip, None)
    else:
        d[ip] = vorher
    _speichere(daten, "konfig", "dtu_fuehrung.json", d)


def pruefen(daten, ip, f, namen, zugang, t, netz=abschaltung.netz_bezug, anfrage=None):
    """Meldungen zu einer geführten DTU. `namen`: {Seriennummer: Name} der Wechselrichter, die geregelt werden sollen."""
    anfrage = anfrage or schreibweg._anfrage
    erg = []

    def melde(text, stufe="stoerung"):
        erg.append({"stufe": stufe, "text": text})

    try:
        m = anfrage(ip, "/api/powermeter/config", zugang)
        l = anfrage(ip, "/api/powerlimiter/config", zugang)
        grenzen = anfrage(ip, "/api/limit/status", zugang)
        werte = (m.get("http_json") or {}).get("values") or [{}]
        url = (werte[0].get("http_request") or {}).get("url")
        if not m.get("enabled") or m.get("source") != 3 or url != f["url"]:
            melde("Die DTU nutzt EMM nicht mehr als Stromzähler, sie regelt nicht nach EMM. Unter Geräte „DTU von EMM führen lassen“ erneut ausführen.")
        gefuehrt = {str(i.get("serial")) for i in l.get("inverters") or [] if i.get("is_governed")}
        if not l.get("enabled"):
            melde("Der Limiter der DTU ist ausgeschaltet, es wird nicht geregelt. Unter Geräte „DTU von EMM führen lassen“ erneut ausführen.")
        else:
            for s, name in namen.items():
                if s in f["serials"] and s not in gefuehrt:
                    melde("Die DTU regelt %s nicht mehr. Unter Geräte „DTU von EMM führen lassen“ erneut ausführen." % name)
        abgelehnt = {s for s in namen if (grenzen.get(s) or {}).get("limit_set_status") == "Failure"}
        erreichbar = set()
        if abgelehnt:
            live = anfrage(ip, "/api/livedata/status", zugang)
            erreichbar = {str(i.get("serial")) for i in live.get("inverters") or [] if i.get("reachable")}
        for s, name in namen.items():
            if s in abgelehnt and s in erreichbar:
                if t - _abgelehnt.setdefault((daten, ip, s), t) >= ERREICHBAR_S:
                    melde("%s nimmt die Grenze der DTU nicht an." % name)
            else:
                _abgelehnt.pop((daten, ip, s), None)
    except (OpenDtuFehler, AttributeError, TypeError, IndexError):
        melde("Die DTU antwortet nicht oder lehnt die Anmeldung ab. Strom, WLAN und Passwort der DTU prüfen.")
    abruf = _lies(daten, *os.path.split(speicherorte.status_lesepfad(daten, "netzabruf.json"))).get(ip, 0)
    if t - max(abruf, f.get("t", 0)) > ABRUF_MAX_S:
        melde("Die DTU holt den Zählerwert nicht ab, sie drosselt auf den Ersatzwert. Prüfen, ob EMM noch unter derselben Adresse erreichbar ist (%s)." % f["url"])
    bezug = netz(daten, t)
    erlaubt = einspeisung.wirksam_w(daten, t)
    if bezug is None:
        melde("EMM hat keinen frischen Netzwert, die DTU drosselt auf den Ersatzwert. Netzzähler prüfen.")
    if bezug is not None and erlaubt < einspeisung.KEINE_GRENZE_W and -bezug > erlaubt + UEBER_W:
        if t - _zu_hoch.setdefault((daten, ip), t) >= UEBER_S:
            melde("Seit Minuten wird mehr eingespeist als erlaubt (%d W statt höchstens %d W), die DTU regelt das nicht weg." % (-bezug, erlaubt))
    else:
        _zu_hoch.pop((daten, ip), None)
    return erg


def schritt(k):
    fuehrung = _lies(k.daten, "konfig", "dtu_fuehrung.json")
    t = k.jetzt()
    if not fuehrung or t - _zuletzt.get(k.daten, 0) < TAKT_S:
        return
    _zuletzt[k.daten] = t
    meldungen = []
    for ip, f in fuehrung.items():
        namen = {str(g["serial"]): g["name"] for g in k.geraete.values() if g["ip"] == ip and g.get("regelbar")}
        zugang = schreibweg._zugang(k.daten, ip)
        if namen and zugang is not None:                       # Freigabe entzogen oder DTU entfernt: nichts zu überwachen
            meldungen += pruefen(k.daten, ip, f, namen, zugang, t)
    _speichere(k.daten, *os.path.split(speicherorte.status_schreibpfad(k.daten, "meldungen_dtu.json")), {"t": t, "meldungen": meldungen})
