"""Shelly mit getrenntem Messkanal (EM Gen3): Leistung kommt aus `em1`, nicht vom Relais."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.shelly import lesen          # noqa: E402
from emm.kern import lasten                      # noqa: E402

SCHALTER = {"id": 0, "output": True, "temperature": {"tC": 33.0}}
EM1 = {"id": 0, "voltage": 230.0, "current": 13.0, "act_power": 2990.0}


def antwort(ip, pfad, timeout=None):
    return dict(EM1) if pfad.startswith("/rpc/EM1.") else dict(SCHALTER)


class Messkanal(unittest.TestCase):
    def test_aufzeichnung(self):
        g = {"art": "last", "name": "Heizstab", "ip": "192.0.2.67", "ausgang": 0}
        st = lesen.nachlesen(g, dict(SCHALTER), antwort, 1.0)
        e = lesen.eintrag(g, st)
        self.assertEqual((e["w"], e["v"], e["a"], e["an"]), (2990.0, 230.0, 13.0, True))

    def test_schalter_mit_eigener_messung_wird_nicht_nachgelesen(self):
        g = {"art": "last", "ip": "192.0.2.67", "ausgang": 0}
        self.assertEqual(lesen.nachlesen(g, {"apower": 5}, None, 1.0), {"apower": 5})

    def test_ohne_messkanal_bleibt_es_leer(self):
        def kaputt(*a):
            raise OSError("404")
        g = {"art": "last", "ip": "192.0.2.67", "ausgang": 0}
        self.assertEqual(lesen.nachlesen(g, dict(SCHALTER), kaputt, 1.0), SCHALTER)

    def test_anzeige_und_analyse(self):
        alt = lasten._hole
        self.addCleanup(setattr, lasten, "_hole", alt)
        lasten._hole = antwort
        s = lasten._status({"ip": "192.0.2.67", "ausgang": 0})
        self.assertEqual((s["leistung_w"], s["strom_a"], s["an"]), (2990.0, 13.0, True))


class Offline(unittest.TestCase):
    def test_meldung_beim_schalten(self):
        t = lasten.fehlertext({"name": "Heizstab"}, OSError("<urlopen error timed out>"))
        self.assertIn("Heizstab: Der Shelly ist offline", t)

    def test_automatik_laesst_offline_aus(self):
        from emm.kern import lastautomatik as la
        live = [{"schluessel": "a#0", "name": "Heizstab", "erreichbar": False, "nennleistung_w": 2000}]
        _, loads, _ = la.baue_eingabe(os.path.join(os.path.dirname(__file__), "gibtsnicht"), live_fn=lambda d: live)
        self.assertEqual((loads[0]["offline"], loads[0]["gesperrt"]), (True, True))


class PhaseAusZaehlerzeilen(unittest.TestCase):
    def test_sprung_auf_l2(self):
        import json, shutil, tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "poll"))
        t = 1797933000.0
        with open(os.path.join(d, "poll", "zaehler_%s.jsonl" % __import__("datetime").date.fromtimestamp(t)), "w") as f:
            for s in range(-12, 27, 3):
                f.write(json.dumps({"ts": t + s, "l": [260.0, -15.0 + (1300 if s >= 3 else 0), 1100.0]}) + "\n")
        self.assertEqual(lasten._phase_aus_deltas(lasten._zaehler_aenderung(d, t, 25.0), 1300), 2)
        self.assertIsNone(lasten._zaehler_aenderung(d, t + 3600, 25.0))


if __name__ == "__main__":
    unittest.main()
