#!/usr/bin/env python3
"""EINZELNER SCHREIBBEFEHL für Hybrid-Einstellungen der Betriebsart Self Use.

Register laut SolaX-Protokoll Hybrid G4 V3.29 (Lese- und Schreibtabelle sind GETRENNT):
  Schreiben (FC6)                             Lesen (Halteregister, nur zur Kontrolle)
  0x0061  SelfUse_Discharge_MinSoC  10..100   0x0093 oberes Byte
  0x0062  SelfUse_NightCharge_Enable 0/1      0x0093 unteres Byte
  0x0063  SelfUse_NightCharge_UpperSoC 10..100  0x0094
Die Leseadressen 0x0093 und 0x0094 sind NICHT beschreibbar (am 2026-12-16 getestet: FC6 auf 0x0093 Ausnahme 4, FC16 Ausnahme 3,
FC6 auf 0x0094 nur Echo ohne Wirkung). Geschrieben wird deshalb nur auf 0x0061 bis 0x0063.
Hinweis der Doku: Diese Register liegen teilweise im EEPROM, zu häufiges Schreiben kann ihn zerstören (darum das Schreiblimit).

Sicherheitsregeln (im Code festgelegt, nicht per Option änderbar):
  * nur Funktion 6, nur Adresse 1, nur die Register 0x0061, 0x0062, 0x0063, ein Register je Aufruf
  * Wertebereich: Min SOC 10 bis 100 %, Netzladen 0 oder 1, Laden bis 10 bis 100 %
  * ohne --go wird NICHTS gesendet (nur Lesen und Anzeige des Rahmens)
  * steht der Wert schon so, wird nichts gesendet, außer mit --auch-gleich (Gleichwert-Test: schreibt den gelesenen Wert zurück, ändert nichts)
  * Schreiblimit (Datei konfig/schreiblimit_hybrid.json, Modul schreiblimit.py): ohne Erlaubnis wird nichts gesendet, jeder Versuch wird VOR dem Senden gezählt
  * ein Befehl, danach Rücklesen über 0x0093/0x0094; bei Fehler, Ausnahme oder fehlender Bestätigung Abbruch ohne weiteren Versuch
  * Entsperren nur mit --mit-entsperren (und --go), genau einmal vor dem Befehl
Gedacht für den Aufruf über `einstellung.sh`, das den Abfrager kurz anhält (nur ein Master auf der Leitung).

Aufruf:  python3 rs485_einstellung.py --port /dev/ttyUSB1 --min-soc 26 [--go]
         python3 rs485_einstellung.py --port /dev/ttyUSB1 --netzladen 0 [--go]
         python3 rs485_einstellung.py --port /dev/ttyUSB1 --laden-bis 22 [--go]
         python3 rs485_einstellung.py --port /dev/ttyUSB1 --min-soc 25 --auch-gleich [--go]   (Gleichwert-Test)
"""
import argparse, os, select, struct, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rs485_poller import crc16, oeffnen, abfragen   # nur Lesen und Hilfsfunktionen

ADRESSE = 1
REG_MIN_SOC = 0x0061
REG_NETZLADEN = 0x0062
REG_LADEN_BIS = 0x0063
ERLAUBT = (REG_MIN_SOC, REG_NETZLADEN, REG_LADEN_BIS)
LESE_START = 0x0093          # 0x0093 (Min SOC oben, Netzladen unten) und 0x0094 (Laden bis), nur zur Kontrolle
MIN_SOC = (10, 100)
LADEN_BIS = (10, 100)


def wert_min_soc(prozent):
    if not (MIN_SOC[0] <= prozent <= MIN_SOC[1]):
        raise ValueError("Min SOC %r außerhalb %d bis %d" % (prozent, *MIN_SOC))
    return prozent


def wert_netzladen(w):
    if w not in (0, 1):
        raise ValueError("Netzladen muss 0 oder 1 sein")
    return w


