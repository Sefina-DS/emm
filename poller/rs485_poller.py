#!/usr/bin/env python3
"""Nur lesender Modbus-RTU-Abfrager (Master) für einen Wechselrichter, zum Loggen ohne DataHub.

SENDET AUSSCHLIESSLICH Lesebefehle (FC3 und FC4). Alle anderen Funktionscodes werden im Code abgelehnt
(Schreiben nur mit ausdrücklichem Go und mit einem anderen Programm). Der Abfrager darf nur laufen, wenn
KEIN anderer Master auf der Leitung abfragt (DataHub-Port deaktiviert) und der Mitschnitt-Dienst dieses Ports
gestoppt ist (sonst teilen sich zwei Leser die Bytes).

Beispiele:
  python3 rs485_poller.py --port /dev/ttyUSB1 --baud 19200 --set hybrid --probe
  python3 rs485_poller.py --port /dev/ttyUSB1 --baud 19200 --set hybrid --interval 10 --out /mnt/emmdata/data/poll
"""
import argparse, datetime, fcntl, json, os, select, struct, sys, termios, time

# Abfragesätze (FC, Startadresse, Anzahl). "datahub" = die Lesezugriffe, die der DataHub zyklisch am Hybrid/PRO sendet
# (Mitschnitt 2026-11-29). "eigene" = die bestätigten Messblöcke aus dem Dongle-Log.
SAETZE = {
    "eigene_hybrid": [(4, 0x0000, 12), (4, 0x0014, 9), (4, 0x0040, 8), (4, 0x0048, 4), (4, 0x0052, 2),
                      (4, 0x0082, 6), (4, 0x0094, 2), (4, 0x0098, 4), (4, 0x001D, 6), (4, 0x006A, 12),
                      (4, 0x00B8, 2), (4, 0x00C9, 8)],
    "datahub": [(3, 0x007D, 8), (4, 0xF000, 21), (4, 0xF01E, 1), (4, 0xF01F, 120), (4, 0xF097, 120), (4, 0xF10F, 60),
                (3, 0x008B, 1), (3, 0x00DA, 1), (3, 0x0025, 1), (3, 0x0026, 2),
                (4, 0x00CA, 1), (4, 0x00CB, 1), (4, 0x00CC, 1), (4, 0x00CE, 1), (4, 0x00CF, 1), (4, 0x00D0, 1),
                (4, 0x0046, 2), (4, 0x00C0, 1), (4, 0x00C4, 1), (4, 0x00C8, 1), (4, 0x0048, 64)],
}
SAETZE["hybrid"] = SAETZE["eigene_hybrid"] + SAETZE["datahub"]
# Uhr des Hybrid (FC3 0x0085 bis 0x008A: Sekunde, Minute, Stunde, Tag, Monat, Jahr zweistellig; Handbuch Modbus V3.28), nur Lesen (ab 2026-12-06).
SAETZE["hybrid"] += [(3, 0x0085, 6)]
# Kennung und Nennleistung (ab 2026-12-06, nur Lesen): Seriennummer, Hersteller, Modul (21 Register ab 0x0000) und "Inverter Power Type" 0x00BA (Watt, Handbuch V3.29).
SAETZE["hybrid"] += [(3, 0x0000, 21), (3, 0x00BA, 1)]
# PRO (Port 3, 19200 Baud) und MIC (9600 Baud): genau die Lesezugriffe, die der DataHub zyklisch sendet (Mitschnitt 2026-12-05 05 Uhr, Adresse 1).
# Der DataHub beschreibt beide Geräte nur noch mit der Uhrzeit; hier wird NICHTS geschrieben.
SAETZE["pro"] = [(3, 0x007D, 8), (3, 0x008B, 1), (3, 0x00DA, 1), (4, 0x0026, 2), (4, 0x0046, 2), (4, 0x0048, 64), (4, 0x00C0, 1), (4, 0x00C4, 1),
                 (4, 0x00C8, 1), (4, 0x00CA, 1), (4, 0x00CB, 1), (4, 0x00CC, 1), (4, 0x00CE, 1), (4, 0x00CF, 1), (4, 0x00D0, 1), (4, 0x013A, 2),
                 (4, 0xF000, 21), (4, 0xF01E, 1), (4, 0xF01F, 120), (4, 0xF097, 120), (4, 0xF10F, 60)]
