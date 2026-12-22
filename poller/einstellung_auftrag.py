#!/usr/bin/env python3
"""HYBRID-EINSTELLUNG (Self Use) ALS AUFTRAG AN DEN KOMMUNIKATOR (Ersatz für den direkten Weg von `rs485_einstellung.py`, solange ein Kommunikator die Leitung führt).

Der Kommunikator prüft und sendet (Wertebereich, Schreiblimit, genau ein Befehl, Rücklesen). Dieses Werkzeug fragt nur und zeigt die Antwort.
Aufruf:  python3 einstellung_auftrag.py --min-soc 26 [--go]
         python3 einstellung_auftrag.py --netzladen 0 [--go]
         python3 einstellung_auftrag.py --laden-bis 22 [--go]
         [--auch-gleich] [--mit-entsperren]
Ohne --go wird NICHTS geschrieben: das Werkzeug liest die Einstellungen (Leseauftrag) und zeigt, was es tun würde.
Ergebnis-Codes wie bei `rs485_einstellung.py`: 0 ok, 1 Angabe falsch, 2 Gerät antwortet nicht, 3 Fehler beim Schreiben, 4 Wert nicht übernommen, 5 Schreiblimit;
dazu 10 = kein Kommunikator mit Schreibfreigabe für den Hybrid (`einstellung.sh` nimmt dann den bisherigen Weg), 11 = keine Antwort des Kommunikators.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kommunikator_auftrag as ka

BEREICHE = {"min_soc": (10, 100), "netzladen": (0, 1), "laden_bis": (10, 100)}
NAMEN = {"min_soc": "Min SOC", "netzladen": "Netzladen", "laden_bis": "Laden bis"}
LESE_START = 0x0093


def zerlegen(regs):
    return {"min_soc": regs[0] >> 8, "netzladen": regs[0] & 0xFF, "laden_bis": regs[1]}


def auswahl(a):
    """Genau ein Wunsch -> (name, wert); ValueError bei falscher Angabe."""
    gesetzt = [(n, getattr(a, n)) for n in BEREICHE if getattr(a, n) is not None]
    if len(gesetzt) != 1:
        raise ValueError("genau eine Einstellung je Aufruf: --min-soc ODER --netzladen ODER --laden-bis")
    name, wert = gesetzt[0]
    lo, hi = BEREICHE[name]
    if not lo <= wert <= hi:
        raise ValueError("%s %r außerhalb %d bis %d" % (NAMEN[name], wert, lo, hi))
    return name, wert


def main(argv, lauf=None, senden=ka.senden, jetzt=time.time, ausgabe=print):
    ap = argparse.ArgumentParser(description="Hybrid-Einstellung über den Kommunikator setzen")
    ap.add_argument("--min-soc", dest="min_soc", type=int)
    ap.add_argument("--netzladen", type=int)
    ap.add_argument("--laden-bis", dest="laden_bis", type=int)
    ap.add_argument("--auch-gleich", action="store_true")
    ap.add_argument("--mit-entsperren", action="store_true")
    ap.add_argument("--go", action="store_true")
    a = ap.parse_args(argv)
    try:
        name, wert = auswahl(a)
    except ValueError as ex:
        ausgabe("ABBRUCH:", ex)
        return 1
    lauf = lauf or ka.lauf_fuer("hybrid")
    if not lauf:
        ausgabe("Kein Kommunikator mit Schreibfreigabe für den Hybrid.")
        return 10
    kennung = "einstellung-%d" % int(jetzt())
    try:
        if not a.go:
            r = senden(lauf, kennung, {"geraet": "hybrid", "art": "lesen", "parameter": {"fc": 3, "start": LESE_START, "anzahl": 2}, "von": "einstellung_auftrag.py"}, 15)
            if not r.get("ok"):
                ausgabe("ABBRUCH: Gerät antwortet nicht (%s), es wird nichts gesendet." % r.get("fehler"))
                return 2
            aktuell = zerlegen(r["regs"])[name]
            ausgabe("Vorher: Min SOC %d %%, Netzladen %d, Laden bis %d %%" % tuple(zerlegen(r["regs"])[n] for n in ("min_soc", "netzladen", "laden_bis")))
            ausgabe("%s: %d -> %d%s" % (NAMEN[name], aktuell, wert, " (steht schon so, nichts zu tun)" if aktuell == wert and not a.auch_gleich else ""))
            ausgabe("Ohne --go: nichts gesendet.")
            return 0
        r = senden(lauf, kennung, {"geraet": "hybrid", "art": "einstellung", "von": "einstellung_auftrag.py", "frist_s": 60,
                                    "parameter": {"name": name, "wert": wert, "auch_gleich": a.auch_gleich, "mit_entsperren": a.mit_entsperren}}, 60)
    except TimeoutError as ex:
        ausgabe("KEINE ANTWORT des Kommunikators (%s). Nicht noch einmal senden, ohne den Wert nachzulesen." % ex)
        return 11
    for k in ("vorher", "nachher", "entsperrt"):
        if k in r:
            ausgabe("%s: %s" % (k, r[k]))
    ausgabe(r.get("ergebnis") or r.get("fehler") or "?")
    if r.get("ok"):
        return 0
    text = str(r.get("fehler") or "")
    if text.startswith("Schreiblimit"):
        return 5
    if "nicht" in text and "antwortet" in text:
        return 2
    if r.get("geschrieben"):
        return 4
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
