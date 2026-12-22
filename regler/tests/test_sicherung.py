"""Tests der EMM-Sicherung: Konfiguration, Zugangsdaten, Planung, Zeitplan und Übertragung gegen eine Attrappe der NAS (lokaler HTTP-Server)."""
import datetime
import email.parser
import http.server
import io
import json
import os
import tempfile
import threading
import time
import sys
import unittest
from unittest import mock
import urllib.parse

from emm.betrieb import sicherung as S
from emm.betrieb import sicherung_konfig as K
from emm.kern import fernzugang as F


class AttrappeNas(http.server.BaseHTTPRequestHandler):
    """Kleiner Nachbau der File-Station-Schnittstelle: Info, Anmeldung, Hochladen, Abmeldung."""
    zustand = None            # wird je Test gesetzt

    def log_message(self, *a):
        pass

    def _antwort(self, d, status=200):
        b = json.dumps(d).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        api = q.get("api", [""])[0]
        if api == "SYNO.API.Info":
            self._antwort({"success": True, "data": {}})
        elif api == "SYNO.API.Auth" and q.get("method") == ["logout"]:
            self.server.zustand["abgemeldet"] += 1
            self._antwort({"success": True})
        else:
            self._antwort({"success": False}, 404)

    def do_POST(self):
        z = self.server.zustand
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if q.get("api") == ["SYNO.FileStation.Upload"]:
            if q.get("_sid") != ["SID123"]:
                return self._antwort({"success": False, "error": {"code": 119}})
            msg = email.parser.BytesParser().parsebytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body)
            felder, datei = {}, None
            for teil in msg.get_payload():
                name = teil.get_param("name", header="content-disposition")
                if name == "file":
                    datei = (teil.get_filename(), teil.get_payload(decode=True))
                else:
                    felder[name] = teil.get_payload(decode=True).decode()
            if datei[0] in z["verbieten"]:
                return self._antwort({"success": False, "error": {"code": 408}})
            z["dateien"][felder["path"] + "/" + datei[0]] = (datei[1], felder)
            return self._antwort({"success": True, "data": {"file": datei[0]}})
        f = urllib.parse.parse_qs(body.decode())
        if f.get("method") == ["login"]:
            z["anmeldungen"] += 1
            if f["account"] == ["emm-standart"] and f["passwd"] == ["geheim"]:
                return self._antwort({"success": True, "data": {"sid": "SID123"}})
            return self._antwort({"success": False, "error": {"code": 400}})
        self._antwort({"success": False}, 404)


