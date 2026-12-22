"""Simulierter Modbus-TCP-Server für Tests: bedient die Lesefunktionen 03 und 04 aus einem Registerabbild (`{adresse: wert}`); unbekannte Adressen
beantwortet er mit der Ausnahme 2. Schreibfunktionen beantwortet er mit der Ausnahme 1 und zählt sie (Tests prüfen, dass nie geschrieben wird)."""
import socketserver
import struct
import threading


class Attrappe:
    def __init__(self, register, unit=None, je_unit=None, ablehnen=()):
        """`je_unit` = {Unit-Id: Registerabbild}: dann antwortet nur eine dieser Units, jede mit ihrem Abbild (wie die Geräte hinter einem Victron GX)."""
        self.register, self.unit, self.schreibversuche, self.anfragen = dict(register), unit, 0, []
        self.je_unit = {u: dict(r) for u, r in je_unit.items()} if je_unit else None
        attr = self

        class H(socketserver.BaseRequestHandler):
            def handle(self):
                while True:
                    k = b""
                    while len(k) < 7:
                        r = self.request.recv(7 - len(k))
                        if not r:
                            return
                        k += r
                    tid, pid, laenge, unit = struct.unpack(">HHHB", k)
                    pdu = b""
                    while len(pdu) < laenge - 1:
                        r = self.request.recv(laenge - 1 - len(pdu))
                        if not r:
                            return
                        pdu += r
                    fc = pdu[0]
                    if attr.unit is not None and unit != attr.unit:
                        return                                                  # antwortet nicht auf eine fremde Unit-Id
                    if attr.je_unit is not None and unit not in attr.je_unit:
                        return
                    if unit in ablehnen:                                        # wie ein GX bei einer unbenutzten Unit
                        antwort = bytes([pdu[0] | 0x80, 10])
                        self.request.sendall(struct.pack(">HHHB", tid, 0, len(antwort) + 1, unit) + antwort)
                        continue
                    reg = attr.je_unit[unit] if attr.je_unit is not None else attr.register
                    if fc in (3, 4):
                        adr, n = struct.unpack(">HH", pdu[1:5])
                        attr.anfragen.append((fc, adr, n))
                        if all((adr + i) in reg for i in range(n)):
                            daten = struct.pack(">%dH" % n, *[reg[adr + i] for i in range(n)])
                            antwort = bytes([fc, len(daten)]) + daten
                        else:
                            antwort = bytes([fc | 0x80, 2])
                    else:
                        attr.schreibversuche += 1
                        antwort = bytes([fc | 0x80, 1])
                    self.request.sendall(struct.pack(">HHHB", tid, 0, len(antwort) + 1, unit) + antwort)

        class S(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.srv = S(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def int32(wert):
    """32-Bit-Wert als zwei Wörter, niedriges Wort zuerst (wie beim EM24)."""
    v = wert & 0xFFFFFFFF
    return [v & 0xFFFF, v >> 16]


def em24_register(kennung=0x671, serie="BX00000000001", w_gesamt=-1234, bezug=12345, einsp=678):
    """Registerabbild eines EM24 mit den Werten (Rohwerte wie im Gerät: Leistung in 0,1 W, Energie in 0,1 kWh)."""
    r = {a: 0 for a in range(0x0050)}
    def setze(adr, w):
        for i, x in enumerate(w):
            r[adr + i] = x
    setze(0x00, int32(2301)); setze(0x02, int32(2302)); setze(0x04, int32(2303))               # Spannungen in 0,1 V
    setze(0x0C, int32(1500)); setze(0x0E, int32(1600)); setze(0x10, int32(1700))               # Ströme in mA
    setze(0x12, int32(-4000)); setze(0x14, int32(-4100)); setze(0x16, int32(-4200))            # Leistungen L1 bis L3 in 0,1 W
    setze(0x28, int32(w_gesamt)); r[0x31] = 0xFC18; r[0x33] = 500                              # PF -1,000 (0xFC18 = -1000), 50,0 Hz
    setze(0x34, int32(bezug)); setze(0x4E, int32(einsp))
    r[0x000B] = kennung
    for i, (a, b) in enumerate(zip(serie[0::2], serie[1::2] + "\0")):
        r[0x5000 + i] = (ord(a) << 8) | ord(b)
    r[0x0302] = 0x101E
    return r
