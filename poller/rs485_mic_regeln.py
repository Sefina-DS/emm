#!/usr/bin/env python3
"""Leistungsbegrenzung des MIC über RS485 (Register 0x1800/0x1801, DataLoggerPowerRatioLimit), wie der DataHub sie sendet.

NUR FÜR EINEN KURZEN, ÜBERWACHTEN VERSUCH mit ausdrücklichem Go. Der DataHub-Port 2 muss vorher deaktiviert und der Mitschnitt-Dienst
`emm-sniffer@mic` gestoppt sein (nur ein Master auf der Leitung).

Telegramm (FC16, 2 Register ab 0x1800, wie im Mitschnitt des DataHub, Dokument MIC-G2/PRO-G2 Modbus-RTU V4.0):
  Wert = Begrenzung in 0,001 % (100000 = 100 %), Uint32, höherwertiges Wort zuerst. Die Wirkleistung wird auf Begrenzung x Nennleistung (5 kW) beschränkt.
Der DataHub sendet es alle 2 bis 3 s als Rundschreiben (Adresse 0). Hier wird standardmäßig direkt an Adresse 1 gesendet (mit Antwort).
Zum Schluss (und bei jedem Abbruch) wird 100 % (frei) gesendet.

Ob der MIC bei ausbleibenden Telegrammen von selbst freigibt, ist NICHT bekannt. Deshalb sendet das Werkzeug zum Schluss immer 100 %.

Sicherheitsregeln im Code (nicht per Option änderbar):
  * nur FC16, nur Register 0x1800, nur 2 Register
  * Begrenzung nur 0 bis 100 % in ganzen oder 0,1-Prozent-Schritten
  * jeder Schritt 5 bis 60 s, insgesamt höchstens 180 s; der Schritt "x" bedeutet STILLE (nichts wird gesendet)
  * bei Ausnahme, Fehler oder Strg+C: sofort 100 % senden und beenden
  * ohne --go wird nichts gesendet

Aufruf (Anzeige):  python3 rs485_mic_regeln.py --port /dev/ttyUSB2 --schritte=6:40,3:40,0:30,100:15,3:20,x:30   (Prozent:Sekunden)
Aufruf (senden):   ... --go
"""
import argparse, datetime, json, os, select, struct, sys, termios, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rs485_poller import crc16, oeffnen

TAKT = 2.5
MAX_GESAMT = 180
REGISTER = 0x1800


def telegramm(adresse, prozent):
    """FC16, 2 Register: Begrenzung in 0,001 % als Uint32 (hohes Wort zuerst)."""
    p = float(prozent)
    if not 0.0 <= p <= 100.0:
        raise ValueError("Begrenzung %r nicht erlaubt (0 bis 100 %%)" % prozent)
    wert = int(round(p * 1000))
    if abs(wert - p * 1000) > 1e-6 and abs(wert / 1000 - p) > 0.0501:
        raise ValueError("Begrenzung %r hat zu viele Nachkommastellen" % prozent)
    nutz = struct.pack(">BBHHBI", adresse, 0x10, REGISTER, 2, 4, wert)
    return nutz + crc16(nutz).to_bytes(2, "little")


def senden(fd, adresse, rahmen, timeout=0.8):
    termios.tcflush(fd, termios.TCIFLUSH)
    os.write(fd, rahmen)
    if adresse == 0:
        return True, None
    puffer = b""
    ende = time.time() + timeout
    while time.time() < ende:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            puffer += os.read(fd, 256)
            if puffer.startswith(rahmen) and len(puffer) >= len(rahmen) + 8:
                puffer = puffer[len(rahmen):]
            if len(puffer) >= 5 and puffer[1] & 0x80:
                break
            if len(puffer) >= 8:
                break
    if len(puffer) < 5:
        return False, "keine Antwort"
    if crc16(puffer[:-2]) != int.from_bytes(puffer[-2:], "little"):
        return False, "CRC-Fehler in der Antwort"
    if puffer[1] & 0x80:
        return False, "Ausnahme %d" % puffer[2]
    if puffer[1] != 0x10 or puffer[2:6] != struct.pack(">HH", REGISTER, 2):
        return False, "unerwartete Antwort %s" % puffer.hex()
    return True, None