# Zusätzlich (ab 2026-12-05, CT-Klemmen am PRO aktiviert): die Netzmess-Register, wie sie beim Hybrid liegen (Vergleich mit Zähler und Hybrid-CT). Nur Lesen.
SAETZE["pro"] += [(4, 0x0082, 6), (4, 0x0094, 2), (4, 0x0098, 4), (4, 0x00B8, 2), (4, 0x00C9, 8)]
# Kennung und Nennleistung wie beim Hybrid (ab 2026-12-06, nur Lesen).
SAETZE["pro"] += [(3, 0x0000, 21), (3, 0x00BA, 1)]
# Einstellungen (ab 2026-12-17, nur Lesen, Block-Intervall 60 s, siehe EINSTELLUNGS_BLOECKE): Manual-Modus bis Backup (0x008C bis 0x0096), EPS/Min ESC SOC (0x00A0 bis 0x00B8),
# Self-Use-Backup (0x011E/0x011F), TOU (0x016E bis 0x0173). Der Arbeitsmodus 0x008B steht schon in den Blöcken oben (jede Runde).
EINSTELLUNGS_BLOECKE = [(3, 0x008C, 11), (3, 0x00A0, 25), (3, 0x011E, 2), (3, 0x016E, 6)]
EINSTELLUNGS_INTERVALL_S = 60.0
SAETZE["hybrid"] += EINSTELLUNGS_BLOECKE
SAETZE["pro"] += EINSTELLUNGS_BLOECKE
SAETZE["mic"] = [(3, 0x0347, 1), (3, 0x034F, 1), (3, 0x0352, 2), (3, 0x0366, 1), (4, 0xF000, 21), (4, 0xF01E, 1), (4, 0xF01F, 100)]
# Zusätzlich (ab 2026-12-06): Messblock des MIC ab 0x0400 (PV-Spannung, Netzspannung L1 bis L3 bei 0x0404 bis 0x0406, Frequenz, Phasenstrom, Leistung; REGISTER_VERIFIZIERT.md). Nur Lesen.
SAETZE["mic"] += [(4, 0x0400, 24)]
# Kennung (Seriennummer ab 0x0300, 21 Register) und Maschinentyp 0x034E (niederwertiges Byte: Typ, MIC-Protokoll V4.0; 3 = 5 kW), ab 2026-12-06, nur Lesen.
SAETZE["mic"] += [(3, 0x0300, 21), (3, 0x034E, 1)]
# Netzzähler (CHINT DTSU666, Adresse 1, 9600 Baud, keine Parität): genau die zwei Blöcke, die der DataHub alle 0,75 s abfragt (Mitschnitt 2026-12-05).
# 0x2000 (70 Register = 35 Gleitkommawerte: Spannungen, Ströme, Leistungen je Phase, Frequenz u. a.), 0x101E (12 Register, Zählerstände).
SAETZE["zaehler"] = [(4, 0x2000, 70), (4, 0x101E, 12)]
ERLAUBTE_FC = (3, 4)


