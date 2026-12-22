#!/usr/bin/env python3
"""Tests für rs485_pro_regeln.py: Telegramm gegen echte DataHub-Telegramme aus dem Mitschnitt, Simulation, Grenzen.
Kein echter Bus. Aufruf auf dem Pi: python3 test_pro_regeln.py [Mitschnittdatei]
"""
import glob, gzip, json, os, pty, struct, subprocess, sys, threading, time, tty

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from rs485_poller import crc16
import rs485_pro_regeln as R

fehler = 0


def pruefe(bed, text):
    global fehler
    print(("OK   " if bed else "FEHL ") + text)
    fehler += 0 if bed else 1


# 1. Gegen echte DataHub-Telegramme aus dem Mitschnitt
datei = sys.argv[1] if len(sys.argv) > 1 else None
if not datei:
    # Fester Mitschnitt aus dem Repo (die laufenden Aufzeichnungen enthalten keine DataHub-Telegramme mehr)
    datei = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdaten", "port3_20261129_12.jsonl.gz")
gleich = verschieden = 0
if datei:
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
            if len(b) == 35 and b[0] == 0 and b[1] == 0x10 and b[2:4] == b"\x00\x7c":
                v = [int.from_bytes(b[7 + 2 * i:9 + 2 * i], "big") for i in range(13)]
                p = v[2] + v[3] * 65536
                p = p - (1 << 32) if p >= 1 << 31 else p
                try:
                    nachbau = R.telegramm(0, p)
                except ValueError:
                    continue                          # Wert außerhalb der erlaubten Grenzen (z. B. größer als 30 W positiv)
                gleich += nachbau == b
                verschieden += nachbau != b
                if gleich + verschieden >= 200:
                    break
pruefe(gleich >= 20 and verschieden == 0, "1. %d nachgebaute Telegramme sind byte-gleich zu echten DataHub-Telegrammen (%d abweichend), Datei %s" % (gleich, verschieden, os.path.basename(datei or "-")))


# 2. Simulation
class PRO(threading.Thread):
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
                elif req[0] == 1:
                    nutz = struct.pack(">BBHH", 1, 0x10, 0x007C, 13)
                    os.write(self.m, nutz + crc16(nutz).to_bytes(2, "little"))


def lauf(args, modus="ok", adresse=1):
    master, slave = pty.openpty()
    tty.setraw(master)
    os.set_blocking(master, False)
    sim = PRO(master, modus)
    sim.start()
    p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_pro_regeln.py"), "--port", os.ttyname(slave), "--out", "/tmp", "--adresse", str(adresse)] + args,
                       capture_output=True, text=True, timeout=120)
    time.sleep(0.3)
    sim.stop = True
    return p, sim


p, sim = lauf(["--schritte=-1000:5"])
pruefe(p.returncode == 0 and len(sim.rahmen) == 0, "2. ohne --go wird nichts gesendet")
p, sim = lauf(["--schritte=-1000:5,0:5", "--go"])
an = [r for r in sim.rahmen if r[7:9] == b"\x00\x01"]
aus = [r for r in sim.rahmen if r[7:9] == b"\x00\x00"]
pruefe(p.returncode == 0 and len(an) >= 4 and len(aus) == 2, "3. mit --go: %d Telegramme 'an', zum Schluss 2 mal 'aus' (%d)" % (len(an), len(aus)))
p, sim = lauf(["--schritte=-1000:5", "--go"], modus="ausnahme")
pruefe(p.returncode == 3 and len([r for r in sim.rahmen if r[7:9] == b"\x00\x00"]) == 2, "4. Ausnahme des Geräts: Abbruch und 2 mal 'aus' (Code %d)" % p.returncode)
p, sim = lauf(["--schritte=-300:5", "--go"], adresse=0)
pruefe(p.returncode == 0 and len(sim.rahmen) >= 2 and all(r[0] == 0 for r in sim.rahmen), "5. Rundschreiben (Adresse 0) ohne Antwortprüfung funktioniert")
p, sim = lauf(["--schritte=-300:5,x:6", "--go"])
an_n = len([r for r in sim.rahmen if r[7:9] == b"\x00\x01"])
pruefe(p.returncode == 0 and 2 <= an_n <= 3 and len([r for r in sim.rahmen if r[7:9] == b"\x00\x00"]) == 2 and "STILLE" in p.stdout,
       "5b. Schritt 'x' (Stille): nur %d Telegramme 'an' in 5 s, in der Stille nichts, danach 2 mal 'aus'" % an_n)
for text, args in (("6a. -6000 W wird abgelehnt", "-6000:10"), ("6b. +100 W wird abgelehnt", "100:10"), ("6c. 3 s Dauer wird abgelehnt", "-100:3"),
                   ("6d. Gesamtdauer über 180 s wird abgelehnt", "-100:60,-100:60,-100:60,-100:10")):
    p = subprocess.run([sys.executable, os.path.join(HIER, "rs485_pro_regeln.py"), "--port", "/dev/null", "--schritte=" + args, "--go"], capture_output=True, text=True)
    pruefe(p.returncode != 0, text)
print("Ergebnis:", "alle Tests bestanden" if fehler == 0 else "%d Test(s) fehlgeschlagen" % fehler)
sys.exit(fehler)
