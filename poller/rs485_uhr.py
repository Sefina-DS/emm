#!/usr/bin/env python3
"""UHR VON PRO ODER MIC SETZEN (Versuch: was ändert sich, wenn die Uhr des Wechselrichters verstellt wird?).

Sicherheitsregeln (im Code festgelegt):
  * nur PRO oder MIC, nur Adresse 1, nur das Uhr-Register (PRO 0x0000, MIC 0x1015, FC16, 6 Register) und das davor beobachtete Entsperren
    (FC6, Wert 0x1AD4, PRO auf 0x0000, MIC auf 0x0600); Telegramme sind den DataHub-Mitschnitten vom 29.11. bis 5.12.2026 nachgebaut
  * ohne --go wird NICHTS gesendet (nur Lesen und Anzeige der Telegramme)
  * jeder Schreibvorgang wird vorher bei `schreiblimit.py` angemeldet (Zählung, Mindestabstand, Tageslimit); ohne Erlaubnis wird nichts gesendet
  * Versatz höchstens +/- 180 Minuten gegenüber der Ortszeit des Pi
  * zuerst OHNE Entsperren versuchen; nur wenn das Gerät mit einer Ausnahme ablehnt, genau einmal entsperren und genau einmal wiederholen
  * vor und nach dem Setzen wird der komplette Lesesatz des Geräts gelesen (zweimal vorher, damit sich Rauschen erkennen lässt) und verglichen;
    die Rohdaten stehen in `<daten>/bericht/uhrtest_<Gerät>_<Zeit>.json`
Der Abfrager des Geräts muss gestoppt sein (nur ein Master je Leitung); das erledigt `uhr_setzen.sh`.

Aufruf:  python3 rs485_uhr.py --geraet pro --port /dev/ttyUSB3 --baud 19200 --versatz-min 60            (nur Anzeige)
         python3 rs485_uhr.py --geraet pro --port /dev/ttyUSB3 --baud 19200 --versatz-min 60 --go       (sendet)
         python3 rs485_uhr.py --geraet pro --port /dev/ttyUSB3 --baud 19200 --versatz-min 0 --go        (zurück auf die richtige Zeit)
"""
import argparse, datetime, json, os, select, struct, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rs485_poller import crc16, oeffnen, abfragen, SAETZE   # nur Lesen und Hilfsfunktionen

ADRESSE = 1
ENTSPERR_WERT = 0x1AD4
MAX_VERSATZ_MIN = 180
GERAETE_FEST = {
    # Uhr-Register, Register zum Entsperren, Schlüssel für Schreiblimit (Uhr, Entsperren), Lesesatz
    "pro": {"uhr": 0x0000, "entsperr": 0x0000, "limit_uhr": 0x0000, "limit_entsperr": 0x10000},
    "mic": {"uhr": 0x1015, "entsperr": 0x0600, "limit_uhr": 0x1015, "limit_entsperr": 0x10600},
    # Hybrid (ab 2026-12-06): derselbe Ablauf wie beim DataHub-Mitschnitt vom 29.11. (FC6 0x0000 = 0x1AD4, dann FC16 0x0000 mit 6 Registern, Ortszeit).
    # Die Uhr des Hybrid ist lesbar: FC3 0x0085 bis 0x008A (Sekunde, Minute, Stunde, Tag, Monat, Jahr).
    "hybrid": {"uhr": 0x0000, "entsperr": 0x0000, "limit_uhr": 0x0000, "limit_entsperr": 0x10000, "lesen": 0x0085},
}


# --- Geräteprofil (Geräte-Schicht, Schritt 4): Uhr- und Entsperr-Register stehen in `<profil>.schreiben.toml` ---------------------------------------------
# Abschnitte `[schreiben.uhr]` und `[schreiben.entsperren]`. Fehlt die Datei oder ist sie unvollständig, gilt `GERAETE_FEST` oben (ein Hinweis auf die Fehlerausgabe).
# Die Ergebnisse sind in beiden Wegen dieselben (Test `test_uhr_profil.py`: Bytes der Telegramme und Schlüssel).
PROFIL_DATEI = {"hybrid": "solax-x3-hybrid-g4.schreiben.toml", "pro": "solax-x3-hyb-g4-pro.schreiben.toml", "mic": "solax-x3-mic-g2.schreiben.toml"}
PROFIL_SUCHE = [os.environ.get("EMM_PROFILE", ""), "/opt/emm-poller/profile",
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "geraeteschicht", "profile")]
UHR_FELDER = ("sekunde", "minute", "stunde", "tag", "monat", "jahr_2")


