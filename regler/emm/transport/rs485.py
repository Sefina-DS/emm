"""RS485-Zugriff (Modbus RTU): Schnittstelle öffnen, CRC, lesen (FC3/FC4), fertigen FC16-Rahmen senden. Herstellerneutral, kennt keine Register.

Ein Master je Leitung. Zum Schreiben nimmt `Bus.schreiben` nur einen fertigen FC16-Rahmen; welche Register und Werte erlaubt sind, regeln Profil und Schreiblimit.
"""
import os
import select
import struct
import threading
import time


class BusFehler(Exception):
    """Fehler beim Zugriff: keine Antwort, CRC-Fehler, Ausnahme des Geräts, unerwartete Antwort."""

    def __init__(self, text, ausnahme=False):
        super().__init__(text)
        self.ausnahme = ausnahme


def crc16(daten):
    crc = 0xFFFF
    for b in daten:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def oeffnen(pfad, baud):
    """Öffnet die Schnittstelle (8N1), RTS und DTR gelöscht (die Adapter schalten die Richtung selbst)."""
    import fcntl
    import termios
    fd = os.open(pfad, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    cflag = termios.CS8 | termios.CREAD | termios.CLOCAL
    speed = getattr(termios, "B%d" % baud)
    cc = termios.tcgetattr(fd)[6]
    cc[termios.VMIN], cc[termios.VTIME] = 0, 0
    termios.tcsetattr(fd, termios.TCSANOW, [termios.IGNBRK, 0, cflag, 0, speed, speed, cc])
    try:
        fcntl.ioctl(fd, termios.TIOCMBIC, struct.pack("I", termios.TIOCM_RTS | termios.TIOCM_DTR))
    except OSError:
        pass
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


class Bus:
    """Eine RS485-Schnittstelle mit einem Master. Alle Zugriffe sind durch ein Schloss geschützt (Messen und Halten dürfen sich nicht überschneiden)."""

    def __init__(self, pfad=None, baud=19200, fd=None):
        self.fd = fd if fd is not None else oeffnen(pfad, baud)
        self.lock = threading.RLock()

    def schliessen(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def _leeren(self):
        import termios
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def _warten(self, req, mindestens, timeout):
        puffer = b""
        ende = time.time() + timeout
        while time.time() < ende:
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if r:
                puffer += os.read(self.fd, 512)
                if puffer.startswith(req) and len(puffer) >= len(req) + 5:
                    puffer = puffer[len(req):]                  # Echo der eigenen Anfrage überspringen
                if len(puffer) >= 5 and puffer[1] & 0x80:
                    break
                if len(puffer) >= mindestens:
                    break
        return puffer

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        """Liest Register mit Funktion 3 oder 4. Gibt die Registerwerte (0 bis 65535) zurück."""
        if fc not in (3, 4):
            raise ValueError("nur FC3 und FC4 zum Lesen")
        nutz = struct.pack(">BBHH", adresse, fc, start, anzahl)
        req = nutz + crc16(nutz).to_bytes(2, "little")
        with self.lock:
            self._leeren()
            os.write(self.fd, req)
            puffer = self._warten(req, 5 + 2 * anzahl, timeout)
        if len(puffer) < 5:
            raise BusFehler("keine Antwort")
        if crc16(puffer[:-2]) != int.from_bytes(puffer[-2:], "little"):
            raise BusFehler("CRC-Fehler (%d Bytes)" % len(puffer))
        if puffer[0] != adresse:
            raise BusFehler("falsche Adresse %d" % puffer[0])
        if puffer[1] & 0x80:
            raise BusFehler("Ausnahme %d" % puffer[2], ausnahme=True)
        if puffer[1] != fc or puffer[2] != 2 * anzahl or len(puffer) != 5 + 2 * anzahl:
            raise BusFehler("unerwartete Antwort (%d Bytes)" % len(puffer))
        return list(struct.unpack(">%dH" % anzahl, puffer[3:3 + 2 * anzahl]))

    def schreiben(self, adresse, rahmen, timeout=1.0):
        """Sendet einen fertigen FC16-Rahmen (aus den Telegramm-Funktionen). Bei Adresse 0 gibt es keine Antwort. Bestätigt wird nur die passende Antwort
        (Adresse, Funktion, Start, Anzahl); lehnt das Gerät mit einer Ausnahme ab, kommt `BusFehler(..., ausnahme=True)`. FC6 wird hier NICHT angeboten (siehe `schreiben_fc6`)."""
        if len(rahmen) < 9 or rahmen[1] != 0x10 or rahmen[0] != adresse:
            raise ValueError("kein gültiger FC16-Rahmen")
        return self._schreiben(adresse, rahmen, rahmen[:6] + crc16(rahmen[:6]).to_bytes(2, "little"), timeout)

    def schreiben_fc6(self, adresse, rahmen, timeout=1.0):
        """Sendet genau einen FC6-Rahmen (ein Register schreiben), nur für das Entsperren und die Einstellungsregister eines Geräts durch den Treiber des Herstellers (`schreibweg`);
        der Aufrufer meldet den Vorgang vorher beim Schreiblimit an. Bestätigt wird nur die Wiederholung des Befehls. Bei FC6 ist die Antwort gleich dem Befehl:
        ein Echo des Adapters ist davon nicht zu unterscheiden, darum wird nach dem ersten gleichen Rahmen kurz auf einen zweiten gewartet (ist er da, war der erste das Echo)."""
        if len(rahmen) != 8 or rahmen[1] != 6 or rahmen[0] != adresse or crc16(rahmen[:-2]).to_bytes(2, "little") != rahmen[-2:]:
            raise ValueError("kein gültiger FC6-Rahmen")
        return self._schreiben(adresse, rahmen, rahmen, timeout)

    def _schreiben(self, adresse, rahmen, erwartet, timeout):
        with self.lock:
            self._leeren()
            os.write(self.fd, rahmen)
            if adresse == 0:
                return
            puffer = self._warten(rahmen, 8, timeout)
            if rahmen[1] == 6 and puffer == rahmen:
                zweiter = self._warten(b"", 8, 0.15)
                if len(zweiter) >= 8:
                    puffer = zweiter[:8]
        if len(puffer) < 5:
            raise BusFehler("keine Antwort")
        if crc16(puffer[:-2]) != int.from_bytes(puffer[-2:], "little"):
            raise BusFehler("CRC-Fehler in der Antwort")
        if puffer[1] & 0x80:
            raise BusFehler("Ausnahme %d" % puffer[2], ausnahme=True)
        if puffer != erwartet:
            raise BusFehler("unerwartete Antwort %s" % puffer.hex())
