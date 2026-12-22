#!/usr/bin/env python3
"""Nur lesende Aufzeichnung der Netzspannung an den Shelly-Lasten (Switch.GetStatus, GET), eine Zeile je Durchlauf in `poll/shelly_<Tag>.jsonl`.

Die Geräte stammen aus `konfig/lasten.json` (wird jeden Durchlauf neu gelesen, damit nachgeführte IP-Adressen gelten). Es wird NIE geschaltet oder
konfiguriert. Die Datei wird wie die übrigen Poll-Dateien von der Log-Pflege komprimiert und von der PC-Sicherung geholt.
Zeile: {"t", "ts", "dev": "shelly", "lasten": [{"name", "phase", "v", "w", "an", "a", "fehler"?}], "erzeuger"?: [{"name", "w", "v", "wh", "rueck_wh", "fehler"?}]}; Spannung `v` in V (None, wenn nicht erreichbar). `erzeuger` nur, wenn die Anlage Shelly-Erzeuger enthält (lesen, nie schalten).
"""
import argparse, datetime, json, os, sys, time, urllib.request


def lade_lasten(konfig):
    with open(konfig, encoding="utf-8") as f:
        return [l for l in json.load(f).get("lasten", []) if l.get("ip")]


def lese(last, timeout=1.5):
    """Ein Gerät lesen. Gibt das Eintragsdict zurück (bei Fehler mit `fehler`)."""
    e = {"name": last.get("name"), "phase": last.get("phase"), "v": None, "w": None, "an": None, "a": None}
    try:
        url = "http://%s/rpc/Switch.GetStatus?id=%d" % (last["ip"], int(last.get("ausgang", 0)))
        with urllib.request.urlopen(url, timeout=timeout) as r:
            st = json.loads(r.read().decode("utf-8"))
        e.update(v=st.get("voltage"), w=st.get("apower"), an=st.get("output"), a=st.get("current"))
    except Exception as ex:
        e["fehler"] = type(ex).__name__
    return e


def lade_erzeuger(anlage):
    """Shelly-Erzeuger (Balkonkraftwerk usw.) aus `konfig/anlage.json` (Einträge mit art "shelly"); ohne Datei oder Eintrag leer."""
    try:
        with open(anlage, encoding="utf-8") as f:
            return [w for w in json.load(f).get("wechselrichter", []) if w.get("art") == "shelly" and w.get("ip") and w.get("abfrage")]
    except (OSError, ValueError):
        return []


def lese_erzeuger(e, timeout=1.5):
    """Ein Erzeuger (nur GET `<Komponente>.GetStatus`). Leistung roh wie gemessen (das Vorzeichen der Erzeugung wird erst beim Auswerten angewandt), Zähler in Wh."""
    r = {"name": e.get("name"), "w": None, "v": None, "wh": None, "rueck_wh": None}
    try:
        with urllib.request.urlopen("http://%s%s" % (e["ip"], e["abfrage"]), timeout=timeout) as resp:
            st = json.loads(resp.read().decode("utf-8"))
        w = st.get("apower")
        r.update(w=None if w is None else round(w, 1), v=st.get("voltage"), wh=(st.get("aenergy") or {}).get("total"), rueck_wh=(st.get("ret_aenergy") or {}).get("total"))
    except Exception as ex:
        r["fehler"] = type(ex).__name__
    return r


def zeile(lasten_eintraege, jetzt, erzeuger=None):
    z = {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": "shelly", "lasten": lasten_eintraege}
    if erzeuger:
        z["erzeuger"] = erzeuger
    return z


def main():
    ap = argparse.ArgumentParser(description="Nur lesende Shelly-Spannungsaufzeichnung")
    ap.add_argument("--konfig", default="/mnt/emmdata/data/konfig/lasten.json")
    ap.add_argument("--anlage", default="/mnt/emmdata/data/konfig/anlage.json")
    ap.add_argument("--out", default="/mnt/emmdata/data/poll")
    ap.add_argument("--interval", type=float, default=10.0)
    ap.add_argument("--einmal", action="store_true", help="Ein Durchlauf, Ausgabe auf dem Bildschirm, ohne Datei")
    a = ap.parse_args()
    if a.interval < 2:
        sys.exit("interval muss mindestens 2 s sein")
    os.makedirs(a.out, exist_ok=True)
    while True:
        start = time.time()
        try:
            lasten = lade_lasten(a.konfig)
        except Exception as ex:
            lasten = []
            print("Konfiguration nicht lesbar: %s" % ex, file=sys.stderr)
        z = zeile([lese(l) for l in lasten], time.time(), [lese_erzeuger(e) for e in lade_erzeuger(a.anlage)])
        if a.einmal:
            print(json.dumps(z, ensure_ascii=False, indent=1))
            return
        if z["lasten"] or z.get("erzeuger"):
            datei = os.path.join(a.out, "shelly_%s.jsonl" % datetime.date.today().isoformat())
            with open(datei, "a", encoding="utf-8") as f:
                f.write(json.dumps(z, ensure_ascii=False) + "\n")
        rest = a.interval - (time.time() - start)
        if rest > 0:
            time.sleep(rest)


if __name__ == "__main__":
    main()
