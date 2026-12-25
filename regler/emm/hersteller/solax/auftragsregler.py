"""Regler-Geräte, die über den Kommunikator senden und lesen statt selbst die Schnittstelle zu öffnen (Kommunikator Phase 5).

Gleiche Schnittstelle wie `treiber.Rs485Geraet` (rolle_setzen, vorgabe_setzen, herunterfahren, freigeben, halten_schritt, stoppen, messen), aber:
  * Schreiben = Auftrag `regel` (`{"wert": W}` oder `{"frei": true}`, `ttl_s`). Der Kommunikator erneuert die Vorgabe alle 2,5 s selbst und gibt sie nach Ablauf von
    `ttl_s` ohne neuen Auftrag frei. Dieses Gerät erneuert den Auftrag darum nur alle `ttl_s / 2` (`halten_schritt`), nicht alle 2,5 s.
  * Lesen (`messen`) = Aufträge `lesen`.
Wertebereiche und Schreiblimit prüft der Treiber `schreibweg` im Kommunikator; die Bereichsprüfung hier (über die Telegramm-Funktionen) fängt Fehler schon vor dem Auftrag ab.
Der Absender `sender(auftrag_dict, frist_s)` gibt die Antwort des Kommunikators zurück oder wirft `TimeoutError`; er setzt Kennung und Ordner (siehe `kommunikator.auftrag_senden`).
"""
import glob
import itertools
import os
import time
import tomllib

from emm.betrieb import kommunikator as komm
from emm.hersteller.solax import treiber
from emm.kern.geraete import Rolle
from emm.transport.rs485 import BusFehler

TTL_S = 10.0
TTL_NETZ_S = 30.0               # über den Netzwerkstick dauert ein Durchlauf länger, die Vorgabe darf dabei nicht auslaufen
KOMM_ORDNER = "/etc/emm/kommunikator"
LAUF_BASIS = "/run/emm/kommunikator"
_zaehler = itertools.count(1)


