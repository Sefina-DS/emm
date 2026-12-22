#!/usr/bin/env python3
"""EINSTELLUNGS-WÄCHTER: hält die Einstellungen der Wechselrichter (Arbeitsmodus, Min SOC, Netzladen, EPS, TOU usw.) auf dem Pi fest und protokolliert Änderungen.

KEIN eigener Zugriff auf die Geräte: Die RS485-Abfrager (`rs485_poller.py`, nur FC3/FC4) lesen die Einstellungsregister mit und schreiben sie in ihre Abfrage-Dateien
(`poll/<gerät>_<Tag>.jsonl`; der Arbeitsmodus 0x008B in jeder Runde, die übrigen Blöcke alle 60 s). Der Wächter liest nur diese Dateien. Es werden weder Dongles noch das Netzwerk
benutzt, und es wird nie etwas an ein Gerät gesendet.

Dateien (auf dem Pi, `--daten /mnt/emmdata/data`):
  konfig/einstellungen_<gerät>.json             der aktuelle Stand aller beobachteten Register; wird NUR bei einer Änderung neu geschrieben (zusätzlich stündlich, damit "geprüft" aktuell bleibt)
  bericht/einstellungen_aenderungen_<Tag>.jsonl  je Änderung eine Zeile: Zeit, Gerät, Register, alt, neu, Name (wenn bekannt), Sekunden seit dem letzten Schreibvorgang des Pi (Schreiblog)
Der erste Lauf legt nur den Stand an (keine Meldungen). Nach einem Neustart gilt der gespeicherte Stand als Vergleich, Änderungen in der Zwischenzeit werden mit
Hinweis "beim Start gefunden" gemeldet. Register, die mehr als 6-mal je Stunde springen, werden nicht einzeln gemeldet.
"""
import argparse
import collections
import datetime
import json
import os
import sys
import time

# Beobachtete Blöcke (FC3, Startadresse, Anzahl). Müssen in den Geräteprofilen stehen (Test prüft das): 0x008B steht dort schon in jeder Runde, die vier anderen mit alle_s = 60.
BLOECKE = [(3, 0x008B, 1), (3, 0x008C, 11), (3, 0x00A0, 25), (3, 0x011E, 2), (3, 0x016E, 6)]
ABGEDECKT = {a + i for fc, a, n in BLOECKE for i in range(n)}
MAX_ALTER_S = 300.0                                # eine Abfragezeile gilt nur, wenn sie höchstens so alt ist (sonst steht der Abfrager)
SCHWANZ_BYTES = 600_000                            # so viel vom Dateiende reicht für mehrere Runden (Zeilen bis ca. 1 KB, Runde 10 bis 14 s)
UNRUHIG_MAX, UNRUHIG_FENSTER_S, RUHE_S = 6, 3600.0, 3600.0
NAMEN = {
    0x008B: "Arbeitsmodus (0 Self Use, 1 Feed-in, 2 Backup, 3 Manual, 4 Peak Shaving, 5 TOU)", 0x008C: "Manual-Modus (0 Stopp, 1 Laden, 2 Entladen)",
    0x0093: "Self Use: Min SOC (oberes Byte) und Netzladen (unteres Byte)", 0x0094: "Self Use: Laden aus dem Netz bis (%)",
    0x0095: "Feed-in: Laden bis (oben) und Min SOC (unten)", 0x0096: "Backup: Laden bis (oben) und Min SOC (unten)",
    0x00A0: "Min ESC SOC (EpsRestartSoc)", 0x00B8: "EPS Min SOC", 0x011E: "Self-Use-Backup an", 0x011F: "Self-Use-Backup SOC",
}


def hexa(a):
    return "0x%04X" % a


def _schwanz(pfad):
    try:
        with open(pfad, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - SCHWANZ_BYTES))
            return f.read().decode("utf-8", "replace").splitlines()[1:]          # die erste Zeile ist meist angeschnitten
    except OSError:
        return []


