"""GitHub-Quelle von emm-update (Release-Plan R1.7) gegen einen lokalen Attrappen-Server. Kein Zugriff auf GitHub, kein echter Token."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import http.server

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import emm_update as eu                                              # noqa: E402
import emm_update_dienst as ed                                       # noqa: E402
import quelle_github as qg                                           # noqa: E402
from emm.betrieb import aktualisierung as akt                        # noqa: E402

TOKEN = "-".join(("attrappe", "test", "0123456789", "abc"))          # erfundener Wert, kein echter Zugang


class Server:
    """Gibt Releases und Anhänge aus. `releases`: Liste von (tag, prerelease, draft, body, mit_sha); Archivinhalt je Version `b"inhalt-<v>"`."""

    def __init__(self):
        self.releases = []
        self.token_noetig = True
        self.verfaelscht = set()
        self.log = []                                               # (Pfad, Authorization-Kopf)
        self.fehlercode = None
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def antwort(self, code, daten, typ="application/octet-stream", kopf=None):
                self.send_response(code)
                self.send_header("Content-Type", typ)
                self.send_header("Content-Length", str(len(daten)))
                for k, v in (kopf or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(daten)

            def do_GET(self):
                auth = self.headers.get("Authorization")
                outer.log.append((self.path, auth))
                if outer.fehlercode:
                    return self.antwort(outer.fehlercode, b"{}")
                if self.path.startswith("/speicher/"):                # Anhänge liegen auf einem anderen Host, dort kein Token
                    name = self.path.split("/")[-1]
                    return self.antwort(200, outer.inhalt(name))
                if outer.token_noetig and auth != "Bearer " + TOKEN:
                    return self.antwort(404, b"{}")
                if self.path.startswith("/repos/o/r/releases?"):
                    return self.antwort(200, json.dumps(outer.liste()).encode(), "application/json")
                if self.path.startswith("/repos/o/r/releases/assets/"):
                    name = self.path.split("/")[-1]
                    if name.endswith(".sha256"):
                        return self.antwort(200, ("%s  %s\n" % (hashlib.sha256(outer.inhalt(name[:-7], echt=True)).hexdigest(), name[:-7])).encode())
                    return self.antwort(302, b"", kopf={"Location": "http://localhost:%d/speicher/%s" % (outer.port, name)})
                self.antwort(404, b"{}")

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.t.start()
        self.url = "http://127.0.0.1:%d" % self.port

    def inhalt(self, name, echt=False):
        v = name[len("emm-"):-len(".tar.gz")]
        return b"inhalt-" + v.encode() + (b"-VERFAELSCHT" if (v in self.verfaelscht and not echt) else b"")

    def liste(self):
        erg = []
        for tag, pre, draft, body, mit_sha in self.releases:
            v = tag.lstrip("v")
            assets = [{"name": "emm-%s.tar.gz" % v, "url": "%s/repos/o/r/releases/assets/emm-%s.tar.gz" % (self.url, v)}]
            if mit_sha:
                assets.append({"name": "emm-%s.tar.gz.sha256" % v, "url": "%s/repos/o/r/releases/assets/emm-%s.tar.gz.sha256" % (self.url, v)})
            erg.append({"tag_name": tag, "prerelease": pre, "draft": draft, "body": body, "assets": assets})
        return erg

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.t.join(5)


class Basis(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.s = Server()
        self.addCleanup(self.s.stop)
        self.tokenfile = os.path.join(self.w, "zugang_github.json")
        with open(self.tokenfile, "w") as f:
            json.dump({"token": TOKEN}, f)
        os.chmod(self.tokenfile, 0o600)
        self.bereit = os.path.join(self.w, "bereit")

    def q(self, **kw):
        return qg.GitHubQuelle("o/r", self.bereit, kw.pop("token_datei", self.tokenfile), kw.pop("api", self.s.url))


class Pruefen(Basis):
    def test_kanaele_entwuerfe_und_unstimmigkeiten(self):
        self.s.releases = [
            ("v0.3.0-beta.1", True, False, "- Neues Ding\n* Zweites\nText ohne Punkt", True),
            ("v0.2.0", False, False, "- Modbus-TCP\n- Hinweis\u0007mit Steuerzeichen", True),
            ("v0.9.0", False, True, "Entwurf", True),                   # Entwurf
            ("v0.8.0", True, False, "", True),                          # Pre-release mit Stable-Version
            ("v0.7.0-beta.1", False, False, "", True),                  # Beta-Version, aber kein Pre-release
            ("v0.6.0", False, False, "", False),                        # Prüfsumme fehlt
            ("v0.5.0-dev", True, False, "", True),                      # dev wird nie angeboten
            ("meinrelease", False, False, "", True),
            ("v0.1.0", False, False, "", True),
        ]
        st = self.q().pruefen("stable")
        self.assertEqual(st["version"], "0.2.0")
        self.assertEqual(st["aenderungen"], ["Modbus-TCP", "Hinweis mit Steuerzeichen"])
        be = self.q().pruefen("beta")
        self.assertEqual((be["version"], be["aenderungen"]), ("0.3.0-beta.1", ["Neues Ding", "Zweites"]))
        self.s.releases = [("v0.3.0-beta.1", True, False, "", True)]
        self.assertIsNone(self.q().pruefen("stable"))

    def test_token_geht_nur_an_die_schnittstelle(self):
        self.s.releases = [("v0.2.0", False, False, "", True)]
        q = self.q()
        fund = q.pruefen("stable")
        self.assertEqual(self.s.log[0][1], "Bearer " + TOKEN)
        pfad, summe = q.beschaffen(fund)
        speicher = [a for p, a in self.s.log if p.startswith("/speicher/")]
        self.assertEqual(speicher, [None])                              # nach der Weiterleitung auf anderen Host ohne Token
        with open(pfad, "rb") as f:
            self.assertEqual(f.read(), b"inhalt-0.2.0")
        self.assertEqual(summe, hashlib.sha256(b"inhalt-0.2.0").hexdigest())
        with open(pfad + ".sha256") as f:
            self.assertEqual(f.read().split()[0], summe)

    def test_oeffentlich_ohne_token(self):
        self.s.token_noetig = False
        self.s.releases = [("v0.2.0", False, False, "", True)]
        self.assertEqual(self.q(token_datei=os.path.join(self.w, "gibtsnicht")).pruefen("stable")["version"], "0.2.0")
        self.assertIsNone(self.s.log[0][1])

    def test_fehler_ohne_token_in_der_meldung(self):
        for code in (401, 403, 404, 500):
            self.s.fehlercode = code
            with self.assertRaises(qg.QuellenFehler) as c:
                self.q().pruefen("stable")
            self.assertIn(str(code), str(c.exception))
            self.assertNotIn(TOKEN, str(c.exception))
        self.s.fehlercode = None
        self.s.token_noetig = True
        with self.assertRaises(qg.QuellenFehler) as c:                    # falscher Token: Server antwortet 404
            self.q(token_datei=os.path.join(self.w, "gibtsnicht")).pruefen("stable")
        self.assertIn("404", str(c.exception))

    def test_keine_verbindung(self):
        q = self.q(api="http://127.0.0.1:1")
        with self.assertRaises(qg.QuellenFehler) as c:
            q.pruefen("stable")
        self.assertIn("Keine Verbindung", str(c.exception))
        self.assertNotIn(TOKEN, str(c.exception))

    def test_eingaben_werden_geprueft(self):
        for repo in ("o", "o/r/x", "../etc", "o r/x", ""):
            with self.assertRaises(qg.QuellenFehler):
                qg.GitHubQuelle(repo, self.bereit)
        with self.assertRaises(qg.QuellenFehler):
            qg.GitHubQuelle("o/r", self.bereit, api="http://example.org")          # http nur lokal
        qg.GitHubQuelle("o/r", self.bereit, api="https://api.github.com")


class Token(Basis):
    def test_dateiformat_und_rechte(self):
        self.assertEqual(qg.token_lesen(self.tokenfile), TOKEN)
        self.assertIsNone(qg.token_lesen(None))
        self.assertIsNone(qg.token_lesen(os.path.join(self.w, "nichts")))
        for inhalt in ('{"token": "kurz"}', '{"token": "mit Leerzeichen und \\n"}', '{"token": 5}', "kein json", "[]"):
            with open(self.tokenfile, "w") as f:
                f.write(inhalt)
            with self.assertRaises(qg.QuellenFehler, msg=inhalt):
                qg.token_lesen(self.tokenfile)
        with open(self.tokenfile, "w") as f:
            f.write("{}")
        self.assertIsNone(qg.token_lesen(self.tokenfile))

    @unittest.skipIf(os.name == "nt", "Dateirechte nur unter Linux")
    def test_zu_weite_rechte(self):
        os.chmod(self.tokenfile, 0o644)
        with self.assertRaises(qg.QuellenFehler) as c:
            qg.token_lesen(self.tokenfile)
        self.assertIn("Rechte", str(c.exception))
        self.assertNotIn(TOKEN, str(c.exception))


class Beschaffen(Basis):
    def test_verfaelschtes_archiv_wird_nicht_abgelegt(self):
        self.s.releases = [("v0.2.0", False, False, "", True)]
        self.s.verfaelscht.add("0.2.0")
        q = self.q()
        with self.assertRaises(qg.QuellenFehler) as c:
            q.beschaffen(q.pruefen("stable"))
        self.assertIn("Prüfsumme", str(c.exception))
        self.assertFalse(os.path.exists(os.path.join(self.bereit, "emm-0.2.0.tar.gz")))

    def test_dateiname_muss_zur_version_passen(self):
        q = self.q()
        with self.assertRaises(qg.QuellenFehler):
            q.beschaffen({"version": "0.2.0", "name": "../../x", "ref": {}})


class Mehrere(Basis):
    def test_ausgefallene_quelle_blockiert_die_andere_nicht(self):
        ordner = ed.Quelle(self.bereit)
        os.makedirs(self.bereit)
        with open(os.path.join(self.bereit, "emm-0.1.5.tar.gz"), "wb") as f:
            f.write(b"x")
        m = qg.Mehrere([ordner, self.q(api="http://127.0.0.1:1")])
        self.assertEqual(m.pruefen("stable")["version"], "0.1.5")
        self.assertIn("Keine Verbindung", m.fehler)
        self.s.releases = [("v0.2.0", False, False, "", True)]
        m = qg.Mehrere([ordner, self.q()])
        fund = m.pruefen("stable")
        self.assertEqual((fund["version"], m.fehler), ("0.2.0", None))
        pfad, _ = m.beschaffen(fund)
        self.assertTrue(pfad.endswith("emm-0.2.0.tar.gz"))


class MitDienst(Basis):
    def setUp(self):
        super().setUp()
        self.z = os.path.join(self.w, "z")
        self.ep = os.path.join(self.w, "aktualisierung.json")
        self.pfade = eu.Pfade(os.path.join(self.w, "sys"))
        os.makedirs(os.path.join(self.pfade.opt, "emm"))
        with open(os.path.join(self.pfade.opt, "emm", "VERSION"), "w") as f:
            f.write("0.1.0\n")
        self.aufrufe = []
        self.zeit = [1_800_000_000.0]

    def dienst(self, api=None):
        def einspielen(archiv, **kw):
            self.aufrufe.append((os.path.basename(archiv), kw.get("summe"), kw.get("erwartet")))
            return {"ergebnis": "ok"}
        q = qg.Mehrere([ed.Quelle(self.z + "/bereit"), self.q(api=api or self.s.url)])
        return ed.Dienst(self.z, self.ep, quelle=q, pfade=self.pfade, sc=object(), jetzt=lambda: self.zeit[0], einspielen=einspielen, sperre=lambda: None)

    def anfordern(self, art):
        akt._schreibe(akt._pfade(self.z)["dienst"], {"ts": self.zeit[0]})
        akt.anfordern(art, akt.lade(self.ep), self.z, jetzt=self.zeit[0])

    def test_pruefen_laden_einspielen(self):
        self.s.releases = [("v0.2.0", False, False, "- Modbus-TCP", True)]
        d = self.dienst()
        self.anfordern("pruefen")
        d.durchlauf()
        p = akt._pfade(self.z)
        v = akt._lies(p["verfuegbar"], None)
        self.assertEqual((v["version"], v["aenderungen"]), ("0.2.0", ["Modbus-TCP"]))
        self.assertTrue(akt._lies(p["pruefung"], None)["ok"])
        self.assertFalse(os.path.exists(os.path.join(self.z, "bereit", "emm-0.2.0.tar.gz")))      # Prüfen lädt nichts herunter
        self.assertTrue(all("/assets/" not in pf for pf, _ in self.s.log))
        self.anfordern("einspielen")
        d.durchlauf()
        self.assertEqual(self.aufrufe, [("emm-0.2.0.tar.gz", hashlib.sha256(b"inhalt-0.2.0").hexdigest(), "0.2.0")])
        self.assertIsNone(akt._lies(p["verfuegbar"], None))

    def test_einspielen_nach_dienstneustart_holt_den_fund_neu(self):
        self.s.releases = [("v0.2.0", False, False, "", True)]
        d = self.dienst()
        self.anfordern("pruefen")
        d.durchlauf()
        d2 = self.dienst()                                                # frischer Dienst ohne Gedächtnis
        self.anfordern("einspielen")
        d2.durchlauf()
        self.assertEqual(len(self.aufrufe), 1)

    def test_netzfehler_laesst_gefundene_version_stehen(self):
        self.s.releases = [("v0.2.0", False, False, "", True)]
        self.anfordern("pruefen")
        self.dienst().durchlauf()
        self.anfordern("pruefen")
        self.dienst(api="http://127.0.0.1:1").durchlauf()
        p = akt._pfade(self.z)
        pr = akt._lies(p["pruefung"], None)
        self.assertFalse(pr["ok"])
        self.assertIn("Keine Verbindung", pr["fehler"])
        self.assertNotIn(TOKEN, json.dumps(pr))
        self.assertEqual(akt._lies(p["verfuegbar"], None)["version"], "0.2.0")

    def test_download_fehler_wird_als_abgelehnt_gemeldet(self):
        self.s.releases = [("v0.2.0", False, False, "", True)]
        self.s.verfaelscht.add("0.2.0")
        d = self.dienst()
        self.anfordern("pruefen")
        d.durchlauf()
        self.anfordern("einspielen")
        d.durchlauf()
        st = akt._lies(akt._pfade(self.z)["status"], None)
        self.assertEqual(st["ergebnis"], "abgelehnt")
        self.assertIn("Herunterladen", st["fehler"])
        self.assertEqual(self.aufrufe, [])
        self.assertIsNone(akt._lies(akt._pfade(self.z)["lauf"], None))


if __name__ == "__main__":
    unittest.main()