def kommunikator_fuer(geraet, ordner=KOMM_ORDNER, basis=LAUF_BASIS):
    """Laufordner des Kommunikators, der `geraet` bedient UND Schreiben freigegeben hat (`schreiben = true`); sonst None.
    Der Ordner kommt aus dem Schlüssel `lauf` der Konfiguration, sonst `<basis>/<Konfigname>` (wie der Dienst selbst)."""
    treffer = []
    for pfad in sorted(glob.glob(os.path.join(ordner, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
        except (OSError, ValueError):
            continue
        if any(g.get("name") == geraet for g in d.get("geraet", [])):
            treffer.append((pfad, d))
    if len(treffer) != 1 or treffer[0][1].get("schreiben") is not True:     # zwei Verbindungen zu einem Gerät: an keine wird gesendet
        return None
    pfad, d = treffer[0]
    return d.get("lauf") or os.path.join(basis, os.path.splitext(os.path.basename(pfad))[0])


def ttl_fuer(geraet, ordner=KOMM_ORDNER):
    """Haltezeit einer Vorgabe, passend zum Weg des Geräts."""
    for pfad in sorted(glob.glob(os.path.join(ordner, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
        except (OSError, ValueError):
            continue
        if d.get("transport") == komm.TCP_REGISTER and any(g.get("name") == geraet for g in d.get("geraet", [])):
            return TTL_NETZ_S
    return TTL_S


def sender_fuer(lauf, von="regler", jetzt=time.time, schlaf=time.sleep):
    """Absender für ein Regler-Gerät: legt den Auftrag im Laufordner des Kommunikators ab und wartet auf die Antwort (`TimeoutError` ohne Antwort)."""
    def senden(auftrag, warte_s):
        kennung = "%s-%d-%d" % (von, int(jetzt() * 1000) % 10**10, next(_zaehler))
        return komm.auftrag_senden(lauf, kennung[:64], dict(auftrag, von=auftrag.get("von", von)), warte_s=warte_s, jetzt=jetzt, schlaf=schlaf)
    return senden


class AuftragsBus:
    """Nur zum Lesen (für `messen`): jede Abfrage ist ein Auftrag `lesen` an den Kommunikator."""

    def __init__(self, sender, geraet, von="regler"):
        self.sender, self.geraet, self.von = sender, geraet, von

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        try:
            a = self.sender({"geraet": self.geraet, "art": "lesen", "parameter": {"fc": fc, "start": start, "anzahl": anzahl}, "von": self.von, "frist_s": 10}, 10.0)
        except TimeoutError as e:
            raise BusFehler("keine Antwort des Kommunikators") from e
        if not a.get("ok"):
            raise BusFehler(a.get("fehler") or "Fehler")
        return a["regs"]

    def schreiben(self, *a, **k):
        raise RuntimeError("geschrieben wird nur über Aufträge `regel`")


class _AuftragMixin:
    def __init__(self, konfig, sender, adresse=1, ttl_s=TTL_S, von="regler", jetzt=time.time):
        super().__init__(konfig, AuftragsBus(sender, konfig.name, von), adresse, None)
        self.sender, self.ttl_s, self.von, self._jetzt = sender, float(ttl_s), von, jetzt
        self._erneuert = 0.0

    def _auftrag(self, parameter):
        """True, wenn der Kommunikator den Auftrag ausgeführt hat; sonst merkt sich das Gerät den Fehler (Fehlerserie wie beim eigenen Senden)."""
        try:
            a = self.sender({"geraet": self.konfig.name, "art": "regel", "parameter": dict(parameter, ttl_s=self.ttl_s), "von": self.von}, 15.0)
        except TimeoutError:
            self.letzter_fehler, ok = "keine Antwort des Kommunikators", False
        else:
            ok = bool(a.get("ok"))
            self.letzter_fehler = "" if ok else str(a.get("fehler") or a.get("ergebnis") or "Fehler")
        self.fehlserie = 0 if ok else self.fehlserie + 1
        if ok and "wert" in parameter:
            self._erneuert = self._jetzt()
        return ok

    def _senden(self, rahmen):                              # der Basisklasse: nie direkt senden
        raise RuntimeError("Aufträge statt eigener Schnittstelle")

    def _frei(self):
        return self._auftrag({"frei": True})

    def _vorgabe(self, wert):
        return self._auftrag({"wert": wert})

    def rolle_setzen(self, rolle, jetzt):
        from emm.kern.geraete import Rolle as R
        if rolle == R.HAUPT:
            if not self.konfig.kann_hauptregler:
                raise ValueError("%s darf nicht Hauptregler sein" % self.name)
            self.ziel, self.rolle = None, R.HAUPT
            self._frei()
            return
        self.rolle = R.FOLGER
        wert = self._standard_folger()
        if wert is None:
            self.ziel = None
            self._frei()
        else:
            self.ziel = wert
            self._vorgabe(wert)

    def vorgabe_setzen(self, wert, jetzt):
        if self.rolle != Rolle.FOLGER:
            raise RuntimeError("Vorgabe an %s, der kein Folger ist" % self.name)
        self._frame(wert)                                    # prüft den Wertebereich, bevor etwas gesetzt wird
        self.ziel = wert
        self._vorgabe(wert)

    def herunterfahren(self, jetzt):
        if self.rolle == Rolle.HAUPT:
            raise RuntimeError("herunterfahren am Hauptregler %s" % self.name)
        self.rolle = Rolle.FOLGER
        self.ziel = self._wert_herunter()
        self._vorgabe(self.ziel)

    def freigeben(self, jetzt):
        if self.rolle == Rolle.HAUPT:
            raise RuntimeError("freigeben am Hauptregler %s" % self.name)
        self.ziel = None
        self._frei()

    def halten_schritt(self, jetzt):
        """Erneuert den Auftrag, wenn die Hälfte der Haltezeit um ist (der Kommunikator sendet zwischendurch selbst)."""
        if self.ziel is not None and self.rolle == Rolle.FOLGER and self._jetzt() - self._erneuert >= self.ttl_s / 2.0:
            self._vorgabe(self.ziel)

    def stoppen(self):
        self._stopp.set()
        if self._faden:
            self._faden.join(timeout=treiber.TAKT + 1)
        self.ziel = None
        self._frei()


class HybridAuftrag(_AuftragMixin, treiber.HybridRs485):
    pass


class ProAuftrag(_AuftragMixin, treiber.ProRs485):
    pass


class MicAuftrag(_AuftragMixin, treiber.MicRs485):
    pass


KLASSEN = {"hybrid": HybridAuftrag, "pro": ProAuftrag, "mic": MicAuftrag}


def erzeuge(cfg, sender, ttl_s=TTL_S, von="regler"):
    """Wie `treiber.erzeuge`, aber ohne eigene Schnittstelle: alles über den Kommunikator (ein Absender für alle Geräte, zum Beispiel in Tests)."""
    return {g.name: KLASSEN[g.art](g, sender, ttl_s=ttl_s, von=von) for g in cfg.geraete}


def geraet_fuer(g, lauf, ttl_s=TTL_S, von="regler"):
    return KLASSEN[g.art](g, sender_fuer(lauf, von), ttl_s=ttl_s, von=von)
