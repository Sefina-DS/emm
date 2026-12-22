#!/usr/bin/env python3
"""EINZELNER SCHREIBBEFEHL: maximalen Ladestrom des Hybrid (Register 0x0024) auf 0 A oder zurück auf 30,0 A setzen.

Sicherheitsregeln (im Code festgelegt, nicht per Option änderbar):
  * nur Funktion 6 (ein Register), nur Adresse 1, nur Register 0x0024, nur die Werte 0 oder 300 (0,1 A, also 0 A und 30,0 A)
  * ohne --go wird NICHTS gesendet (nur Lesen und Anzeige des Rahmens, der gesendet würde)
  * ein Befehl, danach Rücklesen von 0x0090 (gelesener maximaler Ladestrom) und der Batterieleistung
  * bei Fehler, Ausnahme oder fehlender Bestätigung: Abbruch, KEIN automatischer weiterer Schreibversuch
Gedacht für den Aufruf über `schreiben_ladestrom.sh`, das den Abfrager kurz anhält (nur ein Master auf der Leitung)
und danach wieder startet.

Aufruf:  python3 rs485_schreiben.py --port /dev/ttyUSB1 --baud 19200 --wert 0            (nur Anzeige)
         python3 rs485_schreiben.py --port /dev/ttyUSB1 --baud 19200 --wert 0 --go       (sendet)
"""
import argparse, os, select, struct, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rs485_poller import crc16, oeffnen, abfragen   # nur Lesen und Hilfsfunktionen

ADRESSE = 1
REGISTER = 0x0024          # Battery charge max. current, schreiben (FC6), laut Protokolldokument V001.02
ERLAUBTE_WERTE = (0, 300)  # 0,1 A: 0 = Laden gesperrt, 300 = 30,0 A (Ausgangswert)
LESE_REGISTER = 0x0090     # gelesener maximaler Ladestrom (beobachtet)


def schreib_rahmen(wert):
    nutz = struct.pack(">BBHH", ADRESSE, 6, REGISTER, wert)
    return nutz + crc16(nutz).to_bytes(2, "little")


def senden(fd, wert, timeout=1.5):
    """Sendet genau einen FC6-Befehl. Gibt (True, None) bei Bestätigung (Echo) zurück, sonst (False, Text)."""
    if wert not in ERLAUBTE_WERTE:
        raise ValueError("Wert %r nicht erlaubt" % wert)
    req = schreib_rahmen(wert)
    termios_flush(fd)
    os.write(fd, req)
    puffer = b""
    ende = time.time() + timeout
    while time.time() < ende:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            puffer += os.read(fd, 512)
            if puffer.startswith(req) and len(puffer) >= 2 * len(req):   # Echo der eigenen Anfrage überspringen
                puffer = puffer[len(req):]
            if len(puffer) >= 5 and puffer[1] & 0x80:
                break
            if len(puffer) >= 8:
                break
    if len(puffer) < 5:
        return False, "keine Antwort"
    if crc16(puffer[:-2]) != int.from_bytes(puffer[-2:], "little"):
        return False, "CRC-Fehler in der Antwort (%d Bytes)" % len(puffer)
    if puffer[1] & 0x80:
        return False, "Ausnahme %d (Gerät lehnt ab)" % puffer[2]
    if puffer != req:
        return False, "Antwort weicht vom Befehl ab: %s" % puffer.hex()
    return True, None


def termios_flush(fd):
    import termios
    termios.tcflush(fd, termios.TCIFLUSH)


def lesen(fd, fc, start, n):
    for _ in range(3):
        regs, err = abfragen(fd, ADRESSE, fc, start, n)
        if not err:
            return regs, None
        time.sleep(0.4)
    return None, err


def zustand(fd):
    ich, e1 = lesen(fd, 3, LESE_REGISTER, 2)
    bat, e2 = lesen(fd, 4, 0x0014, 3)
    s = "Ladestrom (0x0090) = %s, Entladestrom (0x0091) = %s | " % (
        ("%.1f A" % (ich[0] / 10)) if ich else e1, ("%.1f A" % (ich[1] / 10)) if ich else "?")
    if bat:
        w = bat[2] - 65536 if bat[2] >= 32768 else bat[2]
        s += "Batterie %.1f V, %.1f A, %d W" % (bat[0] / 10, (bat[1] - 65536 if bat[1] >= 32768 else bat[1]) / 10, w)
    else:
        s += "Batterie: %s" % e2
    return ich, s