def saetze_aus_profil(pfad):
    """Blöcke (FC, Startadresse, Anzahl) aus einem Geräteprofil (TOML, Entwurf `GERAETE_SCHICHT.md`). Nur lesende Funktionscodes (FC3, FC4) sind zulässig;
    ein Profil mit anderen Funktionscodes oder ohne Blöcke wird abgelehnt (der Abfrager startet dann nicht)."""
    import tomllib
    with open(pfad, "rb") as f:
        p = tomllib.load(f)
    erlaubt = set((p.get("profil") or {}).get("nur_fc", []))
    if not erlaubt or not erlaubt <= set(ERLAUBTE_FC):
        raise ValueError("Profil %s: nur_fc muss eine nichtleere Teilmenge von %s sein" % (pfad, list(ERLAUBTE_FC)))
    if "schreiben" in p:
        raise ValueError("Profil %s: Abschnitt [schreiben] gehört nicht in einen lesenden Abfrager" % pfad)
    bloecke = []
    for b in p.get("block", []):
        if b["fc"] not in erlaubt:
            raise ValueError("Profil %s: Block %s nutzt FC%s, erlaubt sind %s" % (pfad, b.get("name"), b["fc"], sorted(erlaubt)))
        bloecke.append((int(b["fc"]), int(b["start"]), int(b["anzahl"])))
    if not bloecke:
        raise ValueError("Profil %s enthält keine Blöcke" % pfad)
    return bloecke


def intervalle_aus_profil(pfad):
    """Block-Intervalle aus einem Profil: {(fc, start, anzahl): Sekunden} für Blöcke mit `alle_s` (selten ändernde Einstellungen müssen nicht in jeder Runde gelesen werden)."""
    import tomllib
    with open(pfad, "rb") as f:
        p = tomllib.load(f)
    return {(int(b["fc"]), int(b["start"]), int(b["anzahl"])): float(b["alle_s"]) for b in p.get("block", []) if b.get("alle_s")}


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def anfrage(adresse, fc, start, anzahl):
    if fc not in ERLAUBTE_FC:
        raise ValueError("Nur FC3 und FC4 erlaubt, nicht FC%s" % fc)
    nutz = struct.pack(">BBHH", adresse, fc, start, anzahl)
    return nutz + crc16(nutz).to_bytes(2, "little")


