"""Kleiner Modbus-TCP-Server: EMM antwortet wie ein Gerät. Er kennt keine Registerbedeutung; die liefert der Aufrufer.

`lesen(adresse, anzahl)` gibt die Wörter zurück, `None` für unbekannte Adressen (Ausnahme 2) und löst `KeinWert` aus, wenn es gerade keine gültigen Werte gibt:
dann wird die Verbindung ohne Antwort geschlossen, wie bei einem ausgefallenen Gerät. `schreiben(adresse, wert)` (Funktion 06) gibt True zurück, wenn es den Wert
annimmt. Alle anderen Funktionen werden abgelehnt."""
import socketserver
import struct
import threading

WARTEN_S = 60.0                       # so lange darf eine Verbindung schweigen


class KeinWert(Exception):
    pass


def _holen(s, n):
    d = b""
    while len(d) < n:
        r = s.recv(n - len(d))
        if not r:
            raise OSError("Verbindung beendet")
        d += r
    return d


def _antwort(pdu, lesen, schreiben):
    fc = pdu[0]
    if fc in (3, 4) and len(pdu) == 5:
        adresse, anzahl = struct.unpack(">HH", pdu[1:])
        if not 1 <= anzahl <= 125:
            return bytes([fc | 0x80, 3])
        w = lesen(adresse, anzahl)
        if w is None:
            return bytes([fc | 0x80, 2])
        return bytes([fc, 2 * anzahl]) + struct.pack(">%dH" % anzahl, *w)
    if fc == 6 and len(pdu) == 5 and schreiben is not None:
        return pdu if schreiben(*struct.unpack(">HH", pdu[1:])) else bytes([fc | 0x80, 2])
    return bytes([fc | 0x80, 1])


class Server:
    def __init__(self, lesen, schreiben=None, adresse="127.0.0.1", port=0, units=(1,)):
        class Anfrage(socketserver.BaseRequestHandler):
            def handle(self):
                try:
                    self.request.settimeout(WARTEN_S)
                    while True:
                        tid, pid, laenge, unit = struct.unpack(">HHHB", _holen(self.request, 7))
                        if pid != 0 or not 2 <= laenge <= 260:
                            return
                        pdu = _holen(self.request, laenge - 1)
                        if unit not in units:
                            continue
                        a = _antwort(pdu, lesen, schreiben)
                        self.request.sendall(struct.pack(">HHHB", tid, 0, len(a) + 1, unit) + a)
                except (OSError, KeinWert):
                    return

        class S(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._s = S((adresse, port), Anfrage)
        self.port = self._s.server_address[1]
        self._faden = None

    def starten(self):
        """Im Hintergrund bedienen (Tests)."""
        self._faden = threading.Thread(target=self._s.serve_forever, daemon=True)
        self._faden.start()
        return self

    def laufen(self):
        self._s.serve_forever()

    def stoppen(self):
        if self._faden is not None:
            self._s.shutdown()
        self._s.server_close()
