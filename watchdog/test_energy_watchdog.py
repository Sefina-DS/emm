"""Tests des Energy-Watchdogs mit einer Attrappe für das System und einer Uhr, die nur beim Schlafen weiterläuft (läuft auch unter Windows)."""
import copy
import os
import sys
import tempfile
import unittest
import shutil

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import energy_watchdog as W
from emm.betrieb import watchdog_konfig as K


class Fake:
    def __init__(self):
        self.t = 0.0
        self.boot = 1000.0                 # Uptime beim Start: Karenz ist schon vorbei
        self.daten = ""                    # Grund des Datenträgers, leer = in Ordnung
        self.daten_je_pfad = {}            # abweichender Grund für einzelne Pfade
        self.sd, self.sd_warn = "", ""     # Systemlaufwerk: Grund bzw. Warnung
        self.gw = True
        self.ntp = True
        self.alter = 10
        self.waechst = False               # Handshake-Alter wächst mit der Zeit
        self.befehle, self.logs, self.neustarts, self.dns = [], [], [], []

    def uhr(self): return self.t
    def uptime(self): return self.boot + self.t
    def schlafen(self, s): self.t += s
    def log(self, text): self.logs.append(text)
    def ausfuehren(self, cmd, timeout=60): self.befehle.append(cmd); return True
    def neustart(self, hart=False): self.neustarts.append(hart)
    def melde(self, t): pass
    def daten_pruefen(self, pfad): return self.daten_je_pfad.get(pfad, self.daten)
    def sd_pruefen(self, pfad, min_frei_mb): return self.sd, self.sd_warn
    def gateway(self, ziel=""): return self.gw
    def ntp_ok(self): return self.ntp
    def tunnel_alter(self, iface): return self.alter + (int(self.t) if self.waechst else 0)
    def tunnel_dns(self, iface, trocken): self.dns.append(trocken); return ["dns geprüft"]
    def wlan_beobachten(self, iface): return []
    def zelle(self, iface): return "yes:test"
    def diagnose(self, iface): return "diag"


