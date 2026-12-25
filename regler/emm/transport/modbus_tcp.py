"""Modbus TCP. `Verbindung` liest nur (Funktionen 03 und 04) und hat absichtlich **keine** Schreibfunktion; `SchreibVerbindung` sendet zusätzlich 06 und 16.

Eine Verbindung bedient eine Abfrage nach der anderen; mit `with` benutzen, damit sie geschlossen wird. Fehler: `OSError` (Netz, Zeitüberschreitung, Abbruch) und
`ModbusFehler` (das Gerät antwortet mit einer Ausnahme oder die Antwort ist unbrauchbar)."""
import socket
import struct

MAX_WOERTER = 125


class ModbusFehler(Exception):
    pass


class Verbindung:
    def __init__(self, host, port=502, unit=1, timeout=3.0):
        self.host, self.port, self.unit, self.timeout = host, port, unit, timeout
        self._s = None
        self._tid = 0

    def __enter__(self):
        self._s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._s.settimeout(self.timeout)
        return self

    def __exit__(self, *a):
        self.schliessen()

    def schliessen(self):
        if self._s is not None:
            try:
                self._s.close()
            except OSError:
                pass
            self._s = None

    def _holen(self, n):
        d = b""
        while len(d) < n:
            r = self._s.recv(n - len(d))
            if not r:
                raise OSError("Verbindung vom Gerät beendet")
            d += r
        return d

    def lesen(self, adresse, anzahl, funktion=3):
        """Liest `anzahl` Wörter ab der nullbasierten Wortadresse; gibt eine Liste von Zahlen 0 bis 65535 zurück."""
        if funktion not in (3, 4):
            raise ModbusFehler("nur Lesefunktionen 03 und 04 sind erlaubt")
        if not (1 <= anzahl <= MAX_WOERTER) or not (0 <= adresse <= 0xFFFF):
            raise ModbusFehler("Adresse oder Anzahl außerhalb des erlaubten Bereichs")
        self._tid = (self._tid % 0xFFFF) + 1
        self._s.sendall(struct.pack(">HHHBBHH", self._tid, 0, 6, self.unit, funktion, adresse, anzahl))
        kopf = self._holen(7)
        tid, pid, laenge, unit = struct.unpack(">HHHB", kopf)
        if tid != self._tid or pid != 0 or not (2 <= laenge <= 260):
            raise ModbusFehler("unbrauchbare Antwort")
        rest = self._holen(laenge - 1)
        if rest[0] & 0x80:
            raise ModbusFehler("Ausnahme %s des Geräts" % (rest[1] if len(rest) > 1 else "?"))
        if rest[0] != funktion or len(rest) < 2 or rest[1] != anzahl * 2 or len(rest) != 2 + anzahl * 2:
            raise ModbusFehler("unerwartete Länge der Antwort")
        return list(struct.unpack(">%dH" % anzahl, rest[2:]))


class SchreibVerbindung(Verbindung):
    """Verbindung, die zusätzlich einen fertigen Befehl senden kann. Nur für Geräte, deren Netzwerkstick Befehle annimmt; Zähler und andere Leser benutzen `Verbindung`."""

    def senden(self, pdu):
        """Sendet `pdu` (Funktionscode und Daten) und gibt die Antwort ohne Kopf zurück. Nur die Schreibfunktionen 06 und 16."""
        if len(pdu) < 5 or pdu[0] not in (6, 16):
            raise ModbusFehler("nur Schreibfunktionen 06 und 16 sind erlaubt")
        self._tid = (self._tid % 0xFFFF) + 1
        self._s.sendall(struct.pack(">HHHB", self._tid, 0, len(pdu) + 1, self.unit) + bytes(pdu))
        tid, pid, laenge, unit = struct.unpack(">HHHB", self._holen(7))
        if tid != self._tid or pid != 0 or not (2 <= laenge <= 260):
            raise ModbusFehler("unbrauchbare Antwort")
        rest = self._holen(laenge - 1)
        if rest[0] & 0x80:
            raise ModbusFehler("Ausnahme %s des Geräts" % (rest[1] if len(rest) > 1 else "?"))
        return rest
