import json
import os
import re
import tempfile
import unittest

from emm.kern import speicherorte

EMM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "emm")


def schreibe(pfad, text="x\n"):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as f:
        f.write(text)


class Speicherorte(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.daten = os.path.join(self.tmp.name, "data")
        self.ram = os.path.join(self.tmp.name, "ram")
        self.alt = (speicherorte.DATEN, speicherorte.STATUS)
        speicherorte.DATEN = self.daten
        speicherorte.STATUS = os.path.join(self.tmp.name, "speicher.json")

    def tearDown(self):
        speicherorte.DATEN, speicherorte.STATUS = self.alt
        self.tmp.cleanup()

    def status(self, **kw):
        schreibe(speicherorte.STATUS, json.dumps(kw))

    def namen(self, pfade):
        return [os.path.basename(p) for p in pfade]

    def test_ohne_status_wie_bisher(self):
        out = speicherorte.poll_ordner(self.daten)
        self.assertEqual(speicherorte.schreib_datei(out, "pro", "2026-12-27T13:05:00"), os.path.join(out, "pro_2026-12-27.jsonl"))
        self.assertEqual(speicherorte.roh_ordner(self.daten), [out])

    def test_stunden_im_ram_und_alte_tagesdatei_zusammen(self):
        self.status(roh=self.ram, stunden=True)
        out = speicherorte.poll_ordner(self.daten)
        self.assertEqual(speicherorte.schreib_datei(out, "pro", "2026-12-27T13:05:00"), os.path.join(self.ram, "pro_2026-12-27_13.jsonl"))
        schreibe(os.path.join(out, "pro_2026-12-27.jsonl"))
        schreibe(os.path.join(self.ram, "pro_2026-12-27_14.jsonl"))
        schreibe(os.path.join(self.ram, "pro_2026-12-27_13.jsonl"))
        self.assertEqual(self.namen(speicherorte.dateien(self.daten, "pro", "2026-12-27")),
                         ["pro_2026-12-27.jsonl", "pro_2026-12-27_13.jsonl", "pro_2026-12-27_14.jsonl"])
        self.assertEqual(os.path.basename(speicherorte.datei(self.daten, "pro", "2026-12-27")), "pro_2026-12-27_14.jsonl")

    def test_fremder_zielordner_bleibt_unberuehrt(self):
        self.status(roh=self.ram, stunden=True)
        anders = os.path.join(self.tmp.name, "probe")
        self.assertEqual(speicherorte.schreib_datei(anders, "mic", "2026-12-27T13:05:00"), os.path.join(anders, "mic_2026-12-27.jsonl"))

    def test_nur_passende_namen(self):
        out = speicherorte.poll_ordner(self.daten)
        for n in ("pro_2026-12-27.jsonl.gz", "pro_2026-12-27.jsonl.gz.tmp", "pro_fernsteuerung_2026-12-27.jsonl", "pro_2026-12-26.jsonl"):
            schreibe(os.path.join(out, n))
        self.assertEqual(self.namen(speicherorte.dateien(self.daten, "pro", "2026-12-27")), ["pro_2026-12-27.jsonl.gz"])
        self.assertEqual(self.namen(speicherorte.dateien(self.daten, "*fernsteuerung", "2026-12-27")), ["pro_fernsteuerung_2026-12-27.jsonl"])
        self.assertEqual(speicherorte.tage(self.daten, "pro"), {"2026-12-26", "2026-12-27"})

    def test_niemand_sonst_baut_pfade_in_den_rohordner(self):
        verboten = re.compile(r"""["']poll["'],\s*["'f]""")
        treffer = []
        for ordner, _, namen in os.walk(EMM):
            for n in namen:
                if n.endswith(".py") and n != "speicherorte.py":
                    with open(os.path.join(ordner, n), encoding="utf-8") as f:
                        if verboten.search(f.read()):
                            treffer.append(n)
        self.assertEqual(treffer, [])

class StatusImRam(unittest.TestCase):
    """Statusdateien liegen im Arbeitsspeicher, wenn es den Ordner gibt; sonst wie bisher in `bericht`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.alt = (speicherorte.DATEN, speicherorte.STATUS_RAM)
        self.daten = os.path.join(self.tmp.name, "data")
        speicherorte.DATEN, speicherorte.STATUS_RAM = self.daten, os.path.join(self.tmp.name, "run")

    def tearDown(self):
        speicherorte.DATEN, speicherorte.STATUS_RAM = self.alt
        self.tmp.cleanup()

    def test_ohne_ram_ordner_bericht(self):
        karte = os.path.join(self.daten, "bericht", "x.json")
        self.assertEqual(speicherorte.status_schreibpfad(self.daten, "x.json"), karte)
        self.assertEqual(speicherorte.status_lesepfad(self.daten, "x.json"), karte)

    def test_mit_ram_ordner(self):
        os.makedirs(speicherorte.STATUS_RAM)
        karte = os.path.join(self.daten, "bericht", "x.json")
        ram = os.path.join(speicherorte.STATUS_RAM, "x.json")
        self.assertEqual(speicherorte.status_schreibpfad(self.daten, "x.json"), ram)
        self.assertEqual(speicherorte.status_lesepfad(self.daten, "x.json"), karte)      # noch nichts geschrieben: alte Datei zählt
        schreibe(ram, "{}")
        self.assertEqual(speicherorte.status_lesepfad(self.daten, "x.json"), ram)

    def test_anderer_datenordner_bleibt(self):
        os.makedirs(speicherorte.STATUS_RAM)
        anderer = os.path.join(self.tmp.name, "probe")
        self.assertEqual(speicherorte.status_schreibpfad(anderer, "x.json"), os.path.join(anderer, "bericht", "x.json"))



if __name__ == "__main__":
    unittest.main()
