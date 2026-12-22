"""Kommunikator Phase 5: Regelvorgaben als Auftrag `regel` (Halten, Ablauf, Freigabe) und die Regler-Geräte `auftragsregler` (Absender über den Kommunikator)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import kommunikator as km                      # noqa: E402
from emm.hersteller.solax import auftragsregler, schreibweg, telegramme   # noqa: E402
from emm.kern import schreiblimit                               # noqa: E402
from emm.kern.geraete import Rolle                              # noqa: E402
from emm.transport.rs485 import BusFehler                       # noqa: E402

HIER = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HIER, "..", "..", "geraeteschicht", "profile")
PROFIL = {"hybrid": "solax-x3-hybrid-g4", "pro": "solax-x3-hyb-g4-pro", "mic": "solax-x3-mic-g2"}
HAT_PROFILE = os.path.exists(os.path.join(PROFILE, "solax-x3-hybrid-g4.toml"))


class Uhr:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def schlaf(self, s):
        self.t += s


class RegelBus:
    def __init__(self):
        self.gesendet, self.fehler_bis, self.register = [], 0, {}

    def schreiben(self, adresse, rahmen, timeout=1.0):
        assert rahmen[1] == 0x10
        if self.fehler_bis > 0:
            self.fehler_bis -= 1
            raise BusFehler("keine Antwort")
        self.gesendet.append(bytes(rahmen))

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        return list(self.register.get((fc, start), [0] * anzahl))


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class RegelAuftrag(unittest.TestCase):
    def setUp(self):
        schreiblimit._dauer.clear()
        self.uhr = Uhr()

    def _bauen(self, art="hybrid", bus=None):
        self.lauf, out, daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        self.bus = bus or RegelBus()
        g = {"name": art, "adresse": 1, "treiber": "solax", "profil": os.path.join(PROFILE, PROFIL[art] + ".toml")}
        k = km.konfig_aus_dict({"port": "/dev/null", "geraet": [g], "out": out, "lauf": self.lauf, "daten": daten, "schreiben": True})
        self.kom = km.Kommunikator(k, self.bus, jetzt=self.uhr, schlaf=self.uhr.schlaf)
        for u in ("auftraege", "antworten", "schreiben"):
            os.makedirs(os.path.join(self.lauf, u), exist_ok=True)
        self.n = 0
        return self.kom

    def _senden(self, geraet, **parameter):
        self.n += 1
        kennung = "r%d" % self.n
        pfad = os.path.join(self.lauf, "schreiben", kennung + ".json")
        with open(pfad, "w") as f:
            json.dump({"geraet": geraet, "art": "regel", "parameter": parameter, "von": "test"}, f)
        os.utime(pfad, (self.uhr(), self.uhr()))
        self.kom.auftraege_abarbeiten()
        with open(os.path.join(self.lauf, "antworten", kennung + ".json")) as f:
            return json.load(f)

    def _weiter(self, sekunden, schritt=0.1):
        ziel = self.uhr() + sekunden
        while self.uhr() < ziel:
            self.uhr.t += schritt
            self.kom.auftraege_abarbeiten()

    def test_vorgabe_wird_gehalten_und_laeuft_ab(self):
        self._bauen()
        a = self._senden("hybrid", wert=500)
        self.assertTrue(a["ok"], a)
        soll = telegramme.hybrid_telegramm(1, 500)
        self.assertEqual(self.bus.gesendet, [soll])
        self._weiter(5.25)                                              # zwei Erneuerungen im Takt von 2,5 s
        self.assertEqual(self.bus.gesendet, [soll] * 3)
        self._weiter(5.2)                                               # TTL 10 s läuft ab: Freigabe (3 Rahmen „aus“)
        frei = telegramme.hybrid_telegramm(1, 0, an=False)
        self.assertEqual(self.bus.gesendet[-3:], [frei] * 3)
        self.assertEqual(self.kom.halten, {})
        n = len(self.bus.gesendet)
        self._weiter(6)
        self.assertEqual(len(self.bus.gesendet), n)                    # danach wird nichts mehr gesendet

    def test_neuer_wert_ersetzt_und_erneuert_ttl(self):
        self._bauen()
        self._senden("hybrid", wert=500)
        self._weiter(8)
        self._senden("hybrid", wert=-300)
        self._weiter(3)
        self.assertEqual(self.bus.gesendet[-1], telegramme.hybrid_telegramm(1, -300))
        self.assertIn("hybrid", self.kom.halten)                        # 11 s nach dem ersten Auftrag: dessen TTL wäre abgelaufen, die des zweiten läuft bis 18 s
        self._weiter(8)
        self.assertEqual(self.kom.halten, {})

    def test_frei_beendet_das_halten(self):
        self._bauen("pro")
        self._senden("pro", wert=-2000)
        a = self._senden("pro", frei=True)
        self.assertTrue(a["ok"])
        self.assertEqual(self.kom.halten, {})
        frei = telegramme.pro_telegramm(1, 0, an=False)
        self.assertEqual(self.bus.gesendet[-3:], [frei] * 3)
        n = len(self.bus.gesendet)
        self._weiter(6)
        self.assertEqual(len(self.bus.gesendet), n)

    def test_unzulaessige_werte_senden_nichts(self):
        self._bauen()
        for p in ({"wert": 3000}, {"wert": "viel"}, {"wert": True}, {}):
            a = self._senden("hybrid", **p)
            self.assertFalse(a["ok"], p)
        self.assertEqual(self.bus.gesendet, [])
        self.assertEqual(self.kom.halten, {})
        self._bauen("pro")
        self.assertFalse(self._senden("pro", wert=500)["ok"])           # PRO nur -5000..0 oder 30
        self._bauen("mic")
        self.assertFalse(self._senden("mic", wert=120)["ok"])
        self.assertEqual(self.bus.gesendet, [])

    def test_mic_wird_bei_ablauf_und_beenden_freigegeben(self):
        self._bauen("mic")
        self.assertTrue(self._senden("mic", wert=40)["ok"])
        self.assertEqual(self.bus.gesendet[-1], telegramme.mic_telegramm(1, 40))
        self._weiter(10.5)
        self.assertEqual(self.bus.gesendet[-1], telegramme.mic_telegramm(1, 100))
        self.assertEqual(self.kom.halten, {})
        self._senden("mic", wert=30)
        self.kom.beenden()                                              # Dienst endet
        self.assertEqual(self.bus.gesendet[-1], telegramme.mic_telegramm(1, 100))
        self.assertEqual(self.kom.halten, {})

    def test_halten_gibt_nach_drei_fehlern_in_folge_auf(self):
        self._bauen()
        self._senden("hybrid", wert=100)
        self.bus.fehler_bis = 10
        self._weiter(9)
        self.assertEqual(self.kom.halten, {})
        n = len(self.bus.gesendet)
        self.bus.fehler_bis = 0
        self._weiter(5)
        self.assertEqual(len(self.bus.gesendet), n)                    # nicht endlos weitersenden

    def test_ein_fehler_beim_halten_wird_verkraftet(self):
        self._bauen()
        self._senden("hybrid", wert=100)
        self.bus.fehler_bis = 1
        self._weiter(6)
        self.assertIn("hybrid", self.kom.halten)
        self.assertEqual(self.kom.halten["hybrid"]["fehler"], 0)

    def test_alte_regelvorgabe_verfaellt_nach_5_s(self):
        self._bauen()
        pfad = os.path.join(self.lauf, "schreiben", "alt.json")
        with open(pfad, "w") as f:
            json.dump({"geraet": "hybrid", "art": "regel", "parameter": {"wert": 100}}, f)
        os.utime(pfad, (self.uhr() - 7, self.uhr() - 7))
        self.kom.auftraege_abarbeiten()
        with open(os.path.join(self.lauf, "antworten", "alt.json")) as f:
            self.assertIn("Frist abgelaufen", json.load(f)["fehler"])
        self.assertEqual(self.bus.gesendet, [])

    def test_regel_im_lese_ordner_abgelehnt_und_ohne_freigabe(self):
        self._bauen()
        pfad = os.path.join(self.lauf, "auftraege", "x.json")
        with open(pfad, "w") as f:
            json.dump({"geraet": "hybrid", "art": "regel", "parameter": {"wert": 100}}, f)
        os.utime(pfad, (self.uhr(), self.uhr()))
        self.kom.auftraege_abarbeiten()
        self.assertEqual(self.bus.gesendet, [])
        self.kom.k.schreiben = False
        self.assertFalse(self._senden("hybrid", wert=100)["ok"])
        self.assertEqual(self.bus.gesendet, [])

    def test_status_zeigt_gehaltene_vorgaben(self):
        self._bauen()
        self._senden("hybrid", wert=100)
        self.kom.status_schreiben(erzwingen=True)
        with open(os.path.join(self.lauf, "status.json")) as f:
            st = json.load(f)
        self.assertIn("hybrid", st["halten"])


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class ReglerGeraeteUeberAuftrag(unittest.TestCase):
    """Die Regler-Geräte `auftragsregler` mit einem Absender, der den echten Kommunikator im selben Prozess bedient."""

    def setUp(self):
        schreiblimit._dauer.clear()
        self.uhr = Uhr()
        self.lauf, out, daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        self.bus = RegelBus()
        gl = [{"name": a, "adresse": 1, "treiber": "solax", "profil": os.path.join(PROFILE, PROFIL[a] + ".toml")} for a in ("hybrid",)]
        k = km.konfig_aus_dict({"port": "/dev/null", "geraet": gl, "out": out, "lauf": self.lauf, "daten": daten, "schreiben": True})
        self.kom = km.Kommunikator(k, self.bus, jetzt=self.uhr, schlaf=self.uhr.schlaf)
        for u in ("auftraege", "antworten", "schreiben"):
            os.makedirs(os.path.join(self.lauf, u), exist_ok=True)
        self.n = 0
        self.auftraege = []

        def sender(auftrag, warte):
            self.n += 1
            self.auftraege.append(auftrag)
            kennung = "s%d" % self.n
            ein = "schreiben" if auftrag["art"] == "regel" else "auftraege"
            pfad = os.path.join(self.lauf, ein, kennung + ".json")
            with open(pfad, "w") as f:
                json.dump(auftrag, f)
            os.utime(pfad, (self.uhr(), self.uhr()))
            self.kom.auftraege_abarbeiten()
            with open(os.path.join(self.lauf, "antworten", kennung + ".json")) as f:
                return json.load(f)
        self.sender = sender

        class Konfig:
            name, art, nennleistung_w, kann_hauptregler = "hybrid", "hybrid", 8000, True
        self.geraet = auftragsregler.HybridAuftrag(Konfig(), sender, jetzt=self.uhr)

    def test_folger_vorgabe_wird_per_auftrag_gesetzt_und_gehalten(self):
        g = self.geraet
        g.rolle_setzen(Rolle.FOLGER, self.uhr())                         # Standard: 0 W am AC-Anschluss
        self.assertEqual(self.bus.gesendet[-1], telegramme.hybrid_telegramm(1, 0))
        g.vorgabe_setzen(800, self.uhr())
        self.assertEqual(self.bus.gesendet[-1], telegramme.hybrid_telegramm(1, 800))
        n = len(self.auftraege)
        g.halten_schritt(self.uhr())
        self.assertEqual(len(self.auftraege), n)                         # zu früh: der Kommunikator erneuert selbst
        self.uhr.t += 5.1
        g.halten_schritt(self.uhr())
        self.assertEqual(len(self.auftraege), n + 1)                     # nach ttl/2 erneuert das Gerät den Auftrag
        self.assertTrue(g.kommunikation_ok)

    def test_bereichspruefung_schon_vor_dem_auftrag(self):
        g = self.geraet
        g.rolle_setzen(Rolle.FOLGER, self.uhr())
        n = len(self.auftraege)
        with self.assertRaises(ValueError):
            g.vorgabe_setzen(5000, self.uhr())
        self.assertEqual(len(self.auftraege), n)

    def test_freigeben_und_stoppen(self):
        g = self.geraet
        g.rolle_setzen(Rolle.FOLGER, self.uhr())
        g.vorgabe_setzen(300, self.uhr())
        g.freigeben(self.uhr())
        self.assertEqual(self.kom.halten, {})
        self.assertEqual(self.bus.gesendet[-1], telegramme.hybrid_telegramm(1, 0, an=False))
        g.vorgabe_setzen(300, self.uhr())
        g.stoppen()
        self.assertEqual(self.kom.halten, {})

    def test_hauptregler_sendet_nur_frei(self):
        g = self.geraet
        g.rolle_setzen(Rolle.HAUPT, self.uhr())
        self.assertEqual(self.bus.gesendet[-1], telegramme.hybrid_telegramm(1, 0, an=False))
        with self.assertRaises(RuntimeError):
            g.vorgabe_setzen(100, self.uhr())

    def test_ausfall_des_kommunikators_zaehlt_als_fehler(self):
        def stumm(auftrag, warte):
            raise TimeoutError("test")
        g = auftragsregler.HybridAuftrag(self.geraet.konfig, stumm, jetzt=self.uhr)
        g.rolle_setzen(Rolle.FOLGER, self.uhr())
        for _ in range(3):
            g.vorgabe_setzen(100, self.uhr())
        self.assertFalse(g.kommunikation_ok)

    def test_messen_ueber_lese_auftraege(self):
        self.bus.register[(4, 0x0000)] = [0, 0, 1234] + [0] * 6 + [2, 100, 200]
        m = self.geraet.messen(self.uhr())
        self.assertTrue(m.erreichbar)
        self.assertEqual(m.ac_w, 1234.0)


class EinstellBus:
    """Scheinbus mit den Einstellungsregistern des Hybrid: Schreiben auf 0x0061..0x0063 ändert die Leseregister 0x0093/0x0094."""

    def __init__(self, soc=26, netz=0, bis=22, annehmen=True, ausnahme_ohne_entsperren=False):
        self.w = {0x61: soc, 0x62: netz, 0x63: bis}
        self.annehmen, self.nur_entsperrt, self.entsperrt = annehmen, ausnahme_ohne_entsperren, False
        self.geschrieben, self.lesefehler = [], 0

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        if self.lesefehler > 0:
            self.lesefehler -= 1
            raise BusFehler("keine Antwort")
        assert (fc, start) == (3, 0x0093)
        return [self.w[0x61] << 8 | self.w[0x62], self.w[0x63]]

    def schreiben_fc6(self, adresse, rahmen, timeout=1.0):
        reg, wert = int.from_bytes(rahmen[2:4], "big"), int.from_bytes(rahmen[4:6], "big")
        if reg == 0x1AD4 or rahmen[2:4] == b"\x00\x00":
            self.entsperrt = True
            self.geschrieben.append(("entsperren", bytes(rahmen)))
            return
        if self.nur_entsperrt and not self.entsperrt:
            raise BusFehler("Ausnahme 2", ausnahme=True)
        self.geschrieben.append((reg, wert))
        if self.annehmen:
            self.w[reg] = wert

    def schreiben(self, *a, **k):
        raise AssertionError("FC16 nicht erwartet")


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class EinstellungAuftrag(unittest.TestCase):
    def setUp(self):
        schreiblimit._dauer.clear()
        self.uhr = Uhr()

    def _bauen(self, bus, art="hybrid"):
        self.lauf, out, self.daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        self.bus = bus
        g = {"name": art, "adresse": 1, "treiber": "solax", "profil": os.path.join(PROFILE, PROFIL[art] + ".toml")}
        k = km.konfig_aus_dict({"port": "/dev/null", "geraet": [g], "out": out, "lauf": self.lauf, "daten": self.daten, "schreiben": True})
        self.kom = km.Kommunikator(k, bus, jetzt=self.uhr, schlaf=self.uhr.schlaf)
        for u in ("auftraege", "antworten", "schreiben"):
            os.makedirs(os.path.join(self.lauf, u), exist_ok=True)
        self.n = 0

    def _senden(self, geraet="hybrid", **parameter):
        self.n += 1
        kennung = "e%d" % self.n
        pfad = os.path.join(self.lauf, "schreiben", kennung + ".json")
        with open(pfad, "w") as f:
            json.dump({"geraet": geraet, "art": "einstellung", "parameter": parameter, "von": "test"}, f)
        os.utime(pfad, (self.uhr(), self.uhr()))
        self.kom.auftraege_abarbeiten()
        with open(os.path.join(self.lauf, "antworten", kennung + ".json")) as f:
            return json.load(f)

    def test_goldwert_rahmen(self):
        self.assertEqual(schreibweg.einstellung_rahmen(1, 0x61, 26).hex(), "01060061001a59df")

    def test_min_soc_setzen_und_zurueckgelesen(self):
        self._bauen(EinstellBus(soc=26))
        a = self._senden(name="min_soc", wert=30)
        self.assertTrue(a["ok"] and a["geschrieben"], a)
        self.assertEqual((a["vorher"], a["nachher"]), (26, 30))
        self.assertEqual(self.bus.geschrieben, [(0x61, 30)])

    def test_gleicher_wert_wird_nicht_gesendet_ausser_auch_gleich(self):
        self._bauen(EinstellBus(soc=26))
        a = self._senden(name="min_soc", wert=26)
        self.assertTrue(a["ok"] and not a["geschrieben"])
        self.assertEqual(self.bus.geschrieben, [])
        a = self._senden(name="min_soc", wert=26, auch_gleich=True)
        self.assertTrue(a["geschrieben"])
        self.assertEqual(self.bus.geschrieben, [(0x61, 26)])

    def test_netzladen_und_laden_bis(self):
        self._bauen(EinstellBus())
        self.assertTrue(self._senden(name="netzladen", wert=1)["ok"])
        self.uhr.t += 60                                                # Mindestabstand gilt je Register, nicht für andere
        self.assertTrue(self._senden(name="laden_bis", wert=40)["ok"])
        self.assertEqual(self.bus.geschrieben, [(0x62, 1), (0x63, 40)])

    def test_ungueltige_angaben_senden_nichts(self):
        self._bauen(EinstellBus())
        for p in ({"name": "min_soc", "wert": 9}, {"name": "min_soc", "wert": 101}, {"name": "netzladen", "wert": 2}, {"name": "min_soc", "wert": "30"},
                  {"name": "min_soc", "wert": True}, {"name": "min_soc", "wert": 30.5}, {"name": "ladestrom", "wert": 5}, {"wert": 30}):
            a = self._senden(**p)
            self.assertFalse(a["ok"], p)
        self.assertEqual(self.bus.geschrieben, [])

    def test_nur_hybrid(self):
        self._bauen(EinstellBus(), art="pro")
        self.assertFalse(self._senden("pro", name="min_soc", wert=30)["ok"])
        self.assertEqual(self.bus.geschrieben, [])

    def test_geraet_antwortet_vorher_nicht(self):
        bus = EinstellBus()
        bus.lesefehler = 3
        self._bauen(bus)
        a = self._senden(name="min_soc", wert=30)
        self.assertFalse(a["ok"])
        self.assertEqual(bus.geschrieben, [])

    def test_wert_nicht_uebernommen_ist_ein_fehler(self):
        self._bauen(EinstellBus(annehmen=False))
        a = self._senden(name="min_soc", wert=30)
        self.assertFalse(a["ok"])
        self.assertTrue(a["geschrieben"])
        self.assertIn("entspricht nicht", a["fehler"])

    def test_ausnahme_ohne_wiederholung(self):
        self._bauen(EinstellBus(ausnahme_ohne_entsperren=True))
        a = self._senden(name="min_soc", wert=30)
        self.assertFalse(a["ok"])
        self.assertEqual(self.bus.geschrieben, [])
        a = self._senden(name="laden_bis", wert=40, mit_entsperren=True)          # anderes Register: der Versuch auf 0x0061 ist schon gezählt (Mindestabstand)
        self.assertTrue(a["ok"] and a["entsperrt"], a)
        self.assertEqual([k for k, _ in self.bus.geschrieben], ["entsperren", 0x63])

    def test_schreiblimit_mindestabstand(self):
        self._bauen(EinstellBus())
        self.assertTrue(self._senden(name="min_soc", wert=30)["ok"])
        a = self._senden(name="min_soc", wert=31)                       # sofort danach: Mindestabstand 30 s
        self.assertFalse(a["ok"])
        self.assertIn("Schreiblimit", a["fehler"])
        self.assertEqual(self.bus.geschrieben, [(0x61, 30)])

    @unittest.skipUnless(sys.platform != "win32", "braucht termios")
    def test_gleicher_rahmen_wie_das_bisherige_werkzeug(self):
        sys.path.insert(0, os.path.join(HIER, "..", "..", "poller"))
        import rs485_einstellung as re_
        for reg, wert in ((0x61, 26), (0x62, 1), (0x63, 100)):
            self.assertEqual(schreibweg.einstellung_rahmen(1, reg, wert), re_.schreib_rahmen(reg, wert))


class _Cfg:
    def __init__(self, namen):
        class G:
            def __init__(self, name):
                self.name, self.art, self.port, self.baud = name, name, "/dev/null", 19200
                self.nennleistung_w, self.kann_hauptregler = 8000, True
        self.geraete = [G(n) for n in namen]


class ErzeugeWaehltDenWeg(unittest.TestCase):
    def _konfig(self, **dateien):
        ordner = tempfile.mkdtemp()
        for name, inhalt in dateien.items():
            with open(os.path.join(ordner, name.replace("_", "-") + ".toml"), "w") as f:
                f.write(inhalt)
        return ordner

    def test_kommunikator_fuer(self):
        o = self._konfig(**{"solax_rs485_01": 'port="x"\nschreiben = true\n[[geraet]]\nname="hybrid"\n',
                             "solax_rs485_02": 'port="x"\nlauf = "/tmp/lauf2"\nschreiben = true\n[[geraet]]\nname="mic"\n',
                             "chint_rs485_01": 'port="x"\n[[geraet]]\nname="zaehler"\n',
                             "solax_rs485_03": 'port="x"\nschreiben = false\n[[geraet]]\nname="pro"\n'})
        self.assertEqual(auftragsregler.kommunikator_fuer("hybrid", o, "/run/x"), os.path.join("/run/x", "solax-rs485-01"))
        self.assertEqual(auftragsregler.kommunikator_fuer("mic", o, "/run/x"), "/tmp/lauf2")
        self.assertIsNone(auftragsregler.kommunikator_fuer("zaehler", o, "/run/x"))      # kein schreiben
        self.assertIsNone(auftragsregler.kommunikator_fuer("pro", o, "/run/x"))          # schreiben = false
        self.assertIsNone(auftragsregler.kommunikator_fuer("gibtsnicht", o, "/run/x"))
        self.assertIsNone(auftragsregler.kommunikator_fuer("hybrid", "/gibt/es/nicht", "/run/x"))

    def test_auto_nimmt_den_kommunikator_und_oeffnet_keine_schnittstelle(self):
        from emm.hersteller.solax import treiber
        o = self._konfig(solax_rs485_01='port="x"\nschreiben = true\n[[geraet]]\nname="hybrid"\n')
        g = treiber.erzeuge(_Cfg(["hybrid"]), komm_ordner=o)["hybrid"]                  # würde sonst Bus("/dev/null") öffnen
        self.assertIsInstance(g, auftragsregler.HybridAuftrag)

    def test_modus_auftrag_ohne_kommunikator_ist_ein_fehler(self):
        from emm.hersteller.solax import treiber
        with self.assertRaises(ValueError):
            treiber.erzeuge(_Cfg(["hybrid"]), modus="auftrag", komm_ordner=self._konfig())
        with self.assertRaises(ValueError):
            treiber.erzeuge(_Cfg(["hybrid"]), modus="egal")

    def test_mitgegebene_busse_und_direkt_gehen_vor(self):
        from emm.hersteller.solax import treiber
        o = self._konfig(solax_rs485_01='port="x"\nschreiben = true\n[[geraet]]\nname="hybrid"\n')
        bus = RegelBus()
        g = treiber.erzeuge(_Cfg(["hybrid"]), busse={"hybrid": bus}, komm_ordner=o)["hybrid"]
        self.assertIsInstance(g, treiber.HybridRs485)
        self.assertNotIsInstance(g, auftragsregler.HybridAuftrag)
        g = treiber.erzeuge(_Cfg(["hybrid"]), busse={"hybrid": bus}, modus="direkt", komm_ordner=o)["hybrid"]
        self.assertNotIsInstance(g, auftragsregler.HybridAuftrag)

    def test_sender_kennungen_sind_gueltig_und_verschieden(self):
        vergeben = []
        def fake(lauf, kennung, auftrag, warte_s, jetzt, schlaf):
            vergeben.append(kennung)
            return {"ok": True}
        orig = km.auftrag_senden
        km.auftrag_senden = fake
        try:
            s = auftragsregler.sender_fuer("/x", von="regler")
            for _ in range(3):
                s({"geraet": "hybrid", "art": "regel", "parameter": {}}, 1)
        finally:
            km.auftrag_senden = orig
        self.assertEqual(len(set(vergeben)), 3)
        self.assertTrue(all(km.ID_MUSTER.match(k) for k in vergeben), vergeben)


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class ReglerGegenEchtenKommunikator(unittest.TestCase):
    """Der Regler (über `treiber.erzeuge`, Modus auto) gegen einen laufenden Kommunikator mit Dateien auf der Platte, echte Uhr."""

    def test_rolle_vorgabe_freigabe_ueber_dateien(self):
        import threading
        import time
        schreiblimit._dauer.clear()
        from emm.hersteller.solax import treiber
        lauf, out, daten, ordner = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        with open(os.path.join(ordner, "t-rs485-01.toml"), "w") as f:
            f.write('port="x"\nlauf = %s\nschreiben = true\n[[geraet]]\nname="hybrid"\n' % json.dumps(lauf))
        bus = RegelBus()
        g = {"name": "hybrid", "adresse": 1, "treiber": "solax", "pause_s": 0.1, "profil": os.path.join(PROFILE, "solax-x3-hybrid-g4.toml")}
        kom = km.Kommunikator(km.konfig_aus_dict({"port": "/dev/null", "geraet": [g], "out": out, "lauf": lauf, "daten": daten, "schreiben": True}), bus)
        t = threading.Thread(target=kom.lauf, daemon=True)
        t.start()
        try:
            for _ in range(100):
                if os.path.isdir(os.path.join(lauf, "schreiben")):
                    break
                time.sleep(0.05)
            geraet = treiber.erzeuge(_Cfg(["hybrid"]), komm_ordner=ordner)["hybrid"]
            geraet.konfig.art = "hybrid"
            geraet.rolle_setzen(Rolle.FOLGER, time.time())
            self.assertEqual(bus.gesendet[-1], telegramme.hybrid_telegramm(1, 0))
            geraet.vorgabe_setzen(-700, time.time())
            self.assertEqual(bus.gesendet[-1], telegramme.hybrid_telegramm(1, -700))
            self.assertTrue(geraet.kommunikation_ok)
            geraet.freigeben(time.time())
            self.assertEqual(bus.gesendet[-1], telegramme.hybrid_telegramm(1, 0, an=False))
        finally:
            kom.halt.set()
            t.join(5)


@unittest.skipUnless(HAT_PROFILE and hasattr(os, "openpty"), "nur Linux mit Profilen")
class MitPseudoTerminal(unittest.TestCase):
    def test_halten_im_echten_takt_und_freigabe_beim_beenden(self):
        import pty
        import struct
        import threading
        import time
        import tty
        from emm.transport import rs485
        schreiblimit._dauer.clear()
        master, slave = pty.openpty()
        tty.setraw(master)
        os.set_blocking(master, False)
        stopp, regel_rahmen = [], []

        def geraet():
            puffer = b""
            while not stopp:
                time.sleep(0.005)
                try:
                    puffer += os.read(master, 256)
                except (BlockingIOError, OSError):
                    continue
                while len(puffer) >= 8:
                    if puffer[1] == 0x10:
                        if len(puffer) < 9 or len(puffer) < 9 + puffer[6]:
                            break
                        req, puffer = puffer[:9 + puffer[6]], puffer[9 + puffer[6]:]
                        regel_rahmen.append((time.time(), req))
                        nutz = req[:6]
                    else:
                        req, puffer = puffer[:8], puffer[8:]
                        n = struct.unpack(">H", req[4:6])[0]
                        nutz = bytes([req[0], req[1], 2 * n]) + b"\0\0" * n
                    os.write(master, nutz + rs485.crc16(nutz).to_bytes(2, "little"))

        th = threading.Thread(target=geraet, daemon=True)
        th.start()
        lauf, out, daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        k = km.konfig_aus_dict({"port": os.ttyname(slave), "baud": 19200, "out": out, "lauf": lauf, "daten": daten, "schreiben": True,
                                "geraet": [{"name": "hybrid", "adresse": 1, "treiber": "solax", "pause_s": 0.1, "profil": os.path.join(PROFILE, "solax-x3-hybrid-g4.toml")}]})
        kom = km.Kommunikator(k, rs485.Bus(os.ttyname(slave), 19200))
        t = threading.Thread(target=kom.lauf, daemon=True)
        t.start()
        try:
            a = km.auftrag_senden(lauf, "pt1", {"geraet": "hybrid", "art": "regel", "parameter": {"wert": 400}, "von": "test"}, warte_s=30)
            self.assertTrue(a["ok"], a)
            time.sleep(5.6)
            vorgaben = [z for z, _ in regel_rahmen]
            self.assertGreaterEqual(len(vorgaben), 3)                                   # 1 Auftrag + mindestens 2 Erneuerungen in 5,6 s
            abstaende = [b - a_ for a_, b in zip(vorgaben, vorgaben[1:])]
            self.assertTrue(all(2.0 <= x <= 3.2 for x in abstaende), abstaende)
        finally:
            kom.halt.set()
            t.join(8)
            stopp.append(1)
            th.join(2)
        frei = telegramme.hybrid_telegramm(1, 0, an=False)
        self.assertEqual([r for _, r in regel_rahmen[-3:]], [frei] * 3)                 # beim Beenden freigegeben


if __name__ == "__main__":
    unittest.main()
