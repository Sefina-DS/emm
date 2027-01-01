"""Kommunikator für Geräte mit HTTP-RPC im Heimnetz (zum Beispiel Shelly): ein Dienst für alle Geräte der Familie, Phase S1: NUR LESEN (Plan, Abschnitt 8).

Phase S4: mit `schreiben = true` nimmt er zusätzlich Aufträge `schalten` aus dem Ordner `<lauf>/schreiben/` an (`emm.hersteller.<treiber>.schreibweg`, nur Lasten der
Geräteliste, Schaltlimit, Rücklesen, Protokoll); alle übrigen schreibenden Arten bleiben abgelehnt. Das Gerät wird mit `geraet` (Schlüssel, zum Beispiel `last:<Name>`) oder
mit `<Adresse>#<Ausgang>` benannt, damit auch Programme ohne Namen schalten können, die nur Adresse und Ausgang kennen.

Unterschied zum RS485-Kommunikator (`kommunikator.py`): bei HTTP hat jedes Gerät seine eigene Verbindung, darum arbeitet ein Pool von Fäden die Geräte gleichzeitig
ab, und ein ausgefallenes Gerät kostet höchstens `timeout_s` in seinem Faden. Auftragsweg, Status, Priorität und Schreibfreigabe sind dieselben wie dort
(die Klasse erbt sie); es gibt nur `lesen`-Aufträge (ein GET auf einen erlaubten Pfad eines Geräts der Liste), alles Schreibende wird abgelehnt.

Konfiguration (TOML), Beispiel `/etc/emm/kommunikator/shelly-http-01.toml`:
    transport = "http-rpc"
    treiber = "shelly"                   # Hersteller-Modul `emm.hersteller.<treiber>.lesen`
    out = "/mnt/emmdata/data/poll"       # optional
    lauf = "/run/emm/kommunikator/shelly-http-01"   # optional (Vorgabe: Konfigname unter /run/emm/kommunikator)
    intervall_s = 10                     # optional, mindestens 2
    timeout_s = 1.5                      # optional, 0,2 bis 10
    arbeiter = 8                         # optional, 1 bis 32
    [quellen]                            # Dateien, aus denen der Treiber die Geräteliste liest (jeden Durchlauf neu); keine Adressen in der Konfiguration
    lasten = "/mnt/emmdata/data/konfig/lasten.json"
    anlage = "/mnt/emmdata/data/konfig/anlage.json"

Der Treiber (`geraete(quellen)`, `pfad(g)`, `eintrag(g, status, fehler)`, `zeile(lasten, erzeuger, jetzt)`) bestimmt Geräteliste, Abfrage und Zeilenformat.
"""
import concurrent.futures
import importlib
import json
import os
import re
import time
import tomllib
import types

from emm.kern import speicherorte
from emm import version
from emm.betrieb import kommunikator as km
from emm.betrieb import zaehlerausgang
from emm.transport import http_rpc

LESE_PFAD = re.compile(r"^/(shelly|rpc/[A-Za-z0-9_]+\.Get[A-Za-z]*)(\?[A-Za-z0-9_=&.-]{0,100})?$")      # nur lesende Abfragen
MIN_INTERVALL_S = 2.0


class HttpKonfig:
    """Hat die Felder, die der geerbte Auftragsweg und der Status brauchen (`lauf`, `schreiben`, `port`, `out`, `daten`, `geraete`)."""

    def __init__(self, treiber, out, lauf, intervall_s, timeout_s, arbeiter, quellen):
        self.transport, self.treiber, self.out, self.lauf = "http-rpc", treiber, out, lauf
        self.intervall_s, self.timeout_s, self.arbeiter, self.quellen = intervall_s, timeout_s, arbeiter, quellen
        self.schreiben = False                              # Vorgabe: nur Lesen; `schreiben = true` erlaubt Aufträge `schalten`
        self.zaehlerausgang = False                         # `zaehlerausgang = true`: die Gegenstellen dürfen den Netzwert bei diesem Kommunikator abholen
        self.port, self.baud, self.geraete = "http-rpc", 0, []
        self.daten = os.path.dirname(out.rstrip("/\\")) or out


