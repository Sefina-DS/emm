"""Dienst `emm-ausgabe`: schiebt die Werte aus dem Archiv in eine externe InfluxDB (ab Werk aus). Er liest nur; EMM selbst hängt nicht davon ab.

Zwei Schreibwege laut Doku von InfluxData: `influx2` ist `POST /api/v2/write?org=&bucket=&precision=s` mit `Authorization: Token ...` (InfluxDB 2, auch von
InfluxDB 3 Core angenommen), `influx1` ist `POST /write?db=&precision=s`, Anmeldung als `u`/`p`. Erfolg ist 204.

Einstellungen in `<daten>/konfig/ausgabe.json`, Token bzw. Passwort in `<daten>/zugaenge/` (nie in Antworten oder Protokollen). Wie weit übertragen wurde,
steht in `<daten>/db/ausgabe_stand.json`; nach einem Ausfall wird von dort an nachgeholt."""
import argparse
import datetime
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from emm.kern import archivdb
from emm.kern import speicherorte
from emm.kern import zugaenge

TAKTE = {"5min": 300, "stunde": 3600, "tag": 86400}
ARTEN = ("influx2", "influx1")
ZUGANG = "ausgabe:influxdb"
MAX_ZEILEN = 5000
VERZUG_S = 600              # ein Zeitraum wird erst übertragen, wenn das Archiv ihn sicher abgeschlossen hat
TAKT_S = 60
VORGABE = {"aktiv": False, "art": "influx2", "url": "", "org": "", "ziel": "", "takt": "5min"}