def _geraet_aus_profil(g):
    """Die Angaben für ein Gerät aus dem Profil oder None. Streng geprüft: nur FC16 (Uhr) und FC6 (Entsperren), genau die sechs Uhrfelder."""
    for ordner in PROFIL_SUCHE:
        pfad = os.path.join(ordner, PROFIL_DATEI[g]) if ordner else None
        if not (pfad and os.path.exists(pfad)):
            continue
        try:
            import tomllib
            with open(pfad, "rb") as f:
                t = tomllib.load(f)["schreiben"]
            u, e = t["uhr"], t["entsperren"]
            if t["geraet"] != g or u["fc"] != 16 or e["fc"] != 6 or sorted(u["felder"]) != sorted(UHR_FELDER) or len(u["felder"]) != 6:
                raise ValueError("Angaben passen nicht")
            for k in (u["start"], e["register"], e["wert"]):
                if not isinstance(k, int) or isinstance(k, bool) or not 0 <= k <= 0xFFFF:
                    raise ValueError("Zahl außerhalb 0 bis 65535")
            r = {"uhr": u["start"], "entsperr": e["register"], "limit_uhr": int(u["limit_schluessel"], 0), "limit_entsperr": int(e["limit_schluessel"], 0),
                 "felder": list(u["felder"]), "entsperr_wert": e["wert"]}
            if "lesen_start" in u:
                r["lesen"] = u["lesen_start"]
            return r
        except Exception as ex:
            print("Schreibprofil %s unbrauchbar (%s), feste Angaben" % (pfad, ex), file=sys.stderr)
            return None
    return None


def _geraete():
    erg = {}
    for g, fest in GERAETE_FEST.items():
        p = _geraet_aus_profil(g)
        erg[g] = p if p is not None else dict(fest, felder=list(UHR_FELDER), entsperr_wert=ENTSPERR_WERT)
    return erg


GERAETE = _geraete()


def rahmen(nutz):
    return nutz + crc16(nutz).to_bytes(2, "little")


def uhr_rahmen(geraet, zeit):
    """FC16 mit 6 Registern: Sekunde, Minute, Stunde, Tag, Monat, Jahr (zweistellig), jeweils als 16-Bit-Wert."""
    alle = {"sekunde": zeit.second, "minute": zeit.minute, "stunde": zeit.hour, "tag": zeit.day, "monat": zeit.month, "jahr_2": zeit.year % 100}
    werte = [alle[n] for n in GERAETE[geraet]["felder"]]
    return rahmen(struct.pack(">BBHHB", ADRESSE, 16, GERAETE[geraet]["uhr"], 6, 12) + b"".join(struct.pack(">H", w) for w in werte))


def entsperr_rahmen(geraet):
    return rahmen(struct.pack(">BBHH", ADRESSE, 6, GERAETE[geraet]["entsperr"], GERAETE[geraet]["entsperr_wert"]))


def antwort_holen(fd, req, erwartet, timeout=1.5):
    """Sendet genau einen Rahmen und liest die Antwort. Gibt (Bytes, None) oder (None, Fehlertext) zurück. Das Echo der eigenen Anfrage wird übersprungen."""
    import termios
    termios.tcflush(fd, termios.TCIFLUSH)
    os.write(fd, req)
    puffer, ende = b"", time.time() + timeout
    while time.time() < ende:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            puffer += os.read(fd, 512)
            # Echo der eigenen Anfrage überspringen. Bei FC6 ist die Antwort selbst gleich der Anfrage, dort zählt erst der zweite Rahmen als Antwort.
            if puffer.startswith(req) and len(puffer) >= (2 * len(req) if req[1] == 6 else len(req)):
                puffer = puffer[len(req):]
            if len(puffer) >= 5 and puffer[1] & 0x80:
                break
            if len(puffer) >= erwartet:
                break
    if len(puffer) < 5:
        return None, "keine Antwort"
    if crc16(puffer[:-2]) != int.from_bytes(puffer[-2:], "little"):
        return None, "CRC-Fehler in der Antwort (%d Bytes)" % len(puffer)
    return puffer, None


