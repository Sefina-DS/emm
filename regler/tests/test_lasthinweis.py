"""Hinweis „Lastautomatik ist aus: hätte … eingeschaltet“ (Release-Plan R3.5/R4): nur bei Betriebsart aus, nur frische Einschaltwünsche, sendet nichts."""
import json
import os
import shutil
import tempfile
import unittest

from emm.betrieb import lasthinweis as lh
from emm.kern import lastautomatik

T0 = 1_800_000_000.0


class Basis(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "bericht"))
        os.makedirs(os.path.join(self.d, "konfig"))

    def status(self, ereignisse, stand=T0):
        with open(lastautomatik._pfad_status(self.d), "w", encoding="utf-8") as f:
            json.dump({"stand": stand, "entscheidung": {"t": stand}, "ereignisse": ereignisse}, f)
        os.utime(lastautomatik._pfad_status(self.d), (stand, stand))

    def aktiv(self, an):
        with open(os.path.join(self.d, "konfig", "lasttreiber.json"), "w", encoding="utf-8") as f:
            json.dump({"aktiv": an}, f)

    def hinweis(self, t=T0 + 10):
        import time as zeit
        echt = zeit.time
        zeit.time = lambda: t
        try:
            return lh.hinweis(self.d, jetzt=t)
        finally:
            zeit.time = echt


class Hinweis(Basis):
    def ereignis(self, t, art="EIN", last="Schlafzimmer - Heizung", grund="Überschuss 1,8 kW"):
        return {"t": t, "art": art, "last": last, "w": 1300, "grund": grund}

    def test_aus_mit_einschaltwunsch_gibt_hinweis(self):
        self.status([self.ereignis(T0 - 60)])
        h = self.hinweis()
        self.assertEqual(h["stufe"], "info")
        self.assertIn("Lastautomatik ist aus: hätte Schlafzimmer - Heizung eingeschaltet", h["text"])
        self.assertIn("Überschuss 1,8 kW", h["text"])
        self.assertEqual(h["t"], T0 - 60)

    def test_an_gibt_keinen_hinweis(self):
        self.aktiv(True)
        self.status([self.ereignis(T0 - 60)])
        self.assertIsNone(self.hinweis())

    def test_ohne_status_veraltet_oder_alt(self):
        self.assertIsNone(self.hinweis())                                         # kein Status
        self.status([self.ereignis(T0 - 60)], stand=T0 - 500)
        self.assertIsNone(self.hinweis())                                         # Status veraltet (Dienst läuft nicht)
        self.status([self.ereignis(T0 - 4000)])
        self.assertIsNone(self.hinweis())                                         # Einschaltwunsch älter als 30 Minuten

    def test_nur_einschaltwuensche_und_der_juengste(self):
        self.status([self.ereignis(T0 - 100, "AUS", "Anderes"), self.ereignis(T0 - 300, last="Erste"), self.ereignis(T0 - 50, last="Zweite")])
        self.assertIn("Zweite", self.hinweis()["text"])
        self.status([self.ereignis(T0 - 100, "AUS")])
        self.assertIsNone(self.hinweis())

    def test_schreibt_nichts(self):
        self.status([self.ereignis(T0 - 60)])
        vorher = sorted(os.listdir(os.path.join(self.d, "bericht")))
        self.hinweis()
        self.assertEqual(sorted(os.listdir(os.path.join(self.d, "bericht"))), vorher)


class Oberflaeche(Basis):
    def setUp(self):
        super().setUp()
        import http.server
        import threading
        import urllib.request
        from emm.oberflaeche import gui
        self.gui, self.urllib = gui, urllib.request
        vorher = getattr(gui.Handler, "daten", None)
        gui.Handler.daten = self.d
        gui.Handler.anmeldung = False
        self.addCleanup(lambda: setattr(gui.Handler, "daten", vorher))
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def anfrage(self, pfad, daten=None):
        import urllib.error
        req = self.urllib.Request(self.url + pfad, data=None if daten is None else json.dumps(daten).encode(), headers={"Content-Type": "application/json"})
        try:
            with self.urllib.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_hinweis_api_und_betriebsart_im_status(self):
        self.assertEqual(self.anfrage("/api/lasthinweis"), (200, {"hinweis": None}))
        import time as zeit
        jetzt = zeit.time()
        self.status([{"t": jetzt - 30, "art": "EIN", "last": "Bad", "w": 800, "grund": "Test"}], stand=jetzt)
        code, d = self.anfrage("/api/lasthinweis")
        self.assertIn("hätte Bad eingeschaltet", d["hinweis"]["text"])
        self.assertIs(self.anfrage("/api/lasten/automatik")[1]["aktiv"], False)
        self.aktiv(True)
        self.assertIsNone(self.anfrage("/api/lasthinweis")[1]["hinweis"])
        self.assertIs(self.anfrage("/api/lasten/automatik")[1]["aktiv"], True)

    def test_treiber_speichern_mit_timer_und_fehler(self):
        from emm.kern import lasten, lasttreiber
        lasten._speichere(self.d, {"version": 1, "lasten": []})
        self.assertEqual(self.anfrage("/api/lasten/treiber", {"aktiv": False, "freigegeben": [], "timer_s": 600, "retrigger_s": 100})[0], 200)
        self.assertEqual(lasttreiber.konfig_lesen(self.d)["timer_s"], 600)
        self.assertEqual(self.anfrage("/api/lasten/treiber", {"aktiv": False, "freigegeben": [], "timer_s": 10})[0], 400)

    def test_seiten_enthalten_die_neuen_teile(self):
        ordner = os.path.dirname(self.gui.__file__)
        def lies(n):
            with open(os.path.join(ordner, n), encoding="utf-8") as f:
                return f.read()
        self.assertIn("emm-lastleiste", lies("leiste.js"))
        self.assertIn("automarke", lies("informationen_seite.html"))
        self.assertIn("Nachtriggern alle", lies("einstellungen_seite.html"))
        self.assertNotIn("Schattenbetrieb", lies("einstellungen_seite.html"))
        self.assertNotIn("Schattenbetrieb", lies("informationen_seite.html"))

if __name__ == "__main__":
    unittest.main()
