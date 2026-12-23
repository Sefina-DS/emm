"""Startet den EEBUS-Dienst: Das Programm (in Go, Quelle in `werkzeuge/eebus`) liegt je Rechnerart unter `emm/bin/` und wird mit dem Release geliefert."""
import os
import platform
import time

ARTEN = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64", "amd64": "amd64"}


def programm(maschine=None):
    """Pfad zum passenden Programm oder None."""
    art = ARTEN.get((maschine or platform.machine()).lower())
    if art is None:
        return None
    pfad = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "emm-eebus-" + art)
    return pfad if os.path.isfile(pfad) else None


def main(argumente, ausfuehren=os.execv, warten=time.sleep):
    import argparse
    ap = argparse.ArgumentParser(prog="emm eebus")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    a = ap.parse_args(argumente)
    pfad = programm()
    if pfad is None:
        # Nicht beenden: systemd würde den Dienst sonst endlos neu starten.
        print("EEBUS: Für diesen Rechner (%s) ist kein Programm im Paket. Der Dienst tut nichts." % platform.machine(), flush=True)
        while True:
            warten(3600)
    ausfuehren(pfad, [pfad, "-daten", a.daten])
