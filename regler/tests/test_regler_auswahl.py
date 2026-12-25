"""Auswahl der zu regelnden Geräte und die Ampel dazu. Alles mit Attrappen, nichts wird gesendet."""
import json
import os
import shutil
import tempfile
import unittest

from emm.betrieb import regler_ampel as am
from emm.betrieb import regler_dienst as rd
from emm.kern import verbindungen
from tests.test_regler_dienst import T0, Basis, Geraet


class Auswahl(Basis):
    def lauf_mit(self, bereit):
        return rd.Lauf(self.d, lambda c, d: {g.name: Geraet(g.name, self.e) for g in c.geraete}, cfg_fn=lambda: self.cfg, jetzt=lambda: self.t[0],
                       melder=self.meldungen.append, bereit_fn=lambda n: (n in bereit, "Schreibfreigabe fehlt."))

    def test_ohne_freigabe_wartet_ohne_fehler_und_ohne_meldungsflut(self):
        rd.speichern(self.d, True)
        l = self.lauf_mit(set())
        for _ in range(3):
            s = l.durchlauf()
            self.t[0] += 5
        self.assertEqual((s["dienst"], s["fehler"], s["geraete"], self.e), ("wartet", None, [], []))
        self.assertEqual(len(self.meldungen), 1)

    def test_nur_ausgewaehlte_und_wechsel_gibt_erst_frei(self):
        rd.speichern(self.d, True)
        rd.speichern_wahl(self.d, ["hybrid", "pro"])
        l = self.lauf_mit({"hybrid", "pro", "mic"})
        self.assertEqual(l.durchlauf()["geraete"], ["hybrid", "pro"])
        rd.speichern_wahl(self.d, ["hybrid"])
        self.e.clear()
        self.assertEqual(l.durchlauf()["geraete"], ["hybrid"])
        self.assertIn(("freigeben", "pro"), self.e)

    def test_ohne_fuehrendes_geraet_wird_nichts_heruntergefahren(self):
        rd.speichern(self.d, True)
        rd.speichern_wahl(self.d, ["mic"])
        l = self.lauf_mit({"hybrid", "pro", "mic"})
        for _ in range(30):
            s = l.durchlauf()
            self.t[0] += 5
        self.assertEqual((s["dienst"], self.e), ("wartet", []))

    def test_ohne_akku_geraet_fuehrt_nichts(self):
        from emm.kern import konfig
        g = {x.name: x for x in konfig.vorgabe().geraete}
        self.assertEqual([n for n in ("hybrid", "pro", "mic") if konfig.kann_auswahl_fuehren(g[n])], ["hybrid"])

    def test_speichern_erhaelt_das_jeweils_andere(self):
        rd.speichern_wahl(self.d, ["pro", "pro"])
        rd.speichern(self.d, True)
        self.assertEqual(rd.lade(self.d), {"an": True, "geraete": ["pro"]})
        self.assertEqual(verbindungen.regler_auswahl(self.d), {"pro"})
        with self.assertRaises(rd.ReglerDienstFehler):
            rd.speichern_wahl(self.d, "pro")


class Freigabe(unittest.TestCase):
    def test_nur_verbindungen_der_auswahl(self):
        v = [{"geraete": [{"name": "hybrid"}], "schreiben": False}, {"geraete": [{"name": "pro"}], "schreiben": False},
             {"geraete": [{"name": "hybrid"}], "schreiben": False, "host": "192.0.2.10"}]
        self.assertEqual([x["schreiben"] for x in verbindungen.mit_freigabe(v, {"hybrid"})], [True, False, True])


class Ampel(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "konfig"))
        def w(name, art, adapter):
            return {"name": name, "art": art, "transport": {"art": "rs485", "aktiv": True, "adapter": adapter, "adresse": 1}}
        with open(os.path.join(self.d, "konfig", "anlage.json"), "w") as f:
            json.dump({"wechselrichter": [w("Keller", "hybrid", "A"), w("Dach", "pro", "B"), {"name": "Garage", "art": "http-stick", "ip": "192.0.2.5"}]}, f)

    def zeilen(self, bereit=("hybrid", "pro"), t=T0 + 1000):
        return {z["anzeige"]: z for z in am.zeilen(self.d, jetzt=lambda: t, bereit_fn=lambda n: (n in bereit, "Schreibfreigabe fehlt."))}

    def status(self, **kw):
        os.makedirs(os.path.join(self.d, "bericht"), exist_ok=True)
        with open(rd.status_pfad(self.d), "w") as f:
            json.dump(dict({"t": T0 + 999, "an": True, "fehler": None, "zustand": "normal", "haupt": "hybrid", "geraete": ["hybrid", "pro"]}, **kw), f)

    def test_farben_und_texte(self):
        rd.speichern_wahl(self.d, ["hybrid", "pro"], jetzt=lambda: T0)
        rd.speichern(self.d, True)
        self.status()
        z = self.zeilen()
        self.assertEqual((z["Keller"]["ampel"], z["Dach"]["ampel"], z["Garage"]["ampel"], z["Garage"]["waehlbar"]), ("gruen", "gruen", "grau", False))
        self.status(erreichbar={"pro": False})
        self.assertEqual(self.zeilen()["Dach"]["text"], "Das Gerät antwortet nicht.")
        z = self.zeilen(bereit=("hybrid",))
        self.assertEqual((z["Dach"]["ampel"], z["Dach"]["text"]), ("rot", "Schreibfreigabe fehlt."))
        self.assertEqual(self.zeilen(bereit=("hybrid",), t=T0 + 30)["Dach"]["ampel"], "gelb")     # gerade erst angehakt
        self.status(fehler="Wächter: Beispiel")
        self.assertEqual(self.zeilen()["Keller"]["text"], "Wächter: Beispiel")

    def test_regler_aus_und_dienst_tot(self):
        rd.speichern_wahl(self.d, ["hybrid"], jetzt=lambda: T0)
        self.status()
        self.assertEqual(self.zeilen()["Keller"]["ampel"], "gelb")
        self.assertEqual(self.zeilen()["Dach"]["ampel"], "grau")
        rd.speichern(self.d, True)
        self.assertEqual(self.zeilen(t=T0 + 5000)["Keller"]["text"], "Der Regler-Dienst läuft nicht.")


class Bereit(unittest.TestCase):
    def test_freigabe_und_frischer_status(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        lauf = os.path.join(d, "lauf")
        os.makedirs(lauf)
        def toml(schreiben):
            with open(os.path.join(d, "a.toml"), "w") as f:
                f.write('%slauf = "%s"\n[[geraet]]\nname = "pro"\n' % ("schreiben = true\n" if schreiben else "", lauf.replace("\\", "/")))
        def b():
            return am.bereit("pro", ordner=d, jetzt=lambda: T0, schalter=os.path.join(d, "fehlt.json"))
        toml(False)
        self.assertIn("abgeschaltet", b()[1])
        toml(True)
        self.assertIn("läuft nicht", b()[1])
        with open(os.path.join(lauf, "status.json"), "w") as f:
            json.dump({"ts": T0, "schreiben_erlaubt": True}, f)
        self.assertEqual(b(), (True, ""))
        self.assertFalse(am.bereit("mic", ordner=d)[0])


if __name__ == "__main__":
    unittest.main()