def lesen(daten):
    try:
        with open(os.path.join(daten, "konfig", "ausgabe.json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    erg = dict(VORGABE)
    erg.update({k: v for k, v in d.items() if k in VORGABE and type(v) is type(VORGABE[k])} if isinstance(d, dict) else {})
    return erg


def _stand_pfad(daten):
    return os.path.join(speicherorte.db_ordner(daten), "ausgabe_stand.json")


def stand(daten):
    try:
        with open(_stand_pfad(daten), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _schreibe_json(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".neu", "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(pfad + ".neu", pfad)


def ansicht(daten):
    """Für die Oberfläche: Einstellungen, ob ein Geheimnis gespeichert ist (nie welches) und der letzte Stand."""
    z = zugaenge.gesetzt(ZUGANG, zugaenge.pfad_fuer(daten))
    return dict(lesen(daten), benutzer=z["benutzer"] if z["benutzer"] != "-" else "", geheimnis_gesetzt=z["gesetzt"], stand=stand(daten))


def speichern(daten, werte):
    d = {k: werte.get(k, VORGABE[k]) for k in VORGABE}
    if not isinstance(d["aktiv"], bool) or d["art"] not in ARTEN or d["takt"] not in TAKTE:
        raise ValueError("Art, Abstand und ein/aus angeben")
    for k in ("url", "org", "ziel"):
        if not isinstance(d[k], str) or len(d[k]) > 200 or any(ord(c) < 32 for c in d[k]):
            raise ValueError("Adresse, Organisation und Ziel: höchstens 200 Zeichen")
        d[k] = d[k].strip()
    if d["aktiv"] or d["url"]:
        u = urllib.parse.urlsplit(d["url"])
        if u.scheme not in ("http", "https") or not u.netloc or u.username or u.query:
            raise ValueError("Adresse in der Form http://rechner:8086")
    if d["aktiv"] and not d["ziel"]:
        raise ValueError("Name des Buckets bzw. der Datenbank angeben")
    geheim, benutzer = werte.get("geheimnis"), werte.get("benutzer") or "-"
    if geheim:
        try:
            zugaenge.setzen(ZUGANG, benutzer, geheim, zugaenge.pfad_fuer(daten))
        except zugaenge.ZugangFehler as e:
            raise ValueError(str(e))
    alt = lesen(daten)
    _schreibe_json(os.path.join(daten, "konfig", "ausgabe.json"), d)
    if (alt["url"], alt["ziel"], alt["org"], alt["takt"]) != (d["url"], d["ziel"], d["org"], d["takt"]):      # anderes Ziel: von vorn
        _schreibe_json(_stand_pfad(daten), {})
    return ansicht(daten)


# ---- Line Protocol ----
def _maske(text, zeichen):
    text = text.replace("\\", "/").replace("\n", " ")
    for z in zeichen:
        text = text.replace(z, "\\" + z)
    return text


def zeile(messung, geraet, felder, t):
    f = ",".join("%s=%r" % (_maske(k, ",= "), float(v)) for k, v in sorted(felder.items()) if isinstance(v, (int, float)) and v == v and abs(v) != float("inf"))
    kopf = _maske(messung, ", ") + (",geraet=" + _maske(geraet, ",= ") if geraet else "")
    return "%s %s %d" % (kopf, f, t) if f else None


def _tage(daten):
    erg = set()
    for m in archivdb.monate(daten):
        c = archivdb.lesend(daten, m)
        if c is None:
            continue
        try:
            erg.update(r[0] for r in c.execute("SELECT DISTINCT tag FROM werte5"))
        finally:
            c.close()
    return sorted(erg)


def _anfang(t, takt):
    """Beginn des Zeitraums (Stunde bzw. Tag in Ortszeit), in dem `t` liegt."""
    if takt == "5min":
        return int(t)
    d = datetime.datetime.fromtimestamp(t).replace(minute=0, second=0, microsecond=0)
    return int((d.replace(hour=0) if takt == "tag" else d).timestamp())


def paket(daten, takt, bis_vorher, jetzt):
    """Nächstes Bündel fertiger Zeiträume nach `bis_vorher`: (Zeilen, neuer Stand). Leer, wenn nichts Neues fertig ist."""
    grenze = _anfang(jetzt - VERZUG_S, takt) if takt != "5min" else int(jetzt - VERZUG_S) - TAKTE["5min"]
    ab_tag = datetime.date.fromtimestamp(max(bis_vorher, 86400)).isoformat()
    zeilen, bis = [], bis_vorher
    for tag in _tage(daten):
        if tag < ab_tag:
            continue
        gruppen = {}
        for t, geraet, werte in archivdb.werte(daten, tag):
            a = _anfang(t, takt)
            if a <= bis_vorher or (a >= grenze if takt != "5min" else a > grenze):
                continue
            for k, v in werte.items():
                if v and isinstance(v[0], (int, float)):
                    gruppen.setdefault((a, geraet), {}).setdefault(k, []).append(v[0])
        for (a, geraet), felder in sorted(gruppen.items()):
            z = zeile("emm", geraet, {k: round(sum(v) / len(v), 3) for k, v in felder.items()}, a)
            if z:
                zeilen.append(z)
                bis = max(bis, a)
        if gruppen:                                                  # Tagesbilanz des Tages mitschicken (ein späterer Lauf überschreibt denselben Punkt)
            summen = archivdb.tagessummen(daten).get(tag)
            mittag = int(datetime.datetime.fromisoformat(tag + "T12:00:00").timestamp())
            z = zeile("emm_tag", None, summen or {}, mittag)
            if z:
                zeilen.append(z)
        if len(zeilen) >= MAX_ZEILEN:                                # nur an Tagesgrenzen trennen, damit kein Zeitraum zerrissen wird
            break
    return zeilen, bis


class _KeineUmleitung(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                                                  # das Geheimnis nie an eine andere Adresse weiterreichen


def senden(daten, e, zeilen, oeffnen=None):
    zugang = zugaenge.lesen(ZUGANG, zugaenge.pfad_fuer(daten))
    kopf = {"Content-Type": "text/plain; charset=utf-8"}
    if e["art"] == "influx2":
        pfad, q = "/api/v2/write", {"org": e["org"], "bucket": e["ziel"], "precision": "s"}
        if zugang:
            kopf["Authorization"] = "Token " + zugang[1]
    else:
        pfad, q = "/write", {"db": e["ziel"], "precision": "s"}
        if zugang:
            q.update(u=zugang[0], p=zugang[1])
    anfrage = urllib.request.Request(e["url"].rstrip("/") + pfad + "?" + urllib.parse.urlencode(q), "\n".join(zeilen).encode("utf-8"), kopf, method="POST")
    oeffnen = oeffnen or urllib.request.build_opener(_KeineUmleitung).open
    try:
        with oeffnen(anfrage, timeout=20) as r:
            if r.status not in (200, 204):
                raise OSError("Antwort %d" % r.status)
    except urllib.error.HTTPError as ex:                             # ohne die Adresse, sie kann das Passwort enthalten
        raise OSError("Antwort %d der Datenbank" % ex.code) from None
    except urllib.error.URLError as ex:
        raise OSError("nicht erreichbar (%s)" % ex.reason) from None


def lauf(daten, jetzt=None, oeffnen=None, pakete=20):
    """Überträgt, was fertig und noch nicht übertragen ist. Gibt die Zahl der Zeilen zurück."""
    e = lesen(daten)
    if not e["aktiv"]:
        return 0
    jetzt = jetzt or time.time()
    s, n = stand(daten), 0
    try:
        for _ in range(pakete):
            zeilen, bis = paket(daten, e["takt"], s.get("bis", 0), jetzt)
            if not zeilen or bis <= s.get("bis", 0):
                break
            senden(daten, e, zeilen, oeffnen)
            s.update(bis=bis, zuletzt=jetzt, fehler="")
            _schreibe_json(_stand_pfad(daten), s)
            n += len(zeilen)
    except (OSError, ValueError) as ex:
        if s.get("fehler") != str(ex):
            print("Ausgabe: %s" % ex, flush=True)
            s["fehler"] = str(ex)
            _schreibe_json(_stand_pfad(daten), s)
    return n


def pruefen(daten, oeffnen=None):
    """Verbindung mit einem einzelnen Testpunkt prüfen."""
    e = lesen(daten)
    if not e["url"] or not e["ziel"]:
        raise ValueError("Erst Adresse und Ziel speichern")
    try:
        senden(daten, e, [zeile("emm_test", None, {"wert": 1}, int(time.time()))], oeffnen)
    except OSError as ex:
        raise ValueError(str(ex))


def main(args):
    ap = argparse.ArgumentParser(prog="emm ausgabe")
    ap.add_argument("--daten", default=speicherorte.DATEN)
    ap.add_argument("--einmal", action="store_true")
    a = ap.parse_args(args)
    while True:
        try:
            n = lauf(a.daten)
        except Exception as ex:                                      # der Dienst darf nie abstürzen
            print("Ausgabe: %s: %s" % (type(ex).__name__, ex), flush=True)
            n = 0
        if a.einmal:
            print("%d Zeilen übertragen" % n)
            return 0
        time.sleep(TAKT_S)
