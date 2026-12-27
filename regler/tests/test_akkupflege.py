"""Akkupflege: die Regeln (`kern.akkupflege`), der Ladeschalter des Victron GX und das Zusammenspiel im Modbus-Kommunikator. Geschaltet wird nur an Attrappen."""
import json
import os
import struct
import tempfile
import unittest
from unittest import mock

from emm.kern import akkupflege as ap
from emm.kern import stoerungen
from emm.hersteller.gavazzi import lesen
from emm.hersteller.victron import laden
from emm.transport import modbus_tcp

T0 = 1_800_000_000.0


class Schalter:
    def __init__(self, stand=11):
        self.wert, self.kaputt, self.geschrieben = stand, False, []

    def _geht(self):
        if self.kaputt:
            raise OSError("weg")

    def stand(self):
        self._geht()
        return self.wert

    def ist_an(self):
        self._geht()
        return self.wert == 9

    def an(self):
        self._geht()
        self.wert = 9
        self.geschrieben.append(9)

    def aus(self, vorher):
        if self.ist_an():
            self.wert = vorher
            self.geschrieben.append(vorher)


def akku(schalter, v=52.0, a=30.0, zelle=3.3, **kw):
    werte = dict(v=v, a=a, installiert_ah=280.0, zellen=16.0, **kw)
    return {"schluessel": "k1", "name": "Akku", "gruppe": "gx", "werte": werte, "grenzen": {"ladeschluss_v": 55.2, "zelle_max_v": zelle}, "schalter": schalter,
            "zugang": {"ip": "192.0.2.10"}}


class Basis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.daten = self.tmp.name
        self.s = Schalter()

    def an(self, tage=30):
        ap.einstellungen_speichern(self.daten, {"aktiv": True, "tage": tage})

    def runde(self, t, akkus=None):
        return ap.runde(self.daten, [akku(self.s)] if akkus is None else akkus, T0 + t, lambda z: self.s, melde=lambda s: None)


