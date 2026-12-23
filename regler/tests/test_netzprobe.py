import json
import os
import tempfile
import time
import unittest
import unittest.mock

from emm.betrieb import eebus_start
from emm.kern import eebus_konfig, netzgrenze, netzprobe, netzschalten, stoerungen
from emm.migration import m0003_eebus_dienst as m3

T = 1_800_000_000.0


class Basis(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.d = self.ordner.name

    def schreibe(self, ordner, name, inhalt):
        os.makedirs(os.path.join(self.d, ordner), exist_ok=True)
        with open(os.path.join(self.d, ordner, name), "w", encoding="utf-8") as f:
            json.dump(inhalt, f)


class Probe(Basis):
    def test_laeuft_ab_und_ist_begrenzt(self):
        netzprobe.starten(self.d, 4200, 5, t=T)
        self.assertEqual(netzgrenze.grenze_lesen(self.d, T + 10)[0], 4200)
        self.assertIsNone(netzgrenze.grenze_lesen(self.d, T + 301)[0])
        for w, m in ((4200, 16), (4200, 0), (-1, 5), (True, 5), (float("nan"), 5), ("4200", 5), (4200, None)):
            with self.assertRaises(ValueError):
                netzprobe.starten(self.d, w, m, t=T)
        netzprobe.beenden(self.d)
        netzprobe.beenden(self.d)
        self.assertIsNone(netzprobe.stand(self.d, T + 10))

    def test_eine_datei_mit_weit_entferntem_ende_zaehlt_nicht(self):
        self.schreibe("konfig", "netzprobe.json", {"grenze_w": 0, "bis": T + 10 ** 6})
        self.assertIsNone(netzprobe.stand(self.d, T))

    def test_kann_eine_echte_vorgabe_nicht_lockern(self):
        self.schreibe("konfig", "eebus.json", {"an": True, "failsafe_w": 4200})
        self.schreibe("bericht", "eebus_lpc.json", {"version": 1, "stand": T, "zustand": "gefuehrt", "grenze_w": 1000, "gueltig_bis": None, "failsafe_w": 4200})
        netzprobe.starten(self.d, 9000, 5, t=T)
        self.assertEqual(netzgrenze.grenze_lesen(self.d, T)[0], 1000)


class Stoerungen(Basis):
    def texte(self, t=None):
        return " | ".join(m["text"] for m in stoerungen.aktuell(self.d, t))

    def test_nichts_eingerichtet_nichts_zu_melden(self):
        self.assertEqual(stoerungen.aktuell(self.d), [])

    def test_dienst_weg_und_steuerbox_weg(self):
        t = time.time()
        self.schreibe("konfig", "eebus.json", {"an": True, "failsafe_w": 4200})
        self.assertIn("EEBUS-Dienst läuft nicht", self.texte(t))
        self.schreibe("bericht", "eebus_lpc.json", {"version": 1, "stand": t, "zustand": "failsafe", "grenze_w": 4200, "gueltig_bis": None, "failsafe_w": 4200})
        eebus_konfig.melde(self.d, "zustand", status={"zustand": "failsafe"})
        self.assertRegex(self.texte(t), r"Keine Verbindung zur Steuerbox seit \d\d\.\d\d\. \d\d:\d\d, es gilt der Ersatzwert")

    def test_probe_abgeschaltet_automatik_weg_und_fehlschlag(self):
        t = time.time()
        netzprobe.starten(self.d, 4200, 5, t=t)
        netzschalten.schalten_setzen(self.d, True)
        netzgrenze.geraet_setzen(self.d, {"name": "Boiler", "kategorie": "waermepumpe", "stellweg": "ein_aus", "steuve": True, "anschluss_w": 6000, "last": None})
        self.schreibe("bericht", "netzschalten_zustand.json", {"aus": {"l1": {"t": t, "name": "Boiler", "zurueck": True}}})
        netzschalten._protokoll(self.d, t, art="AUS", name="Ofen", ok=False, fehler="x")
        text = self.texte(t)
        for teil in ("Probe-Begrenzung auf 4200 W", "ausgeschaltet: Boiler", "Lastautomatik läuft nicht", "Ofen ließ sich um"):
            self.assertIn(teil, text)
        self.assertNotIn("Der Netzbetreiber begrenzt", text)          # eine Probe ist keine Vorgabe des Netzbetreibers


class Start(unittest.TestCase):
    def test_passendes_programm_oder_warten(self):
        self.assertIsNone(eebus_start.programm("riscv64"))
        aufrufe = []
        with unittest.mock.patch.object(eebus_start, "programm", return_value="/x/emm-eebus-arm64"):
            eebus_start.main(["--daten", "/d"], ausfuehren=lambda p, a: aufrufe.append((p, a)))
        self.assertEqual(aufrufe, [("/x/emm-eebus-arm64", ["/x/emm-eebus-arm64", "-daten", "/d"])])


class Migration(unittest.TestCase):
    def lauf(self, gui_an):
        befehle = []

        def fn(*a):
            befehle.append(a[1:])
            return type("R", (), {"returncode": 0, "stdout": "enabled\n" if gui_an else "", "stderr": ""})()

        erg = m3.schritt("/etc/emm", "/d", lauf=fn, ausgabe=lambda x: None)
        return erg, befehle

    def test_nur_auf_laufender_anlage_einschalten(self):
        self.assertEqual(self.lauf(False), (False, [("is-enabled", "emm-gui.service")]))
        self.assertEqual(self.lauf(True)[1][-1], ("enable", "--now", "emm-eebus.service"))
        self.assertFalse(m3.schritt("/tmp/x/etc/emm", "/d"))


if __name__ == "__main__":
    unittest.main()