class MitNas(unittest.TestCase):
    def setUp(self):
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AttrappeNas)
        self.srv.zustand = {"dateien": {}, "anmeldungen": 0, "abgemeldet": 0, "verbieten": set()}
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.basis = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.tmp = tempfile.mkdtemp()
        self.daten = os.path.join(self.tmp, "daten")
        for rel, inhalt in (("poll/a.jsonl", b"eins\n"), ("poll/b.jsonl.gz", b"zwei"), ("bericht/t.json", b"{}"), ("konfig/anlage.json", b"{}"), ("poll/x.tmp", b"nein"), ("anderes/y", b"nein")):
            p = os.path.join(self.daten, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(inhalt)
        self.k = K.vorgaben()
        self.k["allgemein"].update(anlage="anlage1", datenpfad=self.daten, aktiv=True)
        self.k["nas"].update(adresse=self.basis)
        self.manifest = os.path.join(self.tmp, "manifest.json")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def nas(self, pw="geheim"):
        n = S.Nas([self.basis], "emm-standart", pw)
        n.verbinden()
        return n

    def test_erster_lauf_uebertraegt_alles_nur_in_den_gewaehlten_ordnern(self):
        n = self.nas()
        e = S.lauf(self.k, n, {}, self.manifest, heute="2026-12-12")
        n.schliessen()
        self.assertTrue(e["ok"], e)
        self.assertEqual(e["hochgeladen"], 4)
        d = self.srv.zustand["dateien"]
        self.assertEqual(sorted(d), ["/EMM-Sicherung/EMM-Standart/anlage1/bericht/t.json", "/EMM-Sicherung/EMM-Standart/anlage1/konfig/anlage.json",
                                     "/EMM-Sicherung/EMM-Standart/anlage1/poll/a.jsonl", "/EMM-Sicherung/EMM-Standart/anlage1/poll/b.jsonl.gz"])
        self.assertEqual(d["/EMM-Sicherung/EMM-Standart/anlage1/poll/a.jsonl"][0], b"eins\n")
        self.assertEqual(self.srv.zustand["abgemeldet"], 1)

    def test_dateien_des_laufenden_tages_werden_uebersprungen(self):
        for rel in ("poll/hybrid_2026-12-12.jsonl", "poll/hybrid_2026-12-11.jsonl.gz", "bericht/prognose_2026-12-12.jsonl"):
            with open(os.path.join(self.daten, rel), "wb") as fh:
                fh.write(b"x")
        n = self.nas()
        e = S.lauf(self.k, n, {}, self.manifest, heute="2026-12-12")
        d = self.srv.zustand["dateien"]
        self.assertTrue(e["ok"], e)
        self.assertEqual(e["hochgeladen"], 5)       # 4 vorhandene + die .gz von gestern
        self.assertFalse([x for x in d if "2026-12-12" in x])
        self.assertIn("/EMM-Sicherung/EMM-Standart/anlage1/poll/hybrid_2026-12-11.jsonl.gz", d)
        e = S.lauf(self.k, n, S.manifest_lesen(self.manifest), self.manifest, heute="2026-12-13")      # am nächsten Tag kommen sie
        self.assertEqual(e["hochgeladen"], 2)

    def test_zweiter_lauf_uebertraegt_nur_geaendertes(self):
        n = self.nas()
        m = S.manifest_lesen(self.manifest)
        S.lauf(self.k, n, m, self.manifest)
        e = S.lauf(self.k, n, S.manifest_lesen(self.manifest), self.manifest)
        self.assertEqual((e["geplant"], e["hochgeladen"]), (0, 0))
        p = os.path.join(self.daten, "poll", "a.jsonl")
        with open(p, "ab") as fh:
            fh.write(b"drei\n")
        e = S.lauf(self.k, n, S.manifest_lesen(self.manifest), self.manifest)
        self.assertEqual((e["geplant"], e["hochgeladen"]), (1, 1))
        self.assertEqual(self.srv.zustand["dateien"]["/EMM-Sicherung/EMM-Standart/anlage1/poll/a.jsonl"][0], b"eins\ndrei\n")

    def test_abgelehnte_datei_zaehlt_als_fehler_und_wird_wiederholt(self):
        self.srv.zustand["verbieten"] = {"t.json"}
        n = self.nas()
        e = S.lauf(self.k, n, {}, self.manifest)
        self.assertFalse(e["ok"])
        self.assertEqual((e["hochgeladen"], e["fehler_anzahl"]), (3, 1))
        self.assertIn("t.json", e["fehler"][0])
        self.srv.zustand["verbieten"] = set()
        e = S.lauf(self.k, n, S.manifest_lesen(self.manifest), self.manifest)
        self.assertTrue(e["ok"])
        self.assertEqual(e["hochgeladen"], 1)

    def test_falsches_passwort(self):
        with self.assertRaises(S.AnmeldeFehler) as c:
            self.nas("falsch")
        self.assertIn("Passwort falsch", str(c.exception))

    def test_nas_nicht_erreichbar(self):
        with self.assertRaises(S.NasFehler) as c:
            S.Nas(["http://127.0.0.1:1"], "x", "y", timeout=2).verbinden()        # Port 1: nichts hört zu
        self.assertIn("nicht erreichbar", str(c.exception))

    def test_verbindungstest(self):
        r = S.verbindung_testen(self.k, "geheim")
        self.assertTrue(r["ok"], r)
        self.assertIn("/EMM-Sicherung/EMM-Standart/anlage1/_verbindungstest.txt", self.srv.zustand["dateien"])
        r = S.verbindung_testen(self.k, "falsch")
        self.assertFalse(r["ok"])
        self.assertIn("Passwort", r["meldung"])
        self.assertFalse(S.verbindung_testen(self.k, None)["ok"])

    def test_kurz_gewordene_datei_wird_nicht_als_erfolg_gebucht(self):
        n = self.nas()
        with self.assertRaises(S.NasFehler):
            n.hochladen(io.BytesIO(b"abc"), 10, time.time(), "/EMM-Sicherung/x", "k.txt")

    def test_quickconnect_aufloesung_und_bevorzugte_adresse(self):
        k = K.vorgaben()
        k["nas"]["quickconnect_id"] = "meine-nas"
        basen = S.basen_ermitteln(k, "https://b", lambda i: ["https://a", "https://b"])
        self.assertEqual(basen, ["https://b", "https://a"])
        with self.assertRaises(S.NasFehler):
            S.basen_ermitteln(K.vorgaben())


class Zeitplan(unittest.TestCase):
    def setUp(self):
        self.k = K.vorgaben()
        self.k["allgemein"]["aktiv"] = True
        self.tag = datetime.datetime(2026, 12, 12, 3, 0)

    def t(self, h, m=0):
        return self.tag.replace(hour=h, minute=m).timestamp()

    def test_vor_der_uhrzeit_nicht(self):
        self.assertIsNone(S.faellig(self.t(3, 59), self.k, {}, False))

    def test_ab_der_uhrzeit_einmal_am_tag(self):
        self.assertEqual(S.faellig(self.t(4, 0), self.k, {}, False), "zeitplan")
        z = {"letzter_erfolg_tag": "2026-12-12", "letzter_versuch": self.t(4, 0)}
        self.assertIsNone(S.faellig(self.t(9), self.k, z, False))
        self.assertEqual(S.faellig(self.t(4, 0) + 86400, self.k, z, False), "zeitplan")

    def test_nach_fehler_erst_nach_30_minuten_wieder(self):
        z = {"letzter_versuch": self.t(4, 0)}
        self.assertIsNone(S.faellig(self.t(4, 20), self.k, z, False))
        self.assertEqual(S.faellig(self.t(4, 31), self.k, z, False), "zeitplan")

    def test_pi_war_aus_holt_nach(self):
        self.assertEqual(S.faellig(self.t(15), self.k, {"letzter_erfolg_tag": "2026-12-11"}, False), "zeitplan")

    def test_aus_und_manuell(self):
        self.k["allgemein"]["aktiv"] = False
        self.assertIsNone(S.faellig(self.t(5), self.k, {}, False))
        self.assertEqual(S.faellig(self.t(5), self.k, {"letzter_erfolg_tag": "2026-12-12"}, True), "manuell")


class Konfiguration(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.p, self.z = os.path.join(d, "e.json"), os.path.join(d, "zugang.json")

    def test_vorgaben(self):
        k = K.lade(self.p)
        self.assertEqual((k["nas"]["benutzer"], k["nas"]["zielordner"], k["allgemein"]["uhrzeit"], k["allgemein"]["aktiv"]), ("emm-standart", "/EMM-Sicherung/EMM-Standart", "04:00", False))

    def test_speichern_normalisiert_und_prueft(self):
        k, f = K.speichern({"allgemein": {"anlage": "anlage1", "ordner": " poll , bericht,konfig ", "aktiv": True}, "nas": {"quickconnect_id": "meine-nas"}}, self.p)
        self.assertEqual(f, [])
        self.assertEqual(K.lade(self.p)["allgemein"]["ordner"], "poll,bericht,konfig")
        for neu in ({"allgemein": {"uhrzeit": "25:00"}}, {"allgemein": {"uhrzeit": "4:00"}}, {"allgemein": {"anlage": "a/b"}}, {"allgemein": {"ordner": "poll,../etc"}},
                    {"allgemein": {"datenpfad": "relativ"}}, {"nas": {"zielordner": "/a/../b"}}, {"nas": {"adresse": "http://nas.example.com"}},
                    {"nas": {"adresse": "ftp://x"}}, {"nas": {"benutzer": "a b"}}, {"nas": {"zertifikat_pruefen": "ja"}}, {"unbekannt": {}}, {"nas": {"nix": 1}}):
            k2, f2 = K.speichern(neu, self.p)
            self.assertTrue(f2, neu)
        self.assertEqual(K.lade(self.p)["allgemein"]["anlage"], "anlage1")

    def test_adresse_https_und_loopback_erlaubt(self):
        for a in ("https://meine-nas.synology.me:5001", "http://127.0.0.1:5000", ""):
            self.assertEqual(K.speichern({"nas": {"adresse": a}}, self.p)[1], [], a)

    def test_passwort_nie_in_der_konfiguration_und_rechte(self):
        K.zugang_setzen("geheim", self.z)
        self.assertTrue(K.zugang_gesetzt(self.z))
        self.assertEqual(K.zugang_lesen(self.z), "geheim")
        K.speichern({"allgemein": {"anlage": "anlage1"}}, self.p)
        with open(self.p, encoding="utf-8") as fh:
            self.assertNotIn("geheim", fh.read())
        if os.name != "nt":
            self.assertEqual(os.stat(self.z).st_mode & 0o777, 0o600)
        for schlecht in ("", "a\nb", "x" * 201, None):
            with self.assertRaises(ValueError):
                K.zugang_setzen(schlecht, self.z)
        self.assertFalse(K.zugang_gesetzt(os.path.join(os.path.dirname(self.z), "nix.json")))


class Pause(unittest.TestCase):
    def setUp(self):
        import shutil, tempfile
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.alt = os.path.join(self.d, "alt")
        os.makedirs(self.alt)
        werte = dict(DATEN=self.d, PFAD=os.path.join(self.d, "konfig", "sicherung.json"), ZUGANG=os.path.join(self.d, "zugaenge", "nas.json"),
                     ALT_PFAD=os.path.join(self.alt, "sicherung.json"), ALT_ZUGANG=os.path.join(self.alt, "zugang.json"))
        p = mock.patch.multiple(K, **werte)
        p.start()
        self.addCleanup(p.stop)

    def test_alte_dateien_werden_gelesen_neue_im_datenordner_geschrieben(self):
        K.zugang_setzen("frueher", K.ALT_ZUGANG)
        K.speichern({"allgemein": {"anlage": "altanlage"}}, K.ALT_PFAD)
        self.assertEqual((K.zugang_lesen(), K.lade()["allgemein"]["anlage"]), ("frueher", "altanlage"))
        K.speichern({"allgemein": {"aktiv": True}})
        K.zugang_setzen("neu")
        self.assertTrue(os.path.exists(K.PFAD) and os.path.exists(K.ZUGANG))
        self.assertEqual((K.zugang_lesen(), K.lade()["allgemein"]["anlage"]), ("neu", "altanlage"))

    def test_zugangscode_hin_und_zurueck(self):
        code = K.code_erstellen({"nas": {"quickconnect_id": "beispiel-id", "benutzer": "gast"}}, "Geh€im 1")
        self.assertTrue(code.startswith("EMM1:"))
        self.assertNotIn("gast", code)
        self.assertRaises(ValueError, K.code_uebernehmen, code)                   # ohne Namen nicht
        K.code_uebernehmen(" " + code[:20] + "\n" + code[20:] + " ", "nachbar")   # umgebrochen eingefügt
        k, pw = K.entwickler_konfig()
        self.assertEqual((k["nas"]["quickconnect_id"], k["nas"]["benutzer"], k["allgemein"]["anlage"], k["allgemein"]["aktiv"],
                          k["allgemein"]["uhrzeit"], pw), ("beispiel-id", "gast", "nachbar", True, "04:00", "Geh€im 1"))
        with open(K._entwickler_pfad(), encoding="utf-8") as fh:                  # nichts davon steht offen auf der Karte
            inhalt = fh.read()
        for geheim in ("beispiel-id", "gast", "Geh"):
            self.assertNotIn(geheim, inhalt)
        self.assertEqual(K.zugang_lesen(), None)                                  # die private Sicherung bleibt unberührt
        meldung = "NAS nicht erreichbar (beispiel-id: aus) https://x.quickconnect.to/a Benutzer gast"
        self.assertEqual(K.verbergen(meldung), "NAS nicht erreichbar … Benutzer …")
        K.entwickler_schalten(False)
        self.assertFalse(K.entwickler_konfig()[0]["allgemein"]["aktiv"])
        K.code_entfernen()
        self.assertEqual((K.entwickler_konfig(), K.code_daten()), (None, None))

    def test_name_kommt_aus_dem_fernzugang(self):
        pfad = os.path.join(self.d, "beitritt.json")
        code = K.code_erstellen({"nas": {"quickconnect_id": "beispiel-id"}}, "geheim")
        with mock.patch.object(K, "BEITRITT", pfad):
            self.assertEqual(K.name_vorschlag(), "")
            self.assertRaises(ValueError, K.code_uebernehmen, code)
            K.code_uebernehmen(code, "anlage")                                     # ohne Fernzugang bleibt, was da steht
            self.assertEqual(K.entwickler_lesen()["anlage"], "anlage")
            text = F.beitritt_text("01234567-89ab-cdef-0123-456789abcdef", "Haus Mueller", "A" * 43 + "=")
            with open(pfad, "w", encoding="utf-8") as fh:
                json.dump({"text": text}, fh)
            self.assertEqual(K.name_vorschlag(), "Haus-Mueller")
            self.assertEqual(K.entwickler_konfig()[0]["allgemein"]["anlage"], "Haus-Mueller")   # statt der bloßen Vorgabe
            K.code_uebernehmen(code)
            self.assertEqual(K.entwickler_lesen()["anlage"], "Haus-Mueller")
            K.code_uebernehmen(code, "nachbar")                                    # eingetippt hat Vorrang
            self.assertEqual(K.entwickler_lesen()["anlage"], "nachbar")

    def test_alter_code_im_privaten_zugang_bleibt_erhalten(self):
        code = K.code_erstellen({"nas": {"quickconnect_id": "beispiel-id"}}, "geheim")
        K._schreiben(K.ZUGANG, {"code": code}, 0o600)                             # so bis beta.40
        self.assertEqual((K.entwickler_lesen()["aktiv"], K.zugang_lesen()), (False, None))
        K.speichern({"allgemein": {"anlage": "haus-mueller"}})
        self.assertTrue(K.entwickler_lesen()["aktiv"])
        K.zugang_setzen("privat")
        self.assertEqual((K.entwickler_konfig()[1], K.zugang_lesen()), ("geheim", "privat"))

    def test_beide_ziele_laufen_getrennt(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "sicherung"))
        import emm_sicherung as dienst
        K.speichern({"allgemein": {"aktiv": True, "uhrzeit": "00:00"}})
        K.zugang_setzen("privat")
        K.code_uebernehmen(K.code_erstellen({"nas": {"quickconnect_id": "beispiel-id"}}, "entwickler"), "nachbar")
        z, gesehen = {}, []

        def sitzung(konfig, passwort, **kw):
            gesehen.append(passwort)
            raise S.AnmeldeFehler("abgelehnt" if passwort == "privat" else "Konto aus")
        jetzt = time.mktime((2026, 12, 12, 5, 0, 0, 0, 0, -1))
        with mock.patch.object(S, "sitzung", sitzung), mock.patch.object(dienst, "zustand_schreiben", lambda z: None), \
                mock.patch.object(dienst, "log", lambda t: None), mock.patch.object(K, "JETZT", os.path.join(self.d, "jetzt")):
            dienst.einmal(z, jetzt)
            dienst.einmal(z, jetzt + 86400)
        self.assertEqual(gesehen, ["privat", "entwickler"])
        self.assertEqual((z["gesperrt"], z["entwickler"]["gesperrt"]), ("abgelehnt", "Konto aus"))

    def test_zugangscode_fehler_speichert_nichts(self):
        gut = K.code_erstellen({"nas": {"quickconnect_id": "beispiel-id"}}, "geheim")
        for schlecht in ("", "abc", "EMM1:", "EMM1:!!!!", gut[:-6], None):
            self.assertRaises(ValueError, K.code_uebernehmen, schlecht, "name")
        self.assertRaises(ValueError, K.code_erstellen, {"nas": {"quickconnect_id": "beispiel-id"}}, "")
        self.assertRaises(ValueError, K.code_erstellen, {}, "geheim")
        self.assertFalse(os.path.exists(K.PFAD) or os.path.exists(K.ZUGANG) or os.path.exists(K._entwickler_pfad()))

    def test_passwortordner_wird_nicht_gesichert(self):
        for schlecht in ("poll,zugaenge", "Zugaenge", ".", "poll,.."):
            self.assertTrue(K.speichern({"allgemein": {"ordner": schlecht}})[1], schlecht)

    def test_gesperrt_kein_zeitplan_aber_von_hand(self):
        k = K.vorgaben()
        k["allgemein"]["aktiv"] = True
        z = {"gesperrt": "Das Konto ist deaktiviert"}
        jetzt = time.mktime((2026, 12, 12, 12, 0, 0, 0, 0, -1))
        self.assertIsNone(S.faellig(jetzt, k, z, False))
        self.assertEqual(S.faellig(jetzt, k, z, True), "manuell")

    def test_abstand_waechst_bis_zur_grenze(self):
        k = K.vorgaben()
        k["allgemein"]["aktiv"] = True
        jetzt = time.mktime((2026, 12, 12, 23, 0, 0, 0, 0, -1))
        for fehl, pause in ((1, 1800), (2, 3600), (3, 7200), (10, 21600), (500, 21600)):
            z = {"fehlversuche": fehl, "letzter_versuch": jetzt - pause + 1}
            self.assertIsNone(S.faellig(jetzt, k, z, False), fehl)
            z["letzter_versuch"] = jetzt - pause
            self.assertEqual(S.faellig(jetzt, k, z, False), "zeitplan", fehl)

    def test_abgelehnte_anmeldung_pausiert_bis_neu_gespeichert_wird(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "sicherung"))
        import emm_sicherung as dienst
        K.speichern({"allgemein": {"aktiv": True, "uhrzeit": "00:00"}})
        K.zugang_setzen("falsch")
        z, versuche = {}, []

        def sitzung(*a, **kw):
            versuche.append(1)
            raise S.AnmeldeFehler("Das Konto ist deaktiviert")
        jetzt = time.time()
        with mock.patch.object(S, "sitzung", sitzung), mock.patch.object(dienst, "zustand_schreiben", lambda z: None), mock.patch.object(dienst, "log", lambda t: None),                 mock.patch.object(K, "JETZT", os.path.join(self.d, "jetzt")):
            for i in range(5):
                dienst.einmal(z, jetzt + i * 86400)
            self.assertEqual((len(versuche), z["gesperrt"]), (1, "Das Konto ist deaktiviert"))
            os.utime(K.ZUGANG, (z["gesperrt_seit"] + 5,) * 2)                      # neu gespeichert
            dienst.einmal(z, jetzt + 6 * 86400)
            self.assertEqual(len(versuche), 2)


if __name__ == "__main__":
    unittest.main()