def parse_schritte(text):
    out = []
    for teil in text.split(","):
        p, s = teil.split(":")
        p, s = (p if p == "x" else float(p)), int(s)
        if p != "x":
            telegramm(1, p)
        if not 5 <= s <= 60:
            raise ValueError("Dauer %d s nicht erlaubt (5 bis 60)" % s)
        out.append((p, s))
    if sum(s for _, s in out) > MAX_GESAMT:
        raise ValueError("Gesamtdauer über %d s" % MAX_GESAMT)
    return out


def main():
    ap = argparse.ArgumentParser(description="MIC-Leistungsbegrenzung über RS485 (überwachter Kurzversuch)")
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--adresse", type=int, choices=(0, 1), default=1, help="1 = direkt (mit Antwort), 0 = Rundschreiben wie der DataHub")
    ap.add_argument("--schritte", required=True, help='z. B. --schritte=6:40,3:40,0:30,100:15,3:20,x:30 (Prozent:Sekunden, mit "=" schreiben)')
    ap.add_argument("--out", default="/mnt/emmdata/data/poll")
    ap.add_argument("--go", action="store_true")
    a = ap.parse_args()
    schritte = parse_schritte(a.schritte)
    print("Plan (Adresse %d):" % a.adresse, ", ".join(("STILLE für %d s" % s[1]) if s[0] == "x" else "%g %% (%g W) für %d s" % (s[0], s[0] * 50, s[1]) for s in schritte), "| gesamt", sum(s for _, s in schritte), "s")
    for p in sorted({p for p, _ in schritte if p != "x"}):
        print("  Telegramm für %g %%: %s" % (p, telegramm(a.adresse, p).hex()))
    print("  Telegramm frei (100 %%): %s" % telegramm(a.adresse, 100).hex())
    if not a.go:
        print("Ohne --go: nichts gesendet.")
        return 0
    fd = oeffnen(a.port, a.baud)
    os.makedirs(a.out, exist_ok=True)
    datei = os.path.join(a.out, "mic_regeln_%s.jsonl" % datetime.date.today().isoformat())
    log = open(datei, "a")
    rc = 0
    try:
        for p, s in schritte:
            ende = time.time() + s
            if p == "x":
                print("%s STILLE für %d s (nichts wird gesendet)" % (datetime.datetime.now().strftime("%H:%M:%S"), s), flush=True)
                log.write(json.dumps({"t": datetime.datetime.now().isoformat(timespec="milliseconds"), "stille": s}) + "\n")
                log.flush()
                time.sleep(s)
                continue
            print("%s Schritt: %g %% für %d s" % (datetime.datetime.now().strftime("%H:%M:%S"), p, s), flush=True)
            while time.time() < ende:
                t0 = time.time()
                ok, err = senden(fd, a.adresse, telegramm(a.adresse, p))
                log.write(json.dumps({"t": datetime.datetime.now().isoformat(timespec="milliseconds"), "prozent": p, "ok": ok, "fehler": err}) + "\n")
                log.flush()
                if not ok:
                    print("FEHLER:", err, "-> Abbruch, sende 100 %")
                    rc = 3
                    raise StopIteration
                time.sleep(max(0, TAKT - (time.time() - t0)))
    except (StopIteration, KeyboardInterrupt):
        rc = rc or 4
    finally:
        for _ in range(3):
            try:
                senden(fd, a.adresse, telegramm(a.adresse, 100))
            except OSError:
                pass
            time.sleep(0.4)
        log.write(json.dumps({"t": datetime.datetime.now().isoformat(timespec="milliseconds"), "frei": True}) + "\n")
        log.close()
        print("%s 100 %% (frei) gesendet, fertig (Ergebnis-Code %d)" % (datetime.datetime.now().strftime("%H:%M:%S"), rc))
    return rc


if __name__ == "__main__":
    sys.exit(main())
