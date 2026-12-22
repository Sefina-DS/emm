#!/usr/bin/env python3
"""Tests für rs485_hybrid_regeln.py: Telegramm gegen echte DataHub-Telegramme an den Hybrid (Port 1), Simulation, Grenzen. Kein echter Bus.
Aufruf auf dem Pi: python3 test_hybrid_regeln.py
"""
import glob, gzip, json, os, pty, struct, subprocess, sys, threading, time, tty

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from rs485_poller import crc16
import rs485_hybrid_regeln as R

fehler = 0


def pruefe(bed, text):
    global fehler
    print(("OK   " if bed else "FEHL ") + text)
    fehler += 0 if bed else 1


# 1. Gegen echte DataHub-Telegramme an den Hybrid (Port 1, Rundschreiben an Adresse 0)
gleich = verschieden = 0
for datei in sorted(glob.glob("/mnt/emmdata/data/capture/port1_*.jsonl*")):
    op = gzip.open if datei.endswith(".gz") else open
    with op(datei, "rt") as f:
        for l in f:
            try:
                z = json.loads(l)
            except ValueError:
                continue
            if z.get("type") != "frame" or z.get("dir") != "req":
                continue
            b = bytes.fromhex(z["hex"])
            if len(b) == 35 and b[0] == 0 and b[1] == 0x10 and b[2:4] == struct.pack(">H", 0x007C):
                v = [int.from_bytes(b[7 + 2 * i:9 + 2 * i], "big") for i in range(13)]
                if v[0] != 1:
                    continue
                p = v[2] + v[3] * 65536
                p = p - (1 << 32) if p >= 1 << 31 else p
                nachbau = R.rahmen_roh(0, p)
                gleich += nachbau == b
                verschieden += nachbau != b
pruefe(gleich >= 10 and verschieden == 0, "1. %d nachgebaute Telegramme sind byte-gleich zu echten DataHub-Telegrammen an den Hybrid (%d abweichend)" % (gleich, verschieden))


class Hybrid(threading.Thread):
    def __init__(self, master, modus):
        super().__init__(daemon=True)
        self.m, self.modus, self.rahmen, self.stop = master, modus, [], False

    def run(self):
        puffer = b""
        while not self.stop:
            time.sleep(0.01)
            try:
                puffer += os.read(self.m, 256)
            except (BlockingIOError, OSError):
                continue
            while len(puffer) >= 35:
                req, puffer = puffer[:35], puffer[35:]
                self.rahmen.append(req)
                if self.modus == "ausnahme" and len(self.rahmen) >= 2:
                    nutz = bytes([req[0], 0x90, 2])
                    os.write(self.m, nutz + crc16(nutz).to_bytes(2, "little"))
                elif self.modus == "einmal_stumm" and len(self.rahmen) == 3:
                    pass                                   # genau ein Telegramm bleibt ohne Antwort
                elif self.modus == "stumm" and len(self.rahmen) >= 3:
                    pass                                   # ab dem dritten Telegramm keine Antworten mehr
                elif req[0] == 1:
                    nutz = struct.pack(">BBHH", 1, 0x10, 0x007C, 13)
                    os.write(self.m, nutz + crc16(nutz).to_bytes(2, "little"))


def lauf(args, modus="ok", adresse=1):
    master, slave = pty.openpty()
    tty.setraw(master)
    os.set_blocking(master, False)
    sim = Hybrid(master, modus)
    sim.start()
    p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_hybrid_regeln.py"), "--port", os.ttyname(slave), "--out", "/tmp", "--adresse", str(adresse)] + args,
                       capture_output=True, text=True, timeout=120)
    time.sleep(0.3)
    sim.stop = True
    return p, sim


def modus(r):
    return int.from_bytes(r[7:9], "big")


p, sim = lauf(["--schritte=800:5"])
pruefe(p.returncode == 0 and len(sim.rahmen) == 0, "2. ohne --go wird nichts gesendet")
p, sim = lauf(["--schritte=800:5,-800:5", "--go"])
an = [r for r in sim.rahmen if modus(r) == 1]
aus = [r for r in sim.rahmen if modus(r) == 0]
pruefe(p.returncode == 0 and len(an) >= 4 and len(aus) == 3, "3. mit --go: %d Telegramme 'an', zum Schluss 3 mal 'aus' (%d)" % (len(an), len(aus)))
p, sim = lauf(["--schritte=800:5", "--go"], modus="ausnahme")
pruefe(p.returncode == 3 and len([r for r in sim.rahmen if modus(r) == 0]) == 3, "4. Ausnahme des Geräts: Abbruch und 3 mal 'aus' (Code %d)" % p.returncode)
p, sim = lauf(["--schritte=300:10", "--go"], modus="einmal_stumm")
pruefe(p.returncode == 0 and "Wiederholung" in p.stdout and len([r for r in sim.rahmen if modus(r) == 1]) >= 4, "4b. ein Telegramm ohne Antwort: genau eine Wiederholung, der Lauf geht weiter (Code %d)" % p.returncode)
p, sim = lauf(["--schritte=300:10", "--go"], modus="stumm")
pruefe(p.returncode == 3 and len([r for r in sim.rahmen if modus(r) == 0]) == 3, "4c. dauerhaft keine Antwort: Abbruch nach der einen Wiederholung und 3 mal 'aus' (Code %d)" % p.returncode)
p, sim = lauf(["--schritte=300:5", "--go"], adresse=0)
pruefe(p.returncode == 0 and len(sim.rahmen) >= 2 and all(r[0] == 0 for r in sim.rahmen), "5. Rundschreiben (Adresse 0) funktioniert")
p, sim = lauf(["--schritte=300:5,x:6", "--go"])
an_n = len([r for r in sim.rahmen if modus(r) == 1])
pruefe(p.returncode == 0 and 2 <= an_n <= 3 and len([r for r in sim.rahmen if modus(r) == 0]) == 3 and "STILLE" in p.stdout, "5b. Stille: nur %d Telegramme in 5 s, in der Stille nichts, danach 'aus'" % an_n)
for text, args in (("6a. +2500 W wird abgelehnt", "2500:10"), ("6b. -2500 W wird abgelehnt", "-2500:10"), ("6c. 3 s Dauer wird abgelehnt", "100:3"),
                   ("6d. Gesamtdauer über 180 s wird abgelehnt", "100:60,100:60,100:60,100:10")):
    p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_hybrid_regeln.py"), "--port", "/dev/null", "--schritte=" + args, "--go"], capture_output=True, text=True)
    pruefe(p.returncode != 0, text)
print("Ergebnis:", "alle Tests bestanden" if fehler == 0 else "%d Test(s) fehlgeschlagen" % fehler)
sys.exit(fehler)
