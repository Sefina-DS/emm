#!/usr/bin/env python3
"""Test von rs485_uhr.py gegen einen simulierten PRO/MIC (Pseudo-Terminal). Kein echter Bus, nichts wird gesendet.

Fälle: (1) ohne --go kein Schreibbefehl, (2) mit --go genau ein FC16 mit passender Uhrzeit (ohne Entsperren, wenn das Gerät annimmt),
(3) Gerät lehnt zuerst ab: genau ein Entsperren (FC6 0x1AD4) und genau eine Wiederholung, (4) Gerät lehnt auch danach ab: Abbruch, nur 2 FC16 und 1 FC6,
(5) zu großer Versatz: Abbruch ohne Senden, (6) Mindestabstand: zweiter Aufruf kurz danach sendet nicht, (7) Limit-Modul nicht ladbar: nichts gesendet,
(8) MIC nutzt 0x1015 und entsperrt auf 0x0600.
Aufruf (Linux): python3 test_uhr.py
"""
import json, os, pty, struct, subprocess, sys, tempfile, threading, time, tty

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from rs485_poller import crc16, SAETZE

MODUL = os.path.join(HIER, "..", "regler", "emm", "kern", "schreiblimit.py")


def rahmen(nutz):
    return nutz + crc16(nutz).to_bytes(2, "little")


class Geraet(threading.Thread):
    """Beantwortet Lesebefehle mit Nullen und Schreibbefehle je nach Modus."""
    def __init__(self, master, modus="ok", uhr_reg=0x0000):
        super().__init__(daemon=True)
        self.m, self.modus, self.uhr_reg, self.empfangen, self.stop, self.entsperrt = master, modus, uhr_reg, [], False, False

    def run(self):
        puffer = b""
        while not self.stop:
            time.sleep(0.005)
            try:
                puffer += os.read(self.m, 512)
            except (BlockingIOError, OSError):
                continue
            while len(puffer) >= 8:
                if puffer[1] == 16:
                    laenge = 7 + puffer[6] + 2                 # Adresse, FC, Start, Anzahl, Bytezahl, Daten, CRC
                    if len(puffer) < laenge:
                        break
                else:
                    laenge = 8
                req, puffer = puffer[:laenge], puffer[laenge:]
                if crc16(req[:-2]) != int.from_bytes(req[-2:], "little"):
                    continue
                self.empfangen.append(req)
                fc = req[1]
                start, n = struct.unpack(">HH", req[2:6])
                if fc in (3, 4):
                    os.write(self.m, rahmen(bytes([1, fc, 2 * n]) + b"\x00\x01" * n))
                elif fc == 6:
                    self.entsperrt = True
                    os.write(self.m, req)
                elif fc == 16:
                    if self.modus == "nur_nach_entsperren" and not self.entsperrt or self.modus == "immer_ablehnen":
                        os.write(self.m, rahmen(bytes([1, 0x90, 3])))
                    else:
                        os.write(self.m, rahmen(req[:6]))


def lauf(geraet, args, modus="ok", daten=None, modul=MODUL):
    daten = daten or tempfile.mkdtemp()
    master, slave = pty.openpty()
    tty.setraw(master)
    os.set_blocking(master, False)
    sim = Geraet(master, modus)
    sim.start()
    cmd = [sys.executable, os.path.join(HIER, "rs485_uhr.py"), "--geraet", geraet, "--port", os.ttyname(slave), "--baud", "19200",
           "--daten", daten, "--limit-modul", modul, "--warten", "0.2", "--pause", "0"] + args
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    time.sleep(0.2)
    sim.stop = True
    return p, sim


def schreib(sim, fc):
    return [r for r in sim.empfangen if r[1] == fc]


def pruefe(bed, text):
    print(("OK   " if bed else "FEHL ") + text)
    return 0 if bed else 1


fehler = 0
p, sim = lauf("pro", ["--versatz-min", "60"])
fehler += pruefe(p.returncode == 0 and not schreib(sim, 16) and not schreib(sim, 6), "1. ohne --go wird nichts geschrieben (%s)" % p.stdout.strip().splitlines()[1][:40])
d = tempfile.mkdtemp()
p, sim = lauf("pro", ["--versatz-min", "60", "--go"], daten=d)
w = schreib(sim, 16)
ok = p.returncode == 0 and len(w) == 1 and not schreib(sim, 6) and w[0][2:4] == b"\x00\x00" and w[0][4:6] == b"\x00\x06" and w[0][6] == 12
if ok:
    stunde = struct.unpack(">H", w[0][11:13])[0]
    jahr = struct.unpack(">H", w[0][17:19])[0]
    ok = stunde < 24 and jahr == 26
fehler += pruefe(ok, "2. mit --go genau ein FC16 auf 0x0000 mit 6 Registern, kein Entsperren, Jahr 26 (%s)" % (p.stdout.strip().splitlines()[-1][:60] if p.stdout else p.stderr[-200:]))
log = [json.loads(z) for z in open(os.path.join(d, "bericht", [f for f in os.listdir(os.path.join(d, "bericht")) if f.startswith("schreiblog_")][0]))]
fehler += pruefe(len(log) == 1 and log[0]["adresse"] == "0x0000" and log[0]["ok"], "2b. Schreiblimit hat den Vorgang protokolliert")
p, sim = lauf("pro", ["--versatz-min", "-60", "--go"], modus="nur_nach_entsperren")
fehler += pruefe(p.returncode == 0 and len(schreib(sim, 6)) == 1 and schreib(sim, 6)[0][2:6] == b"\x00\x00\x1a\xd4" and len(schreib(sim, 16)) == 2,
                 "3. Gerät lehnt ab: genau ein Entsperren (FC6 0x1AD4) und genau eine Wiederholung")
p, sim = lauf("pro", ["--versatz-min", "0", "--go"], modus="immer_ablehnen")
fehler += pruefe(p.returncode == 3 and len(schreib(sim, 6)) == 1 and len(schreib(sim, 16)) == 2, "4. Ablehnung auch nach Entsperren: Abbruch, kein dritter Versuch")
p, sim = lauf("pro", ["--versatz-min", "181", "--go"])
fehler += pruefe(p.returncode == 2 and not schreib(sim, 16), "5. Versatz über 180 Minuten: nichts gesendet")
d = tempfile.mkdtemp()
lauf("pro", ["--versatz-min", "60", "--go"], daten=d)
p, sim = lauf("pro", ["--versatz-min", "0", "--go"], daten=d)
fehler += pruefe(p.returncode == 5 and not schreib(sim, 16), "6. Mindestabstand: zweiter Versuch kurz danach wird NICHT gesendet")
p, sim = lauf("pro", ["--versatz-min", "60", "--go"], modul="/nicht/vorhanden.py")
fehler += pruefe(p.returncode != 0 and not schreib(sim, 16), "7. Limit-Modul nicht ladbar: nichts gesendet")
p, sim = lauf("mic", ["--versatz-min", "60", "--go"], modus="nur_nach_entsperren")
fehler += pruefe(len(schreib(sim, 16)) == 2 and schreib(sim, 16)[0][2:4] == b"\x10\x15" and len(schreib(sim, 6)) == 1 and schreib(sim, 6)[0][2:4] == b"\x06\x00",
                 "8. MIC: Uhr auf 0x1015, Entsperren auf 0x0600")
print("Ergebnis:", "alle Tests bestanden" if fehler == 0 else "%d Test(s) fehlgeschlagen" % fehler)
sys.exit(fehler)
