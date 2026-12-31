"""Angebundene Cloud-Konten: die Cloud ist ein Gateway, hinter dem die Geräte stehen. Bisher nur Anker.

`konfig/cloud.json` hält die Angaben ohne Geheimnis (E-Mail, Land, Anlagen), das Passwort liegt wie die Gerätezugänge in `zugaenge` (Datei 600). Die zuletzt
gelesenen Werte stehen in `cloud/anker.json`; Oberfläche und Abfragedienst teilen sie sich, damit die Cloud höchstens einmal je `MAX_ALTER_S` gefragt wird.
Es wird nur gelesen. Die Cloud liefert etwa einmal je Minute neue Werte und ist deshalb nur zur Anzeige da, nie zum Regeln."""
import json
import os
import re
import threading
import time

from emm.kern import speicherorte, treiberregister, zugaenge

ANBIETER = {"anker": "Anker SOLIX"}
ZUGANG = "cloud:anker"
MAX_ALTER_S = 55.0
ZU_ALT_S = 300.0              # ältere Werte gelten nicht mehr als Messung
_lock = threading.Lock()


class CloudKontoFehler(Exception):
    pass


def _datei(daten, *teile):
    return os.path.join(daten, *teile)


def _lies(pfad):
    try:
        with open(pfad, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _schreibe(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = "%s.%d.tmp" % (pfad, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)


def _werte_ram(daten):
    return os.path.join(speicherorte.STATUS_RAM, "cloud_anker.json") if speicherorte.ist_standard(daten) and os.path.isdir(speicherorte.STATUS_RAM) else None


def _werte_pfad(daten):
    """Die zuletzt gelesenen Werte: die neuere der Kopien im Arbeitsspeicher und auf der Karte."""
    karte, ram = _datei(daten, "cloud", "anker.json"), _werte_ram(daten)
    return speicherorte.neuere(ram, karte) if ram else karte


def _werte_schreiben(daten, stand):
    def kern(d):
        return sorted((sn, g.get("name"), g.get("modell"), g.get("art"), g.get("pv_eingaenge"), g.get("kapazitaet_kwh")) for sn, g in (d.get("geraete") or {}).items())
    speicherorte.merken(_werte_ram(daten), _datei(daten, "cloud", "anker.json"), stand, kern=kern, ensure_ascii=False)


def konto(daten):
    """{"email", "land", "anlagen"} oder None."""
    k = _lies(_datei(daten, "konfig", "cloud.json")).get("anker")
    return k if isinstance(k, dict) and k.get("email") else None


def _cloud():
    m = treiberregister.dienst("anker-cloud")
    if m is None:
        raise CloudKontoFehler("Die Anker-Anbindung ist nicht installiert")
    return m


def _client(daten, email, passwort, land, **kw):
    return _cloud().Client(email, passwort, land, sitzung_pfad=_datei(daten, "zugaenge", "anker_sitzung.json"), **kw)


def _lesen(client, anlagen):
    cloud = _cloud()
    geraete = {}
    for a in anlagen:
        for g in cloud.geraete_aus_startseite(client.startseite(a["site_id"])):
            geraete[g["sn"]] = dict(g, anlage=a["name"])
    return geraete


def anbinden(daten, anbieter, email, passwort, land, jetzt=time.time, **kw):
    """Prüft die Zugangsdaten an der Cloud, liest die Geräte und merkt das Konto. Bei einem Fehler wird nichts gespeichert. Gibt die Geräteliste zurück."""
    if anbieter != "anker":
        raise CloudKontoFehler("Diese Cloud wird noch nicht unterstützt")
    email, land = str(email or "").strip(), str(land or "DE").strip().upper()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email) or len(email) > 64:
        raise CloudKontoFehler("Bitte die E-Mail-Adresse des Anker-Kontos eintragen")
    if not isinstance(passwort, str) or not 1 <= len(passwort) <= 200:
        raise CloudKontoFehler("Bitte das Passwort eintragen")
    if not re.match(r"^[A-Z]{2}$", land):
        raise CloudKontoFehler("Land als zwei Buchstaben, zum Beispiel DE")
    cloud = _cloud()
    try:
        c = _client(daten, email, passwort, land, **kw)
        anlagen = c.anlagen()
        if not anlagen:
            raise CloudKontoFehler("In diesem Konto ist keine Anlage. Bitte die Anlage in der Anker-App für dieses Konto freigeben und das Land prüfen.")
        geraete = _lesen(c, anlagen)
    except cloud.CloudFehler as e:
        raise CloudKontoFehler(str(e))
    if not geraete:
        raise CloudKontoFehler("Die Anlage wurde gefunden, aber kein Gerät darin")
    try:
        namen = c.geraetenamen()
    except cloud.CloudFehler:
        namen = {}                                              # freigegebenes Konto: dann bleiben die Modellnamen
    for sn, g in geraete.items():
        if namen.get(sn):
            g["name"] = namen[sn]
    zugaenge.setzen(ZUGANG, email, passwort, zugaenge.pfad_fuer(daten))
    d = _lies(_datei(daten, "konfig", "cloud.json"))
    d["anker"] = {"email": email, "land": land, "anlagen": anlagen}
    _schreibe(_datei(daten, "konfig", "cloud.json"), d)
    _werte_schreiben(daten, {"ts": round(jetzt(), 3), "geraete": geraete, "fehler": None})
    return list(geraete.values())


def werte(daten, max_alter=MAX_ALTER_S, jetzt=time.time, **kw):
    """{"ts": Zeit der letzten erfolgreichen Abfrage, "geraete": {Seriennummer: Werte}, "fehler": Text oder None}. Fragt die Cloud nur, wenn die Werte älter
    als `max_alter` sind; auch nach einem Fehler erst wieder nach dieser Zeit."""
    with _lock:
        stand = _lies(_werte_pfad(daten))
        k = konto(daten)
        if k is None:
            return {"ts": None, "geraete": {}, "fehler": "Keine Cloud angebunden"}
        if jetzt() - max(stand.get("ts") or 0, stand.get("versuch") or 0) < max_alter:
            return stand
        zugang = zugaenge.lesen(ZUGANG, zugaenge.pfad_fuer(daten))
        cloud = _cloud()
        try:
            if zugang is None:
                raise CloudKontoFehler("Das Passwort fehlt; bitte die Cloud neu anbinden")
            stand = {"ts": round(jetzt(), 3), "geraete": _lesen(_client(daten, zugang[0], zugang[1], k["land"], **kw), k["anlagen"]), "fehler": None}
        except (cloud.CloudFehler, CloudKontoFehler) as e:
            stand = dict(stand, fehler=str(e), versuch=round(jetzt(), 3))
            stand.setdefault("ts", None)
            stand.setdefault("geraete", {})
        _werte_schreiben(daten, stand)
        return stand


def kapazitaeten(daten):
    """{Geräteschlüssel: kWh} der Speicher aus den zuletzt gelesenen Werten; fragt die Cloud nicht."""
    geraete = _lies(_werte_pfad(daten)).get("geraete") or {}
    return {"%s:%s" % (ZUGANG, sn): g["kapazitaet_kwh"] for sn, g in geraete.items() if isinstance(g, dict) and g.get("kapazitaet_kwh")}


def entladegrenzen(daten):
    """{Geräteschlüssel: Ladestand in %, bis zu dem entladen wird} aus den zuletzt gelesenen Werten; Speicher ohne Angabe fehlen. Fragt die Cloud nicht."""
    geraete = _lies(_werte_pfad(daten)).get("geraete") or {}
    return {"%s:%s" % (ZUGANG, sn): g["entlade_min_soc"] for sn, g in geraete.items() if isinstance(g, dict) and g.get("entlade_min_soc")}


def trennen(daten):
    """Entfernt Konto, Passwort, Token und gemerkte Werte."""
    d = _lies(_datei(daten, "konfig", "cloud.json"))
    d.pop("anker", None)
    _schreibe(_datei(daten, "konfig", "cloud.json"), d)
    zugaenge.loeschen(ZUGANG, zugaenge.pfad_fuer(daten))
    for p in (_datei(daten, "zugaenge", "anker_sitzung.json"), _datei(daten, "cloud", "anker.json"), _werte_ram(daten)):
        if p and os.path.exists(p):
            os.remove(p)
