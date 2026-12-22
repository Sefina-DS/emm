"""Verbindungen: aus der Anlage die RS485-Konfigurationen des Kommunikators ableiten (ohne feste Gerätenamen, ohne Hersteller im Kern)."""
import os
import shutil
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import treiberregister, verbindungen as v        # noqa: E402


def adapter(aid, real=None):
    return {"id": aid, "name": "USB RS485 Adapter – %s" % aid, "treiber": "FTDI_FT232R_USB_UART", "port": "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_%s-if00-port0" % aid,
            "real": real or "/dev/tty-%s" % aid}


def wr(art, aid, baud=19200, adresse=1, name=None, aktiv=True):
    return {"schluessel": "SN-%s-%s" % (art, aid), "name": name or art, "art": art,
            "transport": {"art": "rs485", "aktiv": aktiv, "adapter": aid, "baud": baud, "adresse": adresse}}


class Basis(unittest.TestCase):
    def setUp(self):
        treiberregister.lade_hersteller()
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.ordner = os.path.join(self.t, "kommunikator")
        os.makedirs(self.ordner)

    def schreibe(self, name, text):
        with open(os.path.join(self.ordner, name + ".toml"), "w", encoding="utf-8") as f:
            f.write(text)


class Soll(Basis):
    def test_eine_verbindung_je_adapter(self):
        a = {"wechselrichter": [wr("hybrid", "A1"), wr("pro", "A2"), wr("mic", "A3", baud=9600)]}
        erg, hinweise = v.soll(a, [adapter("A1"), adapter("A2"), adapter("A3")])
        self.assertEqual([(x["adapter"], x["baud"]) for x in erg], [("A1", 19200), ("A2", 19200), ("A3", 9600)])
        self.assertEqual(hinweise, [])
        g = erg[0]["geraete"][0]
        self.assertEqual((g["name"], g["art"], g["adresse"]), ("hybrid", "hybrid", 1))
        self.assertTrue(g["profil"])                                        # aus dem Treiber der Bauart
        self.assertEqual(erg[0]["port"], adapter("A1")["port"])             # fester by-id-Name, kein selbstgebauter Name

    def test_mehrere_geraete_an_einem_adapter(self):
        a = {"wechselrichter": [wr("hybrid", "A1", adresse=1), wr("hybrid", "A1", adresse=2, name="zweiter")]}
        erg, _ = v.soll(a, [adapter("A1")])
        self.assertEqual(len(erg), 1)
        self.assertEqual(sorted(g["name"] for g in erg[0]["geraete"]), ["hybrid1", "hybrid2"])     # gleiche Bauart: Name mit Adresse

    def test_andere_wege_und_lueckenhafte_eintraege_werden_gemeldet(self):
        a = {"wechselrichter": [
            {"name": "Dongle", "art": "hybrid", "transport": {"art": "modbus-tcp", "aktiv": True, "host": "192.0.2.5", "port": 502}},
            wr("hybrid", None, name="ohne"),
            wr("pro", "A2", baud=None, name="ohnebaud"),
            wr("unbekannt", "A3", name="ohnetreiber"),
            wr("hybrid", "A9", name="abgesteckt"),
            wr("mic", "A4", aktiv=False)]}
        erg, h = v.soll(a, [adapter("A2"), adapter("A3"), adapter("A4")])
        self.assertEqual([x["adapter"] for x in erg], ["A9", "tcp-192.0.2.5-502"])               # Dongle und der abgesteckte; er bleibt in der Liste, damit seine Datei nicht gelöscht wird
        self.assertFalse(erg[0]["vorhanden"])
        self.assertEqual((erg[1]["host"], erg[1]["schreiben"]), ("192.0.2.5", False))
        text = " | ".join(h)
        for teil in ("ohne: kein Adapter", "ohnebaud: Baudrate unbekannt", "ohnetreiber: für die Bauart", "Adapter A9 ist nicht gesteckt"):
            self.assertIn(teil, text)

    def test_verschiedene_baudraten_am_selben_adapter(self):
        a = {"wechselrichter": [wr("hybrid", "A1", baud=19200), wr("mic", "A1", baud=9600)]}
        erg, h = v.soll(a, [adapter("A1")])
        self.assertEqual(len(erg[0]["geraete"]), 1)
        self.assertIn("andere Baudrate", h[0])


