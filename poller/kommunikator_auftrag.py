#!/usr/bin/env python3
"""Aufträge an den Kommunikator senden (nur Standardbibliothek, für die Werkzeuge in `poller/`, die kein Paket `emm` im Suchpfad haben).

Das Protokoll ist das von `emm/betrieb/kommunikator.py` (`auftrag_senden`): Auftrag atomar als `<kennung>.json` in `<lauf>/schreiben/` (schreibende Arten) oder
`<lauf>/auftraege/`, Antwort in `<lauf>/antworten/<kennung>.json`. Ein Test (`test_uhr_taeglich_auftrag.py`) lässt beide Seiten zusammenarbeiten.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dienst_name

LAUF_BASIS = "/run/emm/kommunikator"
STATUS_MAX_ALTER_S = 15.0
SCHREIBENDE_ARTEN = ("regel", "uhr_stellen", "einstellung")
ID_MUSTER = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def lauf_fuer(geraet, basis=LAUF_BASIS, ordner=dienst_name.KOMM_ORDNER, jetzt=time.time):
    """Laufordner des Kommunikators, der `geraet` bedient und Schreiben freigegeben hat (`schreiben = true`, Status höchstens 15 s alt); sonst None."""
    verbindung = dienst_name.kommunikator_verbindung(geraet, ordner)
    if not verbindung:
        return None
    lauf = os.path.join(basis, verbindung)
    try:
        with open(os.path.join(lauf, "status.json")) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    if not st.get("schreiben_erlaubt") or jetzt() - float(st.get("ts", 0)) > STATUS_MAX_ALTER_S:
        return None
    return lauf


def senden(lauf, kennung, auftrag, warte_s=60.0, jetzt=time.time, schlaf=time.sleep):
    """Legt den Auftrag ab und wartet auf die Antwort; wirft `TimeoutError`, wenn keine kommt (dann NICHT erneut senden, ohne nachzusehen)."""
    if not ID_MUSTER.match(kennung):
        raise ValueError("ungültige Kennung")
    ein = os.path.join(lauf, "schreiben" if auftrag.get("art") in SCHREIBENDE_ARTEN else "auftraege")
    antwort = os.path.join(lauf, "antworten", kennung + ".json")
    tmp = os.path.join(ein, kennung + ".tmp")
    with open(tmp, "w") as f:
        json.dump(auftrag, f)
    os.replace(tmp, os.path.join(ein, kennung + ".json"))
    ende = jetzt() + warte_s
    while jetzt() < ende:
        if os.path.exists(antwort):
            with open(antwort) as f:
                return json.load(f)
        schlaf(0.05)
    raise TimeoutError("keine Antwort des Kommunikators auf %s" % kennung)
