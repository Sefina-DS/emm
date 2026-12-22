"""Fehler vom 2026-12-18: `rs485_uhr.py` berechnete die Zielzeit am Anfang und sendete erst nach den beiden Schnappschüssen (rund 20 s später), die Uhr ging um so viel nach.
Das Telegramm muss unmittelbar vor dem Senden entstehen (nur Linux, die Datei braucht termios)."""
import os, sys, tempfile, time, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)


class Gestoppt(Exception):
    pass


@unittest.skipUnless(sys.platform != "win32", "braucht termios")
class UhrZielzeit(unittest.TestCase):
    def test_telegramm_entsteht_erst_beim_senden(self):
        import datetime
        import rs485_uhr as ru
        gebaut, gesendet = [], []
        orig = {k: getattr(ru, k) for k in ("oeffnen", "uhr_lesen", "schnappschuss", "unterschiede", "limit_modul", "schreiben", "uhr_rahmen")}
        try:
            ru.oeffnen = lambda *a, **k: os.open(os.devnull, os.O_RDWR)
            ru.uhr_lesen = lambda *a, **k: None

            def schnapp(*a, **k):
                time.sleep(1.0)                                        # steht für die rund 20 s der echten Schnappschüsse
                return {"x": [1]}
            ru.schnappschuss = schnapp
            ru.unterschiede = lambda *a, **k: []
            ru.limit_modul = lambda *a, **k: type("L", (), {"erlaube": staticmethod(lambda *a, **k: {})})()

            def rahmen(g, ziel):
                gebaut.append((time.time(), ziel))
                return orig["uhr_rahmen"](g, ziel)
            ru.uhr_rahmen = rahmen

            def schreiben(fd, req, n):
                gesendet.append(time.time())
                raise Gestoppt()
            ru.schreiben = schreiben
            sys.argv = ["rs485_uhr.py", "--geraet", "pro", "--port", "x", "--baud", "19200", "--versatz-min", "0", "--daten", tempfile.mkdtemp(), "--go"]
            with self.assertRaises(Gestoppt):
                ru.main()
        finally:
            for k, v in orig.items():
                setattr(ru, k, v)
        self.assertEqual(len(gesendet), 1)
        t_bau, ziel = gebaut[-1]
        self.assertLess(gesendet[0] - t_bau, 0.2, "Telegramm muss unmittelbar vor dem Senden gebaut werden")
        self.assertLess(abs(ziel.timestamp() - gesendet[0]), 0.5, "Zielzeit muss der Sendezeit entsprechen")
        self.assertGreater(gesendet[0] - gebaut[0][0], 0.9)           # das erste (Anzeige-)Telegramm entstand vor den Schnappschüssen


if __name__ == "__main__":
    unittest.main()