class Regeln(Basis):
    def test_voll_nach_spannung_und_strom_nicht_nach_prozent(self):
        self.assertTrue(ap.voll_jetzt({"v": 55.0, "a": 4.0, "installiert_ah": 280.0, "soc": 40}, 55.2))
        self.assertFalse(ap.voll_jetzt({"v": 55.0, "a": 30.0, "installiert_ah": 280.0, "soc": 100}, 55.2))
        self.assertFalse(ap.voll_jetzt({"v": 53.5, "a": 1.0, "installiert_ah": 280.0, "soc": 100}, 55.2))
        self.assertFalse(ap.voll_jetzt({"v": 55.0, "a": -10.0}, 55.2))

    def test_ab_werk_aus_merkt_aber_die_vollladung(self):
        for t in (0, 900, 1800):
            z = self.runde(t, [akku(self.s, v=55.1, a=2.0)])
        self.assertEqual(z["akkus"]["k1"]["zuletzt_voll"], T0 + 1800)
        self.assertEqual(self.s.geschrieben, [])

    def test_voll_ladung_und_zurueck(self):
        self.an()
        z = self.runde(0)
        self.assertEqual(self.s.geschrieben, [9])
        self.assertEqual(z["ladungen"]["gx"]["vorher"], 11)
        self.runde(3600, [akku(self.s, v=55.1, a=3.0)])
        z = self.runde(3600 + 1800, [akku(self.s, v=55.1, a=2.0)])
        self.assertEqual(self.s.geschrieben, [9, 11])
        self.assertEqual(z["ladungen"], {})
        self.assertEqual(z["letzte"]["gx"]["grund"], "voll")
        self.runde(6000)                                         # gerade voll gewesen: kein neuer Start
        self.assertEqual(self.s.geschrieben, [9, 11])
        self.runde(5400 + 31 * ap.TAG_S)
        self.assertEqual(self.s.geschrieben, [9, 11, 9])

    def test_senkt_das_bms_die_spannung_zaehlt_die_hoechste(self):
        self.runde(0)
        a = akku(self.s, v=53.4, a=1.0)
        a["grenzen"]["ladeschluss_v"] = 53.6
        z = self.runde(10, [a])
        self.assertNotIn("voll_seit", z["akkus"]["k1"])

    def test_laeuft_nach_neustart_weiter_und_ausschalten_stellt_zurueck(self):
        self.an()
        self.runde(0)
        self.runde(5000)                                         # der Zustand kommt jedes Mal von der Platte
        self.assertEqual(self.s.geschrieben, [9])
        ap.einstellungen_speichern(self.daten, {"aktiv": False, "tage": 30})
        self.runde(5010)
        self.assertEqual(self.s.geschrieben, [9, 11])

    def test_von_hand_geaendert_bleibt_stehen(self):
        self.an()
        self.runde(0)
        self.s.wert = 10
        z = self.runde(100)
        self.assertEqual(z["letzte"]["gx"]["grund"], "am Gerät von Hand geändert")
        self.runde(200)
        self.assertEqual(self.s.geschrieben, [9])

    def test_von_hand_eingeschaltet_wird_nicht_angefasst(self):
        self.an()
        self.s.wert = 9
        z = self.runde(0)
        self.assertEqual((z["ladungen"], self.s.geschrieben), ({}, []))

    def test_abbruch_bei_zu_hoher_zelle_und_nach_zeit(self):
        self.an()
        self.runde(0)
        z = self.runde(100, [akku(self.s, v=55.0, a=20.0, zelle=3.65)])
        self.assertEqual(z["letzte"]["gx"]["grund"], "Spannung zu hoch")
        self.runde(200)
        self.assertEqual(self.s.geschrieben, [9, 11])
        self.runde(200 + 8 * ap.TAG_S)
        self.runde(300 + 8 * ap.TAG_S)                                          # 30 A an 280 Ah: 16 Stunden
        self.assertIn("gx", self.runde(200 + 8 * ap.TAG_S + 15 * 3600)["ladungen"])
        z = self.runde(200 + 8 * ap.TAG_S + 16 * 3600)
        self.assertEqual(z["letzte"]["gx"]["grund"], "nach 16 Stunden nicht voll")
        self.assertEqual(self.s.geschrieben, [9, 11, 9, 11])

    def test_grosser_akku_darf_laenger_hoechstens_48_stunden(self):
        def gross(ah, strom):
            a = akku(self.s, a=strom)
            a["werte"]["installiert_ah"] = ah
            return [a]
        self.an()
        self.runde(0)
        self.runde(100, gross(560.0, 30.0))
        self.assertIn("gx", self.runde(29 * 3600, gross(560.0, 30.0))["ladungen"])
        self.assertEqual(self.runde(31 * 3600, gross(560.0, 30.0))["letzte"]["gx"]["grund"], "nach 30 Stunden nicht voll")
        self.runde(9 * ap.TAG_S)
        self.runde(9 * ap.TAG_S + 100, gross(2000.0, 10.0))
        self.assertEqual(self.runde(9 * ap.TAG_S + 48 * 3600, gross(2000.0, 10.0))["letzte"]["gx"]["grund"], "nach 48 Stunden nicht voll")

    def test_nicht_lesbar_oder_verschwunden_stellt_nach_10_minuten_zurueck(self):
        self.an()
        self.runde(0)
        self.runde(100, [])
        self.assertEqual(self.s.geschrieben, [9])
        self.runde(100 + ap.NICHT_LESBAR_S, [])
        self.assertEqual(self.s.geschrieben, [9, 11])

    def test_schreibfehler_beim_zurueckstellen_wird_wiederholt(self):
        self.an()
        self.runde(0)
        ap.einstellungen_speichern(self.daten, {"aktiv": False, "tage": 30})
        self.s.kaputt = True
        z = self.runde(100)
        self.assertIn("gx", z["ladungen"])
        self.s.kaputt = False
        self.runde(110)
        self.assertEqual(self.s.geschrieben, [9, 11])

    def test_ohne_schalter_nur_merken(self):
        self.an()
        z = self.runde(0, [akku(None)])
        self.assertEqual(z["ladungen"], {})
        self.assertFalse(ap.anzeige(self.daten, T0)["akkus"][0]["schaltbar"])

    def test_einstellungen_werden_geprueft(self):
        for falsch in ({"aktiv": "ja", "tage": 30}, {"aktiv": True, "tage": 3}, {"aktiv": True, "tage": None}):
            with self.assertRaises(ValueError):
                ap.einstellungen_speichern(self.daten, falsch)
        self.assertEqual(ap.einstellungen(self.daten), {"aktiv": False, "tage": 30, "auftrag": 0, "art": "netz"})
        self.assertTrue(os.path.isdir(self.daten))


