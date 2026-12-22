import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import geraetesuche as gs


class Auswahl(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)

    def test_standard_speichern_und_ungueltig(self):
        self.assertEqual(gs.lade_auswahl(self.t.name), gs.STANDARD)
        r = gs.speichere_auswahl(self.t.name, {"dtu": False, "shelly": False})
        self.assertEqual((r["dtu"], r["shelly"], r["usb"]), (False, False, True))
        self.assertEqual(gs.lade_auswahl(self.t.name), r)                       # bleibt für die nächste Suche
        for schlecht in ({"gibtsnicht": True}, {"dongle": True}, {"usb": "ja"}, "x", None):
            with self.assertRaises(gs.SuchFehler):
                gs.speichere_auswahl(self.t.name, schlecht)


class Ablauf(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.reihenfolge = []
        self.alt = (gs._usb, gs._shelly, gs._modbus_und_dtu)
        gs._usb = lambda d: self.reihenfolge.append("usb") or "1 Adapter"
        gs._shelly = lambda d: self.reihenfolge.append("shelly") or (_ for _ in ()).throw(RuntimeError("kaputt"))
        gs._modbus_und_dtu = lambda d, m, t: self.reihenfolge.append("modbus%s%s" % (int(m), int(t))) or "ok"
        self.addCleanup(lambda: (setattr(gs, "_usb", self.alt[0]), setattr(gs, "_shelly", self.alt[1]), setattr(gs, "_modbus_und_dtu", self.alt[2])))

    def _fertig(self):
        for _ in range(100):
            if not gs.status(self.t.name)["laeuft"]:
                return gs.status(self.t.name)
            time.sleep(0.05)
        self.fail("Suche endet nicht")

    def test_nacheinander_nur_angehakte_ein_fehler_stoppt_nicht(self):
        gs.speichere_auswahl(self.t.name, {"dtu": True, "modbus": False})
        self.assertTrue(gs.starten(self.t.name))
        s = self._fertig()
        self.assertEqual(self.reihenfolge, ["usb", "shelly", "modbus01"])             # OpenDTU allein: Durchgang ohne Modbus
        self.assertEqual([(x["id"], x["zustand"]) for x in s["schritte"]], [("usb", "fertig"), ("shelly", "fehler"), ("dtu", "fertig")])
        self.assertIn("kaputt", s["schritte"][1]["text"])

    def test_modbus_und_dtu_in_einem_durchgang(self):
        gs.speichere_auswahl(self.t.name, {"usb": False, "shelly": False})
        gs.starten(self.t.name)
        self._fertig()
        self.assertEqual(self.reihenfolge, ["modbus11"])                              # die WLAN-Dongles findet der Modbus-Durchgang selbst

    def test_nichts_angehakt_ist_ein_fehler(self):
        gs.speichere_auswahl(self.t.name, {k: False for k, _ in gs.ARTEN})
        with self.assertRaises(gs.SuchFehler):
            gs.starten(self.t.name)

    def test_zweiter_start_waehrend_der_suche(self):
        import threading
        frei = threading.Event()
        gs._usb = lambda d: frei.wait(5) and "x"
        gs.speichere_auswahl(self.t.name, {"shelly": False, "modbus": False, "dtu": False})
        self.assertTrue(gs.starten(self.t.name))
        self.assertFalse(gs.starten(self.t.name))
        frei.set()
        self._fertig()


if __name__ == "__main__":
    unittest.main()
