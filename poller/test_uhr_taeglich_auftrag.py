"""Der Tagesdienst stellt die Uhr über den Kommunikator, wenn der die Leitung besitzt und Schreiben freigegeben ist. Beide Seiten arbeiten wirklich zusammen
(der echte Kommunikator mit Scheinbus und dem Treiber `solax`, das echte Werkzeug als Absender). Nur Linux (das Werkzeug importiert termios)."""
import datetime, json, os, sys, tempfile, threading, time, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
sys.path.insert(0, os.path.join(HIER, "..", "regler"))

LINUX = sys.platform != "win32"
if LINUX:
    import kommunikator_auftrag as ka
    import uhr_taeglich as ut
    from emm.betrieb import kommunikator as km
    from emm.transport.rs485 import BusFehler

PROFILE = os.path.join(HIER, "..", "geraeteschicht", "profile")


class Scheinbus:
    def __init__(self, abw=-20.0):
        self.abw, self.geschrieben = abw, []

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        t = datetime.datetime.now() + datetime.timedelta(seconds=self.abw)
        return [t.second, t.minute, t.hour, t.day, t.month, t.year % 100] if (fc, start) == (3, 0x85) else [0] * anzahl

    def schreiben(self, adresse, rahmen, timeout=1.0):
        self.geschrieben.append(bytes(rahmen))
        self.abw = 0.5

    def schreiben_fc6(self, *a, **k):
        raise AssertionError("kein Entsperren erwartet")


@unittest.skipUnless(LINUX, "braucht termios")
class UhrUeberKommunikator(unittest.TestCase):
    def _dienst(self, bus, schreiben=True):
        self.lauf, out, self.daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        g = {"name": "hybrid", "adresse": 1, "treiber": "solax", "pause_s": 0.1, "profil": os.path.join(PROFILE, "solax-x3-hybrid-g4.toml")}
        k = km.konfig_aus_dict({"port": "/dev/null", "geraet": [g], "out": out, "lauf": self.lauf, "daten": self.daten, "schreiben": schreiben})
        self.kom = km.Kommunikator(k, bus)
        self.kom.name = "test-rs485-01"
        self.t = threading.Thread(target=self.kom.lauf, daemon=True)
        self.t.start()
        for _ in range(100):                                        # warten, bis Ordner und Status da sind
            self.kom.status_schreiben(erzwingen=True)
            if os.path.exists(os.path.join(self.lauf, "status.json")):
                break
            time.sleep(0.05)
        self.addCleanup(lambda: (self.kom.halt.set(), self.t.join(3)))

    def test_stelle_schickt_auftrag_und_protokolliert(self):
        bus = Scheinbus()
        self._dienst(bus)
        orig = ka.lauf_fuer
        ka.lauf_fuer = lambda geraet, **k: self.lauf
        try:
            erg = ut.stelle("hybrid", "/dev/null", 19200, self.daten, None, True)
        finally:
            ka.lauf_fuer = orig
        self.assertEqual(erg["weg"], "kommunikator")
        self.assertEqual(erg["telegramm_status"], "ok")
        self.assertIn("gestellt", erg["ergebnis"])
        self.assertLess(abs(erg["abweichung_vorher_s"] + 20), 2)
        self.assertEqual(len(bus.geschrieben), 1)

    def test_kleine_abweichung_nicht_noetig(self):
        bus = Scheinbus(abw=-1.0)
        self._dienst(bus)
        orig = ka.lauf_fuer
        ka.lauf_fuer = lambda geraet, **k: self.lauf
        try:
            erg = ut.stelle("hybrid", "/dev/null", 19200, self.daten, None, True)
        finally:
            ka.lauf_fuer = orig
        self.assertEqual(erg["ergebnis"], "nicht nötig")
        self.assertEqual(bus.geschrieben, [])

    def test_lauf_fuer_nur_bei_freigegebenem_schreiben_und_frischem_status(self):
        konfdir = tempfile.mkdtemp()
        with open(os.path.join(konfdir, "test-rs485-01.toml"), "w") as f:
            f.write('port = "/dev/null"\n[[geraet]]\nname = "hybrid"\nprofil = "x"\n')
        basis = tempfile.mkdtemp()
        lauf = os.path.join(basis, "test-rs485-01")
        os.makedirs(lauf)

        def status(ts, erlaubt):
            with open(os.path.join(lauf, "status.json"), "w") as f:
                json.dump({"ts": ts, "schreiben_erlaubt": erlaubt}, f)
        self.assertIsNone(ka.lauf_fuer("hybrid", basis, konfdir))                  # keine Statusdatei: Dienst läuft nicht
        status(time.time(), False)
        self.assertIsNone(ka.lauf_fuer("hybrid", basis, konfdir))                  # Schreiben nicht freigegeben
        status(time.time() - 60, True)
        self.assertIsNone(ka.lauf_fuer("hybrid", basis, konfdir))                  # Status veraltet
        status(time.time(), True)
        self.assertEqual(ka.lauf_fuer("hybrid", basis, konfdir), lauf)
        self.assertIsNone(ka.lauf_fuer("pro", basis, konfdir))                     # anderes Gerät

    def test_ohne_antwort_wird_nicht_selbst_gesendet(self):
        lauf = tempfile.mkdtemp()
        for u in ("schreiben", "antworten", "auftraege"):
            os.makedirs(os.path.join(lauf, u))
        orig_senden, orig_lauf = ka.senden, ka.lauf_fuer
        ka.lauf_fuer = lambda geraet, **k: lauf
        ka.senden = lambda *a, **k: (_ for _ in ()).throw(TimeoutError("test"))
        try:
            erg = ut.stelle("hybrid", "/dev/null", 19200, tempfile.mkdtemp(), None, True)
        finally:
            ka.senden, ka.lauf_fuer = orig_senden, orig_lauf
        self.assertIn("antwortet nicht", erg["ergebnis"])
        self.assertNotIn("telegramm_status", erg)


if __name__ == "__main__":
    unittest.main()
