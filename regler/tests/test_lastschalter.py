"""Lastschalter: Lasten schalten über den Kommunikator, mit Rückfall auf den direkten Weg. Mit echtem Kommunikator (Attrappen-Geräte) und Laufordner im Temp-Verzeichnis."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import lastschalter                            # noqa: E402
from emm.kern import lasten                                     # noqa: E402
from tests import test_shelly_schalten as T                     # noqa: E402


def _umgebung(schreiben=True, mit_status=True):
    """Konfigordner und Laufordner wie am Pi; der Kommunikator läuft in einem Thread und arbeitet Aufträge ab."""
    konf, daten, out = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
    lauf = tempfile.mkdtemp()
    with open(os.path.join(konf, "shelly-http-01.toml"), "w") as f:
        f.write('transport = "http-rpc"\ntreiber = "shelly"\nschreiben = %s\nlauf = "%s"\n' % ("true" if schreiben else "false", lauf.replace("\\", "/")))
    g = T.Geraete()
    from emm.betrieb import kommunikator_http as kh
    cfg = kh.konfig_aus_dict({"transport": "http-rpc", "treiber": "shelly", "out": out, "lauf": lauf, "daten": daten, "schreiben": schreiben, "timeout_s": 1.0})
    kom = kh.HttpKommunikator(cfg, abfrage=g, modul=T.Modul(T.LISTE))
    for u in ("auftraege", "antworten", "schreiben"):
        os.makedirs(os.path.join(lauf, u), exist_ok=True)
    kom.runde()
    if mit_status:
        kom.status_schreiben(erzwingen=True)
    ende = threading.Event()

    def lauf_fn():
        while not ende.is_set():
            kom.auftraege_abarbeiten()
            time.sleep(0.01)
    th = threading.Thread(target=lauf_fn, daemon=True)
    th.start()
    return konf, lauf, g, ende, th


class Schalter(unittest.TestCase):
    def setUp(self):
        T.schreibweg._zeiten.clear()

    def _mit(self, **kw):
        konf, lauf, g, ende, th = _umgebung(**kw)
        self.addCleanup(lambda: (ende.set(), th.join(2)))
        direkt = []
        s = lastschalter.schalter(lambda *a: direkt.append(a) or {"direkt": True}, ordner=konf, basis=tempfile.mkdtemp())
        return s, g, direkt

    def test_schaltet_ueber_den_kommunikator(self):
        s, g, direkt = self._mit()
        a = s("192.0.2.10", 0, True, 90)
        self.assertTrue(a["ok"])
        self.assertEqual(g.sets(), ["/rpc/Switch.Set?id=0&on=true&toggle_after=90"])
        self.assertEqual(direkt, [])
        self.assertTrue(s("192.0.2.10", 0, False)["ok"])
        self.assertEqual(g.sets()[-1], "/rpc/Switch.Set?id=0&on=false")

    def test_ohne_freigabe_direkt(self):
        s, g, direkt = self._mit(schreiben=False)
        s("192.0.2.10", 0, True, 90)
        self.assertEqual(direkt, [("192.0.2.10", 0, True, 90)])
        self.assertEqual(g.sets(), [])

    def test_veralteter_status_direkt(self):
        konf, lauf, g, ende, th = _umgebung()
        self.addCleanup(lambda: (ende.set(), th.join(2)))
        direkt = []
        spaeter = lambda: time.time() + 60
        s = lastschalter.schalter(lambda *a: direkt.append(a), ordner=konf, jetzt=spaeter)
        s("192.0.2.10", 0, True, 90)
        self.assertEqual(len(direkt), 1)
        self.assertEqual(g.sets(), [])

    def test_ablehnung_wird_nicht_umgangen(self):
        s, g, direkt = self._mit()
        with self.assertRaises(RuntimeError):
            s("192.0.2.99", 0, True, 90)                       # kein Gerät der Liste
        self.assertEqual(direkt, [])

    def test_ohne_antwort_einschalten_fehler_ausschalten_direkt(self):
        konf, lauf, g, ende, th = _umgebung()
        ende.set()
        th.join(2)                                             # Kommunikator antwortet nicht mehr
        direkt = []
        s = lastschalter.schalter(lambda *a: direkt.append(a), ordner=konf)
        orig = lastschalter.WARTE_S
        lastschalter.WARTE_S = 0.3
        self.addCleanup(setattr, lastschalter, "WARTE_S", orig)
        with self.assertRaises(TimeoutError):
            s("192.0.2.10", 0, True, 90)
        self.assertEqual(direkt, [])
        s("192.0.2.10", 0, False)
        self.assertEqual(direkt, [("192.0.2.10", 0, False, None)])

    def test_lasten_nutzt_den_eingehaengten_weg(self):
        vorher = lasten._schaltweg
        self.addCleanup(lasten.schaltweg_setzen, vorher)
        aufrufe = []
        lasten.schaltweg_setzen(lambda *a: aufrufe.append(a) or "x")
        self.assertEqual(lasten._schalten("1.2.3.4", 1, True, 60), "x")
        self.assertEqual(aufrufe, [("1.2.3.4", 1, True, 60)])
        lasten.schaltweg_setzen(None)
        direkt = []
        orig = lasten._hole
        lasten._hole = lambda ip, pfad, timeout=1.5: direkt.append((ip, pfad)) or {}
        self.addCleanup(setattr, lasten, "_hole", orig)
        lasten._schalten("1.2.3.4", 1, True, 60)
        self.assertEqual(direkt, [("1.2.3.4", "/rpc/Switch.Set?id=1&on=true&toggle_after=60")])


if __name__ == "__main__":
    unittest.main()