class Abgleich(Basis):
    def lauf(self, anlage_daten, adapter_liste):
        erg, h1 = v.soll(anlage_daten, adapter_liste)
        akt, h2 = v.abgleich(erg, v.vorhandene(self.ordner))
        return akt, h1 + h2

    def anwenden(self, aktionen):
        for a in aktionen:
            pfad = os.path.join(self.ordner, a["name"] + ".toml")
            if a["art"] == "entfernen":
                os.remove(pfad)
            else:
                with open(pfad, "w", encoding="utf-8") as f:
                    f.write(a["text"])

    def test_neue_datei_ist_gueltiges_toml_mit_marke(self):
        akt, _ = self.lauf({"wechselrichter": [wr("hybrid", "A1")]}, [adapter("A1")])
        self.assertEqual([(a["art"], a["name"].endswith("-rs485-01")) for a in akt], [("neu", True)])
        text = akt[0]["text"]
        self.assertTrue(text.startswith(v.MARKE))
        d = tomllib.loads(text)
        self.assertEqual((d["transport"], d["port"], d["baud"]), ("rs485", adapter("A1")["port"], 19200))
        self.assertEqual(d["lauf"], "/run/emm/kommunikator/" + akt[0]["name"])
        g = d["geraet"][0]
        self.assertEqual((g["name"], g["adresse"], g["art"]), ("hybrid", 1, "hybrid"))
        self.assertGreaterEqual(g["pause_s"], 0.1)
        self.assertNotIn("schreiben", d)                                    # Vorgabe aus: nichts wird geschrieben
        self.assertIs(d.get("wartung"), True)                               # der Treiber nennt Wartung (Uhr täglich stellen): der Dienst darf sie ausführen

    def test_zweiter_lauf_aendert_nichts(self):
        a = {"wechselrichter": [wr("hybrid", "A1"), wr("pro", "A2")]}
        akt, _ = self.lauf(a, [adapter("A1"), adapter("A2")])
        self.assertEqual(len(akt), 2)
        self.anwenden(akt)
        akt2, _ = self.lauf(a, [adapter("A1"), adapter("A2")])
        self.assertEqual(akt2, [])

    def test_namen_werden_fortlaufend_und_stabil_vergeben(self):
        a = {"wechselrichter": [wr("hybrid", "A1")]}
        akt, _ = self.lauf(a, [adapter("A1")])
        self.anwenden(akt)
        a["wechselrichter"].append(wr("pro", "A2"))
        akt, _ = self.lauf(a, [adapter("A1"), adapter("A2")])
        self.assertEqual([x["art"] for x in akt], ["neu"])                  # die erste Verbindung behält ihren Namen
        self.assertTrue(akt[0]["name"].endswith("-rs485-01") or akt[0]["name"].endswith("-rs485-02"))
        namen = {os.path.splitext(f)[0] for f in os.listdir(self.ordner)}
        self.assertNotIn(akt[0]["name"], namen)

    def test_aenderung_der_baudrate_aendert_die_datei(self):
        a = {"wechselrichter": [wr("hybrid", "A1", baud=19200)]}
        akt, _ = self.lauf(a, [adapter("A1")])
        self.anwenden(akt)
        a["wechselrichter"][0]["transport"]["baud"] = 9600
        akt2, _ = self.lauf(a, [adapter("A1")])
        self.assertEqual([(x["art"], x["name"]) for x in akt2], [("aendern", akt[0]["name"])])
        self.assertIn("baud = 9600", akt2[0]["text"])

    def test_von_hand_angelegte_datei_bleibt_unberuehrt_und_wird_nicht_doppelt_angebunden(self):
        port = os.path.join(self.t, "ttyHAND")
        open(port, "w").close()
        self.schreibe("hand-rs485-01", 'transport = "rs485"\nport = "%s"\nbaud = 19200\n\n[[geraet]]\nname = "hybrid"\nadresse = 1\nprofil = "x"\n' % port.replace("\\", "/"))
        akt, h = self.lauf({"wechselrichter": [wr("hybrid", "A1")]}, [adapter("A1", real=os.path.realpath(port))])
        self.assertEqual(akt, [])
        self.assertIn("von Hand angelegt", " ".join(h))

    def test_entfernt_nur_eigene_dateien_und_nur_wenn_kein_geraet_den_adapter_nutzt(self):
        a = {"wechselrichter": [wr("hybrid", "A1"), wr("pro", "A2")]}
        akt, _ = self.lauf(a, [adapter("A1"), adapter("A2")])
        self.anwenden(akt)
        self.schreibe("fremd-rs485-01", 'transport = "rs485"\nport = "/dev/nirgendwo"\nbaud = 19200\n')
        # Adapter A2 abgesteckt: Datei bleibt
        akt1, _ = self.lauf(a, [adapter("A1")])
        self.assertEqual(akt1, [])
        # Gerät am Adapter A2 aus der Anlage genommen: Datei wird entfernt, die fremde nicht
        akt2, _ = self.lauf({"wechselrichter": [wr("hybrid", "A1")]}, [adapter("A1"), adapter("A2")])
        self.assertEqual([x["art"] for x in akt2], ["entfernen"])
        self.assertNotEqual(akt2[0]["name"], "fremd-rs485-01")

    def test_nicht_lesbare_datei_gilt_als_fremd(self):
        self.schreibe("kaputt", "das ist [kein toml")
        akt, _ = self.lauf({"wechselrichter": []}, [])
        self.assertEqual(akt, [])

    def test_ungueltiger_name_wird_abgelehnt(self):
        with self.assertRaises(ValueError):
            v.text_fuer("../etc/x", {"adapter": "A1", "port": "/p", "baud": 1, "geraete": []})


