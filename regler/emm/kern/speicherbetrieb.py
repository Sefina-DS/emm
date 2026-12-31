"""Einstellungen und Regeln zum Speichern der Rohwerte (plaene/PLAN_SPEICHERUNG.md, E6).

`<daten>/konfig/speicher.json`: {"rohdaten": "auto"|"ram"|"system", "roh_tage": 7, "loeschen": false}. Fehlt die Datei: auto, 7 Tage, nichts löschen.
`auto`: Liegen die Daten auf der SD-Karte selbst, gehen die Rohwerte in den Arbeitsspeicher (Stundendateien); sonst bleiben sie in `<daten>/poll`."""
import datetime
import json
import os
import re

from emm.kern import archivdb
from emm.kern import speicherorte

RAM_ORDNER = "/run/emm/roh"
ARTEN = ("auto", "ram", "system")
STUNDEN_BEHALTEN = 2            # im Arbeitsspeicher: die laufende Stunde und so viele davor
RAM_GRENZE_B = 100 * 1024 * 1024
ROH_TAGE = 7


def einstellungen(daten):
    try:
        with open(os.path.join(daten, "konfig", "speicher.json"), encoding="utf-8") as f:
            d = json.load(f)
        d = d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        d = {}
    art = d.get("rohdaten") if d.get("rohdaten") in ARTEN else "auto"
    tage = d.get("roh_tage")
    tage = tage if isinstance(tage, int) and not isinstance(tage, bool) and 1 <= tage <= 3650 else ROH_TAGE
    return {"rohdaten": art, "roh_tage": tage, "loeschen": d.get("loeschen") is True}


def speichern(daten, werte):
    art, tage, loeschen = werte.get("rohdaten"), werte.get("roh_tage"), werte.get("loeschen")
    if art not in ARTEN or not isinstance(tage, int) or isinstance(tage, bool) or not 1 <= tage <= 3650 or not isinstance(loeschen, bool):
        raise ValueError("Ort der Rohwerte, 1 bis 3650 Tage und Löschen ja oder nein angeben")
    ordner = os.path.join(daten, "konfig")
    os.makedirs(ordner, exist_ok=True)
    pfad = os.path.join(ordner, "speicher.json")
    with open(pfad + ".neu", "w", encoding="utf-8") as f:
        json.dump({"rohdaten": art, "roh_tage": tage, "loeschen": loeschen}, f)
    speicherorte.ersetze(pfad + ".neu", pfad)
    return einstellungen(daten)


def auf_sd_karte(daten, mounts="/proc/mounts"):
    """Liegt der Datenordner auf einer SD-Karte? Entschieden nach dem Gerät des längsten passenden Einhängepunkts."""
    try:
        with open(mounts, encoding="utf-8") as f:
            zeilen = [z.split() for z in f]
    except OSError:
        return False
    ziel = daten.replace("\\", "/").rstrip("/") + "/"
    passend = [(len(z[1]), z[0]) for z in zeilen if len(z) > 1 and z[0].startswith("/dev/") and ziel.startswith(z[1].rstrip("/") + "/")]
    return bool(passend) and re.match(r"/dev/(mmcblk|root$)", max(passend)[1]) is not None


def ziel(daten, mounts="/proc/mounts"):
    """Was in die Statusdatei gehört: {"roh": Ordner, "stunden": true} für den Arbeitsspeicher, sonst None (wie bisher in `<daten>/poll`)."""
    art = einstellungen(daten)["rohdaten"]
    if art == "ram" or (art == "auto" and auf_sd_karte(daten, mounts)):
        return {"roh": RAM_ORDNER, "stunden": True}
    return None


def ram_aufraeumen(ordner, jetzt, behalten=STUNDEN_BEHALTEN, grenze_b=RAM_GRENZE_B):
    """Alte Stundendateien im Arbeitsspeicher löschen; ist es trotzdem zu viel, die ältesten (nie die der laufenden Stunde). Gibt die Namen zurück."""
    jetzt_dt = datetime.datetime.fromtimestamp(jetzt)
    aktuell = jetzt_dt.strftime("%Y-%m-%d %H")
    alt_ab = (jetzt_dt - datetime.timedelta(hours=behalten)).strftime("%Y-%m-%d %H")
    try:
        namen = os.listdir(ordner)
    except OSError:
        return []
    dateien = []
    for n in namen:
        t = speicherorte.teile(n)
        if t and t[2] is not None:
            dateien.append(("%s %s" % (t[1], t[2]), n, os.path.join(ordner, n)))
    weg, rest = [], []
    for stunde, n, p in sorted(dateien):
        if stunde < alt_ab:
            weg.append((n, p))
        else:
            rest.append((stunde, n, p, os.path.getsize(p)))
    summe = sum(x[3] for x in rest)
    for stunde, n, p, groesse in rest:
        if summe <= grenze_b or stunde >= aktuell:
            break
        weg.append((n, p))
        summe -= groesse
    for _, p in weg:
        try:
            os.remove(p)
        except OSError:
            pass
    return [n for n, _ in weg]


def _archiviert(daten, tag):
    """Steht der Tag vollständig und aus Rohwerten berechnet im Archiv?"""
    c = archivdb.lesend(daten, tag[:7])
    if c is None:
        return False
    try:
        return archivdb.stand(c, "fertig:" + tag) == "berechnet"
    finally:
        c.close()


def alte_rohdaten_loeschen(daten, heute=None):
    """Rohdateien löschen, die älter als `roh_tage` sind und deren Tag im Archiv steht. Nur mit `loeschen`. Gibt die gelöschten Pfade zurück."""
    e = einstellungen(daten)
    if not e["loeschen"]:
        return []
    heute = heute or datetime.date.today().isoformat()
    grenze = (datetime.date.fromisoformat(heute) - datetime.timedelta(days=e["roh_tage"])).isoformat()
    geprueft, weg = {}, []
    ordner_liste = speicherorte.roh_ordner(daten) + [os.path.join(daten, "capture"), os.path.join(daten, "dongle-log")]
    for ordner in ordner_liste:
        try:
            namen = os.listdir(ordner)
        except OSError:
            continue
        for n in namen:
            t = speicherorte.teile(n)
            if t:
                tag = t[1]
            else:                                                   # Mitschnitte heißen <port>_JJJJMMTT_...
                m = re.match(r"[^_]+_(\d{4})(\d{2})(\d{2})_.*\.jsonl(\.gz)?$", n)
                if not m:
                    continue
                tag = "-".join(m.groups()[:3])
            if tag >= grenze:
                continue
            if tag not in geprueft:
                geprueft[tag] = _archiviert(daten, tag)
            if geprueft[tag]:
                try:
                    os.remove(os.path.join(ordner, n))
                    weg.append(os.path.join(ordner, n))
                except OSError:
                    pass
    return weg
