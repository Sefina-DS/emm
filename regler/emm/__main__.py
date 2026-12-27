"""Aufruf:  python -m emm [--konfig PFAD] <Befehl> ...   (eigene Werte der Anlage: PFAD, sonst Umgebungsvariable EMM_KONFIG, sonst /etc/emm/konfig.toml)
  python -m emm probe     liest die Fähigkeiten der drei Geräte über die Dongles (nur lesend) und zeigt, welcher Hauptregler gewählt würde
  python -m emm wiedergabe --tag JJJJ-MM-TT   spielt die Aufzeichnungen durch den Regler (nur Lesen, Befehle gehen nirgendwohin)
  python -m emm regler   Dienst `emm-regler`: der aktive Regler, nur aus oder an (Einstellung konfig/regler.json, Vorgabe aus), schreibt nur über Kommunikatoren
  python -m emm lastautomatik   Lastautomatik im Schattenbetrieb (rechnet und protokolliert, schaltet NICHTS), schreibt bericht/last_schatten_*.jsonl
  python -m emm lasttreiber   Lastautomatik mit Treiber: wie lastautomatik, schaltet aber die freigegebenen Lasten, wenn in konfig/lasttreiber.json aktiv=true steht (Standard: aus)
  python -m emm eebus     EEBUS-Dienst (nimmt Vorgaben des Netzbetreibers an; aus, bis man den Empfang einschaltet)
  python -m emm prognose   PV-Prognose je Eingang aus der Wetterprognose (Open-Meteo), zeichnet auf und gleicht mit dem Ertrag ab (--einmal: ein Abruf)
  python -m emm schreiblimit [zeige|anlegen]   zeigt die erlaubten Schreibregister je Wechselrichter mit Zählerständen (konfig/schreiblimit_*.json)
  python -m emm kommunikator --konfig DATEI [--probe]   Kommunikator: ein Dienst je Verbindung, mehrere Geräte, nur Lesen (Plan: PLAN_KOMMUNIKATOR.md)
  python -m emm gui       Web-Oberfläche (Port 8080)
  python -m emm version   zeigt Version und Kanal des Pakets
  python -m emm test      führt die Tests aus
"""
import dataclasses
import sys
import unittest

from emm.kern import konfig
from emm.hersteller.solax.dongle import DongleGeraet
from emm.kern.geraete import Rolle
from emm.kern.regler import Regler


def probe():
    cfg = dataclasses.replace(konfig.standard_konfig(), start_stabilitaet_s=0)
    geraete = {g.name: DongleGeraet(g) for g in cfg.geraete}
    regler = Regler(cfg, geraete, melder=lambda t: print("  Meldung:", t))
    print("Messung (nur lesend, dauert etwa eine halbe Minute) ...")
    # Treiber direkt aufrufen, damit Fehler sichtbar werden
    mess = {}
    for n, g in geraete.items():
        mess[n] = g.messen(0.0)
        m = mess[n]
        print("  %-7s erreichbar=%-5s runmode=%s fehler=%-5s akku=%-5s soc=%-5.0f netzmessung=%-5s netz_w=%s ac_w=%.0f nenn=%s"
              % (n, m.erreichbar, m.runmode, m.fehler, m.akku_vorhanden, m.soc, m.netzmessung_vorhanden, m.netz_w, m.ac_w, m.nennleistung_w))
    akt = regler.manager.schritt(0.0, mess)
    print("Entscheidung:")
    for a in akt:
        if a.art == "rolle":
            print("  %-7s -> %s" % (a.geraet, a.wert.value))
        elif a.art == "meldung":
            print("  Meldung:", a.wert)
    print("Zustand:", regler.manager.zustand.value, "| Hauptregler:", regler.manager.haupt)
    return 0


