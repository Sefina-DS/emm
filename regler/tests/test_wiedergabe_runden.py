import datetime
import unittest

from emm.kern import wiedergabe as w


def zeile(s, addr, n, regs=True):
    z = {"t": (datetime.datetime(2027, 1, 1, 12, 0) + datetime.timedelta(seconds=s)).isoformat(), "fc": 4, "addr": addr, "n": n}
    z.update({"regs": [0] * n} if regs else {"fehler": "keine Antwort"})
    return z


def runden(zeilen):
    fertig, akt = [], None
    for z in zeilen:
        akt = w._probe_zeile(akt, z, fertig.append)
    return fertig + [akt]


class Runden(unittest.TestCase):
    def test_haeufiger_leistungsblock_behaelt_die_uebrigen_werte(self):
        r = runden([zeile(0, 0, 12), zeile(2, 0x14, 10), zeile(4, 0x40, 6), zeile(5, 0, 12), zeile(10, 0, 12)])
        self.assertTrue(all(w._runde_fertig_lesbar(p) for p in r))

    def test_veraltete_und_ausgefallene_bloecke_gelten_nicht(self):
        r = runden([zeile(0, 0, 12), zeile(2, 0x14, 10), zeile(4, 0x40, 6), zeile(400, 0, 12), zeile(405, 0, 12, regs=False)])
        self.assertFalse(w._runde_fertig_lesbar(r[-2]))
        self.assertNotIn((4, 0), r[-1]["bloecke"])


if __name__ == "__main__":
    unittest.main()
