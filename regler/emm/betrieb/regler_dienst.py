"""Dienst `emm-regler` (Release-Plan R3.1): der aktive Regler, nur zwei Betriebsarten: **aus** und **an**.

* **aus** (Vorgabe, so ausgeliefert): Der Dienst läuft, liest nichts von den Geräten und sendet nichts. Beim Wechsel von an auf aus werden die gehaltenen
  Vorgaben freigegeben und die Geräte gehen in ihren eigenen Betrieb zurück (Hybrid: Self-Use).
* **an**: Der Regler darf schreiben. Er arbeitet nur über Kommunikatoren mit freigegebenem Schreiben (`schreiben = true`, Auftrag `regel`), nie über eine eigene
  Schnittstelle. Es gibt keinen Schattenbetrieb: Entweder der Regler schreibt oder nicht (Entscheidung R-E10).

Schutz (R3.2) bleibt unverändert und liegt im Regler und in den Treibern: Wächter, Schreiblimit, Schreibfrist, Halten mit TTL (ohne neuen Auftrag gibt der Kommunikator
nach `ttl_s` selbst frei), Freigabe bei Dienstende. Jeder Fehler (Wächter, Treiber, fehlender Kommunikator) führt zur Freigabe aller Geräte; danach wird nach einer
Pause neu begonnen. Der Regler hat nie mehr als EINE Verbindung je Gerät.

Einstellung: `<Daten>/konfig/regler.json` (`{"an": false}`). Status: `<Daten>/bericht/regler_status.json`; Protokoll der Entscheidungen:
`<Daten>/bericht/regler_<Tag>.jsonl` (nur Takte mit Aktionen).

Die Treiber der Hersteller werden von außen übergeben (`bauen_fn`), damit dieses Modul keinen Hersteller kennt (Architekturregel).
"""
import datetime
import dataclasses
import json
import os
import signal
import threading
import time

from emm.kern import einspeisung
from emm import version
from emm.kern import konfig, waechter
from emm.kern.regler import Regler

TAKT_S = 5.0
PAUSE_NACH_FEHLER_S = 30.0
VORGABE = {"an": False}


def _mit_grenze(cfg, daten):
    """Eine unter „Netzbetreiber“ eingetragene Einspeisegrenze ersetzt die der Regler-Konfiguration."""
    w = einspeisung.fest_grenze_w(daten)[0]
    return cfg if w is None else dataclasses.replace(cfg, einspeise_grenze_w=int(w))


class ReglerDienstFehler(Exception):
    pass


# ---- Einstellung ----

def einstellung_pfad(daten):
    return os.path.join(daten, "konfig", "regler.json")


def status_pfad(daten):
    return os.path.join(daten, "bericht", "regler_status.json")


def lade(daten):
    """Gültige Einstellung; fehlt die Datei oder ist sie ungültig, gilt die Vorgabe (aus)."""
    try:
        with open(einstellung_pfad(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return dict(VORGABE)
    if not isinstance(d, dict) or not isinstance(d.get("an"), bool):
        return dict(VORGABE)
    return {"an": d["an"]}


def speichern(daten, an):
    if not isinstance(an, bool):
        raise ReglerDienstFehler("an: Ja oder Nein erwartet")
    pfad = einstellung_pfad(daten)
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"an": an}, f)
    os.replace(tmp, pfad)
    return {"an": an}


