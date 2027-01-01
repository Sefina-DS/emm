"""Statistik je Gruppe: Die Werte der Übersicht werden mitgeschrieben und daraus Kurven und Tagessummen gebildet.

Je Tag `statistik/gruppen_<Tag>.jsonl`, je Zeile {"t": Sekunden, "g": {Gruppen-id: {"pv", "w" (Haus ohne Lasten), "lasten", "netz" (Einspeisung +),
"akku" (Laden +), "soc"}}}. Gerechnet wird wie in der Übersicht, zum Zeitpunkt der Aufzeichnung: eine spätere Umgruppierung ändert alte Tage nicht.
Werte gibt es erst ab dem Einbau. Ein unbekannter Wert (None) zählt nicht mit; fehlt er den ganzen Tag, ist auch die Summe unbekannt."""
import datetime
import json
import os

HAUS = "haus"
TAKT_S = 30.0             # so oft wird mitgeschrieben
MAX_LUECKE_S = 90.0       # länger gilt ein Wert nicht: nach einer Pause wird nichts hochgerechnet
KURVE_S = 120
FELDER = ("pv", "w", "lasten", "netz", "akku", "soc")
_cache = {}


def probe(antwort):
    """Aus der Antwort der Übersicht mit Gruppen die Werte je Gruppe, oder None ohne Gruppen."""
    gruppen = antwort.get("gruppen")
    if not gruppen:
        return None
    f, vorhanden = antwort.get("fluss") or {}, antwort.get("vorhanden") or {}
    erg = {HAUS: {"pv": f.get("pv"), "w": f.get("haus"), "lasten": f.get("lasten") if vorhanden.get("lasten", True) else 0, "netz": f.get("netz"),
                  "akku": f.get("akku"), "soc": f.get("soc")}}
    for g in gruppen:
        netz = g.get("netz")
        erg[g["id"]] = {"pv": g.get("solar") if g.get("hat_solar") else 0, "w": g.get("w"), "lasten": g.get("lasten") if g.get("hat_lasten") else 0,
                        "netz": None if netz is None else -netz, "akku": g.get("akku") if g.get("hat_akku") else None, "soc": g.get("soc")}
    return erg


def _ordner(daten):
    return os.path.join(daten, "statistik")


def _pfad(daten, tag):
    return os.path.join(_ordner(daten), "gruppen_%s.jsonl" % tag)


def schreiben(daten, t, werte):
    os.makedirs(_ordner(daten), exist_ok=True)
    zeile = {"t": round(t), "g": {k: {n: (round(v, 1) if isinstance(v, float) else v) for n, v in x.items()} for k, x in werte.items()}}
    with open(_pfad(daten, datetime.date.fromtimestamp(t).isoformat()), "a", encoding="utf-8") as f:
        f.write(json.dumps(zeile, separators=(",", ":")) + "\n")


def _zeilen(daten, tag):
    erg = []
    try:
        with open(_pfad(daten, tag), "r", encoding="utf-8") as f:
            for z in f:
                try:
                    r = json.loads(z)
                    erg.append((float(r["t"]), dict(r["g"])))
                except (ValueError, KeyError, TypeError):
                    continue                  # eine angerissene Zeile (Stromausfall) überspringen
    except OSError:
        pass
    return sorted(erg, key=lambda x: x[0])


def _summen(zeilen, gruppe):
    e = {}

    def dazu(name, wh):
        e[name] = e.get(name, 0.0) + wh

    for (t, g), (t2, _) in zip(zeilen, zeilen[1:]):
        x = g.get(gruppe)
        if not x:
            continue
        h = min(t2 - t, MAX_LUECKE_S) / 3600.0 / 1000.0
        if x.get("pv") is not None:
            dazu("produktion", max(0, x["pv"]) * h)
        if x.get("w") is not None:
            dazu("haus", x["w"] * h)
        if x.get("lasten") is not None:
            dazu("lasten", x["lasten"] * h)
        if x.get("netz") is not None:
            dazu("einspeisung", max(0, x["netz"]) * h)
            dazu("bezug", max(0, -x["netz"]) * h)
    if not e:
        return None
    if "haus" in e:
        e["haus"] += e.get("lasten", 0.0)          # Verbrauch gesamt, wie in der Statistik der Anlage
    return {k: round(e[k], 2) if k in e else None for k in ("produktion", "haus", "lasten", "einspeisung", "bezug")}


def _tage_vorhanden(daten):
    try:
        namen = os.listdir(_ordner(daten))
    except OSError:
        return []
    return sorted(n[len("gruppen_"):-len(".jsonl")] for n in namen if n.startswith("gruppen_") and n.endswith(".jsonl"))


def tage(daten, gruppe):
    """({Tag: Summen}, Zeit der ersten Aufzeichnung dieser Gruppe oder None)."""
    erg, seit = {}, None
    for tag in _tage_vorhanden(daten):
        try:
            st = os.stat(_pfad(daten, tag))
        except OSError:
            continue
        marke = (st.st_mtime_ns, st.st_size)
        alt = _cache.get((daten, tag, gruppe))
        if not alt or alt[0] != marke:
            zeilen = _zeilen(daten, tag)
            erste = next((t for t, g in zeilen if gruppe in g), None)
            alt = _cache[(daten, tag, gruppe)] = (marke, _summen(zeilen, gruppe), erste)
        if alt[1]:
            erg[tag] = alt[1]
        if alt[2] is not None and (seit is None or alt[2] < seit):
            seit = alt[2]
    return erg, seit


def kurve(daten, tag, gruppe):
    """Tageskurve im Format der Anlagen-Statistik (Mittelwerte je zwei Minuten) samt Summen."""
    zeilen = _zeilen(daten, tag)
    faecher = {}
    for t, g in zeilen:
        x = g.get(gruppe)
        if x:
            faecher.setdefault(int(t // KURVE_S) * KURVE_S, []).append(x)
    rows = []
    for t, liste in sorted(faecher.items()):
        def mittel(n):
            w = [x[n] for x in liste if x.get(n) is not None]
            return round(sum(w) / len(w)) if w else None
        rows.append([t, mittel("pv"), mittel("w"), mittel("netz"), mittel("akku"), mittel("soc"), mittel("lasten")])
    s = _summen(zeilen, gruppe)
    if s:
        s = dict(s, lasten={"kwh": s["lasten"], "minuten": None, "je_last": []})
    erg = {"spalten": ["t", "pv", "haus", "netz", "akku", "soc", "lasten"], "daten": rows, "summen": s}
    if not rows:
        erg["fehler"] = "für diesen Tag sind keine Werte der Gruppe aufgezeichnet"
    return erg
