"""MQTT 3.1.1, nur zum Mitlesen, ohne fremde Pakete: verbinden, Themen abonnieren, eine kurze Aufforderung senden, Nachrichten empfangen (QoS 0, ohne Anmeldung).
EMM betreibt keinen Broker; es meldet sich bei einem vorhandenen an. Fehler: `OSError` (Netz, Zeitüberschreitung, Abbruch) und `MqttFehler` (der Broker lehnt ab oder antwortet unbrauchbar)."""
import socket
import struct
import time

MAX_PAKET = 1 << 20


class MqttFehler(Exception):
    pass


def _laenge(n):
    erg = b""
    while True:
        b, n = n % 128, n // 128
        erg += bytes([b | (128 if n else 0)])
        if not n:
            return erg


def _text(s):
    b = s.encode("utf-8")
    return struct.pack(">H", len(b)) + b


class Verbindung:
    def __init__(self, host, port=1883, kennung="emm-lesen", timeout=3.0):
        self.host, self.port, self.kennung, self.timeout = host, port, kennung, timeout
        self._s = None
        self._puffer = b""
        self._nummer = 0

    def __enter__(self):
        self._s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        try:
            self._sende(0x10, _text("MQTT") + bytes([4, 2]) + struct.pack(">H", 60) + _text(self.kennung))
            art, rumpf = self._paket(time.monotonic() + self.timeout) or (None, b"")
            if art != 2 or len(rumpf) < 2 or rumpf[1] != 0:
                raise MqttFehler("Anmeldung abgelehnt" if art == 2 else "keine Antwort auf die Anmeldung")
        except BaseException:
            self._s.close()
            raise
        return self

    def __exit__(self, *a):
        try:
            self._sende(0xE0, b"")
        except OSError:
            pass
        self._s.close()

    def _sende(self, kopf, rumpf):
        self._s.sendall(bytes([kopf]) + _laenge(len(rumpf)) + rumpf)

    def abonniere(self, *themen):
        self._nummer += 1
        self._sende(0x82, struct.pack(">H", self._nummer) + b"".join(_text(t) + b"\0" for t in themen))

    def sende(self, thema, nutzlast=b""):
        self._sende(0x30, _text(thema) + nutzlast)

    def _zerlege(self):
        """(Art, Rumpf) des ersten vollständigen Pakets im Puffer oder `None`."""
        n, faktor, i = 0, 1, 1
        while i < len(self._puffer):
            b = self._puffer[i]
            n, faktor, i = n + (b & 127) * faktor, faktor * 128, i + 1
            if not b & 128:
                break
            if i > 4:
                raise MqttFehler("unbrauchbare Paketlänge")
        else:
            return None
        if n > MAX_PAKET:
            raise MqttFehler("Paket zu groß")
        if len(self._puffer) < i + n:
            return None
        kopf, rumpf, self._puffer = self._puffer[0], self._puffer[i:i + n], self._puffer[i + n:]
        return kopf >> 4, rumpf

    def _paket(self, ende):
        while True:
            p = self._zerlege()
            if p is not None:
                return p
            rest = ende - time.monotonic()
            if rest <= 0:
                return None
            self._s.settimeout(rest)
            try:
                d = self._s.recv(65536)
            except socket.timeout:
                return None
            if not d:
                raise OSError("Verbindung vom Broker beendet")
            self._puffer += d

    def nachrichten(self, sekunden):
        """(Thema, Nutzlast) aller Veröffentlichungen, die innerhalb von `sekunden` eintreffen."""
        ende = time.monotonic() + sekunden
        while True:
            p = self._paket(ende)
            if p is None:
                return
            art, rumpf = p
            if art == 3 and len(rumpf) >= 2:
                n = struct.unpack(">H", rumpf[:2])[0]
                yield rumpf[2:2 + n].decode("utf-8", "replace"), rumpf[2 + n:]
