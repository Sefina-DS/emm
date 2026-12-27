import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error

from emm.betrieb import archiv
from emm.betrieb import ausgabe
from emm.kern import archivdb

TAG = "2026-12-20"
T0 = datetime.datetime(2026, 12, 20, 10, 0).timestamp()
SPAETER = T0 + 3 * 86400


class Antwort:
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Ausgabe(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.daten, True)
        os.makedirs(os.path.join(self.daten, "poll"))
        with open(os.path.join(self.daten, "poll", "opendtu_%s.jsonl" % TAG), "w", encoding="utf-8") as f:
            for i, w in enumerate((100, 300)):
                t = T0 + 600 * i + 1
                f.write(json.dumps({"ts": t, "t": datetime.datetime.fromtimestamp(t).isoformat(), "dev": "opendtu", "ok": True,
                                    "erzeuger": [{"name": "Dach Sued", "w": w}]}) + "\n")
        archiv.nachtragen(self.daten, heute="2026-12-21", ausgabe=lambda *a: None)
        self.anfragen, self.kaputt = [], False

    def oeffnen(self, anfrage, timeout=0):
        if self.kaputt:
            raise urllib.error.HTTPError(anfrage.full_url, 401, "x", {}, io.BytesIO())
        self.anfragen.append(anfrage)
        return Antwort()

    def einrichten(self, **kw):
        d = dict(aktiv=True, art="influx2", url="http://192.0.2.10:8086", org="haus", ziel="emm", takt="5min", geheimnis="abc123")
        d.update(kw)
        return ausgabe.speichern(self.daten, d)

    def test_aus_ab_werk(self):
        self.assertEqual(ausgabe.lauf(self.daten, SPAETER, self.oeffnen), 0)
        self.assertEqual(self.anfragen, [])

    def test_uebertragen_nur_einmal_und_geheimnis_nur_im_kopf(self):
        a = self.einrichten()
        self.assertTrue(a["geheimnis_gesetzt"])
        self.assertNotIn("abc123", json.dumps(a))
        self.assertGreater(ausgabe.lauf(self.daten, SPAETER, self.oeffnen), 0)
        r = self.anfragen[0]
        self.assertEqual(r.get_header("Authorization"), "Token abc123")
        self.assertIn("/api/v2/write?org=haus&bucket=emm&precision=s", r.full_url)
        self.assertIn("emm,geraet=Dach\\ Sued ", r.data.decode("utf-8"))
        self.assertEqual(ausgabe.lauf(self.daten, SPAETER, self.oeffnen), 0)

    def test_fehler_wird_gemerkt_und_nachgeholt(self):
        self.einrichten(art="influx1", benutzer="u1")
        self.kaputt = True
        self.assertEqual(ausgabe.lauf(self.daten, SPAETER, self.oeffnen), 0)
        self.assertEqual(ausgabe.stand(self.daten)["fehler"], "Antwort 401 der Datenbank")
        self.kaputt = False
        self.assertGreater(ausgabe.lauf(self.daten, SPAETER, self.oeffnen), 0)
        self.assertEqual(ausgabe.stand(self.daten)["fehler"], "")

    def test_stunde_erst_wenn_sie_vorbei_ist(self):
        self.einrichten(takt="stunde")
        self.assertEqual(ausgabe.lauf(self.daten, T0 + 1800, self.oeffnen), 0)
        self.assertGreater(ausgabe.lauf(self.daten, T0 + 4300, self.oeffnen), 0)

    def test_unsinnige_einstellungen(self):
        for kw in ({"url": "ftp://x"}, {"url": "http://a:b@192.0.2.1"}, {"ziel": ""}, {"takt": "sekunde"}):
            with self.assertRaises(ValueError):
                self.einrichten(**kw)


if __name__ == "__main__":
    unittest.main()