class VonHand(Basis):
    def test_auch_ohne_automatik_und_wieder_beenden(self):
        with self.assertRaises(ValueError):
            ap.auftrag(self.daten, True, T0)                       # noch kein Akku bekannt
        self.runde(0)
        meldung = stoerungen.aktuell(self.daten, T0)
        self.assertEqual(meldung, [])
        ap.auftrag(self.daten, True, T0 + 5)
        self.assertEqual(stoerungen.aktuell(self.daten, T0 + 6)[0]["vollladen"], "stopp")
        self.runde(10)
        self.runde(100)
        self.assertEqual(self.s.geschrieben, [9])
        ap.auftrag(self.daten, False, T0 + 200)
        z = self.runde(200)
        self.assertEqual(z["letzte"]["gx"]["grund"], "von Hand beendet")
        self.runde(300)
        self.assertEqual(self.s.geschrieben, [9, 11])

    def test_fertig_geladener_auftrag_startet_nicht_neu(self):
        self.runde(0)
        ap.auftrag(self.daten, True, T0)
        self.runde(10)
        self.runde(100, [akku(self.s, v=55.1, a=2.0)])
        self.runde(100 + 1800, [akku(self.s, v=55.1, a=2.0)])
        self.runde(2500)
        self.assertEqual(self.s.geschrieben, [9, 11])

    def test_alter_auftrag_verfaellt(self):
        self.runde(0)
        ap.auftrag(self.daten, True, T0)
        self.runde(ap.AUFTRAG_GILT_S + 10)
        self.assertEqual(self.s.geschrieben, [])


class SperrSchalter(Schalter):
    gesperrt = False

    def sperre_stand(self):
        self._geht()
        return 100

    def sperre_an(self):
        self.gesperrt = True

    def sperre_aus(self, vorher):
        self.gesperrt = False


class ErstSonne(Basis):
    def setUp(self):
        super().setUp()
        self.s = SperrSchalter()
        self.an()

    def test_eine_woche_sonne_dann_netz(self):
        self.runde(0)
        self.assertTrue(self.s.gesperrt)
        self.assertEqual(self.s.geschrieben, [])
        self.assertEqual(ap.zeichen(self.daten, T0)["gesperrt_bis"], T0 + ap.VORLAUF_S)
        meldung = stoerungen.aktuell(self.daten, T0)[0]
        self.assertIn("Entladen gesperrt", meldung["text"])
        self.assertEqual(meldung["vollladen"], "start")           # nicht abwarten müssen
        self.runde(ap.VORLAUF_S)
        self.assertFalse(self.s.gesperrt)
        self.assertEqual(self.s.geschrieben, [9])

    def test_waehrend_der_woche_direkt_aus_dem_netz(self):
        self.runde(0)
        ap.auftrag(self.daten, True, T0 + 5, "netz")
        self.runde(10)
        self.assertEqual((self.s.gesperrt, self.s.geschrieben), (False, [9]))

    def test_voll_durch_die_sonne_gibt_frei(self):
        self.runde(0)
        self.runde(100, [akku(self.s, v=55.1, a=2.0)])
        self.runde(100 + 1800, [akku(self.s, v=55.1, a=2.0)])
        self.assertFalse(self.s.gesperrt)
        self.runde(2000 + 20 * ap.TAG_S)
        self.assertFalse(self.s.gesperrt)                          # erst in der letzten Woche wieder
        self.runde(2000 + 24 * ap.TAG_S)
        self.assertTrue(self.s.gesperrt)
        self.assertEqual(self.s.geschrieben, [])

    def test_ausschalten_oder_ausfall_gibt_frei(self):
        self.runde(0)
        self.runde(100, [])
        self.assertTrue(self.s.gesperrt)
        self.runde(100 + ap.NICHT_LESBAR_S, [])
        self.assertFalse(self.s.gesperrt)
        self.runde(1000)
        ap.einstellungen_speichern(self.daten, {"aktiv": False, "tage": 30})
        self.runde(1010)
        self.assertFalse(self.s.gesperrt)


class SonneVonHand(Basis):
    def setUp(self):
        super().setUp()
        self.s = SperrSchalter()
        self.runde(0)
        ap.auftrag(self.daten, True, T0 + 5, "sonne")

    def test_woche_sonne_auch_ohne_automatik_dann_netz(self):
        self.runde(10)
        self.assertTrue(self.s.gesperrt)
        self.assertEqual(stoerungen.aktuell(self.daten, T0 + 11)[-1]["vollladen"], "stopp")
        self.runde(10 + 3 * ap.TAG_S)
        self.assertEqual((self.s.gesperrt, self.s.geschrieben), (True, []))
        self.runde(20 + ap.VORLAUF_S)
        self.assertEqual((self.s.gesperrt, self.s.geschrieben), (False, [9]))

    def test_beenden_gibt_frei(self):
        self.runde(10)
        ap.auftrag(self.daten, False, T0 + 20)
        self.runde(30)
        self.runde(40)
        self.assertEqual((self.s.gesperrt, self.s.geschrieben), (False, []))

    def test_voll_gibt_frei_und_bleibt_frei(self):
        self.runde(10)
        self.runde(100, [akku(self.s, v=55.1, a=2.0)])
        self.runde(100 + 1800, [akku(self.s, v=55.1, a=2.0)])
        self.runde(3000)
        self.assertEqual((self.s.gesperrt, self.s.geschrieben), (False, []))

    def test_nur_mit_sperre(self):
        self.s = Schalter()
        self.runde(20)
        with self.assertRaises(ValueError):
            ap.auftrag(self.daten, True, T0 + 30, "sonne")


