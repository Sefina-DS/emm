"""Reiter Netzbetreiber: Seite, Daten, Geräte speichern und löschen. Nichts wird geschaltet."""
import datetime
import http.server
import json
import os
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
import zlib

from emm.kern import eebus_konfig, nachweis_pdf, netzgrenze
from emm.betrieb import sicherung
from emm.kern import anlage, einspeisung
from emm.kern import stammdaten
from emm.oberflaeche import gui

WP = {"name": "Wärmepumpe", "kategorie": "waermepumpe", "stellweg": "leistung", "steuve": True, "anschluss_w": 7000, "min_w": 1500}


class Netzbetreiber(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory()
        daten = self.ordner.name
        self.handler = type("H", (gui.Handler,), {"daten": daten, "anmeldung": False})
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.ordner.cleanup()

    def ruf(self, pfad, daten=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.srv.server_address[1], pfad), data=None if daten is None else json.dumps(daten).encode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def stand(self):
        return json.loads(self.ruf("/api/netzbetreiber")[1])

    def test_seite_und_leerer_stand(self):
        self.assertIn("Netzbetreiber", self.ruf("/netzbetreiber")[1])
        s = self.stand()
        self.assertEqual((s["grenze_w"], s["quellen"], s["geraete"], s["nachweis"]), (None, [], [], []))
        self.assertEqual(self.ruf("/api/netzbetreiber/nachweis"), (200, ""))

    def test_geraet_anlegen_aendern_loeschen(self):
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})[0], 200)
        code, text = self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})
        self.assertEqual((code, json.loads(text)["fehler"]), (400, "Der Name ist schon vergeben"))
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": dict(WP, name="Pumpe"), "alt": "Wärmepumpe"})[0], 200)
        self.assertEqual([g["name"] for g in self.stand()["geraete"]], ["Pumpe"])
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": dict(WP, anschluss_w=0)})[0], 400)
        self.assertEqual(self.ruf("/api/netzbetreiber/entfernen", {"name": "Pumpe"})[0], 200)
        self.assertEqual(self.stand()["geraete"], [])

    def test_ohne_anmeldung_wird_nichts_gespeichert(self):
        self.handler.anmeldung = True
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})[0], 401)
        self.assertEqual(netzgrenze.geraete_lesen(self.handler.daten), ([], []))

    def test_ski_eintragen_und_trennen(self):
        daten = self.handler.daten
        self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "zu kurz"})[0], 400)
        self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "ABCD " * 10})[0], 200)
        e = self.stand()["eebus"]
        self.assertEqual((e["ski_steuerbox"], e["an"]), ("abcd" * 10, False))
        os.makedirs(os.path.join(daten, "konfig", "eebus"))
        with open(os.path.join(daten, "konfig", "eebus", "kopplung.json"), "w") as f:
            json.dump({"ski": "1" * 40}, f)
        self.assertEqual(self.stand()["eebus"]["gekoppelt"], {"ski": "1" * 40})
        self.assertEqual(self.ruf("/api/netzbetreiber/trennen", {})[0], 200)
        e = self.stand()["eebus"]
        self.assertEqual((e["ski_steuerbox"], e["gekoppelt"]), ("", None))
        self.assertTrue(os.path.exists(os.path.join(daten, "konfig", "eebus", "trennen")))

    def test_ersatzwert_folgt_der_geraeteliste(self):
        self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "a" * 40})[0], 200)
        for name in ("Box 1", "Box 2"):
            self.ruf("/api/netzbetreiber/geraet", {"geraet": dict(WP, name=name, kategorie="wallbox")})
        with open(os.path.join(self.handler.daten, "konfig", "eebus.json")) as f:
            self.assertEqual(json.load(f)["failsafe_w"], 7560)
        self.assertEqual(self.stand()["mindest"]["w"], 7560)
        self.ruf("/api/netzbetreiber/entfernen", {"name": "Box 2"})
        with open(os.path.join(self.handler.daten, "konfig", "eebus.json")) as f:
            self.assertEqual(json.load(f)["failsafe_w"], 4200)

    def test_nachweis_als_pdf(self):
        self.ruf("/api/netzbetreiber/geraet", {"geraet": dict(WP, name="Wärmepumpe (Keller)")})
        for i in range(120):
            eebus_konfig.melde(self.handler.daten, "grenze", wert_w=4200, aktiv=True, dauer_s=600, angenommen=True)
        pdf = nachweis_pdf.erzeugen(self.handler.daten, "Testhaus", os.path.join(gui.SYMBOL_ORDNER, "icon-192.png"))
        self.assertTrue(pdf.startswith(b"%PDF-1.4") and pdf.endswith(b"%%EOF\n"))
        stelle = int(pdf.rsplit(b"startxref\n", 1)[1].split()[0])
        self.assertEqual(pdf[stelle:stelle + 4], b"xref")
        texte = b"".join(zlib.decompress(t.split(b"\nendstream")[0]) for t in pdf.split(b"stream\n")[1::2] if b"Tj" in zlib.decompress(t.split(b"\nendstream")[0]))
        for erwartet in (b"Anlage: Testhaus", "Wärmepumpe \\(Keller\\)".encode("cp1252"), b"Seite 2 von", b"4.200 W"):
            self.assertIn(erwartet, texte)
        self.assertIn(b"/SMask", pdf)

    def test_angaben_zur_anlage(self):
        werte = {"anlage": "Haus Muster", "name": "Erika Muster", "strasse": "Musterweg 1", "ort": "12345 Musterstadt", "zaehlernummer": "1ABC000", "marktlokation": "00000000000"}
        self.assertEqual(self.ruf("/api/stammdaten", werte)[0], 200)
        self.assertEqual(stammdaten.lesen(self.handler.daten), werte)
        self.assertEqual(self.ruf("/api/stammdaten", dict(werte, anlage="a/b"))[0], 400)
        pdf = nachweis_pdf.erzeugen(self.handler.daten, "Rechnername")
        texte = b"".join(zlib.decompress(t.split(b"\nendstream")[0]) for t in pdf.split(b"stream\n")[1::2])
        for erwartet in (b"Anlage: Haus Muster", b"Erika Muster", b"Musterweg 1", b"12345 Musterstadt", b"1ABC000", b"Marktlokation: 00000000000"):
            self.assertIn(erwartet, texte)
        konfig = {"nas": {"zielordner": "/Z"}, "allgemein": {"anlage": "anlage", "datenpfad": self.handler.daten}}
        self.assertEqual(sicherung.ziel(konfig, "poll/a.gz")[0], "/Z/Haus-Muster/poll")
        konfig["allgemein"]["anlage"] = "selbst-gewaehlt"
        self.assertEqual(sicherung.ziel(konfig, "poll/a.gz")[0], "/Z/selbst-gewaehlt/poll")
        self.assertIn("/api/stammdaten", gui.NUR_ANGEMELDET)
        self.assertIn("/api/netzbetreiber/nachweis.pdf", gui.NUR_ANGEMELDET)

    def test_seriennummer_in_nachweis(self):
        d = self.handler.daten
        self.assertIsNone(stammdaten.eebus_kennung(d))
        os.makedirs(os.path.join(d, "konfig", "eebus"), exist_ok=True)
        pfad = os.path.join(d, "konfig", "eebus", "kennung")
        with open(pfad, "w") as f:
            f.write("kaputt")
        self.assertIsNone(stammdaten.eebus_kennung(d))
        with open(pfad, "w") as f:
            f.write("0123456789abcdef")
        self.assertEqual(stammdaten.eebus_kennung(d), {"seriennummer": "0123456789abcdef", "ship_id": "EMM-emm-eebus-0123456789abcdef"})
        pdf = nachweis_pdf.erzeugen(d, "Testhaus")
        texte = b"".join(zlib.decompress(t.split(b"\nendstream")[0]) for t in pdf.split(b"stream\n")[1::2])
        self.assertIn(b"Seriennummer EMM: 0123456789abcdef", texte)
        self.assertIn(b"SHIP-ID: EMM-emm-eebus-0123456789abcdef", texte)

    def test_einspeisegrenze_je_wechselrichter(self):
        d = self.handler.daten
        module = lambda wp: [{"nr": 1, "belegt": True, "module": 1, "modul_wp": wp}]
        anlagendaten = {"wechselrichter": [{"schluessel": "a", "name": "Hybrid", "art": "hybrid", "eingaenge": module(7360)},
                                           {"schluessel": "b", "name": "PRO", "art": "pro", "eingaenge": module(16200)},
                                           {"schluessel": "c", "name": "MIC", "art": "mic", "eingaenge": module(5280)},
                                           {"schluessel": "s", "name": "Balkon", "art": "shelly", "eingaenge": []}]}
        with unittest.mock.patch.object(anlage, "lade", return_value=anlagendaten):
            self.assertIsNone(einspeisung.fest_grenze_w(d)[0])
            self.assertEqual(einspeisung.wirksam_w(d), einspeisung.KEINE_GRENZE_W)
            self.assertEqual(self.ruf("/api/netzbetreiber/einspeisung", {"anteile": {"a": 100, "b": 60, "c": 60}, "fest_w": None})[0], 200)
            self.assertEqual(einspeisung.fest_grenze_w(d), (20248, []))
            self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "a" * 40})[0], 200)
            with open(os.path.join(d, "konfig", "eebus.json")) as f:
                self.assertEqual(json.load(f)["einspeise_w"], 20248)
            os.makedirs(os.path.join(d, "bericht"), exist_ok=True)
            with open(os.path.join(d, "bericht", "eebus_lpp.json"), "w") as f:
                json.dump({"stand": time.time(), "zustand": "gefuehrt", "grenze_w": 7000}, f)
            self.assertEqual(einspeisung.wirksam_w(d), 7000)
            self.assertEqual(self.ruf("/api/netzbetreiber/einspeisung", {"anteile": {}, "fest_w": 12000})[0], 200)
            self.assertEqual(einspeisung.fest_grenze_w(d)[0], 12000)
        self.assertEqual(self.ruf("/api/netzbetreiber/einspeisung", {"anteile": {"a": 120}, "fest_w": None})[0], 400)

    def test_tagesnachweise_nur_bei_eingeschaltetem_empfang(self):
        d = self.handler.daten
        ordner = os.path.join(d, "bericht", "nachweise")
        os.makedirs(os.path.join(d, "bericht"), exist_ok=True)

        def zeile(tag, art, **w):
            with open(os.path.join(d, "bericht", "eebus_lpc_%s.jsonl" % tag), "a", encoding="utf-8") as f:
                f.write(json.dumps(dict(w, t=tag + "T10:00:00+01:00", art=art)) + "\n")

        jetzt = datetime.datetime(2027, 1, 10, 12, 0)
        zeile("2027-01-01", "dienst_start")
        self.assertEqual(nachweis_pdf.ablegen(d, "A", jetzt=jetzt), [])          # nie eingeschaltet: nichts
        zeile("2027-01-02", "empfang_ein")
        zeile("2027-01-04", "getrennt")                                             # der 3. hat keinen Eintrag und zählt trotzdem
        zeile("2027-01-05", "empfang_aus")
        zeile("2027-01-08", "empfang_ein")
        self.assertEqual(nachweis_pdf.ablegen(d, "A", jetzt=jetzt), ["2027-01-0%d" % n for n in (2, 3, 4, 5, 8, 9)])
        self.assertEqual(nachweis_pdf.ablegen(d, "A", jetzt=jetzt), [])
        with open(os.path.join(ordner, "emm_nachweis_2027-01-04.pdf"), "rb") as f:
            pdf = f.read()
        texte = b"".join(zlib.decompress(t.split(b"\nendstream")[0]) for t in pdf.split(b"stream\n")[1::2])
        self.assertIn(b"Verbindung zur Steuerbox verloren", texte)
        self.assertNotIn(b"02.01.2027", texte)

    def test_schalten_nur_bei_laufendem_dienst_und_mit_protokoll(self):
        self.assertEqual(self.ruf("/api/netzbetreiber/an", {"an": True})[0], 400)
        self.assertFalse(self.stand()["eebus"]["an"])
        os.makedirs(os.path.join(self.handler.daten, "bericht"), exist_ok=True)
        with open(os.path.join(self.handler.daten, "bericht", "eebus_lpc.json"), "w") as f:
            json.dump({"stand": time.time(), "zustand": "aus", "grenze_w": None, "failsafe_w": 4200, "gueltig_bis": None}, f)
        self.assertEqual(self.ruf("/api/netzbetreiber/an", {"an": "ja"})[0], 400)
        self.assertEqual(self.ruf("/api/netzbetreiber/an", {"an": True})[0], 200)
        self.assertTrue(self.stand()["eebus"]["an"])
        self.assertEqual(self.ruf("/api/netzbetreiber/an", {"an": False})[0], 200)
        self.assertEqual([(x["art"], x["an"]) for x in self.stand()["protokoll"]], [("schalter", True), ("schalter", False)])
        self.assertEqual(len(self.ruf("/api/netzbetreiber/protokoll")[1].splitlines()), 2)
        self.handler.anmeldung = True
        self.assertEqual(self.ruf("/api/netzbetreiber/an", {"an": True})[0], 401)

    def test_qr_und_kopplung_nur_angemeldet(self):
        self.handler.anmeldung = True
        self.assertEqual(self.ruf("/api/netzbetreiber/qr")[0], 401)
        self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "1" * 40})[0], 401)
        self.assertEqual(self.ruf("/api/netzbetreiber/trennen", {})[0], 401)

    def test_kaputte_datei_wird_nicht_ueberschrieben(self):
        os.makedirs(os.path.join(self.handler.daten, "konfig"))
        pfad = os.path.join(self.handler.daten, "konfig", netzgrenze.GERAETE_DATEI)
        with open(pfad, "w") as f:
            f.write("{")
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})[0], 400)
        with open(pfad) as f:
            self.assertEqual(f.read(), "{")


if __name__ == "__main__":
    unittest.main()
