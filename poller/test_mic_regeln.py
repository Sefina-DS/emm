#!/usr/bin/env python3
"""Tests für rs485_mic_regeln.py: Telegramm gegen echte DataHub-Telegramme (0x1800), Simulation, Grenzen. Kein echter Bus.
Aufruf auf dem Pi: python3 test_mic_regeln.py
"""
import glob, gzip, json, os, pty, struct, subprocess, sys, threading, time, tty

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from rs485_poller import crc16
import rs485_mic_regeln as R

fehler = 0


def pruefe(bed, text):
    global fehler
    print(("OK   " if bed else "FEHL ") + text)
    fehler += 0 if bed else 1


# 1. Gegen echte DataHub-Telegramme aus dem Mitschnitt (Adresse 0, FC16 0x1800, 2 Register)
gleich = verschieden = 0
# Feste Mitschnitte aus dem Repo (die laufenden Aufzeichnungen enthalten keine DataHub-Telegramme mehr)
for datei in [os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdaten", "mic_20261129_13.jsonl.gz")]:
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
            if len(b) == 13 and b[0] == 0 and b[1] == 0x10 and b[2:4] == struct.pack(">H", 0x1800):
                wert = int.from_bytes(b[7:11], "big")
                prozent = wert / 1000.0
                if prozent > 100.0:
                    continue
                nachbau = R.telegramm(0, prozent)
                gleich += nachbau == b
                verschieden += nachbau != b
            if gleich + verschieden >= 300:
                break
pruefe(gleich >= 20 and verschieden == 0, "1. %d nachgebaute Telegramme sind byte-gleich zu echten DataHub-Telegrammen (%d abweichend)" % (gleich, verschieden))


class MIC(threading.Thread):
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
            while len(puffer) >= 13:
                req, puffer = puffer[:13], puffer[13:]
                self.rahmen.append(req)
                if self.modus == "ausnahme" and len(self.rahmen) >= 2:
                    nutz = bytes([req[0], 0x90, 2])
                    os.write(self.m, nutz + crc16(nutz).to_bytes(2, "little"))
                elif req[0] == 1:
                    nutz = struct.pack(">BBHH", 1, 0x10, 0x1800, 2)
                    os.write(self.m, nutz + crc16(nutz).to_bytes(2, "little"))


def lauf(args, modus="ok", adresse=1):
    master, slave = pty.openpty()
    tty.setraw(master)
    os.set_blocking(master, False)
    sim = MIC(master, modus)
    sim.start()
    p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_mic_regeln.py"), "--port", os.ttyname(slave), "--out", "/tmp", "--adresse", str(adresse)] + args,
                       capture_output=True, text=True, timeout=120)
    time.sleep(0.3)
    sim.stop = True
    return p, sim


def wert(r):
    return int.from_bytes(r[7:11], "big")


p, sim = lauf(["--schritte=6:5"])
pruefe(p.returncode == 0 and len(sim.rahmen) == 0, "2. ohne --go wird nichts gesendet")
p, sim = lauf(["--schritte=6:5,0:5", "--go"])
unten = [r for r in sim.rahmen if wert(r) < 100000]
frei = [r for r in sim.rahmen if wert(r) == 100000]
pruefe(p.returncode == 0 and len(unten) >= 4 and len(frei) == 3, "3. mit --go: %d Telegramme mit Begrenzung, zum Schluss 3 mal 100 %% (%d)" % (len(unten), len(frei)))
p, sim = lauf(["--schritte=6:5", "--go"], modus="ausnahme")
pruefe(p.returncode == 3 and len([r for r in sim.rahmen if wert(r) == 100000]) == 3, "4. Ausnahme des Geräts: Abbruch und 3 mal 100 %% (Code %d)" % p.returncode)
p, sim = lauf(["--schritte=3:5", "--go"], adresse=0)
pruefe(p.returncode == 0 and len(sim.rahmen) >= 2 and all(r[0] == 0 for r in sim.rahmen), "5. Rundschreiben (Adresse 0) funktioniert")
p, sim = lauf(["--schritte=3:5,x:6", "--go"])
unten = len([r for r in sim.rahmen if wert(r) == 3000])
pruefe(p.returncode == 0 and 2 <= unten <= 3 and len([r for r in sim.rahmen if wert(r) == 100000]) == 3 and "STILLE" in p.stdout, "5b. Stille: nur %d Telegramme in 5 s, in der Stille nichts, danach 100 %%" % unten)
for text, args in (("6a. 101 % wird abgelehnt", "101:10"), ("6b. -1 % wird abgelehnt", "-1:10"), ("6c. 3 s Dauer wird abgelehnt", "6:3"),
                   ("6d. Gesamtdauer über 180 s wird abgelehnt", "6:60,6:60,6:60,6:10")):
    p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_mic_regeln.py"), "--port", "/dev/null", "--schritte=" + args, "--go"], capture_output=True, text=True)
    pruefe(p.returncode != 0, text)
print("Ergebnis:", "alle Tests bestanden" if fehler == 0 else "%d Test(s) fehlgeschlagen" % fehler)
sys.exit(fehler)
