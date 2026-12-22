"""Welcher Dienst besitzt die Leitung? Muss den Kommunikator erkennen, sonst sendet ein Schreibwerkzeug neben einem laufenden Master."""
import os, sys, tempfile, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import dienst_name as dn                                           # noqa: E402


def _ordner(**dateien):
    d = tempfile.mkdtemp()
    for name, inhalt in dateien.items():
        with open(os.path.join(d, name + ".toml"), "w") as f:
            f.write(inhalt)
    return d


KONFIG = 'port = "/dev/ttyUSB1"\n[[geraet]]\nname = "hybrid"\nadresse = 1\nprofil = "x"\n'


class DienstName(unittest.TestCase):
    def test_kommunikator_wenn_eingerichtet(self):
        d = _ordner(**{"solax-rs485-01": KONFIG})
        self.assertEqual(dn.kommunikator_verbindung("hybrid", d), "solax-rs485-01")
        self.assertEqual(dn.dienst("hybrid", d, pruefen=lambda n: n == "emm-kommunikator@solax-rs485-01"), "emm-kommunikator@solax-rs485-01")

    def test_konfig_ohne_eingerichteten_dienst_faellt_auf_abfrager_zurueck(self):
        d = _ordner(**{"solax-rs485-01": KONFIG})
        self.assertEqual(dn.dienst("hybrid", d, pruefen=lambda n: n == "emm-poller@hybrid"), "emm-poller@hybrid")

    def test_anderes_geraet_bleibt_beim_abfrager(self):
        d = _ordner(**{"solax-rs485-01": KONFIG})
        self.assertIsNone(dn.kommunikator_verbindung("pro", d))
        self.assertEqual(dn.dienst("pro", d, pruefen=lambda n: n in ("emm-kommunikator@solax-rs485-01", "emm-poller@pro")), "emm-poller@pro")

    def test_mehrere_geraete_an_einer_verbindung(self):
        d = _ordner(**{"solax-rs485-09": KONFIG + '[[geraet]]\nname = "zweiter"\nadresse = 2\nprofil = "x"\n'})
        self.assertEqual(dn.kommunikator_verbindung("zweiter", d), "solax-rs485-09")

    def test_ohne_ordner_und_kaputte_datei(self):
        self.assertIsNone(dn.kommunikator_verbindung("hybrid", os.path.join(tempfile.mkdtemp(), "gibtsnicht")))
        d = _ordner(kaputt="[[geraet\n")
        self.assertIsNone(dn.kommunikator_verbindung("hybrid", d))
        self.assertEqual(dn.dienst("hybrid", d, pruefen=lambda n: False), "emm-poller@hybrid")


if __name__ == "__main__":
    unittest.main()
