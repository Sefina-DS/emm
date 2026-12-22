"""Rollenmanager: Auswahl des Hauptreglers nach Fähigkeiten, Wechsel, Notzustand (Entwurf Abschnitte 10.5 bis 10.7).

Regeln, die erzwungen werden:
  * genau ein Hauptregler zur selben Zeit (bei einem Wechsel wird der alte zuerst Folger, dann der neue Hauptregler)
  * Hauptregler muss Akku UND Netzmessung haben, gesund sein und die Anforderungen über die Stabilitätszeit erfüllen
  * Auswahl „auto“: größte Nennleistung zuerst, sonst der nächste; fest: ein Gerät nach Namen
  * Ausfall des Hauptreglers: erst nach der Wartezeit Ersatz (kurze Aussetzer lösen keinen Wechsel aus)
  * Aufstieg eines größeren Geräts nur nach Bestätigung (einstellbar), nach jedem Wechsel Prüfzeit, bei Schwingen zurück
  * Notzustand (kein Hauptregler): alle Geräte werden Folger und fahren herunter (Vorgabe des Nutzers, 2026-11-29)
Das Modul sendet nichts. Es liefert Aktionen, die der Wächter prüft und `regler.anwenden` ausführt.
"""
import collections
import enum

from emm.kern.geraete import Aktion, Rolle


class Zustand(enum.Enum):
    START = "start"
    NORMAL = "normal"
    WARTET = "wartet_auf_bestaetigung"
    PRUEFUNG = "pruefung_nach_wechsel"
    NOTZUSTAND = "notzustand"


def qualifiziert(gk, m):
    """Anforderungen an einen Hauptregler (gemessen, nicht nur konfiguriert)."""
    return bool(gk.kann_hauptregler and m is not None and m.gesund() and m.akku_vorhanden and m.netzmessung_vorhanden)


