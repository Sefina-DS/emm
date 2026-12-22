"""Architekturregel (P4 Schritt 2d): Der Kern kennt keinen Hersteller.

Kein Modul in `kern/`, `betrieb/`, `oberflaeche/` oder `transport/` importiert `emm.hersteller`. Heute gibt es noch Ausnahmen (Schritt 2d, D3 baut sie ab):
Der Test schlägt fehl, wenn eine NEUE Datei einen Hersteller importiert, und auch, wenn eine Datei der Ausnahmeliste keinen mehr importiert (dann Zeile streichen).
`emm/__main__.py` ist der Startpunkt und darf alles zusammenstecken.
"""
import ast
import os
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
EMM = os.path.join(HIER, "..", "emm")
GEPRUEFT = ("kern", "betrieb", "oberflaeche", "transport")

AUSNAHMEN = set()                                                                  # der Kern ist frei von Herstellerimporten (D4)


def _importe_von_herstellern(pfad):
    with open(pfad, "rb") as f:
        baum = ast.parse(f.read().decode("utf-8-sig"), pfad)
    treffer = []
    for n in ast.walk(baum):
        if isinstance(n, ast.ImportFrom) and n.module and (n.module == "emm.hersteller" or n.module.startswith("emm.hersteller.")):
            treffer.append(n.lineno)
        elif isinstance(n, ast.Import):
            treffer += [n.lineno for a in n.names if a.name == "emm.hersteller" or a.name.startswith("emm.hersteller.")]
    return treffer


class ArchitekturTest(unittest.TestCase):
    def test_kern_importiert_keinen_hersteller(self):
        gefunden = {}
        for ordner in GEPRUEFT:
            for wurzel, ordnerliste, dateien in os.walk(os.path.join(EMM, ordner)):
                ordnerliste[:] = [d for d in ordnerliste if d not in ("__pycache__", "bilder", "symbole")]
                for f in dateien:
                    if f.endswith(".py"):
                        pfad = os.path.join(wurzel, f)
                        z = _importe_von_herstellern(pfad)
                        if z:
                            gefunden[os.path.relpath(pfad, EMM).replace(os.sep, "/")] = z
        neu = sorted(set(gefunden) - AUSNAHMEN)
        self.assertFalse(neu, "Neue Hersteller-Importe im Kern (nicht erlaubt, Treiber-Register nutzen): %s" % {k: gefunden[k] for k in neu})
        erledigt = sorted(AUSNAHMEN - set(gefunden))
        self.assertFalse(erledigt, "Diese Ausnahmen werden nicht mehr gebraucht, bitte aus AUSNAHMEN streichen: %s" % erledigt)

    def test_transport_importiert_nichts_aus_emm(self):
        for f in os.listdir(os.path.join(EMM, "transport")):
            if f.endswith(".py"):
                with open(os.path.join(EMM, "transport", f), "rb") as fh:
                    baum = ast.parse(fh.read().decode("utf-8-sig"))
                for n in ast.walk(baum):
                    mod = n.module if isinstance(n, ast.ImportFrom) else None
                    namen = [a.name for a in n.names] if isinstance(n, ast.Import) else []
                    for m in ([mod] if mod else []) + namen:
                        self.assertFalse(m.startswith("emm"), "transport/%s importiert %s" % (f, m))


if __name__ == "__main__":
    unittest.main()
