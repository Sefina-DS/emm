"""Änderungswächter im Kern und seine Anbindung im Kommunikator (der Treiber nennt die Register)."""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern.aenderungswaechter import Aenderungen          # noqa: E402
from emm.betrieb import kommunikator as km                    # noqa: E402
from tests.test_kommunikator_wartung import PROFIL            # noqa: E402


class Kern(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)

    def neu(self, **kw):
        return Aenderungen(self.t, "wr", {0x93, 0x94}, {0x93: "Min SOC"}, **kw)

    def zeilen(self):
        ordner = os.path.join(self.t, "bericht")
        out = []
        for f in os.listdir(ordner) if os.path.isdir(ordner) else []:
            if f.startswith("einstellungen_aenderungen_"):
                with open(os.path.join(ordner, f)) as fh:
                    out += [json.loads(z) for z in fh]
        return out

    def test_erster_lauf_nur_stand_dann_aenderung_mit_name(self):
        w = self.neu()
        self.assertEqual(w.pruefen({0x93: 10, 0x94: 100}, 1000.0), [])
        self.assertEqual(self.zeilen(), [])
        e = w.pruefen({0x93: 20}, 1100.0)
        self.assertEqual((e[0]["adresse"], e[0]["alt"], e[0]["neu"], e[0]["name"]), ("0x0093", 10, 20, "Min SOC"))
        self.assertEqual(len(self.zeilen()), 1)
        self.assertEqual(w.pruefen({0x93: 20}, 1200.0), [])

    def test_fremde_register_werden_ignoriert(self):
        w = self.neu()
        w.pruefen({0x93: 1, 0x500: 5}, 1000.0)
        self.assertEqual(w.pruefen({0x93: 1, 0x500: 6}, 1100.0), [])

    def test_neustart_vergleicht_mit_gespeichertem_stand(self):
        self.neu().pruefen({0x93: 10}, 1000.0)
        e = self.neu().pruefen({0x93: 30}, 2000.0)
        self.assertIn("beim Start gefunden", e[0]["hinweis"])

    def test_unruhiges_register_wird_gedaempft(self):
        w = self.neu()
        w.pruefen({0x93: 0}, 0.0)
        meldungen = 0
        for i in range(1, 30):
            meldungen += len(w.pruefen({0x93: i}, float(i)))
        self.assertLess(meldungen, 10)

    def test_schreiblog_quelle_ausnahme(self):
        os.makedirs(os.path.join(self.t, "bericht"))
        import datetime
        tag = datetime.datetime.fromtimestamp(1100.0).date().isoformat()
        with open(os.path.join(self.t, "bericht", "schreiblog_%s.jsonl" % tag), "w") as f:
            f.write(json.dumps({"geraet": "wr", "t": 1090.0, "quelle": "a"}) + "\n")
            f.write(json.dumps({"geraet": "wr", "t": 1099.0, "quelle": "uhr"}) + "\n")
        w = self.neu(ohne_schreiblog=["uhr"])
        w.pruefen({0x93: 1}, 1000.0)
        self.assertEqual(w.pruefen({0x93: 2}, 1100.0)[0]["pi_schrieb_vor_s"], 10)


class Bus:
    def __init__(self):
        self.wert = 10

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        return [self.wert] * anzahl


class Kommunikator(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.profil = os.path.join(self.t, "p.toml")
        with open(self.profil, "w") as f:
            f.write(PROFIL.replace("0x0500", "0x0093").replace("anzahl = 2", "anzahl = 2").replace("fc = 4", "fc = 3").replace("nur_fc = [4]", "nur_fc = [3]"))
        sw = types.ModuleType("emm.hersteller.fakeb.schreibweg")
        sw.beobachten = lambda art: {"bloecke": [(3, 0x93, 2)], "namen": {0x93: "Test"}}
        for n, m in {"emm.hersteller.fakeb": types.ModuleType("emm.hersteller.fakeb"), "emm.hersteller.fakeb.schreibweg": sw}.items():
            sys.modules[n] = m
            self.addCleanup(sys.modules.pop, n, None)

    def dienst(self, beobachten, bus):
        d = {"transport": "rs485", "port": "/dev/null", "out": os.path.join(self.t, "poll"), "daten": self.t, "beobachten": beobachten,
             "geraet": [{"name": "wr", "adresse": 1, "profil": self.profil, "treiber": "fakeb", "art": "hybrid"}]}
        os.makedirs(d["out"], exist_ok=True)
        return km.Kommunikator(km.konfig_aus_dict(d), bus, schlaf=lambda s: None)

    def test_protokolliert_nur_mit_beobachten_true(self):
        for an in (False, True):
            shutil.rmtree(os.path.join(self.t, "konfig"), True)
            bus = Bus()
            k = self.dienst(an, bus)
            g = k.k.geraete[0]
            k.runde(g)
            bus.wert = 11
            k.runde(g)
            self.assertEqual(os.path.exists(os.path.join(self.t, "konfig", "einstellungen_wr.json")), an)
        ordner = os.path.join(self.t, "bericht")
        zeilen = [json.loads(z) for f in os.listdir(ordner) for z in open(os.path.join(ordner, f))]
        self.assertEqual(sorted(z["adresse"] for z in zeilen), ["0x0093", "0x0094"])
        self.assertEqual(zeilen[0]["geraet"], "wr")

    def test_bool_pflicht_und_treiber_ohne_beobachten(self):
        with self.assertRaises(km.KonfigFehler):
            self.dienst("ja", Bus())
        sys.modules["emm.hersteller.fakeb.schreibweg"].beobachten = None
        del sys.modules["emm.hersteller.fakeb.schreibweg"].beobachten
        k = self.dienst(True, Bus())
        k.runde(k.k.geraete[0])
        self.assertFalse(os.path.exists(os.path.join(self.t, "konfig")))


if __name__ == "__main__":
    unittest.main()
