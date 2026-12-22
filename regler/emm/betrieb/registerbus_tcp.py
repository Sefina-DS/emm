"""Registerbus über Modbus TCP (nur Lesen) mit derselben Schnittstelle wie der RS485-Bus: `lesen(adresse, fc, start, anzahl)`. Herstellerneutral.

Gedacht für Geräte, deren Netzwerkstick dieselben Register zeigt wie die RS485-Leitung, der aber wenig Anfragen verträgt, weil ihn auch andere nutzen (zum Beispiel
die Cloud des Herstellers):

* Nahe beieinander liegende Blöcke werden zu einem Fenster (höchstens 125 Register) zusammengefasst, also weniger Anfragen.
* Zwischen zwei Anfragen liegen mindestens `pause_s` Sekunden.
* Je Anfrage eine eigene Verbindung, die sofort wieder geschlossen wird.
* „Langsame“ Fenster (Einstellungen, Kennungen) werden `halten_s` Sekunden wiederverwendet.
* Lehnt das Gerät ein Fenster mit einer Ausnahme ab, werden seine Blöcke ab dann einzeln gelesen.
* Antwortet das Gerät nicht, gilt das für dieses Fenster `FEHLER_HALTEN_S` Sekunden (kein Nachbohren je Block).

Es gibt absichtlich keine Schreibfunktion.
"""
import time

from emm.transport import modbus_tcp
from emm.transport.rs485 import BusFehler

PAUSE_S = 2.4
TIMEOUT_S = 4.0
HALTEN_S = 60.0
FRISCH_S = 30.0                     # so lange darf ein schnelles Fenster auf die übrigen Blöcke derselben Runde warten
FEHLER_HALTEN_S = 10.0
LUECKE_MAX = 60                     # so viele ungenutzte Register darf ein Fenster überbrücken
FENSTER_MAX = modbus_tcp.MAX_WOERTER


class Fenster:
    def __init__(self, fc, start, anzahl, bloecke, langsam):
        self.fc, self.start, self.anzahl = fc, start, anzahl
        self.bloecke, self.langsam = bloecke, langsam
        self.regs, self.fehler, self.t = None, None, None
        self.benutzt = set()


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
    def __init__(self, host, port=502, pause_s=PAUSE_S, timeout=TIMEOUT_S, halten_s=HALTEN_S, jetzt=time.time, schlaf=time.sleep, verbindung=modbus_tcp.Verbindung):
        self.host, self.port, self.pause_s, self.timeout, self.halten_s = host, int(port), float(pause_s), timeout, float(halten_s)
        self.jetzt, self.schlaf, self.verbindung = jetzt, schlaf, verbindung
        self.fenster = {}                       # (adresse, fc, start, anzahl) -> Fenster
        self._frei_ab = 0.0
        self.anfragen = 0

    def planen(self, adresse, bloecke, langsam=()):
        for f in fenster_bilden(bloecke, langsam):
            for b in f.bloecke:
                self.fenster[(adresse,) + tuple(b)] = f

    def schliessen(self):
        pass

    def _anfrage(self, adresse, fc, start, anzahl):
        warten = self._frei_ab - self.jetzt()
        if warten > 0:
            self.schlaf(warten)
        self.anfragen += 1
        try:
            with self.verbindung(self.host, self.port, adresse, self.timeout) as v:
                return v.lesen(start, anzahl, fc)
        finally:
            self._frei_ab = self.jetzt() + self.pause_s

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
        if f is None:                                   # Auftrag außerhalb des Plans: genau das Verlangte lesen
            return self._direkt(adresse, fc, start, anzahl)
        alter = None if f.t is None else self.jetzt() - f.t
        if alter is not None and f.fehler is not None and alter < FEHLER_HALTEN_S:
            raise BusFehler(f.fehler)
        frisch = alter is not None and f.regs is not None and (alter < self.halten_s if f.langsam else alter < FRISCH_S and block not in f.benutzt)
        if not frisch:
            f.regs, f.fehler, f.benutzt = None, None, set()
            try:
                f.regs = self._anfrage(adresse, f.fc, f.start, f.anzahl)
            except modbus_tcp.ModbusFehler as e:
                if len(f.bloecke) > 1:                  # Fenster nicht lesbar (Lücke ohne Register): ab jetzt je Block
                    for b in f.bloecke:
                        self.fenster[(adresse,) + tuple(b)] = Fenster(b[0], b[1], b[2], [b], f.langsam)
                    return self.lesen(adresse, fc, start, anzahl)
                f.fehler, f.t = str(e), self.jetzt()
                raise BusFehler(f.fehler, ausnahme="Ausnahme" in f.fehler)
            except OSError:
                f.fehler, f.t = "keine Antwort", self.jetzt()
                raise BusFehler(f.fehler)
            f.t = self.jetzt()
        f.benutzt.add(block)
        ab = start - f.start
        return list(f.regs[ab:ab + anzahl])
