"""Archiv-Dienst: liest die Rohdateien fortlaufend und legt je 5 Minuten Messwerte, Energien und Qualität in SQLite ab (kern/archivdb.py).

Er sendet nichts und liest nur Dateien. Aufruf: `python -m emm archiv [--daten ...] [--einmal] [--vergleich]`.
Ein abgeschlossenes Fenster wird nicht mehr neu geschrieben (`stand: bis`): nach einem Neustart mit nur noch wenigen Rohwerten bleibt das Frühere erhalten."""
import argparse
import datetime
import gzip
import json
import os
import shutil
import sqlite3
import time

from emm.kern import archivdb
from emm.kern import energie
from emm.kern import speicherbetrieb
from emm.kern import speicherorte
from emm.kern import treiberregister
from emm.kern import wiedergabe
from emm.kern.treiber_schnittstelle import ROLLE_NETZZAEHLER

VERZUG_S = 90.0                 # so lange nach Fensterende wird auf Nachzügler gewartet
TAKT_S = 30.0
F = archivdb.FENSTER_S
# Listen in bereits dekodierten Zeilen: Schlüssel der Liste -> Vorsilbe des Gerätenamens
LISTEN = {"erzeuger": "", "akkus": "akku:", "lasten": "last:"}
_AUS = ("t", "ts", "fc", "addr", "n", "phase", "schluessel", "name", "dev")


def _zahl(x):
    return isinstance(x, (int, float)) and x == x and x not in (float("inf"), float("-inf"))


def flach(d, vorsilbe=""):
    """Alle Zahlen eines Eintrags als {Größe: Wert}; Listen je Phase oder Eingang werden durchgezählt (`v_1`, `eingaenge1_w`)."""
    erg = {}
    for k, v in d.items():
        if not vorsilbe and k in _AUS:
            continue
        if isinstance(v, bool):
            erg[vorsilbe + k] = int(v)
        elif _zahl(v):
            erg[vorsilbe + k] = v
        elif isinstance(v, list):
            for i, x in enumerate(v, 1):
                if _zahl(x):
                    erg["%s%s_%d" % (vorsilbe, k, i)] = x
                elif isinstance(x, dict):
                    erg.update(flach(x, "%s%s%d_" % (vorsilbe, k, i)))
    return erg


def _dekodierer(dev):
    t = treiberregister.treiber_fuer(dev)
    if t is not None:
        return [t]
    if dev == "zaehler":                                    # die Datei heißt nach der Rolle, der Treiber nach dem Gerät
        return list(treiberregister.mit_rolle(ROLLE_NETZZAEHLER))
    return []


def messwerte(z):
    """[(Gerät, {Größe: Wert})] einer Rohzeile."""
    dev = z.get("dev")
    if not dev:
        return []
    if isinstance(z.get("regs"), list):
        for t in _dekodierer(dev):
            m = t.dekodiere_zeile(z)
            if m:
                return [(dev, {k: v for k, v in m.items() if _zahl(v)})]
        return []
    erg = []
    for schluessel, vorsilbe in LISTEN.items():
        for i, e in enumerate(z.get(schluessel) or [], 1):
            if isinstance(e, dict):
                erg.append((vorsilbe + str(e.get("name") or "%s%d" % (schluessel, i)), flach({k: v for k, v in e.items() if k not in _AUS})))
    if erg:
        return erg
    w = flach(z)
    return [(dev, w)] if w else []


