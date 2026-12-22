"""Mehrfache Durchläufe der Netzsuchen: ein verpasstes Gerät wird nachgefunden, Adressen stehen nur einmal drin."""
import unittest

from emm.kern import suchlauf


class Mehrfach(unittest.TestCase):
    def test_gerät_im_zweiten_lauf_wird_nachgefunden(self):
        aufrufe = {}

        def pruefen(ip, faktor):
            aufrufe[ip] = aufrufe.get(ip, 0) + 1
            if ip == "192.0.2.2" and aufrufe[ip] == 1:
                return None                                   # beim ersten Mal verpasst
            return {"ip": ip} if ip in ("192.0.2.1", "192.0.2.2") else None
        erg, nach = suchlauf.mehrfach(["192.0.2.1", "192.0.2.2", "192.0.2.3"], pruefen)
        self.assertEqual(sorted(erg), ["192.0.2.1", "192.0.2.2"])
        self.assertEqual(nach, ["192.0.2.2"])
        self.assertEqual(aufrufe["192.0.2.1"], 1)             # was gefunden ist, wird nicht noch einmal gefragt

    def test_bekannte_adresse_wird_gezielt_langsam_nachgefragt(self):
        faktoren = []

        def pruefen(ip, faktor):
            faktoren.append(faktor)
            return {"ip": ip} if faktor > 1 else None
        erg, nach = suchlauf.mehrfach(["192.0.2.5"], pruefen, bekannte={"192.0.2.5"})
        self.assertEqual(list(erg), ["192.0.2.5"])
        self.assertEqual(nach, ["192.0.2.5"])
        self.assertEqual(faktoren, [1.0, 1.0, suchlauf.LANGSAM])

    def test_unbekannte_adresse_ohne_antwort_wird_nicht_langsam_gefragt(self):
        faktoren = []
        erg, nach = suchlauf.mehrfach(["192.0.2.9"], lambda ip, f: faktoren.append(f))
        self.assertEqual(erg, {})
        self.assertEqual(faktoren, [1.0, 1.0])

    def test_fehler_einer_adresse_beendet_die_suche_nicht(self):
        def pruefen(ip, faktor):
            if ip == "192.0.2.1":
                raise RuntimeError("kaputt")
            return {"ip": ip}
        erg, _ = suchlauf.mehrfach(["192.0.2.1", "192.0.2.2"], pruefen)
        self.assertEqual(list(erg), ["192.0.2.2"])


if __name__ == "__main__":
    unittest.main()