def oeffnen(pfad, baud):
    fd = os.open(pfad, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    cflag = termios.CS8 | termios.CREAD | termios.CLOCAL
    speed = getattr(termios, "B%d" % baud)
    cc = termios.tcgetattr(fd)[6]
    cc[termios.VMIN], cc[termios.VTIME] = 0, 0
    termios.tcsetattr(fd, termios.TCSANOW, [termios.IGNBRK, 0, cflag, 0, speed, speed, cc])
    try:
        fcntl.ioctl(fd, termios.TIOCMBIC, struct.pack("I", termios.TIOCM_RTS | termios.TIOCM_DTR))
    except OSError:
        pass
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


def abfragen(fd, adresse, fc, start, anzahl, timeout=1.0):
    """Gibt (Register-Liste, None) oder (None, Fehlertext) zurück."""
    req = anfrage(adresse, fc, start, anzahl)
    termios.tcflush(fd, termios.TCIFLUSH)
    os.write(fd, req)
    erwartet = 5 + 2 * anzahl
    puffer = b""
    ende = time.time() + timeout
    while time.time() < ende:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            puffer += os.read(fd, 512)
            # das Echo der eigenen Anfrage (bei manchen Adaptern) überspringen
            if puffer.startswith(req) and len(puffer) >= len(req):
                puffer = puffer[len(req):]
            if len(puffer) >= 5 and puffer[1] & 0x80:
                break
            if len(puffer) >= erwartet:
                break
    if len(puffer) < 5:
        return None, "keine Antwort"
    if crc16(puffer[:-2]) != int.from_bytes(puffer[-2:], "little"):
        return None, "CRC-Fehler (%d Bytes)" % len(puffer)
    if puffer[0] != adresse:
        return None, "falsche Adresse %d" % puffer[0]
    if puffer[1] & 0x80:
        return None, "Ausnahme %d" % puffer[2]
    if puffer[1] != fc or puffer[2] != 2 * anzahl or len(puffer) != erwartet:
        return None, "unerwartete Antwort (%d Bytes)" % len(puffer)
    return list(struct.unpack(">%dH" % anzahl, puffer[3:3 + 2 * anzahl])), None


def main():
    ap = argparse.ArgumentParser(description="Nur lesender RS485-Abfrager (FC3/FC4)")
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=19200)
    ap.add_argument("--adresse", type=int, default=1)
    ap.add_argument("--set", choices=sorted(SAETZE), default="hybrid", help="Gerätename für Zeilen und Dateien; ohne --profil auch der Abfragesatz")
    ap.add_argument("--profil", default=None, help="Geräteprofil (TOML): die Blöcke kommen aus dem Profil statt aus dem eingebauten Satz")
    ap.add_argument("--interval", type=float, default=10.0, help="Sekunden zwischen den Durchläufen")
    ap.add_argument("--gap", type=float, default=0.25, help="Pause in Sekunden zwischen zwei Anfragen")
    ap.add_argument("--out", default="/mnt/emmdata/data/poll")
    ap.add_argument("--probe", action="store_true", help="Ein Durchlauf, Ausgabe auf dem Bildschirm, ohne Datei")
    a = ap.parse_args()
    if a.gap < 0.1:
        sys.exit("gap muss mindestens 0,1 s sein")
    fd = oeffnen(a.port, a.baud)
    bloecke = saetze_aus_profil(a.profil) if a.profil else SAETZE[a.set]
    intervalle = intervalle_aus_profil(a.profil) if a.profil else {}
    if not a.profil:
        intervalle = {b: EINSTELLUNGS_INTERVALL_S for b in EINSTELLUNGS_BLOECKE if b in bloecke}
    zuletzt = {}                                  # Block -> Zeit der letzten Abfrage (nur für Blöcke mit Intervall)
    print("Abfrager %s: %d Blöcke aus %s" % (a.set, len(bloecke), a.profil or "dem eingebauten Satz"), flush=True)
    if not a.probe:
        os.makedirs(a.out, exist_ok=True)
    try:
        while True:
            start = time.time()
            zeilen, fehler = [], 0
            for fc, adr, n in bloecke:
                iv = intervalle.get((fc, adr, n))
                if iv and not a.probe and time.time() - zuletzt.get((fc, adr, n), 0.0) < iv:
                    continue                      # noch nicht wieder fällig
                zuletzt[(fc, adr, n)] = time.time()
                regs, err = abfragen(fd, a.adresse, fc, adr, n)
                if err and "keine Antwort" not in err:
                    time.sleep(0.3)
                    regs, err = abfragen(fd, a.adresse, fc, adr, n)   # genau eine Wiederholung
                jetzt = time.time()      # "ts" mit Sekundenbruchteilen für Auswertungen, die genauer als eine Sekunde sein müssen (z. B. Phasen-Erkennung am Zähler)
                z = {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": a.set, "fc": fc, "addr": adr, "n": n}
                if err:
                    z["fehler"] = err
                    fehler += 1
                else:
                    z["regs"] = regs
                zeilen.append(z)
                if not a.probe:          # sofort schreiben: die Anzeige sieht so das echte Alter der Antwort, nicht erst das Rundenende
                    datei = os.path.join(a.out, "%s_%s.jsonl" % (a.set, datetime.date.today().isoformat()))
                    with open(datei, "a") as f:
                        f.write(json.dumps(z) + "\n")
                time.sleep(a.gap)
            if a.probe:
                ok = len(zeilen) - fehler
                print("Probe: %d von %d Blöcken ok, %d Fehler, Dauer %.1f s" % (ok, len(zeilen), fehler, time.time() - start))
                for z in zeilen:
                    print(" FC%d 0x%04X (%d): %s" % (z["fc"], z["addr"], z["n"], z.get("fehler") or str(z["regs"][:6]) + ("…" if z["n"] > 6 else "")))
                return
            rest = a.interval - (time.time() - start)
            if rest > 0:
                time.sleep(rest)
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