def schreiben(fd, req, fc):
    """Gibt ('ok', None), ('ausnahme', Code) oder ('fehler', Text) zurück. Bestätigt wird nur eine passende Antwort."""
    erwartet = 8
    antwort, err = antwort_holen(fd, req, erwartet)
    if antwort is None:
        return "fehler", err
    if antwort[1] & 0x80:
        return "ausnahme", antwort[2]
    soll = req if fc == 6 else rahmen(req[:6])          # FC6 wird als Echo bestätigt, FC16 mit Adresse, FC, Start und Anzahl
    if antwort != soll:
        return "fehler", "Antwort weicht vom Befehl ab: %s" % antwort.hex()
    return "ok", None


def schnappschuss(fd, satz, pause=0.25):
    """Liest den ganzen Lesesatz und gibt {'fc:adresse': [Werte] oder None} zurück."""
    out = {}
    for fc, adr, n in SAETZE[satz]:
        regs, err = abfragen(fd, ADRESSE, fc, adr, n)
        if err and "keine Antwort" not in err:
            time.sleep(0.3)
            regs, err = abfragen(fd, ADRESSE, fc, adr, n)
        out["%d:%d" % (fc, adr)] = regs
        time.sleep(pause)
    return out


def unterschiede(a, b):
    """Liste (Schlüssel, Index, alt, neu) aller geänderten Register."""
    out = []
    for k in a:
        x, y = a.get(k), b.get(k)
        if x is None or y is None:
            continue
        for i, (p, q) in enumerate(zip(x, y)):
            if p != q:
                out.append((k, i, p, q))
    return out



def limit_standard():
    """Pfad des Schreiblimit-Moduls der installierten Instanz: `EMM_PFAD`, `/opt/emm`."""
    for p in (os.environ.get("EMM_PFAD"), "/opt/emm"):
        for rel in ("emm/kern/schreiblimit.py",):
            if p and os.path.exists(os.path.join(p, rel)):
                return os.path.join(p, rel)
    return "/opt/emm/emm/kern/schreiblimit.py"

def limit_modul(pfad):
    import importlib.util
    pfad_abs = os.path.abspath(pfad)
    wurzel = os.path.dirname(os.path.dirname(os.path.dirname(pfad_abs)))
    if os.path.basename(os.path.dirname(os.path.dirname(pfad_abs))) == "emm" and wurzel not in sys.path:
        sys.path.insert(0, wurzel)                            # das Modul importiert `emm.kern.profilsuche`; ohne Paketordner im Suchpfad scheitert das Laden (Dienst ohne PYTHONPATH)
    spec = importlib.util.spec_from_file_location("schreiblimit", pfad)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def uhr_lesen(fd, geraet):
    regs, err = abfragen(fd, ADRESSE, 3, GERAETE[geraet].get("lesen", GERAETE[geraet]["uhr"]), 6)
    return regs if not err else None


