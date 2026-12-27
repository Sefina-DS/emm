import datetime
import gzip
import json
import os
import tempfile
import unittest
from unittest import mock

from emm.betrieb import archiv
from emm.kern import archivdb
from emm.kern import speicherbetrieb
from emm.kern import speicherorte

TAG = "2026-12-20"
T0 = datetime.datetime(2026, 12, 20, 12, 0, 0).timestamp()


def zeile(t, **kw):
    return json.dumps(dict({"t": datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds"), "ts": t}, **kw))


class StickKopie(unittest.TestCase):
    def test_nach_wiederstecken_wird_erneut_kopiert(self):
        folge = [{"daten": "ok"}, {"daten": "ok"}, {"daten": "fehlt"}, {"daten": "ok"}]
        kopien, takt = [], []

        def schlaf(_):
            takt.append(1)
            if len(takt) == len(folge):
                raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(speicherorte, "status", lambda: {"stick": folge[len(takt)]}), \
                mock.patch.object(archiv, "auf_sticks", lambda *a: kopien.append(len(takt))), \
                mock.patch.object(archiv, "TagesArchiv", mock.MagicMock()), \
                mock.patch.object(archiv, "nachtragen", lambda *a, **k: 0), \
                mock.patch.object(speicherbetrieb, "alte_rohdaten_loeschen", lambda *a: []), \
                mock.patch.object(archiv.time, "sleep", schlaf):
            with self.assertRaises(KeyboardInterrupt):
                archiv.dienst(d)
        self.assertEqual(kopien, [0, 3])


class Archiv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.daten = self.tmp.name
        self.poll = speicherorte.poll_ordner(self.daten)
        os.makedirs(self.poll)

    def tearDown(self):
        self.tmp.cleanup()

    def schreibe(self, name, zeilen, art="a"):
        with open(os.path.join(self.poll, name), art, encoding="utf-8") as f:
            f.write("".join(z + "\n" for z in zeilen))

    def lauf(self, bis):
        a = archiv.TagesArchiv(self.daten, TAG)
        try:
            return a.lauf(jetzt=bis)
        finally:
            a.schliessen()

    def erzeuger(self, t, w):
        return zeile(t, dev="opendtu", erzeuger=[{"name": "Dach", "w": w, "erreichbar": True, "eingaenge": [{"w": w / 2}, {"w": w / 2}]}])

    def test_mittel_hoechstwert_und_eingaenge(self):
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 1, 100), self.erzeuger(T0 + 2, 300)])
        self.assertEqual(self.lauf(T0 + 1000), 1)
        (t, geraet, w), = archivdb.werte(self.daten, TAG)
        self.assertEqual((t, geraet), (int(T0), "Dach"))
        self.assertEqual(w["w"], [200.0, 100, 300, 300])
        self.assertEqual(w["eingaenge2_w"][0], 100.0)

    def test_offenes_fenster_bleibt_liegen(self):
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 1, 100)])
        self.assertEqual(self.lauf(T0 + 200), 0)

    def test_abgelegtes_wird_nach_neustart_mit_wenig_rohwerten_nicht_ueberschrieben(self):
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 1, 100), self.erzeuger(T0 + 2, 300)])
        self.lauf(T0 + 1000)
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 2, 999), self.erzeuger(T0 + 301, 50)], art="w")
        self.assertEqual(self.lauf(T0 + 2000), 1)
        self.assertEqual([w["w"][0] for _, _, w in archivdb.werte(self.daten, TAG)], [200.0, 50.0])

    def test_fehler_und_gepackte_datei(self):
        with gzip.open(os.path.join(self.poll, "akku_%s.jsonl.gz" % TAG), "wt", encoding="utf-8") as f:
            f.write(zeile(T0 + 5, dev="akku", akkus=[{"name": "A", "soc": 50, "w": 10}]) + "\n" + zeile(T0 + 6, dev="akku", fehler="x") + "\n")
        self.lauf(T0 + 1000)
        self.assertEqual(archivdb.werte(self.daten, TAG)[0][1], "akku:A")
        c = archivdb.lesend(self.daten, TAG[:7])
        self.assertEqual(c.execute("SELECT bloecke, fehler FROM qualitaet5").fetchone(), (2, 1))
        c.close()

    def test_alte_tage_ohne_rohwerte_werden_uebernommen_und_verglichen(self):
        os.makedirs(os.path.join(self.daten, "statistik"))
        with open(os.path.join(self.daten, "statistik", "tage.json"), "w", encoding="utf-8") as f:
            json.dump({"2026-11-30": {"bezug": 4.5, "lasten": None}}, f)
        archiv.nachtragen(self.daten, heute=TAG, ausgabe=lambda *a: None)
        self.assertEqual(archivdb.tagessummen(self.daten), {"2026-11-30": {"bezug": 4.5}})
        self.assertEqual(archiv.vergleich(self.daten), [])

    def test_saubere_kopie(self):
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 1, 100)])
        self.lauf(T0 + 1000)
        kopien = archivdb.sichern(self.daten, os.path.join(self.daten, "kopie"))
        self.assertEqual([os.path.basename(p) for p in kopien], ["emm_2026-12.db"])

    def test_sicherung_und_einspielen(self):
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 1, 100)])
        self.lauf(T0 + 1000)
        archivdb.sichern(self.daten, os.path.join(self.daten, "kopie"))
        neu = tempfile.TemporaryDirectory()
        self.addCleanup(neu.cleanup)
        self.assertEqual(archiv.einspielen(neu.name, os.path.join(self.daten, "kopie"), ausgabe=lambda *a: None), 1)
        self.assertEqual(archivdb.werte(neu.name, TAG), archivdb.werte(self.daten, TAG))

    def einstellung(self, **kw):
        os.makedirs(os.path.join(self.daten, "konfig"), exist_ok=True)
        with open(os.path.join(self.daten, "konfig", "speicher.json"), "w", encoding="utf-8") as f:
            json.dump(kw, f)

    def test_loeschen_nur_archivierte_alte_tage_und_nur_wenn_eingeschaltet(self):
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 1, 100)])
        self.schreibe("opendtu_2026-12-19.jsonl", [self.erzeuger(T0 - 86400, 100)])
        archiv.nachtragen(self.daten, heute="2026-12-21", ausgabe=lambda *a: None)
        self.schreibe("opendtu_2026-12-18.jsonl", [self.erzeuger(T0 - 2 * 86400, 100)])      # nie archiviert
        self.assertEqual(speicherbetrieb.alte_rohdaten_loeschen(self.daten, "2027-01-30"), [])
        self.einstellung(loeschen=True, roh_tage=7)
        self.assertEqual(speicherbetrieb.alte_rohdaten_loeschen(self.daten, "2026-12-27"),
                         [os.path.join(self.poll, "opendtu_2026-12-19.jsonl")])
        self.assertEqual(sorted(os.listdir(self.poll)), ["opendtu_2026-12-18.jsonl", "opendtu_%s.jsonl" % TAG])

    def test_ziel_nach_datentraeger(self):
        mounts = os.path.join(self.daten, "mounts")
        with open(mounts, "w", encoding="utf-8") as f:
            f.write("/dev/mmcblk0p2 / ext4 rw 0 0\n/dev/sda1 /mnt/emmdata ext4 rw 0 0\n")
        self.assertFalse(speicherbetrieb.auf_sd_karte("/mnt/emmdata/data", mounts))
        self.assertTrue(speicherbetrieb.auf_sd_karte("/srv/emm/data", mounts))

    def test_stundendateien_im_arbeitsspeicher_aufraeumen(self):
        ram = os.path.join(self.daten, "ram")
        os.makedirs(ram)
        for h in ("09", "10", "11", "12"):
            with open(os.path.join(ram, "pro_%s_%s.jsonl" % (TAG, h)), "w", encoding="utf-8") as f:
                f.write("x" * 100)
        self.assertEqual(speicherbetrieb.ram_aufraeumen(ram, T0 + 60), ["pro_%s_09.jsonl" % TAG])
        self.assertEqual(speicherbetrieb.ram_aufraeumen(ram, T0 + 60, grenze_b=150), ["pro_%s_10.jsonl" % TAG, "pro_%s_11.jsonl" % TAG])

    def test_abgelegte_tageswerte_bleiben_gueltig(self):
        os.makedirs(os.path.join(self.daten, "statistik"))
        with open(os.path.join(self.daten, "statistik", "tage.json"), "w", encoding="utf-8") as f:
            json.dump({TAG: {"bezug": 5.64}}, f)
        self.schreibe("opendtu_%s.jsonl" % TAG, [self.erzeuger(T0 + 1, 100)])
        archiv.nachtragen(self.daten, heute="2026-12-21", ausgabe=lambda *a: None)
        self.assertEqual(archivdb.tagessummen(self.daten)[TAG]["bezug"], 5.64)


if __name__ == "__main__":
    unittest.main()