class Sammler:
    """Mittel, Kleinstes, Größtes und Letztes je Fenster, Gerät und Größe, dazu die Qualität der Aufzeichnung."""

    def __init__(self, ab=0):
        self.ab = ab                    # Fenster davor sind schon abgelegt
        self.werte = {}                 # t -> {Gerät: {Größe: [Summe, n, min, max, letzt, Zeit von letzt]}}
        self.qual = {}                  # t -> {Gerät: [Blöcke, Fehler, größte Lücke]}
        self._zuletzt = {}

    def punkt(self, t_s, geraet, werte):
        """Einen Wert, der nicht aus einer Rohzeile stammt (Leistungsfluss), in sein Fenster legen."""
        t = int(t_s // F) * F
        if t < self.ab:
            return
        self._sammle(t, t_s, geraet, werte)

    def _sammle(self, t, ts, geraet, werte):
        ziel = self.werte.setdefault(t, {}).setdefault(geraet, {})
        for k, v in werte.items():
            a = ziel.get(k)
            if a is None:
                ziel[k] = [v, 1, v, v, v, ts]
                continue
            a[0] += v
            a[1] += 1
            if v < a[2]:
                a[2] = v
            if v > a[3]:
                a[3] = v
            if ts >= a[5]:
                a[4], a[5] = v, ts

    def zeile(self, z):
        try:
            ts = float(z["ts"]) if "ts" in z else datetime.datetime.fromisoformat(z["t"]).timestamp()
        except (KeyError, ValueError, TypeError):
            return
        t = int(ts // F) * F
        dev = z.get("dev") or "?"
        if t < self.ab:
            self._zuletzt[dev] = ts
            return
        q = self.qual.setdefault(t, {}).setdefault(dev, [0, 0, 0.0])
        q[0] += 1
        fehler = z.get("fehler") or z.get("ok") is False
        if fehler:
            q[1] += 1
            return
        vorher = self._zuletzt.get(dev)
        if vorher is not None and ts - vorher > q[2]:
            q[2] = round(ts - vorher, 1)
        self._zuletzt[dev] = ts
        for geraet, werte in messwerte(z):
            self._sammle(t, ts, geraet, werte)

    def entnehme(self, t):
        werte = {g: {k: [round(a[0] / a[1], 3), a[2], a[3], a[4]] for k, a in groessen.items()} for g, groessen in self.werte.pop(t, {}).items()}
        qual = {g: tuple(q) for g, q in self.qual.pop(t, {}).items()}
        return werte, qual

    def fenster(self):
        return set(self.werte) | set(self.qual)


class TagesArchiv:
    """Alles für einen Tag: liest nur Neues und schreibt die Fenster, die abgeschlossen sind."""

    def __init__(self, daten, tag):
        self.daten, self.tag = daten, tag
        self.c = archivdb.schreibend(daten, tag[:7])
        bis = archivdb.stand(self.c, "bis:" + tag)
        self.bis = int(bis) if bis else 0
        self.sammler = Sammler(self.bis)
        self.offsets = {}
        self.leser = wiedergabe.TagesLeser(daten, tag)

    def schliessen(self):
        self.c.close()

    def _lies_rohdateien(self):
        for pfad in speicherorte.dateien(self.daten, "*", self.tag):
            gepackt = pfad.endswith(".gz")
            schluessel = pfad[:-3] if gepackt else pfad
            ab = self.offsets.get(schluessel, 0)
            try:
                if not gepackt and os.path.getsize(pfad) <= ab:
                    continue
                with (gzip.open(pfad, "rb") if gepackt else open(pfad, "rb")) as f:
                    f.seek(ab)
                    for zeile in f:
                        if not zeile.endswith(b"\n"):
                            break                           # wird gerade geschrieben
                        ab += len(zeile)
                        try:
                            z = json.loads(zeile)
                        except ValueError:
                            continue
                        if isinstance(z, dict):
                            self.sammler.zeile(z)
            except (OSError, EOFError):
                continue
            self.offsets[schluessel] = ab

    def _energien(self, v):
        """{Fensterbeginn: {Größe: (kWh, Sekunden)}} aus den Verläufen, dazu die besonderen Lasten aus dem Protokoll der Lastautomatik."""
        erg = {}

        def plus(t, k, kwh, s):
            f = erg.setdefault(int(t // F) * F, {})
            x, y = f.get(k, (0.0, 0.0))
            f[k] = (x + kwh, y + s)

        for t, beitraege, dt, p in energie._beitraege(v, rollen=energie._rollen_karte(self.daten)):
            if t >= self.bis:
                for k, x in beitraege.items():
                    plus(t, k, x, dt)
                self.sammler.punkt(t, archivdb.FLUSS, {k: p[k] for k in ("pv", "haus", "netz", "akku", "soc") if _zahl(p.get(k))})
        vorher = None
        for t, w in energie._lasten_verlauf(self.daten, self.tag):
            if vorher is not None and vorher[0] >= self.bis:
                dt = min(t - vorher[0], 150.0)
                if dt > 0:
                    plus(vorher[0], "lasten", vorher[1] * dt / 3600.0 / 1000.0, dt)
                    self.sammler.punkt(vorher[0], archivdb.FLUSS, {"lasten": vorher[1]})
            vorher = (t, w)
        return erg

    def lauf(self, jetzt=None):
        """Gibt die Zahl der neu geschriebenen Fenster zurück."""
        jetzt = time.time() if jetzt is None else jetzt
        self._lies_rohdateien()
        fertig_bis = int((jetzt - VERZUG_S) // F) * F            # Fenster mit Beginn davor sind abgeschlossen
        energien = self._energien(self.leser.aktualisieren())
        n = 0
        for t in sorted(x for x in (self.sammler.fenster() | set(energien)) if self.bis <= x < fertig_bis and archivdb.tag_von(x) == self.tag):
            werte, qual = self.sammler.entnehme(t)
            archivdb.schreibe_fenster(self.c, t, werte, energien.get(t, {}), qual)
            n += 1
            self.bis = t + F
        if n:
            archivdb.stand(self.c, "bis:" + self.tag, self.bis)
            self.sammler.ab = self.bis
        return n


def rohtage(daten):
    erg = set()
    for ordner in speicherorte.roh_ordner(daten):
        try:
            namen = os.listdir(ordner)
        except OSError:
            continue
        for name in namen:
            t = speicherorte.teile(name)
            if t:
                erg.add(t[1])
    return sorted(erg)


def alte_summen(daten):
    try:
        with open(os.path.join(daten, "statistik", "tage.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def nachtragen(daten, heute=None, pause_s=0.0, ausgabe=print):
    """Alle früheren Tage, die noch nicht fertig sind: aus den Rohwerten, sonst die Summen aus `statistik/tage.json`."""
    heute = heute or datetime.date.today().isoformat()
    alt = alte_summen(daten)
    vorhanden = set(rohtage(daten))
    for tag in sorted(vorhanden | set(alt)):
        if tag >= heute:
            continue
        c = archivdb.schreibend(daten, tag[:7])
        try:
            if archivdb.stand(c, "fertig:" + tag):
                continue
            if tag not in vorhanden:
                archivdb.uebernimm_tag(c, tag, alt[tag])
                archivdb.stand(c, "fertig:" + tag, "uebernommen")
                continue
        finally:
            c.close()
        a = TagesArchiv(daten, tag)
        try:
            n = a.lauf(jetzt=datetime.datetime.fromisoformat(tag).timestamp() + 3 * 86400)
            if tag in alt:
                archivdb.behalte_tag(a.c, tag, alt[tag])
            archivdb.stand(a.c, "fertig:" + tag, "berechnet")
        finally:
            a.schliessen()
        ausgabe("Archiv: %s nachgetragen (%d Fenster)" % (tag, n))
        time.sleep(pause_s)


def vergleich(daten, toleranz_kwh=0.05, toleranz_anteil=0.01):
    """[(Tag, Größe, alt, neu)] mit Abweichungen zwischen `statistik/tage.json` und dem, was das Archiv selbst gerechnet hat (nur Tage mit Rohwerten)."""
    neu = archivdb.berechnete_summen(daten)
    erg = []
    for tag, summen in sorted(alte_summen(daten).items()):
        if tag not in neu:
            continue
        for k, a in summen.items():
            if not isinstance(a, (int, float)):
                continue
            b = neu.get(tag, {}).get(k)
            if b is None and not a:
                continue
            if b is None or abs(a - b) > max(toleranz_kwh, abs(a) * toleranz_anteil):
                erg.append((tag, k, a, b))
    return erg


def einspielen(daten, quelle, ausgabe=print):
    """Monatsdateien aus einer Sicherung zurückholen. Jede wird vorher geprüft, die bisherige bleibt als `.vor-einspielen` liegen.
    Den Dienst `emm-archiv` vorher anhalten."""
    namen = sorted(n for n in os.listdir(quelle) if n.startswith("emm_") and n.endswith(".db"))
    if not namen:
        raise ValueError("In %s liegt keine Datenbank (emm_JJJJ-MM.db)" % quelle)
    for n in namen:                                             # erst alle prüfen, dann anfassen
        c = sqlite3.connect(os.path.join(quelle, n))
        try:
            if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("%s ist beschädigt, nichts eingespielt" % n)
        finally:
            c.close()
    os.makedirs(speicherorte.db_ordner(daten), exist_ok=True)
    for n in namen:
        ziel = os.path.join(speicherorte.db_ordner(daten), n)
        shutil.copyfile(os.path.join(quelle, n), ziel + ".neu")
        for rest in ("", "-wal", "-shm"):
            if os.path.exists(ziel + rest):
                os.replace(ziel + rest, ziel + ".vor-einspielen" + rest)
        os.replace(ziel + ".neu", ziel)
        ausgabe("eingespielt: %s" % n)
    return len(namen)


STICK_ORT = "/mnt/emmstick"
SICHERUNG_ORT = "/mnt/emmsicherung"


def auf_sticks(daten, sticks, stick=STICK_ORT, sicherung=SICHERUNG_ORT):
    """Kopie der Datenbank auf den Daten-Stick; auf den Sicherungs-Stick zusätzlich Konfiguration, Berichte und Tageswerte (nie Zugangsdaten)."""
    if sticks.get("daten") == "ok":
        archivdb.sichern(daten, os.path.join(stick, "db-kopie"))
    if sticks.get("sicherung") == "ok":
        ziel = os.path.join(sicherung, "data")
        archivdb.sichern(daten, os.path.join(ziel, "db"))
        for name in ("konfig", "bericht", "statistik"):
            if os.path.isdir(os.path.join(daten, name)):
                shutil.copytree(os.path.join(daten, name), os.path.join(ziel, name), dirs_exist_ok=True, copy_function=shutil.copyfile)


def dienst(daten, einmal=False):
    offen = {}
    nachgetragen = None
    kopiert = {}
    while True:
        jetzt = time.time()
        heute = archivdb.tag_von(jetzt)
        for tag in (archivdb.tag_von(jetzt - 3600), heute):          # nach Mitternacht den Vortag abschließen
            if tag not in offen:
                offen[tag] = TagesArchiv(daten, tag)
            try:
                offen[tag].lauf(jetzt)
            except Exception as e:                                   # ein kaputter Wert darf den Dienst nicht beenden
                print("Archiv: %s: %s: %s" % (tag, type(e).__name__, e), flush=True)
        for tag in [t for t in offen if t not in (heute, archivdb.tag_von(jetzt - 3600))]:
            archivdb.stand(offen[tag].c, "fertig:" + tag, "berechnet")
            offen.pop(tag).schliessen()
        if nachgetragen != heute:
            try:
                nachtragen(daten, heute=archivdb.tag_von(jetzt - 3600), pause_s=0.0 if einmal else 2.0)
                nachgetragen = heute
                weg = speicherbetrieb.alte_rohdaten_loeschen(daten, heute)
                if weg:
                    print("Archiv: %d alte Rohdateien gelöscht" % len(weg), flush=True)
            except Exception as e:
                print("Archiv: Nachtragen: %s: %s" % (type(e).__name__, e), flush=True)
        sticks = (speicherorte.status() or {}).get("stick") or {}
        ok = sorted(r for r, z in sticks.items() if z == "ok")
        if not ok:
            kopiert = {}                                             # gezogen: nach dem Wiederstecken erneut kopieren
        if ok and kopiert != {heute: ok}:                            # einmal am Tag und gleich nach dem Einstecken
            try:
                auf_sticks(daten, sticks)
                kopiert = {heute: ok}
            except Exception as e:
                print("Archiv: Kopie auf den Stick: %s: %s" % (type(e).__name__, e), flush=True)
        if einmal:
            for a in offen.values():
                a.schliessen()
            return 0
        if (speicherorte.status() or {}).get("stunden") is not None:
            speicherbetrieb.ram_aufraeumen(speicherbetrieb.RAM_ORDNER, jetzt)
        time.sleep(TAKT_S)


def main(args):
    ap = argparse.ArgumentParser(prog="emm archiv")
    ap.add_argument("--daten", default=speicherorte.DATEN)
    ap.add_argument("--einmal", action="store_true", help="nachtragen, heute bis jetzt ablegen und beenden")
    ap.add_argument("--vergleich", action="store_true", help="Tagessummen mit statistik/tage.json vergleichen")
    ap.add_argument("--einspielen", metavar="ORDNER", help="Datenbank aus einer Sicherung zurückholen (Dienst vorher anhalten)")
    a = ap.parse_args(args)
    if a.einspielen:
        einspielen(a.daten, a.einspielen)
        return 0
    if a.vergleich:
        ab = vergleich(a.daten)
        for tag, k, alt, neu in ab:
            print("%s %-14s alt %8.2f  neu %s" % (tag, k, alt, "%8.2f" % neu if neu is not None else "fehlt"))
        print("%d Abweichungen über %d Tage" % (len(ab), len(alte_summen(a.daten))))
        return 1 if ab else 0
    return dienst(a.daten, einmal=a.einmal)