def main():
    ap = argparse.ArgumentParser(description="Uhr von PRO oder MIC setzen (Versuch)")
    ap.add_argument("--geraet", required=True, choices=sorted(GERAETE))
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, required=True)
    ap.add_argument("--versatz-min", type=int, required=True, help="Minuten gegenüber der Ortszeit des Pi (0 = richtige Zeit)")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--limit-modul", default=limit_standard())
    ap.add_argument("--warten", type=float, default=20.0, help="Sekunden zwischen Setzen und Nachher-Lesen")
    ap.add_argument("--pause", type=float, default=0.25, help="Pause in Sekunden zwischen zwei Leseanfragen (mindestens 0, am echten Gerät 0,25 lassen)")
    ap.add_argument("--go", action="store_true", help="wirklich senden (ohne diese Option nur Anzeige)")
    a = ap.parse_args()
    if abs(a.versatz_min) > MAX_VERSATZ_MIN:
        print("ABBRUCH: Versatz höchstens +/- %d Minuten." % MAX_VERSATZ_MIN)
        return 2
    g = a.geraet
    fd = oeffnen(a.port, a.baud)
    ziel = datetime.datetime.now() + datetime.timedelta(minutes=a.versatz_min)
    req = uhr_rahmen(g, ziel)
    print("Gerät %s, Ortszeit des Pi: %s, Zielzeit: %s (Versatz %+d min)" % (g, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ziel.strftime("%Y-%m-%d %H:%M:%S"), a.versatz_min))
    print("Uhr-Telegramm:   %s" % req.hex())
    print("Entsperr-Telegramm (nur falls das Gerät ablehnt): %s" % entsperr_rahmen(g).hex())
    uhr0 = uhr_lesen(fd, g)
    if uhr0:
        text = bytes(b for x in uhr0 for b in (x >> 8, x & 255))
        print("Lesen am Schreibregister liefert: %s (als Text: %r). Das muss keine Uhrzeit sein (PRO 0x0000 liefert eine Zeichenkette); "
              "die Wirkung wird deshalb über den Vergleich des ganzen Lesesatzes gesucht." % (uhr0, text))
    else:
        print("Lesen am Schreibregister: keine Antwort (Uhrzeit nicht direkt lesbar, die Wirkung wird über den Vergleich des ganzen Lesesatzes gesucht).")
    if not a.go:
        print("Ohne --go: nichts gesendet.")
        return 0
    v1 = schnappschuss(fd, g, a.pause)
    if not any(v is not None for v in v1.values()):
        print("ABBRUCH: Gerät antwortet vor dem Schreiben nicht, es wird nichts gesendet.")
        return 2
    v2 = schnappschuss(fd, g, a.pause)
    rauschen = {(k, i) for k, i, _, _ in unterschiede(v1, v2)}
    print("Vorher gelesen (zweimal), %d Register schwanken von allein." % len(rauschen))

    sl = limit_modul(a.limit_modul)

    def erlaubt(schluessel, wert):
        try:
            print("Schreiblimit erlaubt:", sl.erlaube(a.daten, g, GERAETE[g][schluessel], wert, quelle="rs485_uhr.py"))
            return True
        except Exception as ex:
            print("ABBRUCH durch Schreiblimit (%s): %s" % (type(ex).__name__, ex))
            return False

    if not erlaubt("limit_uhr", None):
        return 5
    req = uhr_rahmen(g, datetime.datetime.now() + datetime.timedelta(minutes=a.versatz_min))     # Zielzeit erst jetzt: die Schnappschüsse oben dauern etwa 20 s, sonst ginge die Uhr um so viel nach
    t_senden = time.time()
    status, info = schreiben(fd, req, 16)
    entsperrt = False
    if status == "ausnahme":
        print("Gerät lehnt ab (Ausnahme %s). Einmal entsperren, einmal wiederholen." % info)
        if not erlaubt("limit_entsperr", GERAETE[g]["entsperr_wert"]):
            return 5
        st2, inf2 = schreiben(fd, entsperr_rahmen(g), 6)
        if st2 != "ok":
            print("FEHLER beim Entsperren:", st2, inf2, "| kein weiterer Versuch.")
            return 3
        entsperrt = True
        time.sleep(0.4)
        # Die Wiederholung gehört zum selben Versuch und hängt am gezählten Entsperren (höchstens 4 am Tag); sie wird deshalb nicht noch einmal als Uhr-Schreibvorgang gezählt.
        req = uhr_rahmen(g, datetime.datetime.now() + datetime.timedelta(minutes=a.versatz_min))
        t_senden = time.time()
        status, info = schreiben(fd, req, 16)
    if status != "ok":
        print("FEHLER beim Setzen der Uhr:", status, info, "| kein weiterer Versuch.")
        return 3
    print("Bestätigung erhalten (%s)." % ("mit Entsperren" if entsperrt else "ohne Entsperren"))
    time.sleep(a.warten)
    uhr1 = uhr_lesen(fd, g)
    print("Uhr-Register nachher:", uhr1 if uhr1 else "nicht lesbar")
    v3 = schnappschuss(fd, g, a.pause)
    diff = unterschiede(v2, v3)
    echt = [d for d in diff if (d[0], d[1]) not in rauschen]
    print("Unterschiede nachher gegen vorher: %d Register, davon %d, die vorher nicht von allein schwankten:" % (len(diff), len(echt)))
    for k, i, alt, neu in echt[:80]:
        fc, adr = k.split(":")
        print("  FC%s 0x%04X [%d]  %d -> %d" % (fc, int(adr), i, alt, neu))
    if len(echt) > 80:
        print("  ... %d weitere in der Datei" % (len(echt) - 80))
    pfad = os.path.join(a.daten, "bericht", "uhrtest_%s_%s.json" % (g, datetime.datetime.now().strftime("%Y%m%d_%H%M%S")))
    try:
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad, "w") as f:
            json.dump({"geraet": g, "versatz_min": a.versatz_min, "gesendet_um": t_senden, "telegramm": req.hex(), "entsperrt": entsperrt,
                       "uhr_vorher": uhr0, "uhr_nachher": uhr1, "vorher1": v1, "vorher2": v2, "nachher": v3}, f)
        print("Rohdaten:", pfad)
    except OSError as ex:
        print("WARNUNG: Rohdaten nicht gespeichert:", ex)
    return 0


if __name__ == "__main__":
    sys.exit(main())
