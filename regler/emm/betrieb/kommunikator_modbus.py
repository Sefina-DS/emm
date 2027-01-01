"""Kommunikator für Modbus-TCP-Zähler im Heimnetz (zum Beispiel Carlo Gavazzi EM24): ein Dienst für alle Geräte der Familie. Er liest; geschrieben wird nur für die
Akkupflege (regelmäßiges Vollladen, ab Werk aus) über den Ladeschalter des Treibers.

Wie der HTTP-Kommunikator (`kommunikator_http.py`): jedes Gerät hat seine eigene Verbindung, ein Pool von Fäden liest die Geräte gleichzeitig, Status und Zeilenschreiben sind dieselben
(die Klasse erbt sie). Es gibt keine Aufträge außer dem Lesen aus der Geräteliste; jede schreibende Art wird abgelehnt, der Transport kennt keine Schreibfunktion.

Konfiguration (TOML), Beispiel `/etc/emm/kommunikator/em24-tcp-01.toml`:
    transport = "modbus-tcp"
    treiber = "gavazzi"                  # Hersteller-Modul `emm.hersteller.<treiber>.lesen`
    intervall_s = 2                      # optional, mindestens 2 (andere Geräte lesen denselben Zähler mit)
    timeout_s = 2.0                      # optional, 0,2 bis 10
    [quellen]
    anlage = "/mnt/emmdata/data/konfig/anlage.json"      # dort stehen die Zähler als Erzeuger (`wechselrichter`, art `modbus-zaehler`); keine Adressen in der Konfiguration
Treiber: `geraete(quellen)`, `lese(g, timeout)`, `eintrag(g, werte, fehler)`, `zeile(lasten, erzeuger, jetzt)`."""
import concurrent.futures
import json
import os
import signal
import time
import tomllib

from emm.kern import speicherorte
from emm.kern import akkupflege, akkuwerte
from emm.betrieb import kommunikator as km
from emm.betrieb import kommunikator_http as kh

MIN_INTERVALL_S = 2.0


def konfig_aus_dict(d):
    if d.get("transport") != "modbus-tcp":
        raise km.KonfigFehler("transport muss \"modbus-tcp\" sein")
    k = kh.konfig_aus_dict(dict(d, transport="http-rpc", schreiben=False, timeout_s=d.get("timeout_s", 2.0)))
    if k.intervall_s < MIN_INTERVALL_S:
        raise km.KonfigFehler("intervall_s muss mindestens %.0f sein (der Zähler wird auch von anderen Geräten gelesen)" % MIN_INTERVALL_S)
    k.transport, k.port = "modbus-tcp", "modbus-tcp"
    return k


def konfig_laden(pfad):
    try:
        with open(pfad, "rb") as f:
            return konfig_aus_dict(tomllib.load(f))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise km.KonfigFehler("%s: %s" % (pfad, e))