def konfig_aus_dict(d):
    if d.get("transport") != "http-rpc":
        raise km.KonfigFehler("transport muss \"http-rpc\" sein")
    treiber = d.get("treiber")
    if not isinstance(treiber, str) or not re.match(r"^[a-z0-9_]{1,32}$", treiber):
        raise km.KonfigFehler("treiber fehlt oder ist ungültig")
    zahlen = {}
    for name, vorgabe, lo, hi in (("intervall_s", 10.0, MIN_INTERVALL_S, 3600.0), ("timeout_s", 1.5, 0.2, 10.0), ("arbeiter", 8, 1, 32)):
        w = d.get(name, vorgabe)
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not lo <= w <= hi:
            raise km.KonfigFehler("%s muss zwischen %s und %s liegen" % (name, lo, hi))
        zahlen[name] = int(w) if name == "arbeiter" else float(w)
    quellen = d.get("quellen") or {}
    if not isinstance(quellen, dict) or not all(isinstance(v, str) for v in quellen.values()):
        raise km.KonfigFehler("quellen muss eine Tabelle aus Dateipfaden sein")
    if d.get("schreiben") is not None and not isinstance(d["schreiben"], bool):
        raise km.KonfigFehler("schreiben muss true oder false sein")
    k = HttpKonfig(treiber, str(d.get("out", km.VORGABE_OUT)), d.get("lauf"), zahlen["intervall_s"], zahlen["timeout_s"], zahlen["arbeiter"], quellen)
    k.schreiben = bool(d.get("schreiben", False))
    if d.get("zaehlerausgang") is not None and not isinstance(d["zaehlerausgang"], bool):
        raise km.KonfigFehler("zaehlerausgang muss true oder false sein")
    k.zaehlerausgang = bool(d.get("zaehlerausgang", False))
    if d.get("daten"):
        k.daten = str(d["daten"])
    return k


def konfig_laden(pfad):
    try:
        with open(pfad, "rb") as f:
            return konfig_aus_dict(tomllib.load(f))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise km.KonfigFehler("%s: %s" % (pfad, e))


