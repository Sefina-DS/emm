"""HTTP-Kommunikator (Phase S1, nur Lesen): Transport, Shelly-Lesen, Pool, Aufträge, Status. Mit lokalem HTTP-Server und mit Attrappen."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import kommunikator as km                      # noqa: E402
from emm.betrieb import kommunikator_http as kh                 # noqa: E402
from emm.hersteller.shelly import lesen                         # noqa: E402
from emm.transport import http_rpc                              # noqa: E402
from emm.transport.http_rpc import HttpFehler                   # noqa: E402

HIER = os.path.dirname(os.path.abspath(__file__))


class Server:
    """Lokaler Shelly-Ersatz: /rpc/Switch.GetStatus?id=N, /pm/..., /langsam (schläft), /kaputt (kein JSON), /404."""

    def __init__(self):
        outer = self
        self.anfragen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.anfragen.append(self.path)
                if self.path.startswith("/langsam"):
                    time.sleep(1.0)
                if self.path.startswith("/404"):
                    self.send_error(404)
                    return
                if self.path.startswith("/kaputt"):
                    body = b"<html>"
                elif self.path.startswith("/rpc/Switch.GetStatus"):
                    body = json.dumps({"id": 0, "output": True, "apower": 41.5, "voltage": 231.2, "current": 0.2}).encode()
                elif self.path.startswith("/pm"):
                    body = json.dumps({"apower": 123.456, "voltage": 230.0, "aenergy": {"total": 5000.5}, "ret_aenergy": {"total": 12.0}}).encode()
                else:
                    body = b"{}"
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass                                                           # der Client hat wegen Zeitüberschreitung schon aufgegeben
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.host = "127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def schliessen(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Transport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server()

    @classmethod
    def tearDownClass(cls):
        cls.s.schliessen()

    def test_get_liefert_json(self):
        self.assertEqual(http_rpc.get(self.s.host, "/rpc/Switch.GetStatus?id=0")["apower"], 41.5)

    def test_fehlerarten(self):
        for pfad, art in (("/404", "HTTPError"), ("/kaputt", "JSONDecodeError")):
            with self.assertRaises(HttpFehler) as c:
                http_rpc.get(self.s.host, pfad)
            self.assertEqual(c.exception.art, art, pfad)
        with self.assertRaises(HttpFehler) as c:
            http_rpc.get(self.s.host, "/langsam", timeout=0.3)
        self.assertIn(c.exception.art, ("TimeoutError", "URLError", "timeout"))
        with self.assertRaises(HttpFehler):
            http_rpc.get("127.0.0.1:1", "/x", timeout=0.5)                      # Verbindung abgelehnt

    def test_ungueltige_angaben_werden_nicht_gesendet(self):
        for host, pfad in (("a b", "/x"), ("evil.com/pfad", "/x"), ("user@host", "/x"), ("", "/x"), (self.s.host, "x"), (self.s.host, "/../etc"), (self.s.host, "/x y"),
                           (self.s.host, "http://andere/x"), (None, "/x")):
            with self.assertRaises(HttpFehler):
                http_rpc.get(host, pfad)
        self.assertEqual(self.s.anfragen.count("x"), 0)


class ShellyLesen(unittest.TestCase):
    def _dateien(self, lasten=None, anlage=None):
        d = tempfile.mkdtemp()
        q = {}
        if lasten is not None:
            q["lasten"] = os.path.join(d, "lasten.json")
            json.dump({"lasten": lasten}, open(q["lasten"], "w"))
        if anlage is not None:
            q["anlage"] = os.path.join(d, "anlage.json")
            json.dump({"wechselrichter": anlage}, open(q["anlage"], "w"))
        return q

    def test_geraeteliste_und_schluessel(self):
        q = self._dateien([{"name": "A", "ip": "192.0.2.1", "ausgang": 1, "phase": "L1"}, {"name": "A", "ip": "192.0.2.2"}, {"name": "ohne ip"}],
                          [{"name": "Solar", "art": "shelly", "ip": "192.0.2.3", "abfrage": "/rpc/PM1.GetStatus?id=0"}, {"name": "Growatt", "art": "growatt", "ip": "x"}])
        g = lesen.geraete(q)
        self.assertEqual([x["schluessel"] for x in g], ["last:A", "last:A#2", "erzeuger:Solar"])
        self.assertEqual(lesen.pfad(g[0]), "/rpc/Switch.GetStatus?id=1")
        self.assertEqual(lesen.pfad(g[2]), "/rpc/PM1.GetStatus?id=0")

    def test_fehlende_oder_kaputte_dateien_sind_leer(self):
        self.assertEqual(lesen.geraete({"lasten": "/gibt/es/nicht", "anlage": ""}), [])
        d = tempfile.mkdtemp()
        p = os.path.join(d, "x.json")
        open(p, "w").write("{kaputt")
        self.assertEqual(lesen.geraete({"lasten": p}), [])

    def test_eintraege_gleich_wie_die_bisherige_aufzeichnung(self):
        """Gleiche Werte wie `poller/shelly_spannung.py` gegen denselben Server."""
        poller = os.path.join(HIER, "..", "..", "poller")
        if not os.path.exists(os.path.join(poller, "shelly_spannung.py")):
            self.skipTest("Werkzeugordner nicht vorhanden")
        sys.path.insert(0, poller)
        import shelly_spannung as alt
        s = Server()
        try:
            last = {"name": "L", "ip": s.host, "ausgang": 0, "phase": "L2"}
            erz = {"name": "E", "ip": s.host, "abfrage": "/pm?id=0"}
            self.assertEqual(alt.lese(last), lesen.eintrag(dict(last, art="last"), http_rpc.get(s.host, "/rpc/Switch.GetStatus?id=0")))
            self.assertEqual(alt.lese_erzeuger(erz), lesen.eintrag(dict(erz, art="erzeuger"), http_rpc.get(s.host, "/pm?id=0")))
            self.assertEqual(alt.zeile([1], 1800000000.0, [2]), lesen.zeile([1], [2], 1800000000.0))
            self.assertEqual(alt.zeile([1], 1800000000.0), lesen.zeile([1], [], 1800000000.0))
        finally:
            s.schliessen()


def _geraete(n, art="last"):
    return [{"schluessel": "%s:g%d" % (art, i), "name": "g%d" % i, "ip": "192.0.2.%d" % (i % 250 + 1), "art": art, "ausgang": 0, "phase": "L1"} for i in range(n)]


class Modul:
    """Treiber-Attrappe: feste Geräteliste, sonst die echten Funktionen."""

    def __init__(self, liste):
        self.liste = liste
        self.pfad, self.eintrag, self.zeile = lesen.pfad, lesen.eintrag, lesen.zeile

    def geraete(self, quellen):
        return [dict(g) for g in self.liste]


def _kom(liste, abfrage, **k):
    out, lauf = tempfile.mkdtemp(), tempfile.mkdtemp()
    cfg = kh.konfig_aus_dict(dict({"transport": "http-rpc", "treiber": "shelly", "out": out, "lauf": lauf, "arbeiter": 8, "timeout_s": 1.0}, **k))
    kom = kh.HttpKommunikator(cfg, abfrage=abfrage, modul=Modul(liste))
    for u in ("auftraege", "antworten", "schreiben"):
        os.makedirs(os.path.join(lauf, u), exist_ok=True)
    return kom, out, lauf


class Runde(unittest.TestCase):
    def test_zeile_status_und_datei(self):
        kom, out, lauf = _kom(_geraete(3) + _geraete(1, "erzeuger"),
                              lambda ip, pfad, t: {"voltage": 230.0, "apower": 12.34, "output": True, "current": 0.1, "aenergy": {"total": 1.0}})
        z = kom.runde()
        self.assertEqual((z["dev"], len(z["lasten"]), len(z["erzeuger"])), ("shelly", 3, 1))
        datei = [f for f in os.listdir(out) if f.startswith("shelly_")]
        self.assertEqual(len(datei), 1)
        self.assertEqual(json.loads(open(os.path.join(out, datei[0])).readline())["ts"], z["ts"])
        kom.status_schreiben(erzwingen=True)
        st = json.load(open(os.path.join(lauf, "status.json")))
        self.assertEqual((st["geraete_anzahl"], st["arbeiter"], st["schreiben_erlaubt"]), (4, 8, False))
        self.assertEqual(st["geraete"]["last:g0"]["ok"], 1)

    def test_ausgefallene_geraete_halten_die_anderen_nicht_auf(self):
        tot = {"last:g%d" % i for i in range(0, 100, 5)}                         # 20 von 100 antworten nicht

        def abfrage(ip, pfad, timeout):
            n = int(ip.split(".")[-1]) - 1
            if "last:g%d" % n in tot:
                time.sleep(0.3)
                raise HttpFehler("Zeitüberschreitung", "TimeoutError")
            return {"voltage": 230.0, "apower": 1.0, "output": False, "current": 0.0}
        kom, _, _ = _kom(_geraete(100), abfrage, arbeiter=10)
        t0 = time.time()
        z = kom.runde()
        dauer = time.time() - t0
        self.assertEqual(len(z["lasten"]), 100)
        self.assertEqual(sum(1 for e in z["lasten"] if e.get("fehler") == "TimeoutError"), 20)
        self.assertLess(dauer, 2.0, dauer)                                        # nacheinander wären es 6 s
        self.assertEqual(kom.statistik["last:g0"]["fehler_serie"], 1)
        self.assertEqual(kom.statistik["last:g1"]["ok"], 1)

    def test_fehlerserie_und_erholung(self):
        zustand = {"tot": True}

        def abfrage(ip, pfad, t):
            if zustand["tot"]:
                raise HttpFehler("x", "URLError")
            return {"voltage": 1, "apower": 1, "output": True, "current": 0}
        kom, _, _ = _kom(_geraete(1), abfrage)
        kom.runde(); kom.runde()
        self.assertEqual(kom.statistik["last:g0"]["fehler_serie"], 2)
        zustand["tot"] = False
        kom.runde()
        self.assertEqual(kom.statistik["last:g0"]["fehler_serie"], 0)

    def test_fehler_des_treibers_beenden_den_dienst_nicht(self):
        kom, _, _ = _kom(_geraete(2), lambda ip, p, t: ["keine", "Liste"])
        z = kom.runde()
        self.assertTrue(all(e.get("fehler") == "ValueError" for e in z["lasten"]))
        kom, _, _ = _kom(_geraete(1), lambda ip, p, t: (_ for _ in ()).throw(RuntimeError("x")))
        self.assertEqual(kom.runde()["lasten"][0]["fehler"], "RuntimeError")

    def test_liste_aendert_sich_zwischen_runden(self):
        kom, _, _ = _kom(_geraete(3), lambda ip, p, t: {"voltage": 1, "apower": 1, "output": True, "current": 0})
        kom.runde()
        kom.modul.liste = _geraete(2)
        kom.runde()
        self.assertEqual(sorted(kom.statistik), ["last:g0", "last:g1"])

    def test_keine_geraete_keine_zeile(self):
        kom, out, _ = _kom([], lambda *a: {})
        self.assertIsNone(kom.runde())
        self.assertEqual(os.listdir(out), [])

    def test_probe_schreibt_nichts(self):
        kom, out, _ = _kom(_geraete(1), lambda ip, p, t: {"voltage": 1, "apower": 1, "output": True, "current": 0})
        kom.probe = True
        kom.runde()
        self.assertEqual(os.listdir(out), [])
        self.assertEqual(len(kom.letzte_zeilen), 1)


class Auftraege(unittest.TestCase):
    def _senden(self, kom, lauf, kennung, ordner="auftraege", **a):
        pfad = os.path.join(lauf, ordner, kennung + ".json")
        with open(pfad, "w") as f:
            json.dump(a, f)
        kom.auftraege_abarbeiten()
        with open(os.path.join(lauf, "antworten", kennung + ".json")) as f:
            return json.load(f)

    def test_lesen_erlaubt_nur_lesende_pfade(self):
        kom, _, lauf = _kom(_geraete(1), lambda ip, pfad, t: {"pfad": pfad})
        kom.runde()
        a = self._senden(kom, lauf, "a1", geraet="last:g0", art="lesen", parameter={"pfad": "/rpc/Shelly.GetStatus"})
        self.assertTrue(a["ok"] and a["antwort"]["pfad"] == "/rpc/Shelly.GetStatus")
        self.assertTrue(self._senden(kom, lauf, "a2", geraet="last:g0", art="lesen", parameter={"pfad": "/shelly"})["ok"])
        for i, p in enumerate(("/rpc/Switch.Set?id=0&on=true", "/rpc/Shelly.Reboot", "/relay/0?turn=on", "/rpc/Sys.SetConfig", "rpc/Shelly.GetStatus", "/rpc/../x", None)):
            a = self._senden(kom, lauf, "b%d" % i, geraet="last:g0", art="lesen", parameter={"pfad": p})
            self.assertFalse(a["ok"], p)

    def test_schreibende_arten_und_unbekanntes(self):
        aufrufe = []
        kom, _, lauf = _kom(_geraete(1), lambda ip, pfad, t: aufrufe.append(pfad) or {})
        kom.runde()
        n = len(aufrufe)
        for i, art in enumerate(("schalten", "regel", "einstellung", "uhr_stellen")):            # ohne `schreiben = true` (Vorgabe) wird nichts geschaltet
            a = self._senden(kom, lauf, "s%d" % i, ordner="schreiben", geraet="last:g0", art=art, parameter={"an": True})
            self.assertFalse(a["ok"], art)
            self.assertTrue("nicht freigegeben" in a["fehler"] or "nur die schreibende Art schalten" in a["fehler"], a["fehler"])
        self.assertFalse(self._senden(kom, lauf, "u1", geraet="gibts nicht", art="lesen", parameter={"pfad": "/shelly"})["ok"])
        self.assertFalse(self._senden(kom, lauf, "u2", geraet="last:g0", art="was", parameter={})["ok"])
        self.assertEqual(len(aufrufe), n)                                         # nichts an ein Gerät gesendet

    def test_konfiguration(self):
        grund = {"transport": "http-rpc", "treiber": "shelly"}
        self.assertFalse(kh.konfig_aus_dict(grund).schreiben)                      # Vorgabe: nur Lesen
        self.assertTrue(kh.konfig_aus_dict(dict(grund, schreiben=True)).schreiben)
        for schlecht in ({"transport": "rs485"}, {"treiber": "../x"}, {"intervall_s": 1}, {"timeout_s": 60}, {"arbeiter": 0}, {"arbeiter": 100}, {"arbeiter": True},
                         {"quellen": {"lasten": 5}}, {"schreiben": "ja"}, {"schreiben": 1}):
            with self.assertRaises(km.KonfigFehler, msg=schlecht):
                kh.konfig_aus_dict(dict(grund, **schlecht))


class Takt(unittest.TestCase):
    """Der Takt liegt auf einem festen Raster (Fehler vom 2026-12-19: jede Wartestufe von 0,1 s schoss etwas über, 10 s wuchsen so auf 10,04 s)."""

    class Uhr:
        t = 1_800_000_000.0

        def __call__(self):
            return self.t

    class Halt:
        UEBERSCHUSS_S = 0.004                                   # wie im Betrieb: ein Warten dauert etwas länger als verlangt

        def __init__(self, uhr, runden):
            self.uhr, self.n = uhr, runden

        def is_set(self):
            return self.n <= 0

        def wait(self, s):
            self.uhr.t += s + self.UEBERSCHUSS_S

    def _lauf(self, dauer_liste, intervall=10.0, runden=20):
        uhr = self.Uhr()
        t0 = uhr.t
        starts = []
        kom, _, _ = _kom(_geraete(1), lambda *a: {"voltage": 1, "apower": 1, "output": True, "current": 0}, intervall_s=intervall)
        kom.jetzt = uhr
        kom.halt = self.Halt(uhr, runden)
        zaehler = [0]

        def runde(pool=None):
            starts.append(uhr.t - t0)
            uhr.t += dauer_liste[zaehler[0] % len(dauer_liste)]
            zaehler[0] += 1
            kom.halt.n -= 1
        kom.runde = runde
        kom.lauf()
        return starts

    def test_die_abweichung_waechst_nicht(self):
        starts = self._lauf([0.37])
        self.assertEqual(len(starts), 20)
        for i, s in enumerate(starts):
            self.assertLess(abs(s - i * 10.0), 0.2, (i, s))              # nach 19 Runden höchstens ein Wartestufen-Überschuss, nicht 19 davon
        self.assertLess(starts[-1] - 190.0, 0.2)

    def test_schwankende_rundendauer_verschiebt_das_raster_nicht(self):
        starts = self._lauf([0.2, 1.4, 0.3, 2.9, 0.37])
        for i, s in enumerate(starts):
            self.assertLess(abs(s - i * 10.0), 0.2, (i, s))

    def test_zu_lange_runde_holt_nicht_auf(self):
        starts = self._lauf([0.3, 12.0, 0.3, 0.3, 0.3], runden=5)
        abstaende = [b - a for a, b in zip(starts, starts[1:])]
        self.assertAlmostEqual(abstaende[0], 10.0, delta=0.2)
        self.assertAlmostEqual(abstaende[1], 12.0, delta=0.2)             # überzogen: sofort die nächste Runde
        self.assertTrue(all(9.8 <= x <= 10.3 for x in abstaende[2:]), abstaende)   # danach wieder im Takt, kein Aufholen mit kurzen Abständen


class MitEchtemServer(unittest.TestCase):
    def test_lauf_gegen_lokalen_server_und_aufruf_ueber_main(self):
        s = Server()
        d = tempfile.mkdtemp()
        lasten = os.path.join(d, "lasten.json")
        json.dump({"lasten": [{"name": "L%d" % i, "ip": s.host, "ausgang": i, "phase": "L1"} for i in range(5)]}, open(lasten, "w"))
        anlage = os.path.join(d, "anlage.json")
        json.dump({"wechselrichter": [{"name": "Solar", "art": "shelly", "ip": s.host, "abfrage": "/pm?id=0"}]}, open(anlage, "w"))
        out, lauf = os.path.join(d, "poll"), os.path.join(d, "lauf")
        toml = os.path.join(d, "shelly-http-test.toml")
        with open(toml, "w") as f:
            f.write('transport = "http-rpc"\ntreiber = "shelly"\nout = %s\nlauf = %s\nintervall_s = 2\n[quellen]\nlasten = %s\nanlage = %s\n'
                    % tuple(json.dumps(x) for x in (out, lauf, lasten, anlage)))
        try:
            ausgabe = io.StringIO()
            with contextlib.redirect_stdout(ausgabe):
                rc = km.main(["--konfig", toml, "--probe"])
            self.assertEqual(rc, 0)
            zeile = json.loads([l for l in ausgabe.getvalue().splitlines() if l.startswith("{")][0])
            self.assertEqual((len(zeile["lasten"]), len(zeile["erzeuger"])), (5, 1))
            self.assertEqual(zeile["erzeuger"][0]["w"], 123.5)
            self.assertFalse(os.path.exists(out))                                  # Probe schreibt nichts
            cfg = kh.konfig_laden(toml)
            kom = kh.HttpKommunikator(cfg)
            kom.name = "shelly-http-test"
            t = threading.Thread(target=kom.lauf, daemon=True)
            t.start()
            a = km.auftrag_senden(lauf, "e2e1", {"geraet": "last:L2", "art": "lesen", "parameter": {"pfad": "/rpc/Switch.GetStatus?id=2"}}, warte_s=10)
            self.assertTrue(a["ok"], a)
            self.assertEqual(a["antwort"]["apower"], 41.5)
            time.sleep(2.3)                                                        # zweite Runde
            kom.halt.set()
            t.join(5)
            zeilen = open(os.path.join(out, [f for f in os.listdir(out) if f.startswith("shelly_")][0])).read().splitlines()
            self.assertGreaterEqual(len(zeilen), 2)
            kom.status_schreiben(erzwingen=True)
            st = json.load(open(os.path.join(lauf, "status.json")))
            self.assertEqual((st["geraete_anzahl"], st["geraete"]["last:L0"]["fehler"]), (6, 0))
        finally:
            s.schliessen()


if __name__ == "__main__":
    unittest.main()
