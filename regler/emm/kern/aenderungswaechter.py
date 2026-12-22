"""Änderungswächter: merkt sich die zuletzt gelesenen Werte ausgewählter Register eines Geräts und protokolliert jede Änderung.

Er liest nichts selbst und sendet nie etwas. Der Kommunikator reicht ihm die Werte, die er ohnehin gelesen hat; welche Register beobachtet werden und wie sie heißen,
nennt der Treiber des Herstellers (`schreibweg.beobachten(art)`). Dieselben Dateien wie beim früheren Einzeldienst (`poller/konfig_waechter.py`):
  konfig/einstellungen_<gerät>.json              aktueller Stand; nur bei einer Änderung neu geschrieben (zusätzlich stündlich, damit „geprüft“ aktuell bleibt)
  bericht/einstellungen_aenderungen_<Tag>.jsonl  je Änderung eine Zeile (Zeit, Gerät, Adresse, alt, neu, Name, Sekunden seit dem letzten Schreibvorgang des Programms)
Der erste Lauf legt nur den Stand an. Nach einem Neustart gilt der gespeicherte Stand als Vergleich (Hinweis „beim Start gefunden“). Register, die öfter als
`UNRUHIG_MAX` je Stunde springen, werden nicht einzeln gemeldet.
"""
import collections
import datetime
import json
import os

UNRUHIG_MAX, UNRUHIG_FENSTER_S, RUHE_S = 6, 3600.0, 3600.0
PRUEF_S = 3600.0


def hexa(a):
    return "0x%04X" % a


def _atomar(pfad, obj):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(tmp, pfad)


class Aenderungen:
    def __init__(self, daten, geraet, adressen, namen=None, ohne_schreiblog=()):
        self.daten, self.geraet = daten, geraet
        self.adressen = set(adressen)
        self.namen = dict(namen or {})
        self.ohne_schreiblog = set(ohne_schreiblog)          # Quellen im Schreiblog, die keine Einstellung verändern (zum Beispiel die tägliche Uhr)
        self.pfad = os.path.join(daten, "konfig", "einstellungen_%s.json" % geraet)
        self.werte = {}
        self.unruhig = {}
        self.spruenge = collections.defaultdict(collections.deque)
        self.geprueft = 0.0
        self.schreiben_noetig = False
        self.beim_start = False
        self.erster_lauf = True
        try:
            with open(self.pfad, "r", encoding="utf-8") as f:
                alt = json.load(f)
            self.werte = {int(k, 16): v for k, v in alt.get("register", {}).items() if int(k, 16) in self.adressen}
            self.erster_lauf = not self.werte
            self.beim_start = bool(self.werte)
        except (OSError, ValueError, AttributeError):
            pass

    def _pi_schrieb_vor(self, jetzt):
        tag = datetime.datetime.fromtimestamp(jetzt).date().isoformat()
        letzte = None
        try:
            with open(os.path.join(self.daten, "bericht", "schreiblog_%s.jsonl" % tag), "r", encoding="utf-8") as f:
                for z in f:
                    try:
                        e = json.loads(z)
                    except ValueError:
                        continue
                    if e.get("geraet") == self.geraet and e.get("t") is not None and e.get("quelle") not in self.ohne_schreiblog:
                        letzte = e["t"]
        except OSError:
            return None
        return None if letzte is None else round(jetzt - letzte)

    def pruefen(self, neu, jetzt):
        """`neu`: {Adresse: Wert} der eben gelesenen Register. Gibt die gemeldeten Änderungen zurück."""
        neu = {a: v for a, v in neu.items() if a in self.adressen}
        aenderungen = []
        if not neu:
            return aenderungen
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
            if a in self.namen:
                ev["name"] = self.namen[a]
            if self.beim_start:
                ev["hinweis"] = "beim Start gefunden (Änderung seit dem letzten Stand, Zeitpunkt unbekannt)"
            aenderungen.append(ev)
        self.beim_start = False
        if self.erster_lauf:
            aenderungen = []
            self.schreiben_noetig = True
            self.erster_lauf = False
        if aenderungen:
            pi = self._pi_schrieb_vor(jetzt)
            for ev in aenderungen:
                ev.update({"t": round(jetzt, 3), "geraet": self.geraet, "pi_schrieb_vor_s": pi})
            tag = datetime.datetime.fromtimestamp(jetzt).date().isoformat()
            pfad = os.path.join(self.daten, "bericht", "einstellungen_aenderungen_%s.jsonl" % tag)
            os.makedirs(os.path.dirname(pfad), exist_ok=True)
            with open(pfad, "a", encoding="utf-8") as f:
                for ev in aenderungen:
                    f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        if self.schreiben_noetig or jetzt - self.geprueft > PRUEF_S:
            self._speichern(jetzt)
        return aenderungen

    def _speichern(self, jetzt):
        geaendert = self.schreiben_noetig
        zuletzt = round(jetzt) if geaendert else None
        if zuletzt is None:
            try:
                with open(self.pfad, "r", encoding="utf-8") as f:
                    zuletzt = json.load(f).get("zuletzt_geaendert")
            except (OSError, ValueError):
                pass
        _atomar(self.pfad, {"geraet": self.geraet, "quelle": "Kommunikator", "geprueft": round(jetzt), "zuletzt_geaendert": zuletzt,
                            "register": {hexa(a): v for a, v in sorted(self.werte.items())}})
        self.geprueft = jetzt
        self.schreiben_noetig = False