class Netzzaehler(Basis):
    def zaehler_adapter(self, aid="Z1", **kw):
        d = dict(art="zaehler", baud=9600, adresse=1)
        d.update(kw)
        return dict(adapter(aid), gerat=d)

    def test_gewaehlter_zaehler_am_adapter_bekommt_eine_verbindung(self):
        a = {"wechselrichter": [wr("hybrid", "A1")], "netzzaehler": {"quelle": "adapter:Z1"}}
        erg, hinweise = v.soll(a, [adapter("A1"), self.zaehler_adapter()])
        z = [x for x in erg if x["adapter"] == "Z1"][0]
        g = z["geraete"][0]
        self.assertEqual((z["baud"], g["name"], g["art"], g["adresse"], g["intervall_s"], g["pause_s"]), (9600, "zaehler", "zaehler", 1, 1.0, 0.15))
        self.assertEqual(g["treiber"], "chint")
        self.assertEqual(hinweise, [])
        d = tomllib.loads(v.text_fuer("chint-rs485-01", z))
        self.assertEqual((d["baud"], d["geraet"][0]["name"], d["geraet"][0]["profil"]), (9600, "zaehler", "chint-dtsu666"))
        self.assertNotIn("wartung", d)

    def test_ohne_wahl_oder_andere_quelle_keine_verbindung(self):
        for q in ({}, {"netzzaehler": {"quelle": "shelly:192.0.2.5"}}, {"netzzaehler": {"quelle": "wr:SN"}}):
            erg, _ = v.soll(dict(q, wechselrichter=[]), [self.zaehler_adapter()])
            self.assertEqual(erg, [])

    def test_gespeicherte_baudrate_reicht_ohne_erkennung(self):
        """Neueinrichtung: Der Helfer läuft in einem eigenen Prozess, er kennt weder das Suchergebnis noch eine Aufzeichnung."""
        a = {"wechselrichter": [], "netzzaehler": {"quelle": "adapter:Z1", "baud": 9600, "adresse": 3}}
        erg, hinweise = v.soll(a, [adapter("Z1")])
        self.assertEqual(([(x["adapter"], x["baud"], x["geraete"][0]["adresse"]) for x in erg], hinweise), ([("Z1", 9600, 3)], []))

    def test_auswahl_und_suche_speichern_die_baudrate(self):
        from unittest import mock
        from emm.kern import adapter as ad, anlage
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "konfig"))
        fund = {"art": "zaehler", "baud": 9600, "adresse": 1}
        werte = lambda: {k: w for k, w in anlage.lade(d)["netzzaehler"].items() if k != "gewaehlt"}
        with mock.patch.object(ad, "gefundenes_geraet", return_value=None):
            anlage.netzzaehler_waehlen(d, "adapter:Z1", ["adapter:Z1"])
        self.assertEqual(werte(), {"quelle": "adapter:Z1"})
        anlage.netzzaehler_merken(d, "Z2", fund)                                     # anderer Adapter: nichts
        anlage.netzzaehler_merken(d, "Z1", {"art": "hybrid", "baud": 19200})         # kein Zähler: nichts
        self.assertEqual(werte(), {"quelle": "adapter:Z1"})
        ad._fund_melden(d, fund, "Z1")                                               # die Suche findet den schon eingetragenen Zähler
        self.assertEqual(werte(), {"quelle": "adapter:Z1", "baud": 9600, "adresse": 1})
        with mock.patch.object(ad, "gefundenes_geraet", return_value=None):          # erneut gewählt: die Werte bleiben
            anlage.netzzaehler_waehlen(d, "adapter:Z1", ["adapter:Z1"])
        self.assertEqual(werte(), {"quelle": "adapter:Z1", "baud": 9600, "adresse": 1})
        with mock.patch.object(ad, "gefundenes_geraet", return_value=dict(fund, baud=19200)):
            anlage.netzzaehler_waehlen(d, "adapter:Z9", ["adapter:Z9"])
        self.assertEqual(werte(), {"quelle": "adapter:Z9", "baud": 19200, "adresse": 1})

    def test_nicht_erkannt_nicht_gesteckt_belegt(self):
        a = {"wechselrichter": [], "netzzaehler": {"quelle": "adapter:Z1"}}
        self.assertIn("nicht gesteckt", v.soll(a, [])[1][0])
        self.assertIn("kein Zähler erkannt", v.soll(a, [adapter("Z1")])[1][0])
        a["wechselrichter"] = [wr("hybrid", "Z1")]
        erg, h = v.soll(a, [self.zaehler_adapter()])
        self.assertEqual([x["geraete"][0]["art"] for x in erg], ["hybrid"])
        self.assertIn("schon für Wechselrichter", h[0])


