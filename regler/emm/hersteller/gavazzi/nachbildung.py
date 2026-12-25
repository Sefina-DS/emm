"""EMM als EM24 (Modbus TCP): gibt den Netzwert des eigenen Netzzählers so aus, wie ein Victron GX einen EM24 liest.

**Noch an keinem echten GX geprüft.** Register nach Herstellerdokument (`REGISTER_EM24.md`) und dem, was Victrons Treiber `carlo_gavazzi.py` liest und schreibt.
EMM kennt hier nur die Gesamtleistung: Sie steht einphasig auf L1. Spannung und Frequenz sind feste Nennwerte, der Strom ist daraus gerechnet, die Zählerstände
beginnen beim Start bei 0. Ohne frischen Messwert antwortet die Nachbildung nicht, statt einen alten Wert auszugeben.

Von Hand starten (läuft sonst nirgends): `python3 -m emm.hersteller.gavazzi.nachbildung --daten <Datenordner> --adresse <IP> --port 502`"""
import argparse
import threading
import time

from emm.kern import netzleistung
from emm.transport import modbus_tcp_server

KENNUNG = 1648                        # EM24DINAV23XE1X
SERIE = "EMMNACHBILD01"
SPANNUNG_V, FREQUENZ_HZ = 230.0, 50.0
PHASENART_1P = 3                      # Reihenfolge bei Victron: 3P.n, 3P.1, 2P, 1P, 3P
ADR_ANWENDUNG, ANWENDUNG_H = 0xA000, 7
LUECKE_MAX_S = 10.0                   # nach längerer Pause wird keine Energie nachgerechnet


def _int32(wert):
    v = int(round(wert)) & 0xFFFFFFFF
    return [v & 0xFFFF, v >> 16]      # niedriges Wort zuerst


def register(w, bezug_wh=0.0, einsp_wh=0.0):
    """Registerabbild zu einer Netzleistung `w` in Watt (Bezug positiv)."""
    r = {a: 0 for a in range(0x0080)}

    def setze(adresse, woerter):
        for i, x in enumerate(woerter):
            r[adresse + i] = x
    setze(0x0000, _int32(SPANNUNG_V * 10))
    setze(0x000C, _int32(abs(w) / SPANNUNG_V * 1000))
    setze(0x0012, _int32(w * 10))
    setze(0x0028, _int32(w * 10))
    r[0x0031] = 1000
    r[0x0033] = int(FREQUENZ_HZ * 10)
    setze(0x0034, _int32(bezug_wh / 100))
    setze(0x0040, _int32(bezug_wh / 100))
    setze(0x004E, _int32(einsp_wh / 100))
    r[0x000B] = KENNUNG               # liegt mitten in der Spannungstabelle: beim echten Gerät liefert nur die Einzelabfrage die Kennung
    r[0x0302] = r[0x0304] = 0x101E
    r[0x1002] = PHASENART_1P
    r[ADR_ANWENDUNG] = ANWENDUNG_H
    r[0xA100] = 3                     # Frontschalter „Locked“
    for i in range(7):
        a, b = (SERIE + "\0\0")[2 * i:2 * i + 2]
        r[0x5000 + i] = (ord(a) << 8) | ord(b)
    return r


class Nachbildung:
    def __init__(self, quelle, uhr=time.time):
        """`quelle()` gibt den Netzbezug in W zurück (negativ = Einspeisung) oder None ohne frischen Wert."""
        self.quelle, self.uhr = quelle, uhr
        self.bezug_wh = self.einsp_wh = 0.0
        self._zuletzt = None
        self._sperre = threading.Lock()

    def lesen(self, adresse, anzahl):
        with self._sperre:
            w = self.quelle()
            t = self.uhr()
            if w is None:
                self._zuletzt = None
                raise modbus_tcp_server.KeinWert()
            if self._zuletzt is not None and 0 < t - self._zuletzt <= LUECKE_MAX_S:
                wh = w * (t - self._zuletzt) / 3600.0
                self.bezug_wh += max(wh, 0.0)
                self.einsp_wh += max(-wh, 0.0)
            self._zuletzt = t
            r = register(w, self.bezug_wh, self.einsp_wh)
        if anzahl == 1 and adresse == 0x000B:
            return [KENNUNG]
        if adresse <= 0x000B < adresse + anzahl:
            r[0x000B] = 0             # in einer Blockabfrage steht dort die obere Hälfte der Spannung L3-L1 (hier 0)
        if all(adresse + i in r for i in range(anzahl)):
            return [r[adresse + i] for i in range(anzahl)]
        return None

    def schreiben(self, adresse, wert):
        """Nur das Umstellen auf die Anwendung H, das der GX verlangt; alles andere wird abgelehnt."""
        return adresse == ADR_ANWENDUNG and wert == ANWENDUNG_H


def netzquelle(daten, uhr=time.time):
    def quelle():
        n = netzleistung.netz_bezug(daten, uhr(), netzleistung.NETZ_MAX_ALTER_S)
        return None if n is None else n[0]
    return quelle


def main(argv=None):
    p = argparse.ArgumentParser(description="EMM als EM24 ausgeben")
    p.add_argument("--daten", required=True)
    p.add_argument("--adresse", default="127.0.0.1", help="nur auf diesem Rechner erreichbar, solange keine andere Adresse genannt wird")
    p.add_argument("--port", type=int, default=5020)
    a = p.parse_args(argv)
    n = Nachbildung(netzquelle(a.daten))
    s = modbus_tcp_server.Server(n.lesen, n.schreiben, a.adresse, a.port)
    print("EM24-Nachbildung auf %s:%d, Daten aus %s" % (a.adresse, s.port, a.daten), flush=True)
    try:
        s.laufen()
    except KeyboardInterrupt:
        pass
    finally:
        s.stoppen()


if __name__ == "__main__":
    main()
