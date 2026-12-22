"""NUR LESENDER Treiber über die Dongles (Modbus TCP, FC3 und FC4). Zum Probieren der Rollenauswahl an der echten Anlage, ohne etwas zu senden.

Jede Schreib-Methode ist gesperrt. Zwischen zwei Abfragen liegen 1,2 s (Vorgabe des Protokolldokuments). Die Messung dauert deshalb einige Sekunden je Gerät.
"""
import socket
import struct
import time

from emm.kern.geraete import Geraet, Messung


class SchreibenGesperrt(Exception):
    pass


def _lesen(host, fc, adresse, anzahl, timeout=5.0):
    with socket.create_connection((host, 502), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall(struct.pack(">HHHBBHH", 1, 0, 6, 1, fc, adresse, anzahl))
        kopf = s.recv(7)
        if len(kopf) < 7:
            raise OSError("keine Antwort")
        laenge = struct.unpack(">HHHB", kopf)[2]
        body = b""
        while len(body) < laenge - 1:
            teil = s.recv(laenge - 1 - len(body))
            if not teil:
                break
            body += teil
        if body[0] & 0x80:
            raise OSError("Ausnahme %d" % body[1])
        return list(struct.unpack(">%dH" % (body[1] // 2), body[2:2 + body[1]]))


def _s16(x):
    return x - 65536 if x >= 32768 else x


def _s32(lo, hi):
    v = hi * 65536 + lo
    return v - (1 << 32) if v >= 1 << 31 else v


class DongleGeraet(Geraet):
    def __init__(self, konfig, pause=1.2):
        super().__init__(konfig)
        self.pause = pause

    def _l(self, fc, a, n):
        r = _lesen(self.konfig.host, fc, a, n)
        time.sleep(self.pause)
        return r

    def messen(self, jetzt):
        k = self.konfig
        try:
            if k.art == "mic":
                ac = self._l(4, 0x040E, 1)[0]
                return Messung(zeit=jetzt, erreichbar=True, runmode=2, ac_w=ac, nennleistung_w=k.nennleistung_w)
            runmode = self._l(4, 0x0009, 1)[0]
            fehler = any(self._l(4, 0x0040, 6))
            ac = _s16(self._l(4, 0x0002, 1)[0])
            bms = self._l(4, 0x0017, 1)[0]
            bat = self._l(4, 0x0014, 3)
            soc = self._l(4, 0x001C, 1)[0]
            spannungen = self._l(4, 0x00C9, 4)
            netz1 = self._l(4, 0x0082, 6)
            nenn = self._l(3, 0x00BA, 1)[0]
        except OSError:
            return Messung(zeit=jetzt, erreichbar=False)
        akku = bms == 1 and bat[0] > 0 and soc > 0
        netz = any(v > 0 for v in spannungen)
        netz_w = sum(_s32(netz1[i], netz1[i + 1]) for i in (0, 2, 4)) if netz else None
        return Messung(zeit=jetzt, erreichbar=True, runmode=runmode, fehler=fehler, akku_vorhanden=akku, soc=float(soc),
                       bat_w=float(_s16(bat[2])), netzmessung_vorhanden=netz, netz_w=netz_w, ac_w=float(ac), nennleistung_w=float(nenn))

    def rolle_setzen(self, rolle, jetzt):
        raise SchreibenGesperrt("dongle-Treiber ist nur lesend")

    vorgabe_setzen = herunterfahren = freigeben = rolle_setzen