def limit_standard():
    """Pfad des Schreiblimit-Moduls der installierten Instanz: `EMM_PFAD`, `/opt/emm`."""
    for p in (os.environ.get("EMM_PFAD"), "/opt/emm"):
        for rel in ("emm/kern/schreiblimit.py",):
            if p and os.path.exists(os.path.join(p, rel)):
                return os.path.join(p, rel)
    return "/opt/emm/emm/kern/schreiblimit.py"

def limit_pruefer(modul_pfad):
    """Lädt das Schreiblimit-Modul des Reglers (braucht den Paketordner von `emm`, siehe unten). Gibt das Modul zurück oder wirft eine Ausnahme."""
    import importlib.util
    pfad_abs = os.path.abspath(modul_pfad)
    wurzel = os.path.dirname(os.path.dirname(os.path.dirname(pfad_abs)))
    if os.path.basename(os.path.dirname(os.path.dirname(pfad_abs))) == "emm" and wurzel not in sys.path:
        sys.path.insert(0, wurzel)                            # das Modul importiert `emm.kern.profilsuche`; ohne Paketordner im Suchpfad scheitert das Laden (Dienst ohne PYTHONPATH)
    spec = importlib.util.spec_from_file_location("schreiblimit", modul_pfad)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    ap = argparse.ArgumentParser(description="Maximalen Ladestrom des Hybrid per RS485 setzen (ein Befehl)")
    ap.add_argument("--daten", default="/mnt/emmdata/data", help="Datenordner mit konfig/schreiblimit_hybrid.json")
    ap.add_argument("--limit-modul", default=limit_standard())
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=19200)
    ap.add_argument("--wert", type=int, required=True, choices=ERLAUBTE_WERTE, help="0 = Laden sperren, 300 = 30,0 A")
    ap.add_argument("--go", action="store_true", help="wirklich senden (ohne diese Option nur Anzeige)")
    a = ap.parse_args()
    fd = oeffnen(a.port, a.baud)
    vorher, text = zustand(fd)
    print("Vorher:  ", text)
    rahmen = schreib_rahmen(a.wert)
    print("Befehl:   FC6, Adresse %d, Register 0x%04X, Wert %d (%.1f A), Rahmen %s" % (ADRESSE, REGISTER, a.wert, a.wert / 10, rahmen.hex()))
    if not a.go:
        print("Ohne --go: nichts gesendet.")
        return 0
    if vorher is None:
        print("ABBRUCH: Gerät antwortet vor dem Schreiben nicht, es wird nichts gesendet.")
        return 2
    try:                                                  # Schreiblimit: ohne Prüfung wird nichts gesendet; die Zählung geschieht VOR dem Senden
        stand = limit_pruefer(a.limit_modul).erlaube(a.daten, "hybrid", REGISTER, a.wert, quelle="rs485_schreiben.py")
    except Exception as ex:
        print("ABBRUCH durch Schreiblimit (%s): %s" % (type(ex).__name__, ex))
        return 5
    print("Schreiblimit erlaubt:", stand)
    ok, err = senden(fd, a.wert)
    if not ok:
        print("FEHLER beim Schreiben:", err, "| kein weiterer Versuch.")
        time.sleep(0.5)
        print("Nachher: ", zustand(fd)[1])
        return 3
    print("Bestätigung (Echo) erhalten.")
    for i in range(4):
        time.sleep(1.0)
        nachher, text = zustand(fd)
        print("Nachher %d:" % (i + 1), text)
        if nachher and nachher[0] == a.wert:
            break
    if not nachher or nachher[0] != a.wert:
        print("WARNUNG: gelesener Wert entspricht nicht dem Befehl.")
        return 4
    print("OK: Wert übernommen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
