"""SQLite-Archiv: eine Datei je Monat in `<daten>/db/emm_JJJJ-MM.db` (plaene/PLAN_SPEICHERUNG.md). Einziger Schreiber ist der Dienst `emm-archiv`.

Fenster sind 5 Minuten lang, `t` ist ihr Beginn (Sekunden seit 1970). `tag` ist der Ortszeit-Tag des Beginns.
Werte je Fenster und Gerät liegen als ein gepackter Block: {Größe: [Mittel, Kleinstes, Größtes, Letztes]}."""
import datetime
import json
import os
import sqlite3
import zlib

from emm.kern import speicherorte

FENSTER_S = 300
VERSION = 1
FLUSS = "_fluss"                    # Gerätename für den Leistungsfluss der Übersicht (pv, haus, netz, akku, soc, lasten)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS werte5 (t INTEGER, geraet TEXT, tag TEXT, werte BLOB, PRIMARY KEY (t, geraet)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS energie5 (t INTEGER, groesse TEXT, tag TEXT, kwh REAL, sekunden REAL, PRIMARY KEY (t, groesse)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS qualitaet5 (t INTEGER, geraet TEXT, tag TEXT, bloecke INTEGER, fehler INTEGER, luecke_s REAL, PRIMARY KEY (t, geraet)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tag (tag TEXT, groesse TEXT, kwh REAL, quelle TEXT, PRIMARY KEY (tag, groesse)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS stand (schluessel TEXT PRIMARY KEY, wert TEXT);
"""


def tag_von(t):
    return datetime.date.fromtimestamp(t).isoformat()


def pfad(daten, monat):
    return os.path.join(speicherorte.db_ordner(daten), "emm_%s.db" % monat)


def monate(daten):
    try:
        namen = os.listdir(speicherorte.db_ordner(daten))
    except OSError:
        return []
    return sorted(n[4:11] for n in namen if n.startswith("emm_") and n.endswith(".db"))


def schreibend(daten, monat):
    """Verbindung des Archiv-Dienstes: legt Datei und Tabellen an."""
    os.makedirs(speicherorte.db_ordner(daten), exist_ok=True)
    c = sqlite3.connect(pfad(daten, monat), timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=FULL")
    c.executescript(_SCHEMA)
    c.execute("PRAGMA user_version=%d" % VERSION)
    return c


def lesend(daten, monat):
    """Nur lesende Verbindung oder None, wenn es den Monat nicht gibt."""
    p = pfad(daten, monat)
    if not os.path.exists(p):
        return None
    c = sqlite3.connect(p, timeout=10)
    c.execute("PRAGMA query_only=ON")
    return c


def packen(werte):
    return zlib.compress(json.dumps(werte, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), 6)


def entpacken(blob):
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def schreibe_fenster(c, t, werte, energie, qualitaet):
    """Ein Fenster in einer Transaktion. `werte`: {Gerät: {Größe: [m, min, max, letzt]}}, `energie`: {Größe: (kWh, Sekunden)},
    `qualitaet`: {Gerät: (Blöcke, Fehler, größte Lücke in s)}. Ein zweites Mal ersetzt das erste."""
    tag = tag_von(t)
    with c:
        c.executemany("INSERT OR REPLACE INTO werte5 VALUES (?,?,?,?)", [(t, g, tag, packen(w)) for g, w in werte.items() if w])
        c.executemany("INSERT OR REPLACE INTO energie5 VALUES (?,?,?,?,?)", [(t, k, tag, x, s) for k, (x, s) in energie.items()])
        c.executemany("INSERT OR REPLACE INTO qualitaet5 VALUES (?,?,?,?,?,?)", [(t, g, tag) + tuple(q) for g, q in qualitaet.items()])
        for k in energie:
            c.execute("INSERT OR REPLACE INTO tag SELECT ?, ?, SUM(kwh), 'berechnet' FROM energie5 WHERE tag=? AND groesse=?", (tag, k, tag, k))


def uebernimm_tag(c, tag, summen):
    """Tagessummen aus der früheren Ablage (`statistik/tage.json`) für Tage ohne Rohwerte; berechnete Werte bleiben."""
    with c:
        c.executemany("INSERT OR IGNORE INTO tag VALUES (?,?,?,'uebernommen')", [(tag, k, v) for k, v in summen.items() if isinstance(v, (int, float))])


def behalte_tag(c, tag, summen):
    """Schon früher abgelegte Tagessummen bleiben die gültigen, auch wenn der Tag aus Rohwerten neu gerechnet wurde (die Historie ändert sich nicht)."""
    with c:
        c.executemany("INSERT OR REPLACE INTO tag VALUES (?,?,?,'uebernommen')", [(tag, k, v) for k, v in summen.items() if isinstance(v, (int, float))])


def berechnete_summen(daten):
    """{Tag: {Größe: kWh}} rein aus den 5-Minuten-Energien (zum Vergleichen)."""
    erg = {}
    for m in monate(daten):
        c = lesend(daten, m)
        if c is None:
            continue
        try:
            for tag, groesse, kwh in c.execute("SELECT tag, groesse, SUM(kwh) FROM energie5 GROUP BY tag, groesse"):
                erg.setdefault(tag, {})[groesse] = round(kwh, 2)
        finally:
            c.close()
    return erg


def stand(c, schluessel, wert=None):
    if wert is None:
        r = c.execute("SELECT wert FROM stand WHERE schluessel=?", (schluessel,)).fetchone()
        return r[0] if r else None
    with c:
        c.execute("INSERT OR REPLACE INTO stand VALUES (?,?)", (schluessel, str(wert)))


def tagessummen(daten):
    """{Tag: {Größe: kWh}} über alle Monate."""
    erg = {}
    for m in monate(daten):
        c = lesend(daten, m)
        if c is None:
            continue
        try:
            for tag, groesse, kwh in c.execute("SELECT tag, groesse, kwh FROM tag"):
                erg.setdefault(tag, {})[groesse] = round(kwh, 2)
        finally:
            c.close()
    return erg


def werte(daten, tag, geraet=None):
    """[(t, Gerät, {Größe: [m, min, max, letzt]})] eines Tages, nach Zeit."""
    c = lesend(daten, tag[:7])
    if c is None:
        return []
    try:
        sql, arg = "SELECT t, geraet, werte FROM werte5 WHERE tag=?", [tag]
        if geraet:
            sql, arg = sql + " AND geraet=?", arg + [geraet]
        return [(t, g, entpacken(b)) for t, g, b in c.execute(sql + " ORDER BY t", arg)]
    finally:
        c.close()


def kurve(daten, tag):
    """Tageskurve im Format der Oberfläche aus den 5-Minuten-Werten: {"tag", "spalten", "daten", "summen"} oder None ohne Werte."""
    zeilen = []
    for t, _, w in werte(daten, tag, FLUSS):
        def m(k, leer=None):
            return round(w[k][0], 1 if k == "soc" else None) if k in w else leer
        zeilen.append([t, m("pv"), m("haus"), m("netz"), m("akku"), m("soc"), m("lasten", 0)])
    if not zeilen:
        return None
    return {"tag": tag, "spalten": ["t", "pv", "haus", "netz", "akku", "soc", "lasten"], "daten": zeilen, "summen": tagessummen(daten).get(tag, {})}


def letzter_ladestand(daten, ab_soc, vor=None):
    """(Beginn des jüngsten Fensters mit Ladestand ab `ab_soc` oder None, erster Tag mit Ladestandwerten oder None)."""
    zuletzt, erster = None, None
    for m in reversed(monate(daten)):
        c = lesend(daten, m)
        if c is None:
            continue
        try:
            for t, tag, blob in c.execute("SELECT t, tag, werte FROM werte5 WHERE geraet=? ORDER BY t DESC", (FLUSS,)):
                soc = entpacken(blob).get("soc")
                if soc is None:
                    continue
                erster = tag
                if soc[2] >= ab_soc:
                    return t, erster
        finally:
            c.close()
    return zuletzt, erster


def sichern(daten, ziel_ordner):
    """Saubere Kopie jeder Monatsdatei nach `ziel_ordner` (auch während geschrieben wird). Gibt die Pfade zurück."""
    os.makedirs(ziel_ordner, exist_ok=True)
    erg = []
    for m in monate(daten):
        ziel = os.path.join(ziel_ordner, "emm_%s.db" % m)
        quelle = pfad(daten, m)
        aenderung = max(os.path.getmtime(p) for p in (quelle, quelle + "-wal") if os.path.exists(p))
        if os.path.exists(ziel) and os.path.getmtime(ziel) >= aenderung:
            erg.append(ziel)
            continue
        q = sqlite3.connect(quelle, timeout=30)
        z = sqlite3.connect(ziel + ".neu")
        try:
            q.backup(z)
            if z.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("Kopie von %s ist nicht in Ordnung" % m)
        finally:
            z.close()
            q.close()
        os.replace(ziel + ".neu", ziel)
        erg.append(ziel)
    return erg
