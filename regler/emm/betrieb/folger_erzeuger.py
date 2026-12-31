"""Erzeuger, die ein HTTP-Kommunikator abfragt und begrenzen darf, als Folger des Reglers. Herstellerneutral.

Welche Bauarten dafür taugen, sagt der Schreibweg des Herstellers (`REGLER = True`). Der Regler liest die Leistung aus der Aufzeichnung des Kommunikators und gibt ihm
Aufträge „Leistung begrenzen“ (Prozent mit Dauer). Die Dauer ist der Rückfall: Bleibt die Erneuerung aus, stellt der Kommunikator selbst wieder 100 %."""
import datetime
import glob
import importlib
import json
import os
import threading
import time
import tomllib

from emm.kern import speicherorte
from emm.betrieb import begrenzen
from emm.betrieb import lastschalter
from emm.kern import anlage, netzleistung, zugaenge
from emm.kern.geraete import Geraet, Messung, Rolle

DAUER_S = 180                  # so lange gilt eine Vorgabe ohne Erneuerung
ERNEUERN_S = 60.0
MIN_ABSTAND_S = 15.0           # zwischen zwei Befehlen an dasselbe Gerät
STUFE_PROZENT = 2              # kleinere Änderungen werden nicht geschickt
WERTE_MAX_ALTER_S = 60.0