class ModbusKommunikator(kh.HttpKommunikator):
    def __init__(self, konfig, lesefn=None, **kw):
        super().__init__(konfig, **kw)
        self.name = "kommunikator-modbus"
        self.lesefn = lesefn or self.modul.lese

    def _eines(self, g):
        """(Eintrag, Fehlerart oder None); ein Fehler des Geräts beendet den Dienst nie."""
        try:
            werte = self.lesefn(g, self.k.timeout_s)
        except Exception as e:
            return self.modul.eintrag(g, None, type(e).__name__), type(e).__name__
        try:
            return self.modul.eintrag(g, werte, None), None
        except Exception as e:
            return self.modul.eintrag(g, None, type(e).__name__), type(e).__name__

    def runde(self, pool=None):
        """Ein Durchlauf aller Geräte gleichzeitig. Erzeuger gehen in eine Zeile nach `poll/erzeugerzaehler_<Tag>.jsonl`, ein gewählter Netzzähler in eine Zeile nach
        `poll/zaehler_<Tag>.jsonl`. Gibt die Zeile der Erzeuger zurück (sonst die des Netzzählers, ohne Geräte `None`); in der Probe wird nichts geschrieben."""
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
            ergebnisse = [(g, f.result()) for g, f in [(g, pool.submit(self._eines, g)) for g in liste]]
        finally:
            if eigener:
                pool.shutdown(wait=True)
        t = self.jetzt()
        erzeuger, netz, akkus, haus = [], [], [], []
        art_akku = getattr(self.modul, "ART_AKKU", None)
        for g, (e, fehler) in ergebnisse:
            st = self.statistik.setdefault(g["schluessel"], {"ok": 0, "fehler": 0, "fehler_serie": 0, "letzte_antwort_ts": None})
            if fehler:
                st["fehler"] += 1
                st["fehler_serie"] += 1
            else:
                st["ok"] += 1
                st["fehler_serie"] = 0
                st["letzte_antwort_ts"] = round(t, 3)
            if g["art"] == getattr(self.modul, "ART_MESS", None):
                haus.append(self.modul.messpunkt_zeile(g, e, t))
                continue
            (netz if g["art"] == self.modul.ART_NETZ else akkus if g["art"] == art_akku else erzeuger).append(e)
        for alt in set(self.statistik) - set(self.geraete):
            del self.statistik[alt]
        self.runde_dauer_s = round(self.jetzt() - start, 3)
        self.runden += 1
        zeilen = []
        if erzeuger:
            zeilen.append(self.modul.zeile([], erzeuger, t))
        zeilen.extend(self.modul.netz_zeile(e, t) for e in netz)
        zeilen.extend(haus)
        if akkus:
            zeilen.append(self.modul.akku_zeile(akkus, t))
            if not self.probe:
                try:
                    akkuwerte.merke(os.path.dirname(os.path.abspath(self.k.out)), akkus, t)
                except OSError as e:
                    print("Akkuwerte nicht speicherbar: %s" % e, flush=True)
        if not self.probe and hasattr(self.modul, "ladeschalter"):
            try:
                self._akkupflege([(g, e) for g, (e, _) in ergebnisse if g["art"] == art_akku], t)
            except Exception as e:           # die Pflege darf das Lesen nie anhalten
                print("Akkupflege: %s: %s" % (type(e).__name__, e), flush=True)
        for z in zeilen:
            if self.probe:
                self.letzte_zeilen.append(z)
            else:
                datei = speicherorte.schreib_datei(self.k.out, z["dev"], z["t"])
                with open(datei, "a", encoding="utf-8") as f:
                    f.write(json.dumps(z, ensure_ascii=False) + "\n")
        return zeilen[0] if zeilen else None

    def _akkupflege(self, paare, jetzt):
        """Die Regeln stehen in `kern.akkupflege`, der Schalter kommt vom Treiber."""
        daten = os.path.dirname(os.path.abspath(self.k.out))
        akkus = []
        for g, e in paare:
            schalter = self.modul.ladeschalter(g, self.k.timeout_s)
            grenzen = schalter.grenzen() if schalter is not None and "fehler" not in e else {}
            akkus.append({"schluessel": g["schluessel"], "name": g["name"], "gruppe": "%s:%s" % (g["ip"], g["port"]), "werte": e, "grenzen": grenzen,
                          "schalter": schalter, "zugang": self.modul.zugang(g)})
        if akkus or os.path.exists(os.path.join(daten, "bericht", "akkupflege.json")):
            akkupflege.runde(daten, akkus, jetzt, lambda z: self.modul.ladeschalter(z, self.k.timeout_s), lambda s: print(s, flush=True))

    def _ausfuehren(self, kennung, a, quelle="auftraege"):
        return {"ok": False, "fehler": "diese Verbindung nimmt keine Aufträge an (nur Lesen nach Geräteliste)"}, None


def main(a):
    """Aufruf aus `kommunikator.main` für Konfigurationen mit `transport = "modbus-tcp"`."""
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
    kom = ModbusKommunikator(k, probe=a.probe, modul=None)
    kom.name = name
    signal.signal(signal.SIGTERM, lambda *_: kom.halt.set())
    print("Kommunikator %s: Modbus TCP, Treiber %s, %d Arbeiter, alle %.0f s" % (os.path.basename(a.konfig), k.treiber, k.arbeiter, k.intervall_s), flush=True)
    try:
        kom.lauf()
        if a.probe:
            for z in kom.letzte_zeilen:
                print(json.dumps(z, ensure_ascii=False))
    except KeyboardInterrupt:
        pass
    return 0