def wert_laden_bis(prozent):
    if not (LADEN_BIS[0] <= prozent <= LADEN_BIS[1]):
        raise ValueError("Laden bis %r außerhalb %d bis %d" % (prozent, *LADEN_BIS))
    return prozent


def gelesen_zerlegen(regs):
    """Aus den gelesenen Registern 0x0093/0x0094: (Min SOC, Netzladen, Laden bis)."""
    return regs[0] >> 8, regs[0] & 0xFF, regs[1]


def schreib_rahmen(register, wert):
    if register not in ERLAUBT:
        raise ValueError("Register 0x%04X nicht erlaubt" % register)
    nutz = struct.pack(">BBHH", ADRESSE, 6, register, wert)
    return nutz + crc16(nutz).to_bytes(2, "little")


def senden(fd, register, wert, timeout=1.5):
    """Sendet genau einen FC6-Befehl. (True, None) bei Bestätigung (Echo), sonst (False, Text)."""
    req = schreib_rahmen(register, wert)
    import termios
    termios.tcflush(fd, termios.TCIFLUSH)
    os.write(fd, req)
    puffer = b""
    ende = time.time() + timeout
    while time.time() < ende:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            puffer += os.read(fd, 512)
            if puffer.startswith(req) and len(puffer) >= 2 * len(req):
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


def lesen(fd, start, n):
    err = "?"
    for _ in range(3):
        regs, err = abfragen(fd, ADRESSE, 3, start, n)
        if not err:
            return regs
        time.sleep(0.4)
    return None


def anzeige(regs):
    if not regs:
        return "nicht lesbar"
    soc, netz, bis = gelesen_zerlegen(regs)
    return "0x0093 = %d (Min SOC %d %%, Netzladen %d) | 0x0094 = %d (Laden bis %d %%)" % (regs[0], soc, netz, regs[1], bis)



def limit_standard():
    """Pfad des Schreiblimit-Moduls der installierten Instanz: `EMM_PFAD`, `/opt/emm`."""
    for p in (os.environ.get("EMM_PFAD"), "/opt/emm"):
        for rel in ("emm/kern/schreiblimit.py",):
            if p and os.path.exists(os.path.join(p, rel)):
                return os.path.join(p, rel)
    return "/opt/emm/emm/kern/schreiblimit.py"

def limit_pruefer(modul_pfad):
    import importlib.util
    pfad_abs = os.path.abspath(modul_pfad)
    wurzel = os.path.dirname(os.path.dirname(os.path.dirname(pfad_abs)))
    if os.path.basename(os.path.dirname(os.path.dirname(pfad_abs))) == "emm" and wurzel not in sys.path:
        sys.path.insert(0, wurzel)                            # das Modul importiert `emm.kern.profilsuche`; ohne Paketordner im Suchpfad scheitert das Laden (Dienst ohne PYTHONPATH)
    spec = importlib.util.spec_from_file_location("schreiblimit", modul_pfad)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def auswahl(a):
    """Genau ein Wunsch -> (Register, Wert, Index in gelesen_zerlegen, Name)."""
    gewuenscht = [(a.min_soc, REG_MIN_SOC, wert_min_soc, 0, "Min SOC"),
                  (a.netzladen, REG_NETZLADEN, wert_netzladen, 1, "Netzladen"),
                  (a.laden_bis, REG_LADEN_BIS, wert_laden_bis, 2, "Laden bis")]
    gesetzt = [g for g in gewuenscht if g[0] is not None]
    if len(gesetzt) != 1:
        raise ValueError("genau ein Register je Aufruf: --min-soc ODER --netzladen ODER --laden-bis")
    wert, register, pruefer, index, name = gesetzt[0]
    return register, pruefer(wert), index, name