class LautLadestand(Basis):
    def tag(self, name, socs):
        os.makedirs(os.path.join(self.daten, "statistik"), exist_ok=True)
        with open(os.path.join(self.daten, "statistik", "tag_%s.json" % name), "w", encoding="utf-8") as f:
            json.dump({"spalten": ["t", "soc"], "daten": [[T0 + i, s] for i, s in enumerate(socs)]}, f)

    def test_letzter_tag_mit_hundert_prozent(self):
        self.assertIsNone(ap.laut_ladestand(self.daten))
        self.tag("2026-01-01", [50, 100, 100, 90])
        self.tag("2026-01-02", [60, None, 80])
        self.assertEqual(ap.laut_ladestand(self.daten), {"zuletzt": T0 + 2, "seit_tag": "2026-01-01"})
        self.assertEqual(ap.anzeige(self.daten, T0)["laut_ladestand"]["zuletzt"], T0 + 2)

    def test_nie_voll(self):
        self.tag("2026-01-02", [60, 80])
        self.assertEqual(ap.laut_ladestand(self.daten), {"zuletzt": None, "seit_tag": "2026-01-02"})


class Gx(unittest.TestCase):
    def setUp(self):
        self.register = {(100, 2900): 11, (100, 2902): 1, (2, 305): 552, (2, 1291): 329}
        self.pdus = []
        test = self

        class Lese:
            def __init__(self, host, port, unit, timeout):
                self.unit = unit

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def lesen(self, adresse, anzahl):
                return [test.register[(self.unit, adresse + i)] for i in range(anzahl)]

        class Schreib(Lese):
            def senden(self, pdu):
                if pdu[0] == 16:
                    _, adresse, _, _, wert = struct.unpack(">BHHBi", pdu)
                    test.pdus.append((self.unit, adresse, wert))
                    test.register[(self.unit, adresse)], test.register[(self.unit, adresse + 1)] = struct.unpack(">HH", struct.pack(">i", wert))
                    return
                _, adresse, wert = struct.unpack(">BHH", pdu)
                test.pdus.append((self.unit, adresse, wert))
                test.register[(self.unit, adresse)] = wert

        for name, klasse in (("Verbindung", Lese), ("SchreibVerbindung", Schreib)):
            p = mock.patch.object(modbus_tcp, name, klasse)
            p.start()
            self.addCleanup(p.stop)
        self.s = lesen.ladeschalter({"art": "akku", "treiber": "victron-gx", "ip": "192.0.2.10", "port": 502, "unit": 2})

    def test_laden_schreibt_nur_register_2900(self):
        self.assertEqual(self.s.grenzen(), {"ladeschluss_v": 55.2, "zelle_max_v": 3.29})
        vorher = self.s.stand()
        self.s.an()
        self.s.aus(vorher)
        self.assertEqual(self.pdus, [(100, 2900, 9), (100, 2900, 11)])

    def test_entladesperre_ueber_2720(self):
        self.register.update({(100, 2720): 0xFFFF, (100, 2721): 0xFFFF})
        vorher = self.s.sperre_stand()
        self.assertEqual(vorher, -1)
        self.s.sperre_an()
        self.assertIsNone(self.s.sperre_stand())                     # schon gesperrt: nichts Neues merken
        self.s.sperre_aus(vorher)
        self.s.sperre_aus(vorher)                                    # steht nicht mehr auf 0: nichts schreiben
        self.assertEqual(self.pdus, [(100, 2720, 0), (100, 2720, -1)])

    def test_externe_steuerung_und_handaenderung(self):
        self.register[(100, 2902)] = 3
        self.assertIsNone(self.s.stand())
        self.register[(100, 2900)] = 2
        self.s.aus(11)
        self.assertEqual(self.pdus, [])

    def test_nur_akkus_am_gx_haben_einen_schalter(self):
        self.assertIsNone(lesen.ladeschalter({"art": "netzzaehler", "treiber": "victron-gx"}))
        self.assertIsInstance(self.s, laden.Ladeschalter)


if __name__ == "__main__":
    unittest.main()