class HttpKommunikator(km.Kommunikator):
    def __init__(self, konfig, abfrage=http_rpc.get, probe=False, jetzt=time.time, schlaf=time.sleep, modul=None):
        self.k, self.probe, self.jetzt, self.schlaf = konfig, probe, jetzt, schlaf
        import threading
        self.halt = threading.Event()
        self.letzte_zeilen = []
        self.statistik = {}
        self.auftraege_erledigt = 0
        self.wartezeit_max_s = 0.0
        self.halten = {}
        self._status_ts = 0.0
        self.name = "kommunikator-http"
        self.abfrage = abfrage
        self.modul = modul or importlib.import_module("emm.hersteller.%s.lesen" % konfig.treiber)
        self.geraete = {}                                   # Schlüssel -> Gerät der letzten Runde (für Aufträge)
        self.runde_dauer_s = 0.0
        self.runden = 0

    # ---- Lesen ----
    def _eines(self, g):
        """(Eintrag, Fehlerart oder None) für ein Gerät; die Statistik wird im Hauptfaden geführt."""
        if hasattr(self.modul, "lese_eintrag"):               # der Treiber liest selbst (zum Beispiel aus einer Cloud)
            try:
                return self.modul.lese_eintrag(g, self.k.timeout_s)
            except Exception as e:
                return {"schluessel": g["schluessel"], "name": g["name"], "w": None, "fehler": type(e).__name__}, type(e).__name__
        if g.get("art") in ("zaehler", "messpunkt"):          # Netzzähler: mehrere Abfragen, der Treiber setzt die Messwerte zusammen
            try:
                return self.modul.lese_zaehler(g, self.abfrage, self.k.timeout_s), None
            except http_rpc.HttpFehler as e:
                return {"fehler": e.art}, e.art
            except Exception as e:
                return {"fehler": type(e).__name__}, type(e).__name__
        try:
            st = self.abfrage(g["ip"], self.modul.pfad(g), self.k.timeout_s)
            if hasattr(self.modul, "nachlesen"):                       # zweite Abfrage, wenn die erste nicht alle Messwerte enthält
                st = self.modul.nachlesen(g, st, self.abfrage, self.k.timeout_s)
        except http_rpc.HttpFehler as e:
            return self.modul.eintrag(g, None, e.art), e.art
        except Exception as e:                              # Fehler des Treibers oder der Attrappe: als Gerätefehler zählen, nie den Dienst beenden
            return self.modul.eintrag(g, None, type(e).__name__), type(e).__name__
        if not isinstance(st, dict):
            return self.modul.eintrag(g, None, "ValueError"), "ValueError"
        try:
            return self.modul.eintrag(g, st, None), None
        except Exception as e:
            return self.modul.eintrag(g, None, type(e).__name__), type(e).__name__

    def runde(self, pool=None):
        """Ein Durchlauf aller Geräte gleichzeitig. Gibt die Zeile zurück (oder None ohne Geräte) und schreibt sie, außer in der Probe."""
        try:
            liste = self.modul.geraete(self.k.quellen)
        except Exception as e:
            print("Geräteliste nicht lesbar: %s" % e, flush=True)
            liste = []
        self.geraete = {g["schluessel"]: g for g in liste}
        start = self.jetzt()
        eigener = pool is None
        pool = pool or concurrent.futures.ThreadPoolExecutor(max_workers=self.k.arbeiter)
        try:
            futs = [(g, pool.submit(self._eines, g)) for g in liste]
            ergebnisse = [(g, f.result()) for g, f in futs]
        finally:
            if eigener:
                pool.shutdown(wait=True)
        lasten, erzeuger, zaehler, akkus, haus = [], [], [], [], []
        t = self.jetzt()
        for g, (e, fehler) in ergebnisse:
            st = self.statistik.setdefault(g["schluessel"], {"ok": 0, "fehler": 0, "fehler_serie": 0, "letzte_antwort_ts": None})
            if fehler:
                st["fehler"] += 1
                st["fehler_serie"] += 1
            else:
                st["ok"] += 1
                st["fehler_serie"] = 0
                st["letzte_antwort_ts"] = round(t, 3)
            if g["art"] == "akku":
                akkus.append(e)
            elif g["art"] == "messpunkt":
                haus.append(self.modul.messpunkt_zeile(g, None if fehler else e, t, fehler))
            elif g["art"] == "zaehler":
                zaehler.append(self.modul.zaehler_zeile(None if fehler else e, t, fehler))
            else:
                (lasten if g["art"] == "last" else erzeuger).append(e)
        for alt in set(self.statistik) - set(self.geraete):
            del self.statistik[alt]                         # Gerät aus der Liste verschwunden
        self.runde_dauer_s = round(self.jetzt() - start, 3)
        self.runden += 1
        zeilen = list(zaehler) + haus
        if lasten or erzeuger:
            zeilen.insert(0, self.modul.zeile(lasten, erzeuger, t))
        if akkus:
            zeilen.append(self.modul.akku_zeile(akkus, t))
        for z in zeilen:
            if self.probe:
                self.letzte_zeilen.append(z)
            else:
                datei = speicherorte.schreib_datei(self.k.out, z["dev"], z["t"])
                with open(datei, "a", encoding="utf-8") as f:
                    f.write(json.dumps(z, ensure_ascii=False) + "\n")
        return zeilen[0] if zeilen else None

    # ---- Aufträge (nur lesen) ----
    def _finde(self, bezeichnung):
        """Gerät der letzten Runde nach Schlüssel (`last:<Name>`) oder nach `<Adresse>#<Ausgang>`; nur Geräte der Liste (die Liste ist die Whitelist)."""
        if not isinstance(bezeichnung, str):
            return None
        if bezeichnung in self.geraete:
            return self.geraete[bezeichnung]
        for g in self.geraete.values():
            if g.get("art") == "last" and "%s#%s" % (g.get("ip"), g.get("ausgang")) == bezeichnung:
                return g
        return None

    def _schreibauftrag(self, kennung, a, quelle):
        art = a.get("art")
        modul, fehler = None, None
        try:
            modul = importlib.import_module("emm.hersteller.%s.schreibweg" % self.k.treiber)
        except ImportError as e:
            fehler = "Treiber %s hat keinen Schreibweg (%s)" % (self.k.treiber, e)
        arten = getattr(modul, "ARTEN", ("schalten",))
        if art not in arten:
            return {"ok": False, "fehler": "für diese Verbindung gibt es nur die schreibende Art %s, nicht %s" % (", ".join(arten), art)}, None
        if quelle != "schreiben":
            return {"ok": False, "fehler": "schreibende Aufträge nur im Ordner schreiben/ (%s)" % art}, None
        if not self.k.schreiben:
            return {"ok": False, "fehler": "schreibende Aufträge sind in dieser Phase nicht freigegeben (schreiben = false)"}, None
        g = self._finde(a.get("geraet"))
        if g is None:
            return {"ok": False, "fehler": "unbekanntes Gerät %r" % (a.get("geraet"),)}, None
        if modul is None:
            return {"ok": False, "fehler": fehler}, None
        k = types.SimpleNamespace(geraet=g, get=self.abfrage, timeout=max(self.k.timeout_s, 3.0), daten=self.k.daten, von=a.get("von", "?"), jetzt=self.jetzt, schlaf=self.schlaf)
        try:
            erg = modul.auftrag(art, a.get("parameter") or {}, k)
        except Exception as e:
            return {"ok": False, "fehler": "%s: %s" % (type(e).__name__, e)}, None
        print("Schreibauftrag %s von %s an %s: ok=%s %s" % (kennung, a.get("von", "?"), g["name"], erg.get("ok"), erg.get("ergebnis") or erg.get("fehler") or ""), flush=True)
        return erg, None

    def nachlauf(self):
        """Treiber mit zeitlich begrenzten Vorgaben stellen hier zurück (`schreibweg.nachlauf`); nur mit Schreibfreigabe."""
        if not self.k.schreiben or self.probe:
            return
        try:
            modul = importlib.import_module("emm.hersteller.%s.schreibweg" % self.k.treiber)
        except ImportError:
            return
        if hasattr(modul, "nachlauf"):
            try:
                modul.nachlauf(types.SimpleNamespace(geraete=self.geraete, daten=self.k.daten, jetzt=self.jetzt, schlaf=self.schlaf))
            except Exception as e:
                print("Nachlauf: %s: %s" % (type(e).__name__, e), flush=True)

    def _ausfuehren(self, kennung, a, quelle="auftraege"):
        art = a.get("art")
        if art in km.SCHREIBENDE_ARTEN:
            return self._schreibauftrag(kennung, a, quelle)
        if art != "lesen":
            return {"ok": False, "fehler": "unbekannte Art %r" % (art,)}, None
        g = self._finde(a.get("geraet"))
        if g is None:
            return {"ok": False, "fehler": "unbekanntes Gerät %r" % (a.get("geraet"),)}, None
        pfad = (a.get("parameter") or {}).get("pfad")
        if not isinstance(pfad, str) or not LESE_PFAD.match(pfad):
            return {"ok": False, "fehler": "pfad muss eine lesende Abfrage sein (/shelly oder /rpc/<Komponente>.Get...)"}, None
        try:
            return {"ok": True, "antwort": self.abfrage(g["ip"], pfad, self.k.timeout_s)}, None
        except http_rpc.HttpFehler as e:
            return {"ok": False, "fehler": "%s: %s" % (e.art, e)}, None

    def status_schreiben(self, erzwingen=False):
        if not self.k.lauf or (not erzwingen and self.jetzt() - self._status_ts < km.STATUS_ALLE_S):
            return
        self._status_ts = self.jetzt()
        os.makedirs(self.k.lauf, exist_ok=True)
        self._atomar(os.path.join(self.k.lauf, "status.json"), {
            "verbindung": self.name, "version": version.lese(), "pid": os.getpid(), "ts": round(self.jetzt(), 3), "port": self.k.port, "geraete": self.statistik,
            "schreiben_erlaubt": self.k.schreiben, "halten": {}, "warteschlange": len(self._eingang()), "auftraege_erledigt": self.auftraege_erledigt,
            "auftrag_wartezeit_max_s": round(self.wartezeit_max_s, 3), "runde_dauer_s": self.runde_dauer_s, "runden": self.runden,
            "arbeiter": self.k.arbeiter, "geraete_anzahl": len(self.geraete)})
        self.aufraeumen()

    def lauf(self):
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=self.k.arbeiter)
        ausgang = None
        try:
            if self.k.zaehlerausgang and not self.probe:
                ausgang = zaehlerausgang.Ausgaenge(self.k.daten)
            if not self.probe:
                os.makedirs(self.k.out, exist_ok=True)
                if self.k.lauf:
                    for u in ("auftraege", "antworten", "schreiben"):
                        os.makedirs(self._ordner(u), exist_ok=True)
                    os.chmod(self._ordner("schreiben"), 0o770)
            faellig = self.jetzt()                          # festes Raster: jede Runde beginnt `intervall_s` nach der vorigen (kein Wegdriften durch Laufzeit und Wartestufen)
            while not self.halt.is_set():
                self.runde(pool)
                if ausgang is not None:
                    ausgang.abgleichen(self.geraete.values())
                self.nachlauf()
                self.status_schreiben()
                if self.probe:
                    return
                faellig += self.k.intervall_s
                if faellig < self.jetzt():
                    faellig = self.jetzt()                  # eine Runde war länger als das Intervall: nicht aufholen, sondern neu ansetzen
                while not self.halt.is_set():
                    rest = faellig - self.jetzt()
                    if rest <= 0:
                        break
                    self.auftraege_abarbeiten()
                    self.status_schreiben()
                    self.halt.wait(min(0.1, rest))
        finally:
            if ausgang is not None:
                ausgang.schliessen()
            pool.shutdown(wait=True)


def main(a):
    """Aufruf aus `kommunikator.main` für Konfigurationen mit `transport = "http-rpc"` (`a`: ausgewertete Argumente)."""
    import signal
    try:
        k = konfig_laden(a.konfig)
    except km.KonfigFehler as e:
        print("Konfiguration fehlerhaft: %s" % e)
        return 2
    if a.out:
        k.out = a.out
    name = os.path.splitext(os.path.basename(a.konfig))[0]
    if a.probe:
        k.lauf = None
    elif k.lauf is None:
        k.lauf = os.path.join("/run/emm/kommunikator", name)
    kom = HttpKommunikator(k, probe=a.probe)
    kom.name = name
    signal.signal(signal.SIGTERM, lambda *_: kom.halt.set())
    print("Kommunikator %s: HTTP-RPC, Treiber %s, %d Arbeiter, alle %.0f s" % (os.path.basename(a.konfig), k.treiber, k.arbeiter, k.intervall_s), flush=True)
    try:
        kom.lauf()
        if a.probe:
            for z in kom.letzte_zeilen:
                print(json.dumps(z, ensure_ascii=False))
    except KeyboardInterrupt:
        pass
    return 0