def aus_abfragedateien(daten, geraet, jetzt):
    """Letzte gelesene Werte der beobachteten Blöcke aus den Abfrage-Dateien: ({Adresse: Wert}, {Block: Zeit der Zeile}). Fehlende Blöcke fehlen im Ergebnis."""
    gesucht = {(fc, a, n) for fc, a, n in BLOECKE}
    werte, zeiten = {}, {}
    heute = datetime.datetime.fromtimestamp(jetzt).date()
    for tag in (heute, heute - datetime.timedelta(days=1)):                    # kurz nach Mitternacht steht der Block noch in der Datei von gestern
        zeilen = _schwanz(os.path.join(daten, "poll", "%s_%s.jsonl" % (geraet, tag.isoformat())))
        for z in reversed(zeilen):
            if '"regs"' not in z or '"fc": 3' not in z:
                continue
            try:
                r = json.loads(z)
            except ValueError:
                continue
            blk = (r.get("fc"), r.get("addr"), r.get("n"))
            if blk not in gesucht or blk in zeiten or "regs" not in r or len(r["regs"]) != blk[2]:
                continue
            t = r.get("ts")
            if t is None or jetzt - t > MAX_ALTER_S:
                continue
            zeiten[blk] = t
            for i, v in enumerate(r["regs"]):
                werte[blk[1] + i] = v
            if len(zeiten) == len(gesucht):
                return werte, zeiten
    return werte, zeiten


def _atomar(pfad, obj):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(tmp, pfad)


class Waechter:
    def __init__(self, daten, geraet, uhr=time.time):
        self.daten, self.geraet, self.uhr = daten, geraet, uhr
        self.pfad = os.path.join(daten, "konfig", "einstellungen_%s.json" % geraet)
        self.werte = {}                                 # Adresse -> Wert (Stand auf dem Pi)
        self.unruhig = {}
        self.spruenge = collections.defaultdict(collections.deque)
        self.geprueft = 0.0
        self.schreiben_noetig = False
        self.beim_start = False
        self.erster_lauf = True
        self._laden()

    def _laden(self):
        try:
            with open(self.pfad, "r", encoding="utf-8") as f:
                alt = json.load(f)
            self.werte = {int(k, 16): v for k, v in alt.get("register", {}).items() if int(k, 16) in ABGEDECKT}      # Reste einer früheren Version (Dongle-Abzug) verwerfen
            self.erster_lauf = not self.werte
            self.beim_start = bool(self.werte)
        except (OSError, ValueError):
            pass

    def _pi_schrieb_vor(self, jetzt):
        """Sekunden seit dem letzten Schreibvorgang des Pi an diesem Gerät (aus dem Schreiblog von heute), sonst None."""
        tag = datetime.datetime.fromtimestamp(jetzt).date().isoformat()
        pfad = os.path.join(self.daten, "bericht", "schreiblog_%s.jsonl" % tag)
        letzte = None
        try:
            with open(pfad, "r", encoding="utf-8") as f:
                for z in f:
                    try:
                        e = json.loads(z)
                    except ValueError:
                        continue
                    if e.get("geraet") == self.geraet and e.get("t") is not None and e.get("quelle") != "uhr_taeglich.py":
                        letzte = e["t"]                   # der tägliche Uhrenabgleich verändert keine Einstellungen
        except OSError:
            return None
        return None if letzte is None else round(jetzt - letzte)

    def zyklus(self):
        """Ein Durchlauf. Gibt (Änderungen, fehlende Blöcke) zurück; schreibt Dateien nur bei Änderung."""
        jetzt = self.uhr()
        neu, zeiten = aus_abfragedateien(self.daten, self.geraet, jetzt)
        fehlend = [hexa(a) for fc, a, n in BLOECKE if (fc, a, n) not in zeiten]
        aenderungen = []
        if not neu:
            return aenderungen, fehlend
        for a, v in sorted(neu.items()):
            alt = self.werte.get(a)
            if alt is None:
                self.werte[a] = v
                self.schreiben_noetig = True
                continue
            if alt == v:
                if a in self.unruhig and jetzt - self.unruhig[a] > RUHE_S:
                    del self.unruhig[a]
                continue
            sp = self.spruenge[a]
            sp.append(jetzt)
            while sp and jetzt - sp[0] > UNRUHIG_FENSTER_S:
                sp.popleft()
            if a in self.unruhig or len(sp) > UNRUHIG_MAX:
                meldung = a not in self.unruhig
                self.unruhig[a] = jetzt
                self.werte[a] = v
                if meldung:
                    aenderungen.append({"adresse": hexa(a), "alt": alt, "neu": v, "hinweis": "unruhig: ändert sich ständig, wird nicht mehr einzeln gemeldet"})
                continue
            self.werte[a] = v
            self.schreiben_noetig = True
            ev = {"adresse": hexa(a), "alt": alt, "neu": v}
            if a in NAMEN:
                ev["name"] = NAMEN[a]
            if self.beim_start:
                ev["hinweis"] = "beim Start gefunden (Änderung seit dem letzten Stand, Zeitpunkt unbekannt)"
            aenderungen.append(ev)
        self.beim_start = False
        if self.erster_lauf:
            aenderungen = []                                       # der erste Lauf legt nur den Stand an
            self.schreiben_noetig = True
            self.erster_lauf = False
        if aenderungen:
            pi = self._pi_schrieb_vor(jetzt)
            for ev in aenderungen:
                ev.update({"t": round(max(zeiten.values()) if zeiten else jetzt, 3), "geraet": self.geraet, "pi_schrieb_vor_s": pi})
            self._protokollieren(jetzt, aenderungen)
        if self.schreiben_noetig or jetzt - self.geprueft > 3600.0:
            self._speichern(jetzt, bool(self.schreiben_noetig), fehlend)
        return aenderungen, fehlend

    def _protokollieren(self, jetzt, aenderungen):
        tag = datetime.datetime.fromtimestamp(jetzt).date().isoformat()
        pfad = os.path.join(self.daten, "bericht", "einstellungen_aenderungen_%s.jsonl" % tag)
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad, "a", encoding="utf-8") as f:
            for ev in aenderungen:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    def _speichern(self, jetzt, geaendert, fehlend):
        obj = {"geraet": self.geraet, "quelle": "RS485-Abfrager (poll-Dateien)", "geprueft": round(jetzt),
               "zuletzt_geaendert": round(jetzt) if geaendert else self._alt_geaendert(), "fehlende_bloecke": fehlend,
               "register": {hexa(a): v for a, v in sorted(self.werte.items())}}
        _atomar(self.pfad, obj)
        self.geprueft = jetzt
        self.schreiben_noetig = False

    def _alt_geaendert(self):
        try:
            with open(self.pfad, "r", encoding="utf-8") as f:
                return json.load(f).get("zuletzt_geaendert")
        except (OSError, ValueError):
            return None


