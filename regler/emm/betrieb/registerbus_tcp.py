"""Registerbus über Modbus TCP mit derselben Schnittstelle wie der RS485-Bus: `lesen`, `schreiben` (FC16) und `schreiben_fc6`. Herstellerneutral.

Gedacht für Geräte, deren Netzwerkstick dieselben Register zeigt wie die RS485-Leitung, der aber wenig Anfragen verträgt, weil ihn auch andere nutzen (zum Beispiel
die Cloud des Herstellers):

* Nahe beieinander liegende Blöcke werden zu einem Fenster (höchstens 125 Register) zusammengefasst, also weniger Anfragen.
* Zwischen zwei Anfragen liegen mindestens `pause_s` Sekunden.
* Je Anfrage eine eigene Verbindung, die sofort wieder geschlossen wird.
* „Langsame“ Fenster (Einstellungen, Kennungen) werden `halten_s` Sekunden wiederverwendet.
* Lehnt das Gerät ein Fenster mit einer Ausnahme ab, werden seine Blöcke ab dann einzeln gelesen.
* Antwortet das Gerät nicht, gilt das für dieses Fenster `FEHLER_HALTEN_S` Sekunden (kein Nachbohren je Block).

* Schreiben nimmt dieselben fertigen Rahmen wie der RS485-Bus (Adresse und Prüfsumme bleiben weg) und nur, wenn der Bus mit `schreiben=True` angelegt ist. Zwischen
  zwei Anfragen genügen dafür `SCHREIB_ABSTAND_S`: Eine Regelvorgabe muss alle paar Sekunden erneuert werden.
* Liegt ein verlangter Block innerhalb eines geplanten schnellen Fensters, wird er daraus bedient statt einzeln gelesen.
* Darf geschrieben werden, liest `starten()` die geplanten Fenster laufend im Hintergrund (eine Anfrage je `pause_s`). `lesen` gibt dann sofort den letzten Stand
  zurück: Regelvorgaben und Messabfragen warten nicht hinter den Pausen zum Stick.
"""
import threading
import time

from emm.transport import modbus_tcp
from emm.transport.rs485 import BusFehler, crc16

PAUSE_S = 2.4
TIMEOUT_S = 4.0
HALTEN_S = 60.0
FRISCH_S = 30.0                     # so lange darf ein schnelles Fenster auf die übrigen Blöcke derselben Runde warten
FEHLER_HALTEN_S = 10.0
LUECKE_MAX = 60                     # so viele ungenutzte Register darf ein Fenster überbrücken
FENSTER_MAX = modbus_tcp.MAX_WOERTER
SCHREIB_ABSTAND_S = 1.2
GEFRAGT_S = 60.0                    # so lange zählt ein Fenster nach dem letzten Auftrag als gebraucht
VORRANG = 4.0                       # so viel öfter liest der Hintergrund gebrauchte Fenster
NEBEN_FRISCH_S = 300.0              # gibt es Leistungsfenster, warten die übrigen länger und werden so lange aus dem letzten Stand beantwortet
LIVE_FOLGE = 2                      # so viele Leistungsfenster höchstens hintereinander, dann kommt ein anderes dran


class Fenster:
    def __init__(self, fc, start, anzahl, bloecke, langsam):
        self.fc, self.start, self.anzahl = fc, start, anzahl
        self.bloecke, self.langsam = bloecke, langsam
        self.regs, self.fehler, self.t = None, None, None
        self.benutzt = set()
        self.gefragt = None
        self.live_s = 0.0                   # größer als 0: Leistungswerte, sollen in diesem Takt gelesen werden


def fenster_bilden(bloecke, langsam=(), luecke=LUECKE_MAX):
    """`bloecke` als [(fc, start, anzahl)], `langsam` die Teilmenge davon mit seltenem Lesen. Gibt die Fenster zurück; langsame und schnelle Blöcke werden nie gemischt."""
    erg = []
    langsam = set(langsam)
    for fc in sorted({b[0] for b in bloecke}):
        for art in (False, True):
            offen = None
            for b in sorted((b for b in bloecke if b[0] == fc and (b in langsam) == art), key=lambda b: (b[1], b[2])):
                ende = b[1] + b[2]
                if offen and b[1] - (offen[1] + offen[2]) <= luecke and max(ende, offen[1] + offen[2]) - offen[1] <= FENSTER_MAX:
                    offen[2] = max(ende, offen[1] + offen[2]) - offen[1]
                    offen[3].append(b)
                    continue
                if offen:
                    erg.append(Fenster(fc, offen[1], offen[2], offen[3], art))
                offen = [fc, b[1], b[2], [b]]
            if offen:
                erg.append(Fenster(fc, offen[1], offen[2], offen[3], art))
    return erg


