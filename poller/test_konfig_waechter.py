import datetime, glob, json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import konfig_waechter as k

HIER = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HIER, "..", "geraeteschicht", "profile")
T0 = 1_800_000_000.0


class Geraet:
    """Schreibt wie ein Abfrager Zeilen in die poll-Datei; Register 0x008B bis 0x01FF mit Werten."""
    def __init__(self, daten, name="hybrid"):
        self.daten, self.name = daten, name
        self.reg = {a: 0 for a in range(0x0080, 0x0200)}
        self.reg[0x008B] = 0
        self.reg[0x0093] = 6400
        self.reg[0x0094] = 22
        os.makedirs(os.path.join(daten, "poll"), exist_ok=True)

    def runde(self, t, bloecke=None, nur_fehler=()):
        tag = datetime.datetime.fromtimestamp(t).date().isoformat()
        with open(os.path.join(self.daten, "poll", "%s_%s.jsonl" % (self.name, tag)), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": "x", "ts": t, "dev": self.name, "fc": 4, "addr": 0, "n": 12, "regs": [0] * 12}) + "\n")     # Messblock dazwischen
            for fc, a, n in (bloecke or k.BLOECKE):
                if (fc, a, n) in nur_fehler:
                    f.write(json.dumps({"t": "x", "ts": t, "dev": self.name, "fc": fc, "addr": a, "n": n, "fehler": "keine Antwort"}) + "\n")
                    continue
                f.write(json.dumps({"t": "x", "ts": t, "dev": self.name, "fc": fc, "addr": a, "n": n, "regs": [self.reg[a + i] for i in range(n)]}) + "\n")


class TestWaechter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.g = Geraet(self.d)
        self.t = T0
        self.w = k.Waechter(self.d, "hybrid", uhr=lambda: self.t)

    def tearDown(self):
        self.tmp.cleanup()

    def lauf(self, minuten=1, **kw):
        self.t += 60 * minuten
        self.g.runde(self.t - 5, **kw)
        return self.w.zyklus()

    def stand(self):
        with open(os.path.join(self.d, "konfig", "einstellungen_hybrid.json"), encoding="utf-8") as f:
            return json.load(f)

    def aenderungen(self):
        z = []
        for p in glob.glob(os.path.join(self.d, "bericht", "einstellungen_aenderungen_*.jsonl")):
            with open(p, encoding="utf-8") as f:
                z += [json.loads(x) for x in f if x.strip()]
        return z

    def test_erster_lauf_legt_stand_an_ohne_meldung(self):
        aend, fehlend = self.lauf()
        self.assertEqual((aend, fehlend), ([], []))
        s = self.stand()["register"]
        self.assertEqual(len(s), len(k.ABGEDECKT))
        self.assertEqual(s["0x0093"], 6400)
        self.assertEqual(self.aenderungen(), [])

    def test_aenderung_wird_protokolliert(self):
        self.lauf()
        self.g.reg[0x0093] = 6656
        aend, _ = self.lauf()
        self.assertEqual(len(aend), 1)
        e = self.aenderungen()[0]
        self.assertEqual((e["geraet"], e["adresse"], e["alt"], e["neu"]), ("hybrid", "0x0093", 6400, 6656))
        self.assertIn("Min SOC", e["name"])
        self.assertEqual(self.stand()["register"]["0x0093"], 6656)

    def test_arbeitsmodus_aus_jeder_runde(self):
        self.lauf()
        self.g.reg[0x008B] = 2
        aend, _ = self.lauf(bloecke=[(3, 0x008B, 1)])                    # nur der Block der Runde, die Einstellungsblöcke kommen seltener
        self.assertEqual([(e["adresse"], e["neu"]) for e in aend], [("0x008B", 2)])

    def test_ohne_aenderung_wird_nichts_geschrieben(self):
        self.lauf()
        pfad = os.path.join(self.d, "konfig", "einstellungen_hybrid.json")
        m = os.path.getmtime(pfad)
        os.utime(pfad, (m - 100, m - 100))
        for _ in range(4):
            self.assertEqual(self.lauf()[0], [])
        self.assertAlmostEqual(os.path.getmtime(pfad), m - 100, places=2)
        self.assertEqual(self.aenderungen(), [])
        self.lauf(minuten=62)                                            # stündlicher Stempel
        self.assertGreater(os.path.getmtime(pfad), m - 50)

    def test_staendig_springendes_register_wird_gedaempft(self):
        self.lauf()
        gemeldet = 0
        for i in range(1, 30):
            self.g.reg[0x00A5] = i
            gemeldet += len(self.lauf()[0])
        self.assertLessEqual(gemeldet, k.UNRUHIG_MAX + 1)

    def test_fehlender_block_behaelt_alte_werte_ohne_meldung(self):
        self.lauf()
        self.g.reg[0x00A5] = 99
        aend, fehlend = self.lauf(minuten=10, nur_fehler={(3, 0x00A0, 25)})            # die letzte gute Zeile ist älter als MAX_ALTER_S
        self.assertEqual(aend, [])
        self.assertEqual(fehlend, ["0x00A0"])
        self.assertEqual(self.w.werte[0x00A5], 0)

    def test_alte_zeilen_gelten_nicht(self):
        self.g.runde(self.t - 1000)
        aend, fehlend = self.w.zyklus()
        self.assertEqual(len(fehlend), len(k.BLOECKE))
        self.assertFalse(os.path.exists(os.path.join(self.d, "konfig", "einstellungen_hybrid.json")))

    def test_neustart_vergleicht_mit_gespeichertem_stand(self):
        self.lauf()
        self.g.reg[0x008B] = 2
        w2 = k.Waechter(self.d, "hybrid", uhr=lambda: self.t)
        self.t += 600
        self.g.runde(self.t - 5)
        aend, _ = w2.zyklus()
        self.assertEqual(len(aend), 1)
        self.assertIn("beim Start gefunden", aend[0]["hinweis"])

    def test_alter_stand_aus_dongle_zeiten_wird_auf_beobachtete_register_gekuerzt(self):
        os.makedirs(os.path.join(self.d, "konfig"))
        with open(os.path.join(self.d, "konfig", "einstellungen_hybrid.json"), "w", encoding="utf-8") as f:
            json.dump({"register": {"0x0000": 5, "0x0093": 6400}}, f)
        w2 = k.Waechter(self.d, "hybrid", uhr=lambda: self.t)
        self.assertEqual(w2.werte, {0x0093: 6400})

    def test_pi_schreibvorgang_wird_erkannt_uhrenabgleich_nicht(self):
        self.lauf()
        os.makedirs(os.path.join(self.d, "bericht"), exist_ok=True)
        tag = datetime.datetime.fromtimestamp(T0 + 60).date().isoformat()
        with open(os.path.join(self.d, "bericht", "schreiblog_%s.jsonl" % tag), "w", encoding="utf-8") as f:
            f.write(json.dumps({"t": T0 + 40, "geraet": "hybrid", "adresse": "0x0061", "wert": 26, "ok": True, "quelle": "rs485_einstellung.py"}) + "\n")
            f.write(json.dumps({"t": T0 + 50, "geraet": "hybrid", "adresse": "0x0085", "wert": None, "ok": True, "quelle": "uhr_taeglich.py"}) + "\n")
        self.g.reg[0x0093] = 6656
        self.lauf()
        self.assertEqual(self.aenderungen()[0]["pi_schrieb_vor_s"], 80)       # 120 - 40, nicht 120 - 50

    def test_kein_netzwerk_und_kein_senden_im_code(self):
        quelle = open(os.path.join(HIER, "konfig_waechter.py"), encoding="utf-8").read()
        for verboten in ("import socket", "create_connection", "sendall", "os.write", "termios", "502"):
            self.assertNotIn(verboten, quelle)


class TestProfile(unittest.TestCase):
    def test_beobachtete_bloecke_stehen_in_den_profilen_mit_intervall(self):
        import tomllib
        for name in ("solax-x3-hybrid-g4.toml", "solax-x3-hyb-g4-pro.toml"):
            with open(os.path.join(PROFILE, name), "rb") as f:
                p = tomllib.load(f)
            vorhanden = {(b["fc"], b["start"], b["anzahl"]): b.get("alle_s") for b in p["block"]}
            for blk in k.BLOECKE:
                self.assertIn(blk, vorhanden, "%s: Block %s fehlt" % (name, blk))
                if blk != (3, 0x008B, 1):
                    self.assertEqual(vorhanden[blk], 60, "%s: %s ohne alle_s = 60" % (name, blk))
                else:
                    self.assertIsNone(vorhanden[blk])                         # der Arbeitsmodus wird in jeder Runde gelesen


if __name__ == "__main__":
    unittest.main()
