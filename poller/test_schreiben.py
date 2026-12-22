#!/usr/bin/env python3
"""Test des Schreibwerkzeugs gegen einen simulierten Hybrid (Pseudo-Terminal). Kein echter Bus, nichts wird gesendet.

Fälle: (1) ohne --go wird nichts gesendet, (2) mit --go wird genau ein FC6 auf 0x0024 gesendet und zurückgelesen,
(3) Gerät lehnt mit Ausnahme ab: Abbruch ohne weiteren Versuch, (4) Gerät antwortet nicht: Abbruch, (5) nicht erlaubter Wert wird abgelehnt.
Aufruf (Linux): python3 test_schreiben.py
"""
import os, pty, struct, subprocess, sys, threading, time, tty

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from rs485_poller import crc16


def rahmen(nutz):
    return nutz + crc16(nutz).to_bytes(2, "little")


class Hybrid(threading.Thread):
    def __init__(self, master, modus="ok"):
        super().__init__(daemon=True)
        self.m, self.modus, self.ladestrom, self.empfangen, self.stop = master, modus, 300, [], False

    def run(self):
        puffer = b""
        while not self.stop:
            time.sleep(0.01)
            try:
                puffer += os.read(self.m, 256)
            except (BlockingIOError, OSError):
                continue
            while len(puffer) >= 8:
                req, puffer = puffer[:8], puffer[8:]
                if crc16(req[:-2]) != int.from_bytes(req[-2:], "little"):
                    continue
                self.empfangen.append(req)
                fc = req[1]
                start, n = struct.unpack(">HH", req[2:6])
                if fc == 3 and start == 0x0090:
                    os.write(self.m, rahmen(bytes([1, 3, 4]) + struct.pack(">HH", self.ladestrom, 300)))
                elif fc == 4 and start == 0x0014:
                    os.write(self.m, rahmen(bytes([1, 4, 6]) + struct.pack(">HHH", 4800, 20, 0 if self.ladestrom == 0 else 1000)))
                elif fc == 6 and start == 0x0024:
                    if self.modus == "ausnahme":
                        os.write(self.m, rahmen(bytes([1, 0x86, 2])))
                    elif self.modus == "stumm":
                        pass
                    else:
                        self.ladestrom = n
                        os.write(self.m, req)


MODUL = os.path.join(HIER, "..", "regler", "emm", "kern", "schreiblimit.py")


def lauf(args, modus="ok", daten=None, modul=MODUL):
    import tempfile
    daten = daten or tempfile.mkdtemp()          # frische Zähler: sonst sperrt der Mindestabstand die nächsten Fälle
    args = ["--daten", daten, "--limit-modul", modul] + args
    master, slave = pty.openpty()
    tty.setraw(master)
    os.set_blocking(master, False)
    sim = Hybrid(master, modus)
    sim.start()
    p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_schreiben.py"), "--port", os.ttyname(slave)] + args,
                       capture_output=True, text=True, timeout=60)
    time.sleep(0.2)
    sim.stop = True
    return p, sim


def pruefe(bed, text):
    print(("OK   " if bed else "FEHL ") + text)
    return 0 if bed else 1


fehler = 0
p, sim = lauf(["--wert", "0"])
fehler += pruefe(p.returncode == 0 and not any(r[1] == 6 for r in sim.empfangen), "1. ohne --go wird kein Schreibbefehl gesendet")
p, sim = lauf(["--wert", "0", "--go"])
schreib = [r for r in sim.empfangen if r[1] == 6]
fehler += pruefe(p.returncode == 0 and len(schreib) == 1 and schreib[0][2:4] == b"\x00\x24" and sim.ladestrom == 0,
                 "2. mit --go genau ein FC6 auf 0x0024 mit Wert 0, Rücklesen bestätigt (%s)" % p.stdout.strip().splitlines()[-1])
p, sim = lauf(["--wert", "300", "--go"])
fehler += pruefe(p.returncode == 0 and sim.ladestrom == 300, "3. Rückstellung auf 300 funktioniert")
p, sim = lauf(["--wert", "0", "--go"], modus="ausnahme")
fehler += pruefe(p.returncode == 3 and len([r for r in sim.empfangen if r[1] == 6]) == 1, "4. Ausnahme des Geräts: Abbruch nach genau einem Versuch")
p, sim = lauf(["--wert", "0", "--go"], modus="stumm")
fehler += pruefe(p.returncode == 3 and len([r for r in sim.empfangen if r[1] == 6]) == 1, "5. keine Antwort: Abbruch nach genau einem Versuch")
p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_schreiben.py"), "--port", "/dev/null", "--wert", "150", "--go"], capture_output=True, text=True)
fehler += pruefe(p.returncode != 0 and "invalid choice" in p.stderr, "6. nicht erlaubter Wert (150) wird abgelehnt")
import tempfile
d = tempfile.mkdtemp()
p, sim = lauf(["--wert", "0", "--go"], daten=d)
p, sim = lauf(["--wert", "300", "--go"], daten=d)
fehler += pruefe(p.returncode == 5 and not any(r[1] == 6 for r in sim.empfangen), "7. Schreiblimit (Mindestabstand): zweiter Befehl wird NICHT gesendet")
p, sim = lauf(["--wert", "0", "--go"], modul="/nicht/vorhanden.py")
fehler += pruefe(p.returncode == 5 and not any(r[1] == 6 for r in sim.empfangen), "8. Prüfung nicht ladbar: nichts wird gesendet")
print("Ergebnis:", "alle Tests bestanden" if fehler == 0 else "%d Test(s) fehlgeschlagen" % fehler)
sys.exit(fehler)
