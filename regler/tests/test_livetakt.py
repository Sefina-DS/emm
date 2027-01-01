"""Leistungsblöcke haben ihren eigenen, kürzeren Takt, über Kabel und über den Netzwerkstick."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import registerbus_tcp as rb     # noqa: E402
from emm.kern import verbindungen               # noqa: E402


class Uhr:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def lauf(anzahl_live, anzahl_uebrig, dauer=240.0, pause=2.4):
    """Das Lesen im Hintergrund nachgestellt: je Anfrage vergeht `pause`. Gibt je Fenster die längste Lücke zurück."""
    uhr = Uhr()
    bus = rb.Bus("x", pause_s=pause, jetzt=uhr)
    live = [(4, 1000 + i * 200, 2) for i in range(anzahl_live)]
    uebrig = [(4, 5000 + i * 200, 2) for i in range(anzahl_uebrig)]
    bus.planen(1, live + uebrig, (), live, 5.0)
    gelesen = {}
    while uhr.t < 1000.0 + dauer:
        n = bus._faellig()
        if n:
            n[1].t = uhr.t
            gelesen.setdefault(n[1].start, []).append(uhr.t)
        uhr.t += pause
    luecke = {s: max(b - a for a, b in zip(z, z[1:])) for s, z in gelesen.items() if len(z) > 1}
    return [luecke[b[1]] for b in live], [luecke.get(b[1]) for b in uebrig]


class Stick(unittest.TestCase):
    def test_leistung_kommt_oft_und_der_rest_verhungert_nicht(self):
        live, uebrig = lauf(2, 30, dauer=900.0)
        self.assertLessEqual(max(live), 8.0)
        self.assertTrue(all(u is not None and u <= 230.0 for u in uebrig), uebrig)

    def test_aeltere_nebenwerte_werden_nicht_direkt_nachgelesen(self):
        uhr = Uhr()
        bus = rb.Bus("x", jetzt=uhr)
        bus.planen(1, [(4, 1000, 2), (4, 5000, 2)], (), [(4, 1000, 2)], 5.0)
        bus._faden = object()
        bus._holen = lambda a, f: self.fail("direkt nachgelesen")
        f = bus.fenster[(1, 4, 5000, 2)]
        f.regs, f.t = [7, 8], uhr.t - 120.0
        self.assertEqual(bus.lesen(1, 4, 5000, 2), [7, 8])

    def test_ein_leistungsfenster_im_takt(self):
        live, _ = lauf(1, 7)
        self.assertLessEqual(max(live), 7.3)

    def test_nur_leistungsfenster(self):
        live, _ = lauf(3, 0)
        self.assertLessEqual(max(live), 7.3)


class Konfigdatei(unittest.TestCase):
    def test_takt_steht_nur_bei_treibern_die_ihn_nennen(self):
        class Mit:
            live_s = 5.0
        self.assertEqual(verbindungen._live(Mit()), {"live_s": 5.0})
        self.assertEqual(verbindungen._live(object()), {})


if __name__ == "__main__":
    unittest.main()
