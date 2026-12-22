"""Verbindungen, Helfer (root): mit Attrappe für systemctl, in einem Wegwerf-Ordner. Es wird nie ein echter Befehl ausgeführt."""
import json
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
sys.path.insert(0, os.path.join(HIER, "..", "regler"))

import emm_verbindungen as ev                                    # noqa: E402
from emm.kern import treiberregister, verbindungen as v          # noqa: E402


def adapter(aid):
    return {"id": aid, "name": "x", "treiber": "FTDI", "port": "/dev/serial/by-id/usb-FTDI_X_%s-if00-port0" % aid, "real": "/dev/tty-%s" % aid}


def wr(art, aid, baud=19200):
    return {"schluessel": "SN-%s" % art, "name": art, "art": art, "transport": {"art": "rs485", "aktiv": True, "adapter": aid, "baud": baud, "adresse": 1}}


class Attrappe:
    def __init__(self):
        self.befehle = []
        self.rc = 0

    def __call__(self, args, timeout=60):
        self.befehle.append(list(args))
        return self.rc


class Helfer(unittest.TestCase):
    def setUp(self):
        treiberregister.lade_hersteller()
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.daten = os.path.join(self.t, "daten")
        os.makedirs(os.path.join(self.daten, "konfig"))
        self.ordner = os.path.join(self.t, "kommunikator")
        self.schalter = os.path.join(self.t, "verbindungen.json")
        self.protokoll = os.path.join(self.t, "log", "protokoll.log")
        self.adapter = [adapter("A1")]
        self.sc = Attrappe()
        self.zeit = [1000.0]

    def anlage(self, wechselrichter):
        with open(os.path.join(self.daten, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "standort": {"breite": None, "laenge": None}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": wechselrichter}, f)

    def an(self):
        with open(self.schalter, "w", encoding="utf-8") as f:
            json.dump({"aktiv": True}, f)

    def h(self):
        return ev.Verbindungen(daten=self.daten, ordner=self.ordner, schalter=self.schalter, protokoll=self.protokoll, sc=self.sc, adapter=lambda: self.adapter,
                               jetzt=lambda: self.zeit[0], takt_s=30)

    def dateien(self):
        return sorted(os.listdir(self.ordner)) if os.path.isdir(self.ordner) else []

    def test_ohne_schalter_geschieht_nichts(self):
        self.anlage([wr("hybrid", "A1")])
        self.assertEqual(self.h().durchlauf(), [])
        self.assertEqual((self.dateien(), self.sc.befehle), ([], []))

    def test_schalter_aus_oder_kaputt(self):
        self.anlage([wr("hybrid", "A1")])
        for inhalt in ('{"aktiv": false}', "kein json", '["x"]', '{"aktiv": "ja"}'):
            with open(self.schalter, "w") as f:
                f.write(inhalt)
            self.assertEqual(self.h().durchlauf(), [], inhalt)
        self.assertEqual(self.dateien(), [])

    def test_legt_datei_an_und_startet_dienst(self):
        self.an()
        self.anlage([wr("hybrid", "A1")])
        getan = self.h().durchlauf()
        self.assertEqual(len(getan), 1)
        name = getan[0][1]
        self.assertEqual(self.dateien(), [name + ".toml"])
        self.assertEqual(self.sc.befehle, [["enable", "--now", "emm-kommunikator@%s.service" % name]])
        with open(os.path.join(self.ordner, name + ".toml"), encoding="utf-8") as f:
            self.assertIn(adapter("A1")["port"], f.read())
        self.assertFalse(os.path.exists(os.path.join(self.ordner, name + ".toml.tmp")))
        if os.name != "nt":
            self.assertEqual(oct(os.stat(os.path.join(self.ordner, name + ".toml")).st_mode & 0o777), "0o644")
        with open(self.protokoll, encoding="utf-8") as f:
            self.assertIn("angelegt", f.read())

    def test_takt_und_idempotenz(self):
        self.an()
        self.anlage([wr("hybrid", "A1")])
        z = self.h()
        self.assertEqual(len(z.durchlauf()), 1)
        self.assertEqual(z.durchlauf(), [])                        # zu früh
        self.zeit[0] += 31
        self.assertEqual(z.durchlauf(), [])                        # nichts mehr zu tun
        self.assertEqual(len(self.sc.befehle), 1)

    def test_aenderung_startet_den_dienst_neu(self):
        self.an()
        self.anlage([wr("hybrid", "A1")])
        z = self.h()
        name = z.durchlauf()[0][1]
        self.anlage([wr("hybrid", "A1", baud=9600)])
        self.zeit[0] += 31
        self.assertEqual(z.durchlauf(), [("aendern", name)])
        self.assertEqual(self.sc.befehle[-1], ["restart", "emm-kommunikator@%s.service" % name])

    def test_entfernen_stoppt_zuerst_und_loescht_dann(self):
        self.an()
        self.anlage([wr("hybrid", "A1")])
        z = self.h()
        name = z.durchlauf()[0][1]
        self.anlage([])
        self.zeit[0] += 31
        self.assertEqual(z.durchlauf(), [("entfernen", name)])
        self.assertEqual(self.sc.befehle[-1], ["disable", "--now", "emm-kommunikator@%s.service" % name])
        self.assertEqual(self.dateien(), [])

    def test_abgesteckter_adapter_loescht_nichts(self):
        self.an()
        self.anlage([wr("hybrid", "A1")])
        z = self.h()
        z.durchlauf()
        self.adapter = []
        self.zeit[0] += 31
        self.assertEqual(z.durchlauf(), [])
        self.assertEqual(len(self.dateien()), 1)

    def test_fehlende_oder_kaputte_anlage_loescht_nichts(self):
        self.an()
        self.anlage([wr("hybrid", "A1")])
        z = self.h()
        z.durchlauf()
        os.remove(os.path.join(self.daten, "konfig", "anlage.json"))
        self.zeit[0] += 31
        self.assertEqual(z.durchlauf(), [])
        self.assertEqual(len(self.dateien()), 1)
        with open(os.path.join(self.daten, "konfig", "anlage.json"), "w") as f:
            f.write("{kaputt")
        self.zeit[0] += 31
        self.assertEqual(z.durchlauf(), [])
        self.assertEqual(len(self.dateien()), 1)

    def test_von_hand_angelegte_datei_bleibt(self):
        self.an()
        os.makedirs(self.ordner)
        hand = os.path.join(self.ordner, "hand.toml")
        with open(hand, "w") as f:
            f.write('transport = "rs485"\nport = "/dev/nirgendwo"\n')
        self.anlage([])
        self.h().durchlauf()
        self.assertTrue(os.path.exists(hand))
        self.assertEqual(self.sc.befehle, [])

    def _hand(self, name, port):
        os.makedirs(self.ordner, exist_ok=True)
        with open(os.path.join(self.ordner, name + ".toml"), "w") as f:
            f.write('transport = "rs485"\nport = "%s"\nbaud = 19200\n[[geraet]]\nname = "hybrid"\nprofil = "x"\n' % port.replace("\\", "/"))

    def test_umstieg_plan_nennt_nur_handdateien_am_gleichen_adapter(self):
        real = os.path.join(self.t, "ttyA1")
        self.adapter = [dict(adapter("A1"), real=os.path.realpath(real))]
        self._hand("solax-rs485-01", real)
        self._hand("anderer", os.path.join(self.t, "ttyX"))
        self.anlage([wr("hybrid", "A1")])
        plan = self.h().umstieg_plan()
        self.assertEqual([(x["name"], x["adapter"], x["alt_geraete"], x["neu_geraete"]) for x in plan], [("solax-rs485-01", "A1", ["hybrid"], ["hybrid"])])
        self.assertEqual(self.sc.befehle, [])                                   # der Plan ändert nichts

    def test_umsteigen_legt_alte_datei_beiseite_und_die_anlage_legt_neu_an(self):
        real = os.path.join(self.t, "ttyA1")
        self.adapter = [dict(adapter("A1"), real=os.path.realpath(real))]
        self._hand("solax-rs485-01", real)
        self.anlage([wr("hybrid", "A1")])
        h = self.h()
        with self.assertRaises(RuntimeError):                                    # ohne aktiven Abgleich bliebe der Adapter unbedient
            h.umsteigen()
        self.assertEqual(self.dateien(), ["solax-rs485-01.toml"])
        self.an()
        self.assertEqual(h.umsteigen(), ["solax-rs485-01"])
        self.assertTrue(os.path.exists(os.path.join(self.ordner, "umgestiegen", "solax-rs485-01.toml")))
        self.assertEqual(sorted(f for f in self.dateien() if f.endswith(".toml")), ["solax-rs485-01.toml"])        # jetzt die erzeugte Datei
        self.assertTrue(v.vorhandene(self.ordner)["solax-rs485-01"]["unsere"])
        self.assertEqual(self.sc.befehle[0], ["disable", "--now", "emm-kommunikator@solax-rs485-01.service"])
        self.assertIn(["enable", "--now", "emm-kommunikator@solax-rs485-01.service"], self.sc.befehle)

    def test_umstieg_uebernimmt_die_schreibfreigabe(self):
        real = os.path.join(self.t, "ttyA1")
        self.adapter = [dict(adapter("A1"), real=os.path.realpath(real))]
        self._hand("solax-rs485-01", real)
        with open(os.path.join(self.ordner, "solax-rs485-01.toml"), "a") as f:
            pass
        os.rename(os.path.join(self.ordner, "solax-rs485-01.toml"), os.path.join(self.ordner, "x.tmp"))
        with open(os.path.join(self.ordner, "x.tmp")) as f:
            text = f.read()
        with open(os.path.join(self.ordner, "solax-rs485-01.toml"), "w") as f:
            f.write(text.replace('baud = 19200', 'baud = 19200\nschreiben = true'))
        os.remove(os.path.join(self.ordner, "x.tmp"))
        self.anlage([wr("hybrid", "A1")])
        self.an()
        h = self.h()
        self.assertTrue(h.umstieg_plan()[0]["schreiben"])
        h.umsteigen()
        with open(self.schalter) as f:
            self.assertEqual(json.load(f), {"aktiv": True, "schreiben": ["A1"]})
        neu = v.vorhandene(self.ordner)["solax-rs485-01"]
        self.assertTrue(neu["unsere"] and neu["schreiben"])
        self.assertIn("schreiben = true", neu["text"])
        self.h().durchlauf()                                                      # kein ständiges Umschreiben
        self.assertEqual(v.vorhandene(self.ordner)["solax-rs485-01"]["text"], neu["text"])

    def test_adapter_liste_ergaenzt_das_erkannte_geraet(self):
        h = ev.Verbindungen(daten=self.daten, ordner=self.ordner, schalter=self.schalter, protokoll=self.protokoll, sc=self.sc)         # ohne Attrappe für die Adapter
        orig_l, orig_s = ev.ad.adapter_liste, ev.ad.status
        self.addCleanup(setattr, ev.ad, "adapter_liste", orig_l)
        self.addCleanup(setattr, ev.ad, "status", orig_s)
        ev.ad.adapter_liste = lambda *a, **k: [adapter("Z1"), adapter("A1")]
        ev.ad.status = lambda daten, **k: [{"id": "Z1", "gerat": {"art": "zaehler", "baud": 9600, "adresse": 1}}, {"id": "A1", "gerat": None}]
        liste = h.adapter_liste()
        self.assertEqual([(x["id"], bool(x["gerat"])) for x in liste], [("Z1", True), ("A1", False)])
        ev.ad.status = lambda daten, **k: 1 / 0                                    # Erkennung kaputt: Adapter bleiben, nur ohne Gerät
        self.assertEqual([x["gerat"] for x in h.adapter_liste()], [None, None])

    def test_dienst_startet_nicht_wird_protokolliert(self):
        self.an()
        self.anlage([wr("hybrid", "A1")])
        self.sc.rc = 1
        self.h().durchlauf()
        with open(self.protokoll, encoding="utf-8") as f:
            self.assertIn("Dienst startet nicht", f.read())

    def test_hinweise_werden_nur_bei_aenderung_protokolliert(self):
        self.an()
        self.anlage([wr("hybrid", "A9")])                           # Adapter nicht gesteckt
        z = self.h()
        z.durchlauf()
        self.zeit[0] += 31
        z.durchlauf()
        with open(self.protokoll, encoding="utf-8") as f:
            self.assertEqual(f.read().count("nicht gesteckt"), 1)


if __name__ == "__main__":
    unittest.main()