class Basis(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.s = Fake()
        self.k = K.vorgaben()
        self.w = W.Waechter(lambda: copy.deepcopy(self.k), self.s, zdir=self.d, wall=lambda: 1.0e9 + self.s.t)

    def lauf(self, sek):
        for _ in range(int(sek)):
            self.w.tick()
            self.s.schlafen(1)


class Daten(Basis):
    def test_ok_nichts_passiert(self):
        self.lauf(300)
        self.assertEqual(self.s.neustarts, [])

    def test_neustart_nach_ausfallzeit_genau_einmal(self):
        self.s.daten = "nur lesbar eingehängt (ro)"
        self.lauf(80)
        self.assertEqual(self.s.neustarts, [])
        self.lauf(40)
        self.assertEqual(self.s.neustarts, [False])
        self.assertEqual(self.w.neustarts, 1)
        self.lauf(300)
        self.assertEqual(self.s.neustarts.count(False), 1)       # ein normaler Neustart; der harte kommt erst nach 180 s ("haengt")
        self.assertEqual(self.w.letzter_neustart["pruefung"], "daten")

    def test_neustart_nicht_erlaubt(self):
        self.k["allgemein"]["neustart_erlaubt"] = False
        self.s.daten = "nicht eingehängt"
        self.lauf(200)
        self.assertEqual(self.s.neustarts, [])
        self.assertTrue(any("nicht erlaubt" in x for x in self.s.logs))

    def test_limit_gemeinsames_budget(self):
        self.k["allgemein"]["max_neustarts"] = 1
        self.w._setze_zaehler(1)                       # ein Neustart ohne Erfolg ist schon verbraucht (auch von einer anderen Prüfung)
        self.s.daten = "nicht eingehängt"
        self.lauf(200)
        self.assertEqual(self.s.neustarts, [])
        self.assertTrue(any("Limit" in x for x in self.s.logs))

    def test_trockenlauf_zaehlt_und_startet_nichts(self):
        self.k["allgemein"]["trockenlauf"] = True
        self.s.daten = "nicht eingehängt"
        self.lauf(200)
        self.assertEqual((self.s.neustarts, self.w.neustarts), ([], 0))
        self.assertTrue(any("TROCKENLAUF" in x for x in self.s.logs))

    def test_zaehler_zurueck_nach_stabiler_zeit(self):
        self.w._setze_zaehler(2)
        self.lauf(1900)
        self.assertEqual(self.w.neustarts, 0)

    def test_erholung_beendet_ausfall(self):
        self.s.daten = "Schreibtest fehlgeschlagen"
        self.lauf(30)
        self.s.daten = ""
        self.lauf(200)
        self.assertEqual(self.s.neustarts, [])
        self.assertTrue(self.w.zust["daten"]["ok"])

    def test_karenz_nach_dem_booten(self):
        self.s.boot = 0.0
        self.s.daten = "nicht eingehängt"
        self.lauf(200)                                 # Uptime 200 s < 240 s
        self.assertEqual(self.s.neustarts, [])
        self.assertEqual(self.w.zust["daten"]["ausfaelle"], 0)

    def test_harter_neustart_wenn_er_haengt(self):
        self.s.daten = "nicht eingehängt"
        self.lauf(100 + 200)
        self.assertEqual(self.s.neustarts, [False, True])


class Wlan(Basis):
    def test_stufen_und_neustart(self):
        self.s.gw = False
        self.lauf(30)
        self.assertEqual([c[:3] for c in self.s.befehle if c[0] == "nmcli"], [["nmcli", "--wait", "15"]])
        self.assertFalse(any(c[:2] == ["systemctl", "restart"] for c in self.s.befehle))
        self.lauf(20)
        self.assertTrue(any(c == ["systemctl", "restart", "NetworkManager"] for c in self.s.befehle))
        self.lauf(3700)
        self.assertEqual(len(self.s.neustarts), 1)
        self.assertEqual(self.w.letzter_neustart["pruefung"], "wlan")

    def test_wiederholung_alle_300s(self):
        self.s.gw = False
        self.lauf(45)
        n0 = sum(c == ["systemctl", "restart", "NetworkManager"] for c in self.s.befehle)
        self.lauf(300)
        self.assertEqual(sum(c == ["systemctl", "restart", "NetworkManager"] for c in self.s.befehle), n0 + 1)


class Tunnel(Basis):
    def test_gateway_aus_wlan_zustaendig(self):
        self.s.alter = 5000
        self.s.gw = False
        self.k["wlan"]["aktiv"] = False
        self.lauf(300)
        self.assertEqual((self.s.befehle, self.s.neustarts, self.s.dns), ([], [], []))

    def test_stufen(self):
        self.k["wlan"]["aktiv"] = False
        self.s.alter, self.s.waechst = 300, True
        self.lauf(60)
        self.assertTrue(self.s.dns)                                       # Stufe 1
        self.assertFalse(any("wg-quick@wg0" in " ".join(c) for c in self.s.befehle))
        self.lauf(700)
        self.assertTrue(any(c == ["systemctl", "restart", "wg-quick@wg0"] for c in self.s.befehle))   # Stufe 2
        self.assertEqual(self.s.neustarts, [])                            # beobachtete Ausfalldauer < 2 h
        self.lauf(7000)
        self.assertEqual(self.s.neustarts.count(False), 1)

    def test_ohne_ntp_nichts(self):
        self.s.ntp = False
        self.s.alter = 99999
        self.lauf(300)
        self.assertEqual((self.s.befehle, self.s.neustarts), ([], []))

    def test_tunnel_ausgeschaltet(self):
        self.k["tunnel"]["aktiv"] = False
        self.s.alter = 99999
        self.lauf(300)
        self.assertEqual((self.s.dns, self.s.befehle, self.s.neustarts), ([], [], []))


class Zellen(unittest.TestCase):
    def test_wechsel_werden_gebuendelt(self):
        class S(W.System):
            def __init__(self):
                super().__init__()
                self.t, self.ap = 0.0, "yes:Box:AA\\:AA\\:AA\\:AA\\:AA\\:01:36:50"
            def uhr(self): return self.t
            def _aus(self, cmd, timeout=10): return ""
            def zelle(self, iface): return self.ap
        s, ausgabe = S(), []
        for i in range(60):                                   # 30 Minuten, alle 30 s ein Aufruf, jede Minute wechselt die Zelle
            s.ap = "yes:Box:AA\\:AA\\:AA\\:AA\\:AA\\:0%d:36:50" % (i % 2 + 1)
            ausgabe += s.wlan_beobachten("wlan0")
            s.t += 30
        self.assertEqual(len(ausgabe), 2)                      # zwei abgeschlossene Zehn-Minuten-Fenster, das dritte läuft noch
        self.assertTrue(all("Funkzellenwechsel" in x for x in ausgabe))
        self.assertEqual(sum(int(x.split()[1]) for x in ausgabe), 40)


class Konfig(Basis):
    def test_aenderung_wirkt_sofort(self):
        self.s.daten = "nicht eingehängt"
        self.lauf(30)
        self.k["daten"]["ausfall_s"] = 40
        self.lauf(30)
        self.assertEqual(len(self.s.neustarts), 1)

    def test_zustandsdatei(self):
        self.lauf(30)
        z = K.zustand_lesen(os.path.join(self.d, "zustand.json"))
        self.assertEqual(set(z["pruefungen"]), set(W.PRUEFUNGEN))
        self.assertTrue(z["pruefungen"]["daten"]["ok"])


class NeuePruefungen(Basis):
    """Zweiter Datenträger, Systemlaufwerk und LAN: standardmäßig aus, einzeln schaltbar, eigener Zustand."""

    def test_standard_ist_aus(self):
        self.assertEqual([n for n in W.PRUEFUNGEN if self.k[n]["aktiv"]], ["daten", "wlan", "tunnel"])
        self.s.sd, self.s.daten_je_pfad = "nur lesbar", {"/mnt/daten2": "nicht eingehängt"}
        self.lauf(400)
        self.assertEqual(self.s.neustarts, [])

    def test_zweiter_datentraeger_loest_neustart_aus_erster_nicht(self):
        self.k["daten2"]["aktiv"] = True
        self.s.daten_je_pfad = {"/mnt/daten2": "nicht eingehängt"}
        self.lauf(120)
        self.assertEqual(self.s.neustarts, [False])
        self.assertEqual(self.w.letzter_neustart["pruefung"], "daten2")
        self.assertTrue(self.w.zust["daten"]["ok"])
        self.assertFalse(self.w.zust["daten2"]["ok"])

    def test_erster_datentraeger_aus_zweiter_bleibt_wachsam(self):
        self.k["daten"]["aktiv"] = False
        self.k["daten2"]["aktiv"] = True
        self.s.daten = "nicht eingehängt"                 # betrifft beide Pfade; der erste ist aus
        self.s.daten_je_pfad = {"/mnt/emmdata": "nicht eingehängt"}
        self.s.daten_je_pfad["/mnt/daten2"] = ""
        self.lauf(300)
        self.assertEqual(self.s.neustarts, [])

    def test_systemlaufwerk_nur_lesbar_neustart(self):
        self.k["sd"]["aktiv"] = True
        self.s.sd = "nur lesbar eingehängt (ro)"
        self.lauf(80)
        self.assertEqual(self.s.neustarts, [])
        self.lauf(40)
        self.assertEqual(self.s.neustarts, [False])
        self.assertEqual(self.w.letzter_neustart["pruefung"], "sd")

    def test_systemlaufwerk_knapper_platz_nur_warnung(self):
        self.k["sd"]["aktiv"] = True
        self.s.sd_warn = "nur noch 120 MB frei"
        self.lauf(300)
        self.assertEqual(self.s.neustarts, [])
        self.assertTrue(self.w.zust["sd"]["ok"])
        self.assertEqual(self.w.zust["sd"]["grund"], "nur noch 120 MB frei")
        self.assertEqual(sum("Warnung" in x for x in self.s.logs), 1)      # einmal gemeldet, nicht bei jedem Durchlauf

    def test_lan_stufen_und_neustart(self):
        self.k["wlan"]["aktiv"] = False
        self.k["lan"]["aktiv"] = True
        self.s.gw = False
        self.lauf(25)
        self.assertIn(["nmcli", "--wait", "15", "device", "connect", "eth0"], self.s.befehle)
        self.lauf(25)
        self.assertIn(["systemctl", "restart", "NetworkManager"], self.s.befehle)
        self.assertEqual(self.s.neustarts, [])
        self.lauf(3700)
        self.assertEqual(self.w.letzter_neustart["pruefung"], "lan")

    def test_lan_aus_wlan_unveraendert(self):
        self.s.gw = False
        self.lauf(25)
        self.assertIn(["nmcli", "--wait", "15", "device", "connect", "wlan0"], self.s.befehle)
        self.assertFalse(self.w.zust["lan"]["aktiv"] and self.w.zust["lan"]["seit"] is not None)

    def test_zustandsdatei_kennt_alle_pruefungen(self):
        import json
        self.lauf(15)
        with open(os.path.join(self.d, "zustand.json"), encoding="utf-8") as f:
            z = json.load(f)
        self.assertEqual(sorted(z["pruefungen"]), sorted(W.PRUEFUNGEN))
        self.assertFalse(z["pruefungen"]["sd"]["aktiv"])


class AlteEinstellungen(unittest.TestCase):
    def test_alte_datei_ohne_neue_gruppen_bleibt_gueltig(self):
        import json
        alt = {"allgemein": {"neustart_erlaubt": True, "trockenlauf": False, "max_neustarts": 3, "karenz_s": 240, "ok_reset_s": 1800},
               "daten": {"aktiv": True, "pfad": "/mnt/emmdata", "pruef_s": 15, "ausfall_s": 90},
               "wlan": {"aktiv": True, "schnittstelle": "wlan0", "ziel": "", "pruef_s": 5, "schritt1_s": 20, "schritt2_s": 40, "wiederholung_s": 300, "neustart_nach_s": 3600},
               "tunnel": {"aktiv": True, "schnittstelle": "wg0", "pruef_s": 30, "dns_s": 240, "wg_neu_s": 600, "neustart_nach_s": 7200}}
        d = tempfile.mkdtemp()
        pfad = os.path.join(d, "e.json")
        with open(pfad, "w", encoding="utf-8") as f:
            json.dump(alt, f)
        k = K.lade(pfad)
        self.assertEqual(k["daten"]["pfad"], "/mnt/emmdata")
        self.assertEqual([n for n in W.PRUEFUNGEN if k[n]["aktiv"]], ["daten", "wlan", "tunnel"])
        k2, fehler = K.speichern({"sd": {"aktiv": True}}, pfad)
        self.assertEqual(fehler, [])
        self.assertTrue(K.lade(pfad)["sd"]["aktiv"])

    def test_gueltigkeit_der_neuen_felder(self):
        k, fehler = K.zusammenfuehren(K.vorgaben(), {"sd": {"min_frei_mb": 1}, "lan": {"schritt1_s": 100, "schritt2_s": 50}, "daten2": {"pfad": "../x"}})
        self.assertEqual(len(fehler), 3)


class Schreibprobe(unittest.TestCase):
    """Die Karte wird nur stündlich zur Probe beschrieben, „nur lesbar“ fällt trotzdem sofort auf."""

    def test_stuendlich_und_nur_lesbar_sofort(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        befehle, zustand = [], {"t": 1000.0, "opts": "rw,noatime", "ok": True}

        class S(W.System):
            def uhr(self):
                return zustand["t"]

            def ausfuehren(self, cmd, timeout=60):
                befehle.append(cmd)
                return zustand["ok"]

            def _aus(self, cmd, timeout=10):
                return zustand["opts"] if cmd[0] == "findmnt" else "1\n"

        s = S()
        for _ in range(3):
            self.assertEqual(s.sd_pruefen(d, 0), ("", ""))
            zustand["t"] += 30
        self.assertEqual(len(befehle), 1)
        zustand["opts"] = "ro,noatime"
        self.assertIn("nur lesbar", s.sd_pruefen(d, 0)[0])
        zustand.update(opts="rw", t=zustand["t"] + 3600, ok=False)
        self.assertEqual(s.sd_pruefen(d, 0)[0], "Schreibtest fehlgeschlagen")
        zustand["t"] += 30                                   # nach einem Fehler nicht erst in einer Stunde wieder
        self.assertEqual(s.sd_pruefen(d, 0)[0], "Schreibtest fehlgeschlagen")


class Fstab(unittest.TestCase):
    def test_ohne_eintrag_wird_ein_fehlender_datentraeger_nicht_gemeldet(self):
        import tempfile
        d = tempfile.mkdtemp()
        p = os.path.join(d, "fstab")
        with open(p, "w", encoding="utf-8") as f:
            f.write("# /mnt/alt\nUUID=a /mnt/emmdata ext4 defaults 0 2\n")
        s = W.System()
        self.assertTrue(s.in_fstab("/mnt/emmdata", p))
        self.assertFalse(s.in_fstab("/mnt/alt", p))
        self.assertFalse(s.in_fstab("/mnt/emmstick", p))


if __name__ == "__main__":
    unittest.main()