class Bus:
    netz = True                                 # Weg über den Netzwerkstick: die RS485-Buchse des Geräts wird dabei nicht angesprochen

    def __init__(self, host, port=502, pause_s=PAUSE_S, timeout=TIMEOUT_S, halten_s=HALTEN_S, jetzt=time.time, schlaf=time.sleep, verbindung=modbus_tcp.Verbindung,
                 schreiben=False, schreib_verbindung=modbus_tcp.SchreibVerbindung):
        self.host, self.port, self.pause_s, self.timeout, self.halten_s = host, int(port), float(pause_s), timeout, float(halten_s)
        self.jetzt, self.schlaf, self.verbindung = jetzt, schlaf, verbindung
        self.fenster = {}                       # (adresse, fc, start, anzahl) -> Fenster
        self._frei_ab = 0.0
        self._schreib_ab = 0.0
        self.anfragen = 0
        self.darf_schreiben, self.schreib_verbindung = bool(schreiben), schreib_verbindung
        self._schloss = threading.RLock()          # immer nur eine Anfrage an den Stick
        self._ende, self._faden = threading.Event(), None
        self._live, self._live_folge = {}, 0       # (adresse, fc, start, anzahl) eines Leistungsblocks -> Takt
        self._vorn = 0                             # wie viele Aufträge gerade warten: sie gehen vor dem Lesen im Hintergrund

    def planen(self, adresse, bloecke, langsam=(), live=(), live_s=0.0):
        self._live.update({(adresse,) + tuple(b): float(live_s) for b in live if live_s})
        for f in fenster_bilden(bloecke, langsam):
            f.live_s = min((self._live[(adresse,) + tuple(b)] for b in f.bloecke if (adresse,) + tuple(b) in self._live), default=0.0)
            for b in f.bloecke:
                self.fenster[(adresse,) + tuple(b)] = f

    def starten(self):
        """Liest die geplanten Fenster ab jetzt laufend im Hintergrund."""
        if self._faden is None:
            self._faden = threading.Thread(target=self._laufend, daemon=True)
            self._faden.start()

    def schliessen(self):
        self._ende.set()
        if self._faden:
            self._faden.join(timeout=self.timeout + self.pause_s + 1)

    def _faellig(self):
        """Das nächste Fenster, das an der Reihe ist: (Adresse, Fenster) oder None. Am längsten nicht gelesen zuerst; Fenster, die gerade Aufträge brauchen, zählen mehrfach."""
        t = self.jetzt()
        alle = {f: a for (a, *_), f in list(self.fenster.items())}
        faellig = [(float("inf") if f.t is None else t - f.t, -i, a, f) for i, (f, a) in enumerate(alle.items())
                   if f.live_s and (f.t is None or t - f.t >= max(f.live_s - 0.5, FEHLER_HALTEN_S if f.fehler else 0.0))]
        if faellig and self._live_folge < LIVE_FOLGE:
            self._live_folge += 1
            return max(faellig)[2:]
        self._live_folge = 0
        offen = [(float("inf") if f.t is None else (t - f.t) * (VORRANG if f.gefragt is not None and t - f.gefragt < GEFRAGT_S else 1.0), -i, a, f)
                 for i, (f, a) in enumerate(alle.items())
                 if not f.live_s and (f.t is None or t - f.t >= (self.halten_s if f.langsam else FEHLER_HALTEN_S if f.fehler else 0.0))]
        return max(offen)[2:] if offen else max(faellig)[2:] if faellig else None

    def _laufend(self):
        while not self._ende.is_set():
            naechstes = self._faellig()
            if naechstes is None:
                self._ende.wait(0.5)
                continue
            try:
                self._holen(*naechstes)
            except BusFehler:
                pass                                # steht im Fenster, `lesen` meldet es

    def _wenn_frei(self, ab, tun):
        """Wartet, bis die nächste Anfrage erlaubt ist, und führt sie allein aus. Gewartet wird ohne das Schloss. Das Lesen im Hintergrund steht hinten an,
        sonst könnte ein Auftrag mehrmals hintereinander leer ausgehen."""
        hinten = threading.current_thread() is self._faden
        if not hinten:
            with self._schloss:
                self._vorn += 1
        try:
            while True:
                with self._schloss:
                    warten = getattr(self, ab) - self.jetzt()
                    if warten <= 0 and not (hinten and self._vorn):
                        self.anfragen += 1
                        try:
                            return tun()
                        finally:
                            self._beendet()
                self.schlaf(max(warten, 0.05))
        finally:
            if not hinten:
                with self._schloss:
                    self._vorn -= 1

    def _anfrage(self, adresse, fc, start, anzahl):
        def tun():
            with self.verbindung(self.host, self.port, adresse, self.timeout) as v:
                return v.lesen(start, anzahl, fc)
        return self._wenn_frei("_frei_ab", tun)

    def _beendet(self):
        t = self.jetzt()
        self._frei_ab = t + self.pause_s
        self._schreib_ab = t + min(self.pause_s, SCHREIB_ABSTAND_S)

    # --- Schreiben (nur fertige Rahmen der Hersteller-Treiber) ---
    def schreiben(self, adresse, rahmen, timeout=None):
        if len(rahmen) < 9 or rahmen[1] != 0x10 or rahmen[0] != adresse:
            raise ValueError("kein gültiger FC16-Rahmen")
        self._senden(adresse, rahmen[1:-2], rahmen[1:6])

    def schreiben_fc6(self, adresse, rahmen, timeout=None):
        if len(rahmen) != 8 or rahmen[1] != 6 or rahmen[0] != adresse or crc16(rahmen[:-2]).to_bytes(2, "little") != rahmen[-2:]:
            raise ValueError("kein gültiger FC6-Rahmen")
        self._senden(adresse, rahmen[1:-2], rahmen[1:-2])
        for (a, *_), f in self.fenster.items():             # Einstellung geändert: beim nächsten Lesen neu holen
            if a == adresse:
                f.t = None

    def _senden(self, adresse, pdu, erwartet):
        if not self.darf_schreiben:
            raise BusFehler("Schreiben ist für diese Verbindung nicht freigegeben")
        def tun():
            with self.schreib_verbindung(self.host, self.port, adresse, self.timeout) as v:
                return v.senden(pdu)
        try:
            antwort = self._wenn_frei("_schreib_ab", tun)
        except modbus_tcp.ModbusFehler as e:
            raise BusFehler(str(e), ausnahme="Ausnahme" in str(e))
        except OSError:
            raise BusFehler("keine Antwort")
        if antwort != bytes(erwartet):
            raise BusFehler("unerwartete Antwort %s" % antwort.hex())

    def _direkt(self, adresse, fc, start, anzahl):
        try:
            return self._anfrage(adresse, fc, start, anzahl)
        except modbus_tcp.ModbusFehler as e:
            raise BusFehler(str(e), ausnahme="Ausnahme" in str(e))
        except OSError:
            raise BusFehler("keine Antwort")

    def lesen(self, adresse, fc, start, anzahl):
        if fc not in (3, 4):
            raise ValueError("nur FC3 und FC4 zum Lesen")
        block = (fc, start, anzahl)
        f = self.fenster.get((adresse,) + block)
        if f is None:                                   # Auftrag außerhalb des Plans: aus einem Fenster bedienen, sonst genau das Verlangte lesen
            f = next((x for (a, *_), x in self.fenster.items() if a == adresse and x.fc == fc and not x.langsam
                      and x.start <= start and start + anzahl <= x.start + x.anzahl), None)
            if f is None:
                if self._faden is None or fc != 4:
                    return self._direkt(adresse, fc, start, anzahl)
                with self._schloss:                     # Messwerte, die öfter gebraucht werden: ab jetzt im Hintergrund mitlesen (FC3 bleibt direkt)
                    f = self.fenster.setdefault((adresse,) + block, Fenster(fc, start, anzahl, [block], False))
        if threading.current_thread() is not self._faden:
            f.gefragt = self.jetzt()
        alter = None if f.t is None else self.jetzt() - f.t
        if alter is not None and f.fehler is not None and alter < FEHLER_HALTEN_S:
            raise BusFehler(f.fehler)
        if self._faden is not None:                     # der Hintergrund hält die Fenster frisch
            grenze = self.halten_s + FRISCH_S if f.langsam else FRISCH_S
            if self._live and not f.live_s:                 # kein direktes Nachlesen: es stünde vor den Leistungswerten
                grenze = NEBEN_FRISCH_S
            frisch = alter is not None and f.regs is not None and alter < grenze
        else:
            frisch = alter is not None and f.regs is not None and (alter < self.halten_s if f.langsam else alter < FRISCH_S and block not in f.benutzt)
        if not frisch and not self._holen(adresse, f):
            return self.lesen(adresse, fc, start, anzahl)
        regs = f.regs
        if regs is None:
            raise BusFehler(f.fehler or "keine Antwort")
        f.benutzt.add(block)
        ab = start - f.start
        return list(regs[ab:ab + anzahl])

    def _holen(self, adresse, f):
        """Liest ein Fenster. False: Das Gerät lehnt es als Ganzes ab, es wurde in seine Blöcke zerlegt."""
        try:
            regs = self._anfrage(adresse, f.fc, f.start, f.anzahl)
        except modbus_tcp.ModbusFehler as e:
            if len(f.bloecke) > 1:                      # Fenster nicht lesbar (Lücke ohne Register): ab jetzt je Block
                with self._schloss:
                    for b in f.bloecke:
                        einzeln = self.fenster[(adresse,) + tuple(b)] = Fenster(b[0], b[1], b[2], [b], f.langsam)
                        einzeln.live_s = self._live.get((adresse,) + tuple(b), 0.0)
                return False
            f.regs, f.fehler, f.t = None, str(e), self.jetzt()
            raise BusFehler(f.fehler, ausnahme="Ausnahme" in f.fehler)
        except OSError:
            f.regs, f.fehler, f.t = None, "keine Antwort", self.jetzt()
            raise BusFehler(f.fehler)
        f.regs, f.fehler, f.benutzt, f.t = regs, None, set(), self.jetzt()
        return True