def _treiber(ordner=None):
    """{Bauart: Schreibweg-Modul} der HTTP-Verbindungen, deren Hersteller den Regler zulässt. Bauart ist der Name der Abfrage (`lesen.DEV` des Herstellers)."""
    erg = {}
    for pfad in sorted(glob.glob(os.path.join(ordner or lastschalter.KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
            if d.get("transport") != "http-rpc":
                continue
            s = importlib.import_module("emm.hersteller.%s.schreibweg" % d.get("treiber"))
            l = importlib.import_module("emm.hersteller.%s.lesen" % d.get("treiber"))
        except (OSError, ValueError, ImportError):
            continue
        if getattr(s, "REGLER", False):
            erg[l.DEV] = s
    return erg


def eintraege(daten, ordner=None):
    """[(Eintrag der Anlage, Schreibweg-Modul)] der Erzeuger, die der Regler führen könnte."""
    treiber = _treiber(ordner)
    return [(w, treiber[w["art"]]) for w in anlage.lade(daten).get("wechselrichter") or [] if isinstance(w, dict) and w.get("art") in treiber and w.get("schluessel")
            and not (w.get("ip") and netzleistung.weg(daten, w["ip"]) == "gateway")]     # hinter einem selbst regelnden Gateway sendet der Regler nichts


def bereit(daten, schluessel, ordner=None, basis=None, jetzt=time.time):
    """`(True, "")`, wenn der Regler diesen Erzeuger begrenzen kann, sonst `(False, Klartext)`. None, wenn es kein solcher Erzeuger ist."""
    w, modul = next(((w, m) for w, m in eintraege(daten, ordner) if w["schluessel"] == schluessel), (None, None))
    if w is None:
        return None
    if w.get("regelbar") is not True:
        return False, "Beim Gerät zuerst das Begrenzen erlauben."
    if not w.get("nennleistung_w"):
        return False, "Die Nennleistung fehlt, bitte beim Gerät eintragen."
    if not zugaenge.gesetzt(modul.zugang_schluessel(w.get("ip")), zugaenge.pfad_fuer(daten))["gesetzt"]:
        return False, "Zum Begrenzen fehlt die Anmeldung an diesem Gerät."
    if begrenzen.lauf_fuer(schluessel, ordner=ordner, basis=basis, jetzt=jetzt) is None:
        return False, "Der Dienst für dieses Gerät läuft nicht oder darf nicht schreiben."
    return True, ""


def konfigs(daten, wahl, klasse, ordner=None):
    """Die ausgewählten Erzeuger als Gerätekonfigurationen des Reglers (`klasse` = `GeraetKonfig`)."""
    return tuple(klasse(w["schluessel"], "erzeuger", float(w["nennleistung_w"]), False, None, 0, 100, prozent=True, totzeit_s=float(getattr(m, "TOTZEIT_S", 0.0)))
                 for w, m in eintraege(daten, ordner) if w["schluessel"] in wahl and w.get("nennleistung_w"))


class ErzeugerFolger(Geraet):
    def __init__(self, konfig, daten, art, senden=None, jetzt=time.time, im_hintergrund=True):
        super().__init__(konfig)
        self.daten, self.art, self.jetzt, self.im_hintergrund = daten, art, jetzt, im_hintergrund
        self.senden = senden or begrenzen.senden
        self.rolle, self.ziel, self.gesendet = None, None, None          # None = keine Begrenzung
        self.gesendet_t, self.letzter_fehler, self.fehlserie = -1e9, "", 0
        self._faden = None
        self.erreichbar = True

    # --- Lesen -------------------------------------------------------------------------------------------------------------------------
    def _letzter(self, jetzt):
        pfad = speicherorte.datei(self.daten, self.art, datetime.date.fromtimestamp(jetzt).isoformat())
        try:
            with open(pfad, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 16384))
                zeilen = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return None
        for z in reversed(zeilen):
            try:
                d = json.loads(z)
                if jetzt - float(d["ts"]) > WERTE_MAX_ALTER_S:
                    return None
                return next((e for e in d.get("erzeuger") or [] if e.get("schluessel") == self.name), None)
            except (ValueError, KeyError, TypeError):
                continue
        return None

    def messen(self, jetzt):
        e = self._letzter(jetzt)
        self.erreichbar = bool(e and e.get("erreichbar") and e.get("w") is not None)
        if not self.erreichbar:
            return Messung(zeit=jetzt, erreichbar=False)
        return Messung(zeit=jetzt, erreichbar=True, ac_w=float(e["w"]), nennleistung_w=self.konfig.nennleistung_w)

    # --- Vorgaben ----------------------------------------------------------------------------------------------------------------------
    def rolle_setzen(self, rolle, jetzt):
        if rolle == Rolle.HAUPT:
            raise ValueError("%s darf nicht Hauptregler sein" % self.name)
        self.rolle, self.ziel = rolle, None
        self.halten_schritt(jetzt)

    def vorgabe_setzen(self, prozent, jetzt):
        if self.rolle != Rolle.FOLGER:
            raise RuntimeError("Vorgabe an %s, der kein Folger ist" % self.name)
        self.ziel = max(0, min(100, int(round(prozent))))
        self.halten_schritt(jetzt)

    def herunterfahren(self, jetzt):
        self.rolle, self.ziel = Rolle.FOLGER, 0
        self.halten_schritt(jetzt)

    def freigeben(self, jetzt):
        self.ziel = None
        self.halten_schritt(jetzt)

    def _faellig(self, jetzt):
        if not self.erreichbar:
            return False                                                # ein stummer Wechselrichter hält sonst die anderen auf; die Grenze läuft ab
        if self.ziel is None:
            return self.gesendet is not None                            # aufheben, was noch steht
        if self.gesendet is None:
            return self.ziel < 100
        if jetzt - self.gesendet_t >= ERNEUERN_S or self.fehlserie:
            return True
        return abs(self.ziel - self.gesendet) >= STUFE_PROZENT or (self.ziel != self.gesendet and self.ziel in (0, 100))

    def halten_schritt(self, jetzt):
        if self._faden and self._faden.is_alive():
            return                                                      # ein Befehl läuft noch
        if not self._faellig(jetzt) or jetzt - self.gesendet_t < MIN_ABSTAND_S:
            return
        self._schicken(100 if self.ziel is None else self.ziel, jetzt)

    def _schicken(self, prozent, jetzt):
        self.gesendet_t = jetzt
        vorher = self.gesendet
        self.gesendet = None if prozent >= 100 else prozent

        def tun():
            try:
                a = self.senden(self.name, prozent, DAUER_S if prozent < 100 else None)
            except Exception as e:                                      # noqa: BLE001 - als Fehler des Geräts melden
                a = {"ok": False, "fehler": "%s: %s" % (type(e).__name__, e)}
            if a.get("ok"):
                self.letzter_fehler, self.fehlserie = "", 0
            else:
                self.letzter_fehler, self.fehlserie = str(a.get("fehler") or "Fehler"), self.fehlserie + 1
                if prozent >= 100:
                    self.gesendet = vorher                              # nicht aufgehoben: weiter versuchen
        if self.im_hintergrund:
            self._faden = threading.Thread(target=tun, daemon=True)     # die Bestätigung dauert Sekunden, der Regeltakt wartet nicht darauf
            self._faden.start()
        else:
            tun()

    def stoppen(self):
        """Beim Ende: eine stehende Begrenzung sofort aufheben und darauf warten."""
        self.ziel = None
        if self._faden:
            self._faden.join(timeout=begrenzen.WARTE_S)
        if self.gesendet is not None:
            self._schicken(100, self.jetzt())
            if self._faden:
                self._faden.join(timeout=begrenzen.WARTE_S)


def bauen(cfg, daten, ordner=None):
    """Treiber für die Erzeuger der Reglerkonfiguration."""
    arten = {w["schluessel"]: w["art"] for w, _ in eintraege(daten, ordner)}
    return {g.name: ErzeugerFolger(g, daten, arten[g.name]) for g in cfg.geraete if g.art == "erzeuger" and g.name in arten}
