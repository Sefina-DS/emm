"""Kommunikator Phase 1: Konfiguration, mehrere Geräte an einer Leitung, Ausgabeformat wie beim bisherigen Abfrager, nur Lesen.
Mit Scheinbus (überall) und mit einem Pseudo-Terminal und simulierten Geräten (nur Linux)."""
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import kommunikator as km                      # noqa: E402
from emm.transport.rs485 import BusFehler                       # noqa: E402

HIER = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HIER, "..", "..", "geraeteschicht", "profile")
HAT_PROFILE = os.path.exists(os.path.join(PROFILE, "chint-dtsu666.toml"))
POLLER = os.path.join(HIER, "..", "..", "poller")


def _konfig(geraete, **kw):
    d = {"transport": "rs485", "port": "/dev/null", "baud": 9600, "geraet": geraete}
    d.update(kw)
    return d


def _lies(pfad):
    with open(pfad) as f:
        return [json.loads(z) for z in f]


def _profil(name):
    return os.path.join(PROFILE, name + ".toml")


class SchreinBus:
    """Scheinbus: antwortet je (Adresse, FC, Start) mit Registern; Fehler lassen sich je Aufruf vorgeben. Schreiben ist verboten."""

    def __init__(self):
        self.anfragen = []
        self.fehler = {}                    # (adresse, fc, start) -> Liste von Ausnahmen für die nächsten Aufrufe

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        self.anfragen.append((adresse, fc, start, anzahl))
        f = self.fehler.get((adresse, fc, start))
        if f:
            e = f.pop(0)
            if e is not None:
                raise e
        return [adresse * 1000 + i for i in range(anzahl)]

    def schreiben(self, *a, **k):
        raise AssertionError("Der Kommunikator darf in Phase 1 nichts schreiben")


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class Konfiguration(unittest.TestCase):
    def test_zwei_geraete_an_einer_leitung(self):
        k = km.konfig_aus_dict(_konfig([{"name": "zaehler", "adresse": 1, "profil": _profil("chint-dtsu666")},
                                        {"name": "zaehler2", "adresse": 2, "profil": _profil("chint-dtsu666"), "intervall_s": 5}]))
        self.assertEqual([g.name for g in k.geraete], ["zaehler", "zaehler2"])
        self.assertEqual(k.geraete[0].bloecke, [(4, 0x2000, 70), (4, 0x101E, 12)])
        self.assertEqual(k.geraete[1].intervall_s, 5)

    def test_fehler_werden_abgelehnt(self):
        g = {"name": "a", "adresse": 1, "profil": _profil("chint-dtsu666")}
        faelle = [
            (_konfig([]), "mindestens ein"),
            (_konfig([g], port=""), "port fehlt"),
            (_konfig([g], transport="modbus-tcp"), "nicht unterstützt"),
            (_konfig([g], baud=1234), "baud"),
            (_konfig([g, dict(g)]), "doppelt"),
            (_konfig([g, dict(g, name="b")]), "Adresse 1 doppelt"),
            (_konfig([dict(g, adresse=0)]), "außerhalb"),
            (_konfig([dict(g, name="../x")]), "ungültige"),
            (_konfig([dict(g, profil="")]), "profil fehlt"),
            (_konfig([dict(g, profil="gibtsnicht")]), "nicht gefunden"),
            (_konfig([dict(g, pause_s=0.01)]), "pause_s"),
            (_konfig([dict(g, intervall_s=0)]), "intervall_s"),
        ]
        for d, text in faelle:
            with self.assertRaises(km.KonfigFehler, msg=text) as c:
                km.konfig_aus_dict(d)
            self.assertIn(text, str(c.exception))

    def test_profil_mit_schreibabschnitt_wird_abgelehnt(self):
        pfad = _profil("solax-x3-hybrid-g4.schreiben")
        if os.path.exists(pfad):
            with self.assertRaises(Exception):
                km.bloecke_aus_profil(pfad)

    def test_bloecke_gleich_wie_im_bisherigen_abfrager(self):
        """Die Profile liefern dieselben Blöcke, Reihenfolge und Intervalle wie die eingebauten Sätze von `rs485_poller.py`."""
        try:
            sys.path.insert(0, POLLER)
            import rs485_poller as rp
        except ImportError:
            self.skipTest("Abfrager braucht termios (nur Linux)")
        for profil, satz in (("solax-x3-hybrid-g4", "hybrid"), ("solax-x3-hyb-g4-pro", "pro"), ("solax-x3-mic-g2", "mic"), ("chint-dtsu666", "zaehler")):
            bloecke, intervalle = km.bloecke_aus_profil(_profil(profil))
            self.assertEqual(bloecke, rp.SAETZE[satz], satz)
            erwartet = {b: rp.EINSTELLUNGS_INTERVALL_S for b in rp.EINSTELLUNGS_BLOECKE if b in rp.SAETZE[satz]} if satz in ("hybrid", "pro") else {}
            self.assertEqual(intervalle, erwartet, satz)


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class Abfrage(unittest.TestCase):
    def _bauen(self, geraete, bus, **kw):
        self.ordner = tempfile.mkdtemp()
        self.zeit = [1_800_000_000.0]
        k = km.konfig_aus_dict(_konfig(geraete, out=self.ordner))
        kom = km.Kommunikator(k, bus, jetzt=lambda: self.zeit[0], schlaf=lambda s: self.zeit.__setitem__(0, self.zeit[0] + s), **kw)
        return k, kom

    def _zeilen(self, name):
        dateien = [f for f in os.listdir(self.ordner) if f.startswith(name + "_")]
        self.assertEqual(len(dateien), 1)
        with open(os.path.join(self.ordner, dateien[0])) as f:
            return [json.loads(z) for z in f]

    def test_zwei_geraete_nacheinander_mit_eigenen_dateien(self):
        bus = SchreinBus()
        k, kom = self._bauen([{"name": "z1", "adresse": 1, "profil": _profil("chint-dtsu666")},
                              {"name": "z2", "adresse": 2, "profil": _profil("chint-dtsu666")}], bus)
        self.assertEqual(kom.schritt(), 2)
        self.assertEqual([a[0] for a in bus.anfragen], [1, 1, 2, 2])                         # nacheinander, nie gemischt
        z1 = self._zeilen("z1")
        self.assertEqual(len(z1), 2)
        self.assertEqual(sorted(z1[0]), ["addr", "dev", "fc", "n", "regs", "t", "ts"])         # Format wie der bisherige Abfrager
        self.assertEqual((z1[0]["dev"], z1[0]["fc"], z1[0]["addr"], z1[0]["n"]), ("z1", 4, 0x2000, 70))
        self.assertEqual(z1[0]["regs"][:2], [1000, 1001])
        self.assertEqual(self._zeilen("z2")[0]["regs"][:2], [2000, 2001])

    def test_intervall_je_geraet(self):
        bus = SchreinBus()
        k, kom = self._bauen([{"name": "z1", "adresse": 1, "profil": _profil("chint-dtsu666"), "intervall_s": 10},
                              {"name": "z2", "adresse": 2, "profil": _profil("chint-dtsu666"), "intervall_s": 30}], bus)
        self.assertEqual(kom.schritt(), 2)
        self.zeit[0] += 11
        self.assertEqual(kom.schritt(), 1)                                                   # nur z1 ist wieder fällig
        self.assertEqual(sorted({a[0] for a in bus.anfragen[4:]}), [1])
        self.zeit[0] += 25
        self.assertEqual(kom.schritt(), 2)

    def test_fehler_wiederholung_und_fehlerzeile(self):
        bus = SchreinBus()
        bus.fehler[(1, 4, 0x2000)] = [BusFehler("CRC-Fehler (7 Bytes)"), None]              # erster Versuch kaputt, Wiederholung ok
        bus.fehler[(1, 4, 0x101E)] = [BusFehler("keine Antwort")]                           # keine Antwort: keine Wiederholung
        k, kom = self._bauen([{"name": "z1", "adresse": 1, "profil": _profil("chint-dtsu666")}], bus)
        kom.schritt()
        z = self._zeilen("z1")
        self.assertIn("regs", z[0])
        self.assertEqual(z[1]["fehler"], "keine Antwort")
        self.assertNotIn("regs", z[1])
        self.assertEqual([a[2] for a in bus.anfragen], [0x2000, 0x2000, 0x101E])

    def test_dauerhafter_fehler_wird_zeile_nicht_absturz(self):
        bus = SchreinBus()
        bus.fehler[(1, 4, 0x2000)] = [BusFehler("Ausnahme 2", ausnahme=True)] * 2
        k, kom = self._bauen([{"name": "z1", "adresse": 1, "profil": _profil("chint-dtsu666")}], bus)
        kom.schritt()
        self.assertEqual(self._zeilen("z1")[0]["fehler"], "Ausnahme 2")

    def test_schnittstelle_weg_beendet_den_dienst(self):
        bus = SchreinBus()
        bus.fehler[(1, 4, 0x2000)] = [OSError("Eingabe-/Ausgabefehler")]
        k, kom = self._bauen([{"name": "z1", "adresse": 1, "profil": _profil("chint-dtsu666")}], bus)
        with self.assertRaises(OSError):
            kom.schritt()

    def test_einstellungsbloecke_nur_alle_60_s(self):
        if not os.path.exists(_profil("solax-x3-hybrid-g4")):
            self.skipTest("Hybrid-Profil fehlt")
        bus = SchreinBus()
        k, kom = self._bauen([{"name": "h", "adresse": 1, "profil": _profil("solax-x3-hybrid-g4")}], bus)
        kom.schritt()
        alle = len(bus.anfragen)
        self.zeit[0] += 11
        kom.schritt()
        zweite = len(bus.anfragen) - alle
        self.assertEqual(alle - zweite, 6)                                                    # die Einstellungs- und Vorgabeblöcke fehlen
        self.zeit[0] += 60
        kom.schritt()
        self.assertEqual(len(bus.anfragen) - alle - zweite, alle)

    def test_probe_schreibt_keine_datei(self):
        bus = SchreinBus()
        k, kom = self._bauen([{"name": "z1", "adresse": 1, "profil": _profil("chint-dtsu666")}], bus, probe=True)
        kom.lauf()
        self.assertEqual(os.listdir(self.ordner), [])
        self.assertEqual(len(kom.letzte_zeilen), 2)


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class Auftragsweg(unittest.TestCase):
    def _bauen(self, bus, geraete=None):
        self.out, self.lauf = tempfile.mkdtemp(), tempfile.mkdtemp()
        geraete = geraete or [{"name": "z1", "adresse": 1, "profil": _profil("chint-dtsu666"), "pause_s": 0.1},
                              {"name": "z2", "adresse": 2, "profil": _profil("chint-dtsu666"), "pause_s": 0.1}]
        k = km.konfig_aus_dict(_konfig(geraete, out=self.out, lauf=self.lauf))
        kom = km.Kommunikator(k, bus, schlaf=lambda s: None)               # echte Uhr (Wartezeit aus der Dateizeit), keine echten Pausen
        for u in ("auftraege", "antworten"):
            os.makedirs(os.path.join(self.lauf, u), exist_ok=True)
        return kom

    def _auftrag(self, kennung, **a):
        pfad = os.path.join(self.lauf, "auftraege", kennung + ".json")
        with open(pfad, "w") as f:
            json.dump(a, f)
        return pfad

    def _antwort(self, kennung):
        with open(os.path.join(self.lauf, "antworten", kennung + ".json")) as f:
            return json.load(f)

    def test_auftrag_wird_zwischen_zwei_bloecken_ausgefuehrt(self):
        bus = SchreinBus()
        kom = self._bauen(bus)
        gesendet = []
        orig = bus.lesen

        def lesen(adresse, fc, start, anzahl, timeout=1.0):
            r = orig(adresse, fc, start, anzahl)
            if len(bus.anfragen) == 1:                                          # nach dem ersten Block geht der Auftrag ein
                self._auftrag("a1", geraet="z2", art="lesen", parameter={"fc": 3, "start": 0x0100, "anzahl": 2}, von="test")
            return r
        bus.lesen = lesen
        kom.schritt()
        reihe = [(a[0], a[2]) for a in bus.anfragen]
        self.assertEqual(reihe[:3], [(1, 0x2000), (2, 0x0100), (1, 0x101E)])         # genau zwischen den Blöcken, mit der Adresse von z2
        ant = self._antwort("a1")
        self.assertTrue(ant["ok"])
        self.assertEqual(ant["regs"], [2000, 2001])
        self.assertEqual(os.listdir(os.path.join(self.lauf, "auftraege")), [])

    def test_prioritaet_und_eingang(self):
        bus = SchreinBus()
        kom = self._bauen(bus)
        for i, kennung in enumerate(("c", "b", "a")):
            p = self._auftrag(kennung, geraet="z1", art="lesen", parameter={"fc": 4, "start": 10 + i, "anzahl": 1})
            os.utime(p, (1000 + i, 1000 + i))                                  # c älter als b älter als a
        self._auftrag("w", geraet="z1", art="regel", parameter={})
        kom.auftraege_abarbeiten()
        self.assertEqual([a[2] for a in bus.anfragen], [10, 11, 12])           # nach Eingang; die Regel ist abgelehnt und vorn, liest aber nichts
        self.assertFalse(self._antwort("w")["ok"])

    def test_schreibende_arten_werden_abgelehnt_und_nichts_geschrieben(self):
        bus = SchreinBus()
        kom = self._bauen(bus)
        for art in ("uhr_stellen", "einstellung", "regel"):
            self._auftrag(art, geraet="z1", art=art, parameter={"wert": 1})
        kom.auftraege_abarbeiten()
        for art in ("uhr_stellen", "einstellung", "regel"):
            ant = self._antwort(art)
            self.assertFalse(ant["ok"])
            self.assertIn("nur im Ordner schreiben", ant["fehler"])
        self.assertEqual(bus.anfragen, [])                                      # auch kein Lesen; schreiben() hätte eine Ausnahme geworfen

    def test_ungueltige_auftraege(self):
        bus = SchreinBus()
        kom = self._bauen(bus)
        self._auftrag("x1", geraet="gibtsnicht", art="lesen", parameter={"fc": 4, "start": 0, "anzahl": 1})
        self._auftrag("x2", geraet="z1", art="lesen", parameter={"fc": 6, "start": 0, "anzahl": 1})
        self._auftrag("x3", geraet="z1", art="lesen", parameter={"fc": 4, "start": 0, "anzahl": 500})
        self._auftrag("x4", geraet="z1", art="lesen", parameter={})
        self._auftrag("x5", geraet="z1", art="blödsinn")
        with open(os.path.join(self.lauf, "auftraege", "x6.json"), "w") as f:
            f.write("{kaputt")
        self._auftrag("x7", geraet="z1", art="lesen", parameter={"fc": 4, "start": 0, "anzahl": 1}, frist_s=0.0)
        time.sleep(0.02)
        kom.auftraege_abarbeiten()
        for i in range(1, 8):
            self.assertFalse(self._antwort("x%d" % i)["ok"], i)
        self.assertIn("Frist", self._antwort("x7")["fehler"])
        self.assertEqual(bus.anfragen, [])

    def test_ignoriert_tmp_und_ungueltige_namen(self):
        bus = SchreinBus()
        kom = self._bauen(bus)
        ein = os.path.join(self.lauf, "auftraege")
        for name in ("halb.tmp", "a b.json", "a.b.json", "ok.txt"):
            try:
                with open(os.path.join(ein, os.path.basename(name)), "w") as f:
                    f.write("{}")
            except OSError:
                pass
        self.assertEqual(kom.auftraege_abarbeiten(), 0)
        self.assertEqual(os.listdir(os.path.join(self.lauf, "antworten")), [])

    def test_busfehler_wird_antwort(self):
        bus = SchreinBus()
        bus.fehler[(1, 4, 7)] = [BusFehler("keine Antwort")]
        kom = self._bauen(bus)
        self._auftrag("e", geraet="z1", art="lesen", parameter={"fc": 4, "start": 7, "anzahl": 1})
        kom.auftraege_abarbeiten()
        self.assertEqual(self._antwort("e")["fehler"], "keine Antwort")

    def test_status_datei(self):
        bus = SchreinBus()
        bus.fehler[(2, 4, 0x2000)] = [BusFehler("keine Antwort")]
        bus.fehler[(2, 4, 0x101E)] = [BusFehler("keine Antwort")]
        kom = self._bauen(bus)
        kom.name = "test-rs485-01"
        self._auftrag("s", geraet="z1", art="lesen", parameter={"fc": 4, "start": 1, "anzahl": 1})
        kom.schritt()
        kom.status_schreiben(erzwingen=True)
        with open(os.path.join(self.lauf, "status.json")) as f:
            st = json.load(f)
        self.assertEqual(st["verbindung"], "test-rs485-01")
        self.assertEqual(st["geraete"]["z1"]["ok"], 2)
        self.assertEqual(st["geraete"]["z2"]["fehler"], 2)
        self.assertEqual(st["geraete"]["z2"]["fehler_serie"], 2)
        self.assertIsNotNone(st["geraete"]["z1"]["letzte_antwort_ts"])
        self.assertEqual(st["auftraege_erledigt"], 1)
        self.assertEqual(st["warteschlange"], 0)

    def test_alte_antworten_werden_entfernt(self):
        kom = self._bauen(SchreinBus())
        alt = os.path.join(self.lauf, "antworten", "alt.json")
        with open(alt, "w") as f:
            f.write("{}")
        os.utime(alt, (1000, 1000))
        kom.aufraeumen()
        self.assertFalse(os.path.exists(alt))

    def test_client_und_dienst_im_betrieb(self):
        """Dienst im Hintergrund, Absender nutzt `auftrag_senden`; Lesetakt läuft weiter, die Antwort kommt innerhalb der Blockpause."""
        bus = SchreinBus()
        kom = self._bauen(bus)
        kom.schlaf = time.sleep
        t = threading.Thread(target=kom.lauf, daemon=True)
        t.start()
        try:
            ant = km.auftrag_senden(self.lauf, "c1", {"geraet": "z2", "art": "lesen", "parameter": {"fc": 4, "start": 5, "anzahl": 3}, "von": "test"}, warte_s=5)
            self.assertTrue(ant["ok"])
            self.assertEqual(ant["regs"], [2000, 2001, 2002])
            self.assertLess(ant["wartezeit_s"], 1.0)
            with self.assertRaises(TimeoutError):
                km.auftrag_senden(self.lauf, "c2", {"geraet": "z1", "art": "lesen", "parameter": {"fc": 4, "start": 5, "anzahl": 1}}, warte_s=0.0)
        finally:
            kom.halt.set()
            t.join(3)
        with self.assertRaises(ValueError):
            km.auftrag_senden(self.lauf, "../böse", {})
        self.assertTrue(os.path.exists(os.path.join(self.lauf, "status.json")))


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class KonfigurationenFuerReferenzanlage(unittest.TestCase):
    """Die mitgelieferten Konfigurationen (`werkzeuge/kommunikator/konfig`) müssen laden und die heutigen Abfrager abbilden."""
    ORDNER = os.path.join(HIER, "..", "..", "kommunikator", "konfig")
    ERWARTET = {            # Datei: (Port, Baud, Gerät, Profil, Intervall, Pause) wie die laufenden `emm-poller@…` am 2026-12-18
        "solax-rs485-01": ("/dev/ttyUSB1", 19200, "hybrid", 10, 0.25),
        "solax-rs485-02": ("/dev/ttyUSB2", 9600, "mic", 10, 0.25),
        "solax-rs485-03": ("/dev/ttyUSB3", 19200, "pro", 10, 0.25),
        "chint-rs485-01": ("/dev/ttyUSB4", 9600, "zaehler", 1, 0.15),
    }

    def test_alle_laden_und_entsprechen_den_abfragern(self):
        self.assertEqual(sorted(f[:-5] for f in os.listdir(self.ORDNER) if not f.startswith(("shelly-http", "shelly-zaehler", "em24-tcp", "opendtu-http", "stick-http"))), sorted(self.ERWARTET))          # RS485; HTTP und Modbus TCP: eigene Tests

    def test_opendtu_http_konfiguration_laedt(self):
        from emm.betrieb import kommunikator_http as kh
        k = kh.konfig_laden(os.path.join(self.ORDNER, "opendtu-http-01.toml"))
        self.assertEqual((k.treiber, k.schreiben, k.intervall_s), ("hoymiles", True, 5.0))
        self.assertEqual(k.quellen["anlage"], "/mnt/emmdata/data/konfig/anlage.json")

    def test_shelly_http_konfiguration_laedt(self):
        from emm.betrieb import kommunikator_http as kh
        k = kh.konfig_laden(os.path.join(self.ORDNER, "shelly-http-01.toml"))
        self.assertEqual((k.treiber, k.arbeiter, k.intervall_s, k.schreiben), ("shelly", 8, 10.0, False))
        self.assertEqual(k.quellen["lasten"], "/mnt/emmdata/data/konfig/lasten.json")
        self.assertEqual(k.lauf, None)                                                          # Vorgabe: /run/emm/kommunikator/<Konfigname>
        ports = set()
        for name, (port, baud, geraet, intervall, pause) in self.ERWARTET.items():
            k = km.konfig_laden(os.path.join(self.ORDNER, name + ".toml"))
            self.assertEqual((k.port, k.baud, len(k.geraete)), (port, baud, 1), name)
            g = k.geraete[0]
            self.assertEqual((g.name, g.adresse, g.intervall_s, g.pause_s), (geraet, 1, intervall, pause), name)
            self.assertEqual(k.lauf, "/run/emm/kommunikator/" + name)
            ports.add(k.port)
        self.assertEqual(len(ports), 4)                                                       # jede Leitung genau einmal

    def test_unit_passt_zu_den_konfigurationen(self):
        with open(os.path.join(self.ORDNER, "..", "emm-kommunikator@.service")) as f:
            u = f.read()
        for muss in ("User=emm", "Group=dialout", "UMask=0002", "RuntimeDirectory=emm/kommunikator/%i", "--konfig /etc/emm/kommunikator/%i.toml",
                     "ReadWritePaths=/mnt/emmdata/data", "Restart=always"):
            self.assertIn(muss, u)


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
@unittest.skipUnless(hasattr(os, "openpty") or sys.platform != "win32", "nur Linux")
class MitPseudoTerminal(unittest.TestCase):
    def test_zwei_geraete_ueber_die_echte_bus_klasse(self):
        import pty
        import tty
        from emm.transport import rs485
        master, slave = pty.openpty()
        tty.setraw(master)
        os.set_blocking(master, False)
        stopp = []
        gesehen = []

        def geraete():
            puffer = b""
            while not stopp:
                time.sleep(0.005)
                try:
                    puffer += os.read(master, 256)
                except (BlockingIOError, OSError):
                    continue
                while len(puffer) >= 8:
                    req, puffer = puffer[:8], puffer[8:]
                    adr, fc = req[0], req[1]
                    gesehen.append((adr, fc))
                    if adr == 3:
                        continue                                                              # Adresse 3 antwortet nicht
                    n = struct.unpack(">H", req[4:6])[0]
                    nutz = bytes([adr, fc, 2 * n]) + b"".join(struct.pack(">H", adr * 100 + i) for i in range(n))
                    os.write(master, nutz + rs485.crc16(nutz).to_bytes(2, "little"))

        t = threading.Thread(target=geraete, daemon=True)
        t.start()
        ordner = tempfile.mkdtemp()
        try:
            bus = rs485.Bus(os.ttyname(slave), 9600)
            prof = _profil("chint-dtsu666")
            k = km.konfig_aus_dict(_konfig([{"name": "a", "adresse": 1, "profil": prof, "pause_s": 0.1},
                                            {"name": "b", "adresse": 2, "profil": prof, "pause_s": 0.1},
                                            {"name": "c", "adresse": 3, "profil": prof, "pause_s": 0.1}], out=ordner, port=os.ttyname(slave)))
            kom = km.Kommunikator(k, bus)
            os.makedirs(ordner, exist_ok=True)
            kom.schritt()
        finally:
            stopp.append(1)
            t.join(2)
        for name, adr in (("a", 1), ("b", 2)):
            dat = [f for f in os.listdir(ordner) if f.startswith(name + "_")][0]
            zeilen = _lies(os.path.join(ordner, dat))
            self.assertEqual(len(zeilen), 2)
            self.assertEqual(zeilen[0]["regs"][:2], [adr * 100, adr * 100 + 1], name)
        dat = [f for f in os.listdir(ordner) if f.startswith("c_")][0]
        zeilen = _lies(os.path.join(ordner, dat))
        self.assertTrue(all(z.get("fehler") == "keine Antwort" for z in zeilen))
        self.assertEqual({fc for _, fc in gesehen}, {4})                                      # nur lesende Funktionscodes auf dem Bus


if __name__ == "__main__":
    unittest.main()