class Wartung(Basis):
    def test_ohne_wartung_des_treibers_keine_zeile(self):
        verb, _ = v.soll({"wechselrichter": [wr("hybrid", "A1")]}, [adapter("A1")])
        verb[0]["wartung"] = False
        self.assertNotIn("wartung", tomllib.loads(v.text_fuer("x-rs485-01", verb[0])))

    def test_beobachten_wird_vom_treiber_bestimmt(self):
        self.assertTrue(v.hat_beobachten("solax", "hybrid"))
        self.assertFalse(v.hat_beobachten("solax", "mic"))
        verb, _ = v.soll({"wechselrichter": [wr("hybrid", "A1")]}, [adapter("A1")])
        self.assertIs(tomllib.loads(v.text_fuer("x-rs485-01", verb[0])).get("beobachten"), True)

    def test_hat_wartung_fragt_den_treiber(self):
        self.assertTrue(v.hat_wartung("solax", "hybrid"))
        self.assertFalse(v.hat_wartung("solax", "unbekannt"))
        self.assertFalse(v.hat_wartung("gibtsnicht", "hybrid"))


class KernOhneHersteller(unittest.TestCase):
    def test_kern_nennt_keinen_herstellernamen(self):
        pfad = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "emm", "kern", "verbindungen.py")
        with open(pfad, encoding="utf-8") as f:
            t = f.read().lower()
        for name in ("solax", "chint", "shelly", "victron", "hoymiles", "gavazzi"):
            self.assertNotIn(name, t)


if __name__ == "__main__":
    unittest.main()