def main():
    ap = argparse.ArgumentParser(description="Hybrid-Einstellung Self Use per RS485 setzen (ein Befehl auf 0x0061 bis 0x0063)")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--limit-modul", default=limit_standard())
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=19200)
    ap.add_argument("--min-soc", type=int)
    ap.add_argument("--netzladen", type=int, choices=(0, 1))
    ap.add_argument("--laden-bis", type=int)
    ap.add_argument("--auch-gleich", action="store_true",
                    help="auch senden, wenn der Wert schon so steht (Gleichwert-Test: ändert nichts, prüft nur ob das Register angenommen wird)")
    ap.add_argument("--mit-entsperren", action="store_true",
                    help="VOR dem Schreiben genau einmal entsperren (wie beim Uhr-Setzen, Telegramm und Zählung aus rs485_uhr.py). Nur mit --go wirksam.")
    ap.add_argument("--uhr-modul", default="/opt/emm-poller/rs485_uhr.py")
    ap.add_argument("--go", action="store_true", help="wirklich senden (ohne diese Option nur Anzeige)")
    a = ap.parse_args()
    try:
        register, wert, index, name = auswahl(a)
    except ValueError as ex:
        print("ABBRUCH:", ex)
        return 1
    fd = oeffnen(a.port, a.baud)
    vorher = lesen(fd, LESE_START, 2)
    print("Vorher:  ", anzeige(vorher))
    if vorher is None:
        print("ABBRUCH: Gerät antwortet vor dem Schreiben nicht, es wird nichts gesendet.")
        return 2
    aktuell = gelesen_zerlegen(vorher)[index]
    print("Befehl:   FC6, Adresse %d, Register 0x%04X (%s), Wert %d (steht jetzt auf %d), Rahmen %s" % (
        ADRESSE, register, name, wert, aktuell, schreib_rahmen(register, wert).hex()))
    gleich = aktuell == wert
    if gleich and not a.auch_gleich:
        print("Der Wert steht schon so: nichts zu tun, nichts gesendet (Gleichwert-Test mit --auch-gleich).")
        return 0
    if gleich:
        print("Art:      Gleichwert-Test (schreibt den gelesenen Wert zurück, nichts ändert sich)")
    if not a.go:
        print("Ohne --go: nichts gesendet.")
        return 0
    try:
        stand = limit_pruefer(a.limit_modul).erlaube(a.daten, "hybrid", register, wert, quelle="rs485_einstellung.py")
    except Exception as ex:
        print("ABBRUCH durch Schreiblimit (%s): %s" % (type(ex).__name__, ex))
        return 5
    print("Schreiblimit erlaubt:", stand)
    if a.mit_entsperren:
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("rs485_uhr", a.uhr_modul)
            uhr = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(uhr)
            g = uhr.GERAETE["hybrid"]
            lim = limit_pruefer(a.limit_modul).erlaube(a.daten, "hybrid", g["limit_entsperr"], g["entsperr_wert"], quelle="rs485_einstellung.py (Entsperren)")
        except Exception as ex:
            print("ABBRUCH vor dem Entsperren (%s): %s" % (type(ex).__name__, ex))
            return 5
        print("Entsperr-Zählung erlaubt:", lim)
        st, info = uhr.schreiben(fd, uhr.entsperr_rahmen("hybrid"), 6)
        print("Entsperren:", st, info or "")
        if st != "ok":
            print("ABBRUCH: Entsperren nicht bestätigt, es wird nichts weiter gesendet.")
            return 6
        time.sleep(0.3)
    ok, err = senden(fd, register, wert)
    if not ok:
        print("FEHLER beim Schreiben:", err, "| kein weiterer Versuch.")
        time.sleep(0.5)
        print("Nachher: ", anzeige(lesen(fd, LESE_START, 2)))
        return 3
    print("Bestätigung (Echo) erhalten.")
    nachher = None
    for i in range(4):
        time.sleep(1.0)
        nachher = lesen(fd, LESE_START, 2)
        print("Nachher %d:" % (i + 1), anzeige(nachher))
        if nachher and gelesen_zerlegen(nachher)[index] == wert:
            break
    if not nachher or gelesen_zerlegen(nachher)[index] != wert:
        print("WARNUNG: gelesener Wert entspricht nicht dem Befehl.")
        return 4
    print("OK: Wert übernommen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
