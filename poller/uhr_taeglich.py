#!/usr/bin/env python3
"""TÄGLICH DIE UHR VON HYBRID, PRO UND MIC AUF DIE ORTSZEIT DES PI STELLEN (Pi-Zeit kommt per NTP).

Sicherheitsregeln (im Code festgelegt):
  * ohne --go wird NICHTS gesendet (nur Anzeige des Plans)
  * nur wenn der Pi per NTP synchron ist (sonst wird nichts gestellt, nie mit einer ungeprüften Zeit)
  * je Gerät höchstens ein Uhr-Telegramm pro Lauf; jedes wird vorher bei `schreiblimit.py` angemeldet (Tageslimit, Mindestabstand)
  * Hybrid: Uhr wird vorher gelesen (FC3 0x0085); nur wenn sie mehr als SCHWELLE_S Sekunden abweicht, wird gestellt (nachher wird geprüft)
    PRO und MIC: Uhr lässt sich nicht lesen, sie werden jeden Lauf gestellt
  * zuerst OHNE Entsperren; lehnt das Gerät mit einer Ausnahme ab, genau einmal entsperren (FC6 0x1AD4) und genau einmal wiederholen
  * der Abfrager des Geräts wird nur für die Dauer des Schreibens angehalten (ein Master je Leitung) und danach IMMER wieder gestartet
  * Ergebnis je Gerät als eine JSON-Zeile in `<daten>/bericht/uhr_taeglich.jsonl`

Aufruf:  python3 uhr_taeglich.py            (Plan anzeigen, sendet nichts)
         python3 uhr_taeglich.py --go       (wirklich stellen)
"""
import argparse, datetime, json, os, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rs485_uhr as ru
from rs485_poller import oeffnen

SCHWELLE_S = 5.0
LAUF = [("hybrid", "/dev/ttyUSB1", 19200), ("pro", "/dev/ttyUSB3", 19200), ("mic", "/dev/ttyUSB2", 9600)]


def ntp_synchron():
    if os.path.exists("/run/systemd/timesync/synchronized"):      # ohne timedatectl: der Aufruf startet jedes Mal einen Dienst und schreibt auf die Karte
        return True
    try:
        r = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "yes"
    except (OSError, subprocess.SubprocessError):
        return False


def hybrid_abweichung_s(regs, jetzt):
    """Uhr des Hybrid (Register 0x0085..0x008A) minus Ortszeit des Pi in Sekunden; None bei unsinnigen Werten."""
    if not regs or len(regs) < 6:
        return None
    s, mi, h, d, mo, j = regs[:6]
    try:
        t = datetime.datetime(2000 + j, mo, d, h, mi, s)
    except ValueError:
        return None
    return (t - jetzt).total_seconds()


def soll_stellen(geraet, abweichung_s):
    """Hybrid nur bei messbarer Abweichung, PRO und MIC (nicht lesbar) immer."""
    if geraet == "hybrid":
        return abweichung_s is None or abs(abweichung_s) > SCHWELLE_S
    return True


def poller_dienst(geraet):
    """Dienst, der die Leitung des Geräts besitzt: Kommunikator, Abfrager `emm-poller@<gerät>` (siehe `dienst_name.py`)."""
    import dienst_name
    return dienst_name.dienst(geraet)


def poller(aktion, geraet):
    subprocess.run(["sudo", "systemctl", aktion, poller_dienst(geraet)], check=False, timeout=60)


def stelle_per_auftrag(erg, geraet, lauf, ka):
    """Uhr über den Kommunikator stellen (Phase 4): er prüft das Schreiblimit, entsperrt bei Bedarf und prüft nachher. Kein Anhalten, keine eigene Schnittstelle."""
    erg["weg"] = "kommunikator"
    try:
        a = ka.senden(lauf, "uhr-%s-%d" % (geraet, int(time.time())),
                      {"geraet": geraet, "art": "uhr_stellen", "parameter": {"schwelle_s": SCHWELLE_S}, "von": "uhr_taeglich.py", "frist_s": 60}, warte_s=90)
    except TimeoutError as ex:
        erg["ergebnis"] = "Kommunikator antwortet nicht: %s" % ex                     # nicht noch einmal selbst senden: der Auftrag könnte noch laufen
        return erg
    except (OSError, ValueError) as ex:
        erg["ergebnis"] = "Auftrag nicht möglich: %r" % ex
        return erg
    for k in ("abweichung_vorher_s", "abweichung_nachher_s", "entsperrt"):
        if k in a:
            erg[k] = a[k]
    if a.get("geschrieben"):
        erg["telegramm_status"] = "ok"
    erg["ergebnis"] = a.get("ergebnis") or a.get("fehler") or "?"
    return erg


