#!/usr/bin/env python3
"""Fernsteuerung des HYBRID über RS485 (Leistungsregelung, Register 0x007C bis 0x0088), wie der DataHub sie dem Hybrid sendet.

NUR FÜR EINEN KURZEN, ÜBERWACHTEN VERSUCH mit ausdrücklichem Go. Der Hybrid ist das Backup für die Hausverbraucher und hat die Akkus:
kleine Werte, kurze Schritte. Der DataHub-Port 1 muss aus sein, der Abfrager `emm-poller@hybrid` wird durch `hybrid_regeln.sh` für die Zeit des
Versuchs angehalten (nur ein Master auf der Leitung) und danach wieder gestartet.

Telegramm (FC16, 13 Register ab 0x007C, wie im Mitschnitt des DataHub am Hybrid, Dokument V3.29 Seite 91/92):
  [ModbusPowerControl=1, TargetSetType=1, Wirkleistungsziel (int32 W, niedriges Wort zuerst; laut Dokument positiv = Laden, negativ = Entladen),
   Blindleistung 0 (int32), Dauer=10 s, TargetSoc=0, TargetEnergy=0 (2 Register), Charge_Discharge_Power=0 (2 Register), RemoteCtrlTimeOut=5 s]
Alle 2,5 s ein Telegramm. Hört das Senden auf, soll der Hybrid nach 5 s zur normalen Betriebsart zurückkehren (beim PRO bestätigt, beim Hybrid
noch zu prüfen). Zum Schluss wird zusätzlich "aus" gesendet (ModbusPowerControl=0).

Sicherheitsregeln im Code (nicht per Option änderbar):
  * nur FC16, nur Register 0x007C, nur 13 Register, nur Modus 1 (an) oder 0 (aus)
  * Wirkleistungsziel nur zwischen -2000 W und +2000 W
  * jeder Schritt 5 bis 60 s, insgesamt höchstens 180 s; der Schritt "x" bedeutet STILLE (nichts wird gesendet)
  * bei Ausnahme, Fehler oder Strg+C: sofort "aus" senden und beenden
  * ohne --go wird nichts gesendet

Aufruf (Anzeige):  python3 rs485_hybrid_regeln.py --port /dev/ttyUSB1 --schritte=800:30,0:30,-800:30,x:30   (Watt:Sekunden, mit "=" schreiben)
Aufruf (senden):   ... --go
"""
import argparse, datetime, json, os, select, struct, sys, termios, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rs485_poller import crc16, oeffnen

TAKT = 2.5
MAX_GESAMT = 180
GRENZE = 2000


def rahmen_roh(adresse, p_watt, an=True):
    """Baut das 13-Register-Telegramm ohne Wertprüfung (für den Vergleich mit echten DataHub-Telegrammen im Test)."""
    p = (p_watt if an else 0) & 0xFFFFFFFF
    regs = [1 if an else 0, 1, p & 0xFFFF, p >> 16, 0, 0, 10, 0, 0, 0, 0, 0, 5]
    nutz = struct.pack(">BBHHB", adresse, 0x10, 0x007C, 13, 26) + b"".join(struct.pack(">H", r) for r in regs)
    return nutz + crc16(nutz).to_bytes(2, "little")


def telegramm(adresse, p_watt, an=True):
    if an and not (-GRENZE <= p_watt <= GRENZE):
        raise ValueError("Wirkleistungsziel %r nicht erlaubt (%d bis %d W)" % (p_watt, -GRENZE, GRENZE))
    return rahmen_roh(adresse, p_watt, an)


def senden(fd, adresse, rahmen, timeout=1.0):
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
    if puffer[1] != 0x10 or puffer[2:6] != struct.pack(">HH", 0x007C, 13):
        return False, "unerwartete Antwort %s" % puffer.hex()
    return True, None


