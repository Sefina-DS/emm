"""Warnhinweise zur Konfiguration (Release-Plan R1.4): Konfiguration und laufende Dienste müssen zusammenpassen; geprüft wird nur, nichts geändert."""
import glob
import json
import os
import shutil
import tempfile
import unittest

from emm.betrieb import aktualisierung as akt
from emm.betrieb import konsistenz as ko

VORLAGEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "kommunikator", "konfig")


def schreibe(pfad, text):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as f:
        f.write(text)


class Basis(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.kd = os.path.join(self.w, "kommunikator")
        self.daten = os.path.join(self.w, "daten")
        os.makedirs(os.path.join(self.daten, "konfig"))
        os.makedirs(self.kd)
        self.laufen = {}                                               # Dienstname -> True/False
        self.instanzen = set()

    def pruefe(self, **kw):
        kw.setdefault("sicherung_pfad", os.path.join(self.w, "gibtsnicht.json"))
        kw.setdefault("aktualisierung_pfad", os.path.join(self.w, "gibtsnicht2.json"))
        return ko.pruefe(self.daten, self.kd, laeuft_fn=lambda n: self.laufen.get(n), instanzen_fn=lambda: set(self.instanzen), **kw)


class Verbindungen(Basis):
    def test_alles_passt(self):
        schreibe(self.kd + "/shelly-http-01.toml", 'transport = "http-rpc"\ntreiber = "shelly"\n[quellen]\nlasten = "/x"\nanlage = "/y"\n')
        self.instanzen = {"shelly-http-01"}
        self.assertEqual(self.pruefe(), [])

    def test_konfiguriert_ohne_dienst_und_dienst_ohne_konfiguration(self):
        schreibe(self.kd + "/solax-rs485-01.toml", 'transport = "rs485"\nport = "/dev/x"\n')
        self.instanzen = {"alte-verbindung"}
        h = self.pruefe()
        self.assertEqual(len(h), 2, h)
        self.assertIn("emm-kommunikator@solax-rs485-01 läuft nicht", h[0])
        self.assertIn("emm-kommunikator@alte-verbindung läuft, aber es gibt keine Konfiguration", h[1])

    def test_unbekannte_felder(self):
        schreibe(self.kd + "/a.toml", 'transport = "rs485"\nport = "/dev/x"\nbaudrate = 9600\n[quellen]\nlisten = "/x"\n[[geraet]]\nname = "hybrid"\nprofi = "x"\n')
        self.instanzen = {"a"}
        h = self.pruefe()
        self.assertEqual(len(h), 3, h)
        self.assertTrue(any("„baudrate“" in t for t in h))
        self.assertTrue(any("„quellen.listen“" in t for t in h))
        self.assertTrue(any("„profi“ bei Gerät 1 (hybrid)" in t for t in h))

    def test_kaputte_konfiguration(self):
        schreibe(self.kd + "/k.toml", "das ist [ kein toml")
        self.instanzen = {"k"}
        h = self.pruefe()
        self.assertEqual(len(h), 1)
        self.assertIn("nicht lesbar", h[0])

    def test_nicht_feststellbar_wird_nicht_gemeldet(self):
        schreibe(self.kd + "/a.toml", 'transport = "rs485"\nport = "/dev/x"\n')
        self.assertEqual(ko.pruefe(self.daten, self.kd, laeuft_fn=lambda n: None, instanzen_fn=lambda: None,
                                    sicherung_pfad=os.path.join(self.w, "n1"), aktualisierung_pfad=os.path.join(self.w, "n2")), [])

    def test_leeres_oder_fehlendes_verzeichnis(self):
        self.assertEqual(self.pruefe(), [])
        shutil.rmtree(self.kd)
        self.assertEqual(self.pruefe(), [])

    def test_die_mitgelieferten_vorlagen_sind_fehlerfrei(self):
        dateien = glob.glob(os.path.join(VORLAGEN, "*.toml"))
        if not dateien:
            self.skipTest("Vorlagen nicht vorhanden")
        for f in dateien:
            shutil.copy(f, self.kd)
        self.instanzen = {os.path.basename(f)[:-5] for f in dateien}
        self.assertEqual(self.pruefe(), [])


class Weiteres(Basis):
    def test_lastautomatik_im_echtbetrieb_ohne_dienst(self):
        schreibe(os.path.join(self.daten, "konfig", "lasttreiber.json"), json.dumps({"aktiv": True}))
        from emm.kern import lasttreiber
        if not lasttreiber.konfig_lesen(self.daten)["aktiv"]:
            self.skipTest("Dateiname der Lastautomatik-Konfiguration weicht ab")
        self.laufen["emm-lastautomatik.service"] = False
        self.assertEqual(self.pruefe(), [])                                           # ohne Lasten gibt es nichts zu melden
        schreibe(os.path.join(self.daten, "konfig", "lasten.json"), json.dumps({"lasten": [{"schluessel": "a#0", "name": "A"}]}))
        self.assertIn("freigegeben", self.pruefe()[0])
        schreibe(os.path.join(self.daten, "konfig", "lasttreiber.json"), json.dumps({"aktiv": True, "freigegeben": ["a#0"]}))
        self.assertIn("Lastautomatik", self.pruefe()[0])
        self.laufen["emm-lastautomatik.service"] = True
        self.assertEqual(self.pruefe(), [])
        self.laufen["emm-lastautomatik.service"] = None                              # nicht feststellbar
        self.assertEqual(self.pruefe(), [])

    def test_regler_an_ohne_dienst(self):
        schreibe(os.path.join(self.daten, "konfig", "regler.json"), json.dumps({"an": True}))
        self.laufen["emm-regler.service"] = False
        self.assertIn("Regler", self.pruefe()[0])
        self.laufen["emm-regler.service"] = True
        self.assertEqual(self.pruefe(), [])
        self.laufen["emm-regler.service"] = None
        self.assertEqual(self.pruefe(), [])
        schreibe(os.path.join(self.daten, "konfig", "regler.json"), json.dumps({"an": False}))
        self.laufen["emm-regler.service"] = False                                   # aus: der Dienst darf fehlen
        self.assertEqual(self.pruefe(), [])

    def test_lastautomatik_aus_und_dienst_laeuft_ist_in_ordnung(self):
        self.laufen["emm-lastautomatik.service"] = True
        self.assertEqual(self.pruefe(), [])                                          # Dienst an, Echtbetrieb aus: gewollt (Benachrichtigungsmodus)

    def test_sicherung_eingeschaltet_ohne_dienst(self):
        p = os.path.join(self.w, "sicherung.json")
        from emm.betrieb import sicherung_konfig
        sicherung_konfig.speichern({"allgemein": {"aktiv": True}}, p)
        self.laufen["emm-sicherung.service"] = False
        h = self.pruefe(sicherung_pfad=p)
        self.assertEqual(len(h), 1)
        self.assertIn("Sicherung", h[0])
        self.laufen["emm-sicherung.service"] = True
        self.assertEqual(self.pruefe(sicherung_pfad=p), [])

    def test_unbekanntes_feld_in_den_einstellungen_der_aktualisierung(self):
        p = os.path.join(self.w, "aktualisierung.json")
        schreibe(p, json.dumps({"modus": "melden", "kanl": "beta"}))
        h = self.pruefe(aktualisierung_pfad=p)
        self.assertEqual(len(h), 1)
        self.assertIn("„kanl“", h[0])

    def test_pruefung_aendert_nichts(self):
        schreibe(self.kd + "/a.toml", 'transport = "rs485"\nport = "/dev/x"\nquatsch = 1\n')
        def stand():
            erg = {}
            for f in glob.glob(self.w + "/**/*", recursive=True):
                if os.path.isfile(f):
                    with open(f, "rb") as fh:
                        erg[f] = fh.read()
            return erg
        vorher = stand()
        self.pruefe()
        self.assertEqual(vorher, stand())


class InDerLeiste(Basis):
    def setUp(self):
        super().setUp()
        self.z = os.path.join(self.w, "z")
        self.e = dict(akt.VORGABE)

    def h(self, konfig, e=None, verfuegbar=None):
        if verfuegbar:
            akt._schreibe(akt._pfade(self.z)["verfuegbar"], {"version": verfuegbar})
        return akt.hinweis(e or self.e, akt.zustand(self.z, 1e9), "0.1.0", 1e9, konfig)

    def test_nur_hinweise_geben_eine_warnleiste(self):
        self.assertIsNone(self.h([]))
        h = self.h(["a: eins"])
        self.assertEqual(h["stufe"], "warn")
        self.assertIn("1 Hinweis zur Konfiguration: a: eins", h["text"])
        self.assertNotIn("(und weitere)", h["text"])
        self.assertIn("2 Hinweise", self.h(["a", "b"])["text"])
        self.assertEqual(self.h(["a"], dict(self.e, modus="aus"))["stufe"], "warn")        # auch wenn Aktualisierungen ignoriert werden

    def test_neue_version_nennt_die_hinweise_zusaetzlich(self):
        h = self.h(["a", "b"], verfuegbar="0.2.0")
        self.assertEqual(h["stufe"], "info")
        self.assertIn("0.2.0", h["text"])
        self.assertIn("2 Hinweise zur Konfiguration", h["text"])
        self.assertIn("einspielen", h["aktionen"])

    def test_fehler_hat_vorrang(self):
        akt._schreibe(akt._pfade(self.z)["status"], {"zeit": "x", "ergebnis": "zurueckgerollt", "nach": "0.2.0"})
        self.assertEqual(self.h(["a"])["stufe"], "fehler")

    def test_uebersicht_enthaelt_die_liste(self):
        u = akt.uebersicht(e=self.e, zustand_dir=self.z, jetzt=1e9, konfig_hinweise=["x", "y"])
        self.assertEqual(u["konfig_hinweise"], ["x", "y"])
        self.assertEqual(u["hinweis"]["stufe"], "warn")


class ImHandler(Basis):
    def test_gui_fasst_beide_quellen_zusammen_und_merkt_sich_das_ergebnis(self):
        from emm.oberflaeche import gui
        aufrufe = []
        alt_pruefe, alt_abgleich = gui.konsistenz.pruefe, gui.dienste_abgleich
        gui.konsistenz.pruefe = lambda daten: (aufrufe.append(1), ["aus der Konsistenzprüfung"])[1]
        gui.dienste_abgleich = lambda daten: {"hinweise": ["vom Dienste-Abgleich"]}
        gui._konfig_cache[0] = 0.0
        try:
            self.assertEqual(gui._konfig_hinweise(self.daten), ["aus der Konsistenzprüfung", "vom Dienste-Abgleich"])
            gui._konfig_hinweise(self.daten)
            self.assertEqual(len(aufrufe), 1)                                          # zweiter Aufruf aus dem Zwischenspeicher
            gui.konsistenz.pruefe = lambda daten: 1 / 0
            gui._konfig_cache[0] = 0.0
            self.assertEqual(gui._konfig_hinweise(self.daten), [])                    # ein Fehler in der Prüfung bricht die Anzeige nie
        finally:
            gui.konsistenz.pruefe, gui.dienste_abgleich = alt_pruefe, alt_abgleich
            gui._konfig_cache[0] = 0.0


if __name__ == "__main__":
    unittest.main()
