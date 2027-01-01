"""Überwachung einer geführten DTU: still, wenn alles stimmt; je Fehlerfall ein verständlicher Satz."""
import os
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.hoymiles import schreibweg, ueberwachung as uw    # noqa: E402
from emm.kern import einspeisung, stoerungen, zugaenge                # noqa: E402

IP, S, URL = "192.0.2.5", "TEST0001", "http://192.0.2.9:80/kommunikator/opendtu-http-01"


class Dtu:
    def __init__(self):
        self.zaehler = {"enabled": True, "source": 3, "http_json": {"values": [{"http_request": {"url": URL}}]}}
        self.limiter = {"enabled": True, "inverters": [{"serial": S, "is_governed": True}]}
        self.status, self.weg, self.erreichbar = "Ok", False, True

    def __call__(self, ip, pfad, zugang, daten=None, timeout=8.0):
        assert daten is None, "die Überwachung schreibt nie"
        if self.weg:
            raise schreibweg.OpenDtuFehler("weg")
        return {"/api/powermeter/config": self.zaehler, "/api/powerlimiter/config": self.limiter, "/api/limit/status": {S: {"limit_set_status": self.status}},
                "/api/livedata/status": {"inverters": [{"serial": S, "reachable": self.erreichbar}]}}[pfad]


class Ueberwachung(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        uw._zu_hoch.clear()
        uw._abgelehnt.clear()
        self.dtu, self.t, self.bezug = Dtu(), 100000.0, 50.0
        einspeisung.speichern(self.d, {}, 0)
        uw.merke_fuehrung(self.d, IP, URL, [S], self.t - 3600, 1)
        uw._speichere(self.d, "bericht", "netzabruf.json", {IP: self.t})

    def texte(self, t=None):
        f = {"url": URL, "serials": [S], "t": self.t - 3600}
        return " ".join(m["text"] for m in uw.pruefen(self.d, IP, f, {S: "Dach"}, ("admin", "x"), t or self.t, netz=lambda d, t: self.bezug, anfrage=self.dtu))

    def test_alles_in_ordnung_ist_still(self):
        self.assertEqual(self.texte(), "")

    def test_jeder_fehler_bekommt_seinen_satz(self):
        self.dtu.zaehler["enabled"] = False
        self.assertIn("nicht mehr als Stromzähler", self.texte())
        self.dtu = Dtu(); self.dtu.limiter["enabled"] = False
        self.assertIn("ausgeschaltet", self.texte())
        self.dtu = Dtu(); self.dtu.limiter["inverters"][0]["is_governed"] = False
        self.assertIn("regelt Dach nicht mehr", self.texte())
        self.dtu = Dtu(); self.dtu.weg = True
        self.assertIn("antwortet nicht", self.texte())
        self.dtu = Dtu(); self.bezug = None
        self.assertIn("keinen frischen Netzwert", self.texte())

    def test_abgelehnte_grenze_zaehlt_erst_bei_dauerhaft_erreichbarem_wechselrichter(self):
        self.dtu.status = "Failure"
        self.assertNotIn("nimmt die Grenze", self.texte())
        self.assertIn("nimmt die Grenze", self.texte(self.t + 300))
        self.dtu.erreichbar = False                     # Nacht: nie eine Meldung
        self.assertNotIn("nimmt die Grenze", self.texte(self.t + 330))
        self.dtu.erreichbar = True                      # Dämmerung: nach jedem Aussetzer beginnt die Zeit neu
        self.assertNotIn("nimmt die Grenze", self.texte(self.t + 360))
        self.assertNotIn("nimmt die Grenze", self.texte(self.t + 630))
        self.assertIn("nimmt die Grenze", self.texte(self.t + 660))

    def test_kein_abruf_und_dauerhaft_zu_viel_einspeisung(self):
        self.assertIn("holt den Zählerwert nicht ab", self.texte(self.t + 90))
        self.bezug = -400.0
        self.assertNotIn("mehr eingespeist", self.texte())
        self.assertIn("mehr eingespeist", self.texte(self.t + 301))

    def test_meldung_erscheint_in_der_stoerungsleiste(self):
        zugaenge.setzen("http-geraet:" + IP, "admin", "nur-fuer-den-test", zugaenge.pfad_fuer(self.d))
        self.dtu.weg = True
        alt = schreibweg._anfrage
        schreibweg._anfrage = self.dtu
        self.addCleanup(setattr, schreibweg, "_anfrage", alt)
        uw._zuletzt.clear()
        uw.schritt(types.SimpleNamespace(daten=self.d, jetzt=lambda: self.t, geraete={"x": {"ip": IP, "serial": S, "name": "Dach", "regelbar": True}}))
        self.assertTrue(any("antwortet nicht" in m["text"] for m in stoerungen.aktuell(self.d, self.t)))
        self.assertFalse(any("antwortet nicht" in m["text"] for m in stoerungen.aktuell(self.d, self.t + 600)))


if __name__ == "__main__":
    unittest.main()