def wiedergabe_cli(args):
    import argparse
    from emm.kern import wiedergabe as w
    ap = argparse.ArgumentParser(prog="emm wiedergabe")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--ereignisse", default="")
    ap.add_argument("--dt", type=float, default=5.0)
    a = ap.parse_args(args)
    v = w.lade_tag(a.daten, a.tag)
    r = w.wiedergabe(v, dt=a.dt, manuell=w.manuelle_ereignisse(a.ereignisse))
    print(w.bericht_text(r))
    return 0


def _konfig_option(argv):
    """`--konfig PFAD` (oder `--konfig=PFAD`) unmittelbar nach `python -m emm`: setzt `EMM_KONFIG` und gibt die übrigen Argumente zurück."""
    import os
    if len(argv) > 2 and argv[1] == "--konfig":
        os.environ["EMM_KONFIG"] = argv[2]
        return [argv[0]] + argv[3:]
    if len(argv) > 1 and argv[1].startswith("--konfig="):
        os.environ["EMM_KONFIG"] = argv[1].split("=", 1)[1]
        return [argv[0]] + argv[2:]
    return argv


def _lastschalter(von):
    """Lasten schalten über den HTTP-Kommunikator, wenn einer mit Schreibfreigabe läuft (sonst direkt wie bisher); siehe `betrieb/lastschalter.py`."""
    from emm.betrieb import lastschalter
    from emm.kern import lasten
    lastschalter.einrichten(lasten, von=von)


def main(argv):
    argv = _konfig_option(argv)
    if len(argv) > 1 and argv[1] == "version":
        from emm import version
        return version.main(argv[2:])
    if len(argv) > 1 and argv[1] == "probe":
        return probe()
    if len(argv) > 1 and argv[1] == "test":
        s = unittest.defaultTestLoader.discover(__file__.rsplit("emm", 1)[0] + "tests")
        return 0 if unittest.TextTestRunner(verbosity=2).run(s).wasSuccessful() else 1
    if len(argv) > 1 and argv[1] == "kommunikator":
        from emm.betrieb import kommunikator
        return kommunikator.main(argv[2:])
    if len(argv) > 1 and argv[1] == "gui":
        _lastschalter("oberflaeche")
        from emm.oberflaeche import gui
        return gui.main(argv[2:])
    if len(argv) > 1 and argv[1] == "prognose":
        from emm.kern import prognose
        return prognose.main(argv[2:])
    if len(argv) > 1 and argv[1] == "lastautomatik":
        from emm.kern import lastautomatik
        return lastautomatik.main(argv[2:])
    if len(argv) > 1 and argv[1] == "archiv":
        from emm.betrieb import archiv
        return archiv.main(argv[2:])
    if len(argv) > 1 and argv[1] == "ausgabe":
        from emm.betrieb import ausgabe
        return ausgabe.main(argv[2:])
    if len(argv) > 1 and argv[1] == "eebus":
        from emm.betrieb import eebus_start
        return eebus_start.main(argv[2:])
    if len(argv) > 1 and argv[1] == "lasttreiber":
        _lastschalter("lastautomatik")
        from emm.kern import lasttreiber
        return lasttreiber.main(argv[2:])
    if len(argv) > 1 and argv[1] == "regler":
        from emm.betrieb import regler_dienst
        from emm.hersteller.solax import treiber
        from emm.betrieb import folger_erzeuger

        def bauen(cfg, daten):
            eigene = dataclasses.replace(cfg, geraete=tuple(g for g in cfg.geraete if g.art != "erzeuger"))
            return dict(treiber.erzeuge(eigene, modus="auftrag", limit_daten=daten), **folger_erzeuger.bauen(cfg, daten))
        return regler_dienst.main(argv[2:], bauen)
    if len(argv) > 1 and argv[1] == "wiedergabe":
        return wiedergabe_cli(argv[2:])
    if len(argv) > 1 and argv[1] == "schreiblimit":
        from emm.kern import schreiblimit
        return schreiblimit.main(argv[2:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
