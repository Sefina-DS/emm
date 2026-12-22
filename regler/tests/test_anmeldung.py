import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from emm.kern import anmeldung
from emm.oberflaeche import gui


class KeineUmleitung(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Anmeldung(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        vorher = (getattr(gui.Handler, "daten", None), gui.Handler.anmeldung)
        gui.Handler.daten, gui.Handler.anmeldung = self.d, True
        self.addCleanup(lambda: (setattr(gui.Handler, "daten", vorher[0]), setattr(gui.Handler, "anmeldung", vorher[1])))
        anmeldung._sitzungen.clear()
        anmeldung._fehler.clear()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.oeffner = urllib.request.build_opener(urllib.request.ProxyHandler({}), KeineUmleitung())

    def ruf(self, pfad, daten=None, cookie=None):
        req = urllib.request.Request(self.url + pfad, data=None if daten is None else json.dumps(daten).encode())
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with self.oeffner.open(req, timeout=10) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def anmelden(self, passwort=anmeldung.STANDARD_PASSWORT, bleiben=False):
        code, kopf, _ = self.ruf("/api/anmeldung", {"benutzer": "emm", "passwort": passwort, "bleiben": bleiben})
        self.assertEqual("Max-Age" in kopf["Set-Cookie"], bleiben)
        self.assertEqual(code, 200)
        self.assertIn("HttpOnly", kopf["Set-Cookie"])
        self.assertIn("SameSite=Strict", kopf["Set-Cookie"])
        return kopf["Set-Cookie"].split(";")[0]

    def test_ohne_anmeldung_nur_lesen(self):
        self.assertEqual(self.ruf("/api/jetzt")[0], 200)
        for pfad in gui.NUR_ANGEMELDET:
            self.assertEqual(self.ruf(pfad)[0], 401, pfad)
        code, kopf, _ = self.ruf("/einstellungen")
        self.assertEqual((code, kopf["Location"]), (302, "/anmelden?weiter=einstellungen"))
        self.assertEqual(self.ruf("/anmelden")[0], 200)

    def test_ohne_anmeldung_wird_nicht_Erlaubtes_gar_nicht_gezeigt(self):
        for pfad in ("/", "/geraete", "/informationen"):
            self.assertIn(b"classList.add('emm-gast')", self.ruf(pfad)[2], pfad)
        c = self.anmelden()
        for pfad in ("/", "/geraete", "/informationen"):
            self.assertNotIn(b"classList.add('emm-gast')", self.ruf(pfad, cookie=c)[2], pfad)

    def test_jede_aenderung_braucht_die_anmeldung(self):
        with open(gui.__file__, encoding="utf-8") as f:
            import re
            pfade = sorted(set(re.findall(r'pfad == "(/api/[a-z_/]+)":', f.read().split("def do_POST")[1])))
        self.assertGreater(len(pfade), 30)
        for pfad in pfade:
            if pfad in ("/api/anmeldung", "/api/abmelden"):
                continue
            self.assertEqual(self.ruf(pfad, {})[0], 401, pfad)
        self.assertEqual(self.ruf("/api/anmeldung/passwort", {"alt": "x", "neu": "y"})[0], 401)
        self.assertEqual(os.listdir(self.d), [])                       # nichts wurde angelegt

    def test_mit_anmeldung_und_abmelden(self):
        c = self.anmelden()
        self.assertEqual(self.ruf("/api/watchdog", cookie=c)[0], 200)
        self.assertEqual(self.ruf("/einstellungen", cookie=c)[0], 200)
        self.assertEqual(json.loads(self.ruf("/api/anmeldung", cookie=c)[2]), {"angemeldet": True, "standard": True})
        self.ruf("/api/abmelden", {}, cookie=c)
        self.assertEqual(self.ruf("/api/watchdog", cookie=c)[0], 401)

    def test_angemeldet_bleiben_uebersteht_neustart(self):
        fluechtig, gemerkt = self.anmelden(), self.anmelden(bleiben=True)
        anmeldung._sitzungen.clear()                                        # wie ein Neustart der Oberfläche oder ein Update
        self.assertEqual(self.ruf("/api/watchdog", cookie=fluechtig)[0], 401)
        self.assertEqual(self.ruf("/api/watchdog", cookie=gemerkt)[0], 200)
        _, kopf, _ = self.ruf("/api/anmeldung", cookie=gemerkt)
        self.assertIn("Max-Age=%d" % anmeldung.DAUER_S, kopf["Set-Cookie"])     # jede Nutzung verlängert
        with open(os.path.join(self.d, "zugaenge", "sitzungen.json"), encoding="utf-8") as f:
            self.assertNotIn(gemerkt.split("=", 1)[1], f.read())            # nur die Prüfsumme liegt auf der Platte
        self.ruf("/api/abmelden", {}, cookie=gemerkt)
        self.assertEqual(self.ruf("/api/watchdog", cookie=gemerkt)[0], 401)

    def test_passwort_aendern_beendet_andere_gemerkte_anmeldungen(self):
        a, b = self.anmelden(bleiben=True), self.anmelden(bleiben=True)
        self.assertEqual(self.ruf("/api/anmeldung/passwort", {"alt": anmeldung.STANDARD_PASSWORT, "neu": "langgenug123"}, a)[0], 200)
        self.assertEqual(self.ruf("/api/watchdog", cookie=a)[0], 200)
        self.assertEqual(self.ruf("/api/watchdog", cookie=b)[0], 401)

    def test_schutz_bewusst_abschalten_und_wieder_einschalten(self):
        self.assertEqual(self.ruf("/api/anmeldung/schutz", {"aktiv": False})[0], 401)                        # ohne Anmeldung nicht
        c = self.anmelden()
        self.assertEqual(self.ruf("/api/anmeldung/schutz", {"aktiv": "nein"}, c)[0], 400)
        self.assertEqual(self.ruf("/api/watchdog")[0], 401)
        self.assertEqual(self.ruf("/api/anmeldung/schutz", {"aktiv": False}, c)[0], 200)
        anmeldung._sitzungen.clear()                                                    # bleibt auch nach einem Neustart aus
        self.assertEqual(self.ruf("/api/watchdog")[0], 200)
        self.assertEqual(self.ruf("/einstellungen")[0], 200)
        self.assertEqual(json.loads(self.ruf("/api/anmeldung")[2]), {"angemeldet": True, "aus": True})
        self.assertEqual(self.ruf("/api/anmeldung/schutz", {"aktiv": True})[0], 200)
        self.assertEqual(self.ruf("/api/watchdog")[0], 401)

    def test_falsches_passwort_und_sperre(self):
        for _ in range(anmeldung.FEHLVERSUCHE):
            self.assertEqual(self.ruf("/api/anmeldung", {"benutzer": "emm", "passwort": "falsch"})[0], 400)
        code, _, text = self.ruf("/api/anmeldung", {"benutzer": "emm", "passwort": anmeldung.STANDARD_PASSWORT})
        self.assertEqual(code, 400)
        self.assertIn("warten", json.loads(text)["fehler"])

    def test_passwort_aendern(self):
        a, b = self.anmelden(), self.anmelden()
        self.assertEqual(self.ruf("/api/anmeldung/passwort", {"alt": "falsch", "neu": "langgenug123"}, a)[0], 400)
        self.assertEqual(self.ruf("/api/anmeldung/passwort", {"alt": anmeldung.STANDARD_PASSWORT, "neu": "kurz"}, a)[0], 400)
        self.assertEqual(self.ruf("/api/anmeldung/passwort", {"alt": anmeldung.STANDARD_PASSWORT, "neu": "langgenug123"}, a)[0], 200)
        with open(anmeldung.pfad_fuer(self.d), encoding="utf-8") as f:
            self.assertNotIn("langgenug123", f.read())
        self.assertEqual(self.ruf("/api/watchdog", cookie=a)[0], 200)       # die eigene Sitzung bleibt
        self.assertEqual(self.ruf("/api/watchdog", cookie=b)[0], 401)       # alle anderen enden
        self.assertEqual(self.ruf("/api/anmeldung", {"benutzer": "emm", "passwort": anmeldung.STANDARD_PASSWORT})[0], 400)
        self.anmelden("langgenug123")

    def test_kaputte_datei_oeffnet_nicht_mit_standardpasswort(self):
        os.makedirs(os.path.dirname(anmeldung.pfad_fuer(self.d)))
        with open(anmeldung.pfad_fuer(self.d), "w") as f:
            f.write("{kaputt")
        self.assertEqual(self.ruf("/api/anmeldung", {"benutzer": "emm", "passwort": anmeldung.STANDARD_PASSWORT})[0], 400)


if __name__ == "__main__":
    unittest.main()