def status_lesen(daten, jetzt=None):
    """Der letzte Status des Dienstes mit `alter_s`, oder None. Ein Status älter als 60 s gilt als „Dienst läuft nicht“ (`lebt` = False)."""
    try:
        with open(status_pfad(daten), "r", encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(s, dict) or not isinstance(s.get("t"), (int, float)):
        return None
    jetzt = time.time() if jetzt is None else jetzt
    s["alter_s"] = max(0, round(jetzt - s["t"]))
    s["lebt"] = s["alter_s"] <= 60
    return s


def _schreibe_json(pfad, inhalt):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(inhalt, f, ensure_ascii=False)
    os.replace(tmp, pfad)


# ---- Ablauf ----

class Lauf:
    """Zustand des Dienstes. `bauen_fn(cfg, daten)` liefert die Geräte (dict Name -> Gerät, nur über Kommunikatoren); `cfg_fn()` die Reglerkonfiguration."""

    def __init__(self, daten, bauen_fn, cfg_fn=None, jetzt=time.time, melder=print):
        self.daten, self.bauen_fn, self.jetzt, self.melder = daten, bauen_fn, jetzt, melder
        self.cfg_fn = cfg_fn or (lambda: _mit_grenze(konfig.standard_konfig(), self.daten))
        self.regler = None
        self.geraete = {}
        self.fehler = None
        self.pause_bis = 0.0
        self.letzte = []

    # --- Geräte freigeben ---
    def freigeben(self):
        """Gibt alle Geräte frei und beendet die Verbindungen; Fehler dabei werden gemeldet, aber nicht weitergegeben (es soll immer alles probiert werden)."""
        t = self.jetzt()
        for n, g in list(self.geraete.items()):
            for aktion in ("freigeben", "stoppen"):
                try:
                    f = getattr(g, aktion)
                    f(t) if aktion == "freigeben" else f()
                except Exception as e:                         # noqa: BLE001 - alles probieren
                    self.melder("Regler: %s bei %s fehlgeschlagen: %s" % (aktion, n, e))
        self.geraete, self.regler = {}, None

    # --- ein Durchlauf ---
    def durchlauf(self):
        """Ein Durchlauf der Schleife: gibt den Status zurück (wurde schon geschrieben)."""
        t = self.jetzt()
        an = lade(self.daten)["an"]
        if not an:
            if self.geraete:
                self.freigeben()
                self.melder("Regler: aus, Geräte freigegeben")
            self.fehler, self.pause_bis, self.letzte = None, 0.0, []
            return self._status(t, an, "aus")
        if t < self.pause_bis:
            return self._status(t, an, "pause")
        try:
            if self.regler is None:
                cfg = self.cfg_fn()
                self.geraete = self.bauen_fn(cfg, self.daten)
                self.regler = Regler(cfg, self.geraete, melder=self.melder)
                self.melder("Regler: an, Geräte: %s" % ", ".join(sorted(self.geraete)))
            akt = self.regler.takt(t)
            for g in self.geraete.values():
                g.halten_schritt(t)
            self.fehler = None
            self._protokoll(t, akt)
            return self._status(t, an, "an")
        except Exception as e:                                 # noqa: BLE001 - jeder Fehler: sicher freigeben
            art = "Wächter" if isinstance(e, waechter.WaechterFehler) else "Fehler"
            self.fehler = "%s: %s" % (art, e)
            self.melder("Regler: %s, Geräte werden freigegeben, neuer Versuch in %.0f s" % (self.fehler, PAUSE_NACH_FEHLER_S))
            self.freigeben()
            self.pause_bis = t + PAUSE_NACH_FEHLER_S
            return self._status(t, an, "fehler")

    def _protokoll(self, t, akt):
        zeilen = [{"art": a.art, "geraet": getattr(a, "geraet", None), "wert": getattr(getattr(a, "wert", None), "value", getattr(a, "wert", None))} for a in akt]
        zeilen = [z for z in zeilen if z["art"] != "meldung" or z["wert"]]
        if not zeilen:
            return
        self.letzte = (self.letzte + [{"t": round(t), **z} for z in zeilen])[-10:]
        tag = datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d")
        pfad = os.path.join(self.daten, "bericht", "regler_%s.jsonl" % tag)
        try:
            os.makedirs(os.path.dirname(pfad), exist_ok=True)
            with open(pfad, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": round(t, 1), "aktionen": zeilen}, ensure_ascii=False) + "\n")
        except OSError as e:
            self.melder("Regler: Protokoll nicht schreibbar: %s" % e)

    def _status(self, t, an, zustand):
        m = self.regler.manager if self.regler else None
        s = {"t": t, "version": version.lese(), "an": an, "dienst": zustand, "fehler": self.fehler,
             "zustand": m.zustand.value if m else None, "haupt": m.haupt if m else None,
             "rollen": {n: (r.value if r else None) for n, r in self.regler.rollen.items()} if self.regler else {},
             "geraete": sorted(self.geraete), "letzte_aktionen": self.letzte, "pause_s": max(0, round(self.pause_bis - t)) if zustand == "pause" else 0}
        try:
            _schreibe_json(status_pfad(self.daten), s)
        except OSError as e:
            self.melder("Regler: Status nicht schreibbar: %s" % e)
        return s


def main(args, bauen_fn):
    import argparse
    ap = argparse.ArgumentParser(prog="emm regler")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--takt", type=float, default=TAKT_S)
    ap.add_argument("--einmal", action="store_true", help="ein Durchlauf (zum Prüfen), dann Freigabe und Ende")
    a = ap.parse_args(args)
    lauf = Lauf(a.daten, bauen_fn, melder=lambda t: print(t, flush=True))
    ende = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: ende.set())
    print("Regler-Dienst gestartet (Betrieb: %s), Takt %.0f s" % ("AN" if lade(a.daten)["an"] else "aus", a.takt), flush=True)
    try:
        while not ende.is_set():
            t0 = time.time()
            lauf.durchlauf()
            if a.einmal:
                break
            ende.wait(max(0.5, a.takt - (time.time() - t0)))
    finally:
        lauf.freigeben()                                      # Freigabe bei Dienstende
        print("Regler-Dienst beendet, Geräte freigegeben", flush=True)
    return 0