def stelle(geraet, port, baud, daten, limit_modul, go):
    """Ein Gerät. Gibt ein Ergebnis-Dict zurück (wird protokolliert)."""
    erg = {"t": time.time(), "geraet": geraet, "go": go}
    if not go:
        erg["plan"] = "würde stellen" if geraet != "hybrid" else "würde Uhr lesen und bei mehr als %d s Abweichung stellen" % SCHWELLE_S
        return erg
    import kommunikator_auftrag as ka
    lauf = ka.lauf_fuer(geraet)
    if lauf:                                                     # der Kommunikator besitzt die Leitung und darf schreiben: Auftrag statt Anhalten und selbst senden
        return stelle_per_auftrag(erg, geraet, lauf, ka)
    sl = ru.limit_modul(limit_modul)
    poller("stop", geraet)
    time.sleep(1.0)
    fd = None
    try:
        fd = oeffnen(port, baud)
        abw0 = None
        if geraet == "hybrid":
            abw0 = hybrid_abweichung_s(ru.uhr_lesen(fd, geraet), datetime.datetime.now())
            erg["abweichung_vorher_s"] = abw0
            if not soll_stellen(geraet, abw0):
                erg["ergebnis"] = "nicht nötig"
                return erg
        try:
            sl.erlaube(daten, geraet, ru.GERAETE[geraet]["limit_uhr"], None, quelle="uhr_taeglich.py")
        except Exception as ex:
            erg["ergebnis"] = "Schreiblimit: %s" % ex
            return erg
        req = ru.uhr_rahmen(geraet, datetime.datetime.now())
        status, info = ru.schreiben(fd, req, 16)
        if status == "ausnahme":
            try:
                sl.erlaube(daten, geraet, ru.GERAETE[geraet]["limit_entsperr"], ru.GERAETE[geraet]["entsperr_wert"], quelle="uhr_taeglich.py")
            except Exception as ex:
                erg["ergebnis"] = "Schreiblimit Entsperren: %s" % ex
                return erg
            st2, inf2 = ru.schreiben(fd, ru.entsperr_rahmen(geraet), 6)
            if st2 != "ok":
                erg["ergebnis"] = "Entsperren fehlgeschlagen: %s %s" % (st2, inf2)
                return erg
            erg["entsperrt"] = True
            time.sleep(0.4)
            status, info = ru.schreiben(fd, ru.uhr_rahmen(geraet, datetime.datetime.now()), 16)
        erg["telegramm_status"] = status
        if status != "ok":
            erg["ergebnis"] = "Fehler: %s %s" % (status, info)
            return erg
        if geraet == "hybrid":
            time.sleep(2.0)
            abw1 = hybrid_abweichung_s(ru.uhr_lesen(fd, geraet), datetime.datetime.now())
            erg["abweichung_nachher_s"] = abw1
            erg["ergebnis"] = "gestellt, Abweichung nachher %s s" % ("?" if abw1 is None else "%.0f" % abw1)
        else:
            erg["ergebnis"] = "gestellt (Bestätigung erhalten, Uhr nicht lesbar)"
        return erg
    except Exception as ex:                                      # nie abstürzen, ohne den Abfrager wieder zu starten
        erg["ergebnis"] = "Ausnahme: %r" % ex
        return erg
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        poller("start", geraet)


def main():
    ap = argparse.ArgumentParser(description="Uhr von Hybrid, PRO und MIC täglich stellen")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--limit-modul", default=ru.limit_standard())
    ap.add_argument("--go", action="store_true", help="wirklich senden")
    ap.add_argument("--nur", choices=[g for g, _, _ in LAUF], help="nur dieses Gerät")
    a = ap.parse_args()
    if a.go and not ntp_synchron():
        print("ABBRUCH: Pi-Zeit ist nicht per NTP synchron, es wird nichts gestellt.")
        return 4
    print("Pi-Zeit: %s (NTP %s)" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "synchron" if ntp_synchron() else "NICHT synchron"))
    pfad = os.path.join(a.daten, "bericht", "uhr_taeglich.jsonl")
    rc = 0
    for geraet, port, baud in LAUF:
        if a.nur and geraet != a.nur:
            continue
        erg = stelle(geraet, port, baud, a.daten, a.limit_modul, a.go)
        print(json.dumps(erg, ensure_ascii=False))
        if a.go:
            try:
                os.makedirs(os.path.dirname(pfad), exist_ok=True)
                with open(pfad, "a") as f:
                    f.write(json.dumps(erg, ensure_ascii=False) + "\n")
            except OSError as ex:
                print("WARNUNG: Protokoll nicht geschrieben:", ex)
            if not str(erg.get("ergebnis", "")).startswith(("gestellt", "nicht nötig")):
                rc = 3
    return rc


if __name__ == "__main__":
    sys.exit(main())