class RollenManager:
    def __init__(self, cfg):
        self.cfg = cfg
        self.kandidaten = [g for g in sorted(cfg.geraete, key=lambda g: -g.nennleistung_w) if g.kann_hauptregler]
        self.haupt = None
        self.zustand = Zustand.START
        self.start = None
        self.seit = {g.name: None for g in self.kandidaten}
        self.gesperrt_bis = {}
        self.ausfall_seit = None
        self.wechsel = None
        self.netz_hist = collections.deque()
        self.bestaetigt = False
        self.protokoll = []

    # ---- Bedienung ----
    def bestaetige(self):
        self.bestaetigt = True

    # ---- Hilfen ----
    def _log(self, jetzt, text):
        self.protokoll.append((jetzt, text))

    def _aktualisiere_seit(self, jetzt, messungen):
        for g in self.kandidaten:
            if qualifiziert(g, messungen.get(g.name)):
                if self.seit[g.name] is None:
                    self.seit[g.name] = jetzt
            else:
                self.seit[g.name] = None

    def _stabil(self, name, jetzt, stab):
        s = self.seit.get(name)
        if s is None or self.gesperrt_bis.get(name, 0) > jetzt:
            return False
        # Der aktuelle Hauptregler behält seinen Vorrang, solange er die Anforderungen erfüllt. Ein kurzer Aussetzer
        # (seit wurde zurückgesetzt) darf nicht zu einem Wechsel auf ein kleineres Gerät führen.
        return name == self.haupt or jetzt - s >= stab

    def _wunsch(self, jetzt, ausser=None):
        stab = self.cfg.start_stabilitaet_s if self.haupt is None else self.cfg.stabilitaet_s
        if self.cfg.haupt_regler != "auto":
            n = self.cfg.haupt_regler
            return n if n != ausser and self._stabil(n, jetzt, stab) else None
        for g in self.kandidaten:
            if g.name != ausser and self._stabil(g.name, jetzt, stab):
                return g.name
        return None

    def _alle_folger(self, akt, text):
        for g in self.cfg.geraete:
            akt.append(Aktion("rolle", g.name, Rolle.FOLGER, text))

    def _zuweisen(self, name, jetzt, akt, grund):
        self.haupt = name
        self.zustand = Zustand.NORMAL
        self.ausfall_seit = None
        self._log(jetzt, "Hauptregler %s (%s)" % (name, grund))
        for g in self.cfg.geraete:
            akt.append(Aktion("rolle", g.name, Rolle.HAUPT if g.name == name else Rolle.FOLGER, grund))
        akt.append(Aktion("meldung", None, "Hauptregler: %s (%s)" % (name, grund)))

    def _notzustand(self, jetzt, akt, grund):
        if self.zustand != Zustand.NOTZUSTAND:
            self._log(jetzt, "Notzustand: %s" % grund)
            akt.append(Aktion("meldung", None, "NOTZUSTAND: %s, alle Geräte fahren herunter" % grund))
            self._alle_folger(akt, "Notzustand")
        self.haupt = None
        self.zustand = Zustand.NOTZUSTAND
        self.wechsel = None
        for g in self.cfg.geraete:      # in jedem Takt erneuern (der PRO fällt sonst nach 5 s frei)
            akt.append(Aktion("herunter", g.name, None, "Notzustand"))

    def _wechsel_start(self, alt, neu, jetzt, akt, grund):
        """Reihenfolge: zuerst wird der alte Hauptregler Folger, dann der neue Hauptregler (nie zwei Hauptregler)."""
        self._log(jetzt, "Wechsel %s -> %s (%s)" % (alt, neu, grund))
        akt.append(Aktion("rolle", alt, Rolle.FOLGER, grund))
        akt.append(Aktion("rolle", neu, Rolle.HAUPT, grund))
        akt.append(Aktion("meldung", None, "Wechsel des Hauptreglers %s -> %s (%s), Prüfzeit %d s" % (alt, neu, grund, self.cfg.pruefzeit_s)))
        self.wechsel = {"alt": alt, "neu": neu, "start": jetzt, "grund": grund}
        self.haupt = neu
        self.zustand = Zustand.PRUEFUNG
        self.bestaetigt = False
        self.netz_hist.clear()
        self.ausfall_seit = None

    def _schwingt(self, jetzt):
        c = self.cfg
        werte = [v for t, v in self.netz_hist if jetzt - t <= c.schwing_fenster_s and abs(v) >= c.schwing_min_w]
        wechsel = sum(1 for a, b in zip(werte, werte[1:]) if (a > 0) != (b > 0))
        return wechsel >= c.schwing_vorzeichenwechsel

    # ---- Takt ----
    def schritt(self, jetzt, messungen):
        """Ein Regeltakt. Gibt die Liste der Aktionen zurück."""
        akt = []
        if self.start is None:
            self.start = jetzt
        self._aktualisiere_seit(jetzt, messungen)

        if self.zustand == Zustand.NOTZUSTAND:
            w = self._wunsch(jetzt)
            if w:
                self._zuweisen(w, jetzt, akt, "Erholung aus dem Notzustand")
            else:
                self._notzustand(jetzt, akt, "")
            return akt

        if self.zustand == Zustand.START:
            if jetzt - self.start < self.cfg.start_stabilitaet_s:
                return akt                                    # nur beobachten
            w = self._wunsch(jetzt)
            if w:
                self._zuweisen(w, jetzt, akt, "Auswahl beim Start")
            else:
                self._notzustand(jetzt, akt, "kein geeigneter Hauptregler")
            return akt

        if self.zustand == Zustand.PRUEFUNG:
            return self._pruefung(jetzt, messungen, akt)

        # NORMAL oder WARTET: Hauptregler überwachen
        gh = self.cfg.geraet(self.haupt)
        if not qualifiziert(gh, messungen.get(self.haupt)):
            if self.ausfall_seit is None:
                self.ausfall_seit = jetzt
            if jetzt - self.ausfall_seit >= self.cfg.ausfall_wartezeit_s:
                ersatz = self._wunsch(jetzt, ausser=self.haupt)
                if ersatz:
                    self._wechsel_start(self.haupt, ersatz, jetzt, akt, "Ausfall des Hauptreglers, automatisch")
                else:
                    self._notzustand(jetzt, akt, "Hauptregler %s ausgefallen, kein Ersatz" % self.haupt)
            return akt
        self.ausfall_seit = None
        w = self._wunsch(jetzt)
        if w and w != self.haupt:
            if self.cfg.wechsel_bestaetigen and not self.bestaetigt:
                if self.zustand != Zustand.WARTET:
                    self.zustand = Zustand.WARTET
                    akt.append(Aktion("meldung", None, "Gerät %s ist als Hauptregler geeignet, Wechsel wartet auf Bestätigung" % w))
            else:
                self._wechsel_start(self.haupt, w, jetzt, akt, "Aufstieg/Konfiguration")
        elif self.zustand == Zustand.WARTET:
            self.zustand = Zustand.NORMAL
        return akt

    def _pruefung(self, jetzt, messungen, akt):
        w = self.wechsel
        m = messungen.get(w["neu"])
        gk = self.cfg.geraet(w["neu"])
        if m is not None and m.netz_w is not None:
            self.netz_hist.append((jetzt, m.netz_w))
        ok_neu = qualifiziert(gk, m)
        if (not ok_neu) or self._schwingt(jetzt):
            alt_ok = qualifiziert(self.cfg.geraet(w["alt"]), messungen.get(w["alt"]))
            grund = "neuer Hauptregler unbrauchbar" if not ok_neu else "Schwingen der Netzleistung"
            self.gesperrt_bis[w["neu"]] = jetzt + self.cfg.sperre_nach_rueckfall_s
            self.seit[w["neu"]] = None
            if alt_ok:
                self._log(jetzt, "Rückfall %s -> %s (%s)" % (w["neu"], w["alt"], grund))
                akt.append(Aktion("rolle", w["neu"], Rolle.FOLGER, grund))
                akt.append(Aktion("rolle", w["alt"], Rolle.HAUPT, grund))
                akt.append(Aktion("meldung", None, "Rückfall des Hauptreglers auf %s (%s)" % (w["alt"], grund)))
                self.haupt = w["alt"]
                self.zustand = Zustand.NORMAL
                self.wechsel = None
            else:
                self._notzustand(jetzt, akt, "Wechsel gescheitert (%s), alter Hauptregler nicht verfügbar" % grund)
            return akt
        if jetzt - w["start"] >= self.cfg.pruefzeit_s:
            self._log(jetzt, "Wechsel bestätigt: %s" % w["neu"])
            self.zustand = Zustand.NORMAL
            self.wechsel = None
            akt.append(Aktion("meldung", None, "Wechsel zum Hauptregler %s bestätigt" % w["neu"]))
        return akt