def main():
    ap = argparse.ArgumentParser(description="Einstellungs-Wächter (liest nur die Abfrage-Dateien der RS485-Abfrager)")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--geraete", default="hybrid,pro", help="Gerätenamen der Abfrager, durch Komma getrennt")
    ap.add_argument("--intervall", type=float, default=60.0)
    ap.add_argument("--einmal", action="store_true", help="nur einen Durchlauf machen und beenden")
    a = ap.parse_args()
    ws = [Waechter(a.daten, g) for g in a.geraete.split(",")]
    while True:
        start = time.time()
        for w in ws:
            try:
                aend, fehlend = w.zyklus()
            except Exception as ex:                                # nie abstürzen, der Wächter ist nur eine Beobachtung
                print("%s: Fehler im Durchlauf: %s" % (w.geraet, ex), flush=True)
                continue
            for ev in aend:
                print("%s ÄNDERUNG %s: %s -> %s %s" % (w.geraet, ev["adresse"], ev["alt"], ev["neu"], ev.get("name", "")), flush=True)
            if fehlend and len(fehlend) < len(BLOECKE):
                print("%s: Blöcke ohne frische Abfrage: %s" % (w.geraet, ", ".join(fehlend)), flush=True)
        if a.einmal:
            return 0
        time.sleep(max(1.0, a.intervall - (time.time() - start)))


if __name__ == "__main__":
    sys.exit(main())