def parse_schritte(text):
    out = []
    for teil in text.split(","):
        p, s = teil.split(":")
        p, s = (p if p == "x" else int(p)), int(s)
        if p != "x":
            telegramm(1, p)
        if not 5 <= s <= 60:
            raise ValueError("Dauer %d s nicht erlaubt (5 bis 60)" % s)
        out.append((p, s))
    if sum(s for _, s in out) > MAX_GESAMT:
        raise ValueError("Gesamtdauer über %d s" % MAX_GESAMT)
    return out


def main():
    ap = argparse.ArgumentParser(description="Hybrid-Fernsteuerung über RS485 (überwachter Kurzversuch)")
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=19200)
    ap.add_argument("--adresse", type=int, choices=(0, 1), default=1, help="1 = direkt (mit Antwort), 0 = Rundschreiben wie der DataHub")
    ap.add_argument("--schritte", required=True, help='z. B. --schritte=800:30,0:30,-800:30,x:30 (Watt:Sekunden, mit "=" schreiben)')
    ap.add_argument("--out", default="/mnt/emmdata/data/poll")
    ap.add_argument("--go", action="store_true")
    a = ap.parse_args()
    schritte = parse_schritte(a.schritte)
    print("Plan (Adresse %d):" % a.adresse, ", ".join(("STILLE für %d s" % s[1]) if s[0] == "x" else "%d W für %d s" % s for s in schritte), "| gesamt", sum(s for _, s in schritte), "s")
    for p in sorted({p for p, _ in schritte if p != "x"}):
        print("  Telegramm für %d W: %s" % (p, telegramm(a.adresse, p).hex()))
    print("  Telegramm aus:      ", telegramm(a.adresse, 0, an=False).hex())
    if not a.go:
        print("Ohne --go: nichts gesendet.")
        return 0
    fd = oeffnen(a.port, a.baud)
    os.makedirs(a.out, exist_ok=True)
    datei = os.path.join(a.out, "hybrid_fernsteuerung_%s.jsonl" % datetime.date.today().isoformat())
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
            print("%s Schritt: %d W für %d s" % (datetime.datetime.now().strftime("%H:%M:%S"), p, s), flush=True)
            while time.time() < ende:
                t0 = time.time()
                ok, err = senden(fd, a.adresse, telegramm(a.adresse, p))
                log.write(json.dumps({"t": datetime.datetime.now().isoformat(timespec="milliseconds"), "p": p, "ok": ok, "fehler": err}) + "\n")
                log.flush()
                if not ok and (err == "keine Antwort" or err.startswith("CRC")):
                    # genau eine Wiederholung desselben Telegramms (gleicher Zielwert, daher unkritisch), keine Wiederholung bei einer Ausnahme
                    time.sleep(0.3)
                    ok, err = senden(fd, a.adresse, telegramm(a.adresse, p))
                    log.write(json.dumps({"t": datetime.datetime.now().isoformat(timespec="milliseconds"), "p": p, "ok": ok, "fehler": err, "wiederholung": True}) + "\n")
                    log.flush()
                    print("Hinweis: Wiederholung nach fehlender Antwort -> %s" % ("ok" if ok else err), flush=True)
                if not ok:
                    print("FEHLER:", err, "-> Abbruch, sende aus")
                    rc = 3
                    raise StopIteration
                time.sleep(max(0, TAKT - (time.time() - t0)))
    except (StopIteration, KeyboardInterrupt):
        rc = rc or 4
    finally:
        for _ in range(3):
            try:
                senden(fd, a.adresse, telegramm(a.adresse, 0, an=False))
            except OSError:
                pass
            time.sleep(0.3)
        log.write(json.dumps({"t": datetime.datetime.now().isoformat(timespec="milliseconds"), "aus": True}) + "\n")
        log.close()
        print("%s aus gesendet, fertig (Ergebnis-Code %d)" % (datetime.datetime.now().strftime("%H:%M:%S"), rc))
    return rc


if __name__ == "__main__":
    sys.exit(main())
