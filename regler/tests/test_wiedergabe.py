import os
import unittest

from emm.kern import wiedergabe as w
from emm.kern.geraete import Messung


def _verlauf(luecke=None):
    v = w.Verlaeufe()
    t0 = 1_000_000.0
    for i in range(0, 1800, 10):
        t = t0 + i
        if luecke and luecke[0] <= i < luecke[1]:
            continue
        v.hybrid.append((t, Messung(zeit=t, akku_vorhanden=True, soc=50, netzmessung_vorhanden=True, netz_w=0.0, nennleistung_w=8000.0)))
    for lab in ("port3", "mic"):
        v.antworten[lab] = [t0 + i for i in range(0, 1800, 5)]
    return v, t0


class WiedergabeTests(unittest.TestCase):
    def test_sauberer_tag_kein_notzustand(self):
        v, t0 = _verlauf()
        r = w.wiedergabe(v)
        self.assertEqual(r["notzustaende"], [])
        self.assertEqual(r["unsaubere_fenster"], [])
        self.assertEqual(r["wechsel"][-1][2], "hybrid")

    def test_luecke_gibt_notzustand_und_ist_unsauber(self):
        v, t0 = _verlauf(luecke=(600, 900))
        w.lade_hybrid.__doc__  # nur Existenz
        v.hybrid_unnormal.append((t0 + 610, t0 + 890))
        r = w.wiedergabe(v)
        self.assertTrue(r["notzustaende"])
        self.assertTrue(all(uns for _, _, uns in r["notzustaende"]))
        self.assertEqual(r["wechsel"][-1][2], "hybrid")      # Erholung

    def test_fenster_zusammenfuehren(self):
        v = w.Verlaeufe()
        v.datahub_schreiben["port3"] = [100, 110, 120]
        v.pi_befehle["mic"] = [150]
        f = w.unsaubere_fenster(v, [(1000, 1100, "Hand")])
        self.assertEqual(len(f), 2)
        self.assertEqual(f[0][0], 100 - w.RAND_S)

    def test_befehle_gehen_nirgendwohin(self):
        v, _ = _verlauf()
        r = w.wiedergabe(v)
        self.assertIn("rolle", r["befehle"])

    def test_poller_dateien_zaehlen_als_antworten_von_pro_und_mic(self):
        import json
        import tempfile
        tag = "2026-12-05"
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "poll"))
            for name in ("pro", "mic"):
                with open(os.path.join(d, "poll", "%s_%s.jsonl" % (name, tag)), "w") as f:
                    f.write(json.dumps({"t": "2026-12-05T09:42:16", "dev": name, "fc": 4, "addr": 1, "n": 1, "regs": [0]}) + chr(10))
                    f.write(json.dumps({"t": "2026-12-05T09:42:17", "dev": name, "fc": 4, "addr": 2, "n": 1, "fehler": "keine Antwort"}) + chr(10))
            v = w.Verlaeufe()
            w.lade_capture(d, tag, v)
        self.assertEqual(len(v.antworten["port3"]), 1)            # nur die erfolgreiche Zeile
        self.assertEqual(len(v.antworten["mic"]), 1)

    @staticmethod
    def _zaehler_zeile(t, pges_zehntel_w, n=70):
        """Eine Zeile des Zähler-Abfragers: Gesamtwirkleistung (Gleitkommawert Nr. 9, Einheit 0,1 W, Einspeisung negativ)."""
        import json
        import struct
        regs = [0] * n
        b = struct.pack(">f", pges_zehntel_w)
        regs[18], regs[19] = b[0] << 8 | b[1], b[2] << 8 | b[3]
        return json.dumps({"t": "2026-12-05T10:00:00", "ts": t, "dev": "zaehler", "fc": 4, "addr": 8192, "n": n, "regs": regs})

    def test_zaehler_aus_dem_abfrager_wie_aus_dem_mitschnitt(self):
        zeilen = [self._zaehler_zeile(100.0, -6645.0), self._zaehler_zeile(101.0, -7000.0), self._zaehler_zeile(102.5, 1500.0),
                  '{"t": "x", "dev": "zaehler", "fc": 4, "addr": 4126, "n": 12, "regs": [1]}', "kaputt"]
        liste, letzt = w._zaehler_aus_poller(zeilen)
        self.assertEqual([t for t, _ in liste], [100.0, 102.5])      # höchstens alle 2 s ein Wert, fremde Blöcke und Müll werden übergangen
        self.assertAlmostEqual(liste[0][1], 664.5)                   # Einspeisung positiv, wie beim Mitschnitt
        self.assertAlmostEqual(liste[1][1], -150.0)
        self.assertEqual(letzt, 102.5)

    def test_tag_laden_und_tageleser_nehmen_den_zaehler_aus_poll(self):
        import tempfile
        tag = "2026-12-05"
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "poll"))
            pfad = os.path.join(d, "poll", "zaehler_%s.jsonl" % tag)
            with open(pfad, "w") as f:
                f.write("\n".join(self._zaehler_zeile(100.0 + 3 * i, -1000.0 * i) for i in range(4)) + "\n")
            v = w.Verlaeufe()
            w.lade_capture(d, tag, v)
            self.assertEqual(len(v.zaehler), 4)
            leser = w.TagesLeser(d, tag)
            leser._zaehler_lesen()
            self.assertEqual(len(leser.v.zaehler), 4)
            with open(pfad, "a") as f:                                 # es kommt etwas dazu: nur das Neue wird gelesen
                f.write(self._zaehler_zeile(200.0, 5000.0) + "\n")
            leser._zaehler_lesen()
            self.assertEqual(len(leser.v.zaehler), 5)
            self.assertAlmostEqual(leser.v.zaehler[-1][1], -500.0)
            leser._zaehler_lesen()                                      # ohne Neues bleibt es dabei (keine Doppelten)
            self.assertEqual(len(leser.v.zaehler), 5)

    @staticmethod
    def _ac_zeile(dev, t, watt, idx):
        import json
        regs = [0] * 120
        regs[idx] = watt
        return json.dumps({"t": "x", "ts": t, "dev": dev, "fc": 4, "addr": 61471, "n": 120, "regs": regs})

    def test_leistung_von_pro_und_mic_aus_dem_abfrager(self):
        from emm.hersteller.solax import rs485quellen as rq
        t1 = rq.UMSTELLUNG_T + 100
        pro = [self._ac_zeile("pro", t1, 571, 9), self._ac_zeile("pro", t1 + 10, 65535, 9),        # 65535 = -1 -> 0 W
               '{"ts": %s, "dev": "pro", "fc": 4, "addr": 72, "n": 64, "regs": [1]}' % t1]           # anderer Block: übergangen
        liste = w._ac_aus_poller(pro, "pro")
        self.assertEqual(liste, [(t1, 571.0), (t1 + 10, 0.0)])
        mic = w._ac_aus_poller([self._ac_zeile("mic", t1, 123, 78), self._ac_zeile("mic", t1 + 10, 55, 9)], "mic")
        self.assertEqual(mic, [(t1, 123.0), (t1 + 10, 0.0)])                                           # Index 9 ist beim MIC nicht die Leistung

    def test_dongle_gilt_nur_vor_der_umstellung_danach_nur_rs485(self):
        import collections
        from emm.hersteller.solax import rs485quellen as rq
        v = w.Verlaeufe()
        u = rq.UMSTELLUNG_T
        v.dongle_ac["pro"] = [(u - 60, 100.0), (u + 30, 999.0)]
        v.rs485_ac["pro"] = [(u + 10, 200.0)]
        v.dongle_ac["mic"] = [(u + 30, 999.0)]                 # RS485 fehlt nach der Umstellung: kein Rückfall auf den Dongle
        w.ac_zusammenstellen(v)
        self.assertEqual(v.ac["pro"], [(u - 60, 100.0), (u + 10, 200.0)])
        self.assertEqual(v.ac["mic"], [])

    def test_unterbrechungen_werden_erkannt(self):
        v = w.Verlaeufe()
        v.hybrid = [(t, Messung(zeit=t)) for t in (0, 10, 20, 30, 200, 210)]
        v.rs485_ac["pro"] = [(t, 1.0) for t in (0, 10, 60, 70)]
        r = w.unterbrechungen(v)
        self.assertEqual(r["hybrid"], [(30, 200)])
        self.assertEqual(r["pro"], [(10, 60)])
        self.assertEqual(r["mic"], [])

    def test_tag_laden_und_tageleser_nehmen_pro_und_mic_aus_poll(self):
        import json
        import tempfile
        from emm.hersteller.solax import rs485quellen as rq
        tag = "2026-12-05"
        u = rq.UMSTELLUNG_T
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "poll"))
            with open(os.path.join(d, "poll", "dongle_ac_%s.jsonl" % tag), "w") as f:
                f.write(json.dumps({"t": "2026-12-05T08:00:00.000", "dev": "pro", "ac_w": 50, "pv_w": 60, "ok": True}) + "\n")
                f.write(json.dumps({"t": "2026-12-05T10:30:00.000", "dev": "pro", "ac_w": 999, "pv_w": 999, "ok": True}) + "\n")
            pfad = os.path.join(d, "poll", "pro_%s.jsonl" % tag)
            with open(pfad, "w") as f:
                f.write(self._ac_zeile("pro", u + 600, 400, 9) + "\n")
            v = w.lade_tag(d, tag)
            self.assertEqual([x[1] for x in v.ac["pro"]], [50.0, 400.0])                # Dongle um 08 Uhr, nach der Umstellung nur RS485
            leser = w.TagesLeser(d, tag)
            self.assertEqual([x[1] for x in leser.aktualisieren().ac["pro"]], [50.0, 400.0])
            with open(pfad, "a") as f:
                f.write(self._ac_zeile("pro", u + 610, 420, 9) + "\n")
            self.assertEqual([x[1] for x in leser.aktualisieren().ac["pro"]], [50.0, 400.0, 420.0])
            self.assertEqual([x[1] for x in leser.aktualisieren().ac["pro"]], [50.0, 400.0, 420.0])   # nichts Neues: keine Doppelten

    def test_zaehler_ersetzt_ct_und_vorzeichen(self):
        import json
        import struct
        import tempfile
        tag = "2026-11-29"
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "capture"))
            floats = [0.0] * 35
            floats[9] = -6645.0                                   # Pges, 0,1 W, negativ = Einspeisung
            resp = "01048c" + "".join(struct.pack(">f", x).hex() for x in floats)
            with open(os.path.join(d, "capture", "zaehler_20261129_10.jsonl"), "w") as f:
                for t, k, h in ((100.0, "req", "010420000046"), (100.1, "resp", resp)):
                    f.write(json.dumps({"t": t, "label": "zaehler", "type": "frame", "dir": k, "hex": h}, separators=(",", ":")) + chr(10))
            v = w.Verlaeufe()
            w.lade_capture(d, tag, v)
        self.assertEqual(len(v.zaehler), 1)
        self.assertAlmostEqual(v.zaehler[0][1], 664.5)           # Einspeisung positiv
        v.hybrid.append((101.0, Messung(zeit=101.0, netz_w=500.0)))
        w._zaehler_einsetzen(v)
        self.assertAlmostEqual(v.hybrid[0][1].netz_w, 664.5)
        self.assertEqual(v.hybrid[0][1].netz_ct_w, 500.0)


TAG = "2026-12-04"


def _probe_zeilen(sekunde, pv=1000, soc=50):
    """Eine vollständige Abfragerunde des Hybrid als Protokollzeilen (wie der Abfrager sie schreibt)."""
    import json
    zeit = "%sT12:%02d:%02d" % (TAG, sekunde // 60, sekunde % 60)
    b0 = [0, 0, 0, 0, 0, 0, 0, 0, 0, 2, pv, 0]
    b1 = [100, 0, 300, 1, 0, 0, 0, 0, soc]
    b2 = [0] * 8
    netz = [64536, 65535, 0, 0, 0, 0]
    sp = [230, 230, 230, 0]
    daten = [(0, 12, b0), (20, 9, b1), (64, 8, b2), (130, 6, netz), (201, 4, sp)]
    return [json.dumps({"t": zeit, "dev": "hybrid", "fc": 4, "addr": a, "n": n, "regs": r}) + chr(10) for a, n, r in daten]


def _zaehler_datei(d, stunde, sekunden, watt):
    """Mitschnitt des Zählers: Anfrage und Antwort je Sekunde, Pges in 0,1 W (negativ = Einspeisung)."""
    import json
    import struct
    import time
    base = time.mktime(time.strptime("%sT%02d:00:00" % (TAG, stunde), "%Y-%m-%dT%H:%M:%S"))
    floats = [0.0] * 35
    floats[9] = -watt * 10.0
    resp = "01048c" + "".join(struct.pack(">f", x).hex() for x in floats)
    with open(os.path.join(d, "capture", "zaehler_%s_%02d.jsonl" % (TAG.replace("-", ""), stunde)), "w") as f:
        for s in sekunden:
            for dt, k, h in ((0.0, "req", "010420000046"), (0.1, "resp", resp)):
                f.write(json.dumps({"t": base + s + dt, "label": "zaehler", "type": "frame", "dir": k, "hex": h}, separators=(",", ":")) + chr(10))


class TagesLeserTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.d = self._tmp.name
        os.makedirs(os.path.join(self.d, "poll"))
        os.makedirs(os.path.join(self.d, "capture"))
        self.pfad = os.path.join(self.d, "poll", "hybrid_%s.jsonl" % TAG)

    def tearDown(self):
        self._tmp.cleanup()

    def _schreibe(self, sekunden, modus="a", **kw):
        with open(self.pfad, modus) as f:
            for s in sekunden:
                f.writelines(_probe_zeilen(s, **kw))

    def test_gleiches_ergebnis_wie_der_volle_lader(self):
        self._schreibe(range(0, 600, 10))
        _zaehler_datei(self.d, 12, range(0, 600, 3), 700)
        voll = w.lade_tag(self.d, TAG)
        schlank = w.TagesLeser(self.d, TAG).aktualisieren()
        # die jüngste, noch nicht abgeschlossene Runde fehlt dem fortlaufenden Leser
        self.assertEqual(len(schlank.hybrid), len(voll.hybrid) - 1)
        for (t1, m1), (t2, m2) in zip(voll.hybrid, schlank.hybrid):
            self.assertEqual(t1, t2)
            self.assertEqual((m1.soc, m1.pv_w, m1.bat_w, m1.netz_w, m1.erreichbar), (m2.soc, m2.pv_w, m2.bat_w, m2.netz_w, m2.erreichbar))
        self.assertAlmostEqual(schlank.hybrid[5][1].netz_w, 700.0)             # Zähler ersetzt den CT-Wert
        self.assertEqual(len(schlank.zaehler), len(voll.zaehler))

    def test_liest_nur_neue_zeilen_und_behaelt_den_stand(self):
        self._schreibe(range(0, 100, 10))
        leser = w.TagesLeser(self.d, TAG)
        n1 = len(leser.aktualisieren().hybrid)
        self.assertEqual(n1, 9)
        off = leser._offsets[self.pfad]
        self.assertEqual(off, os.path.getsize(self.pfad))
        self._schreibe(range(100, 160, 10))
        n2 = len(leser.aktualisieren().hybrid)
        self.assertEqual(n2, 15)
        self.assertEqual(leser.v.hybrid[-1][0] - leser.v.hybrid[0][0], 140.0)
        self.assertEqual(leser.aktualisieren().hybrid.__len__(), n2)            # ohne neue Zeilen ändert sich nichts

    def test_halbe_zeile_wird_erst_beim_naechsten_mal_gelesen(self):
        self._schreibe(range(0, 30, 10))
        zeilen = "".join(_probe_zeilen(30))
        with open(self.pfad, "a") as f:
            f.write(zeilen[:-20])                                 # letzte Zeile unvollständig
        leser = w.TagesLeser(self.d, TAG)
        leser.aktualisieren()
        with open(self.pfad, "a") as f:
            f.write(zeilen[-20:])
            f.writelines(_probe_zeilen(40))
        leser.aktualisieren()
        self.assertEqual([round(t - leser.v.hybrid[0][0]) for t, _ in leser.v.hybrid], [0, 10, 20, 30])
        self.assertTrue(all(m.erreichbar for _, m in leser.v.hybrid))

    def test_angefangene_letzte_runde_zaehlt_nicht_als_ausgefallen(self):
        # Der Abfrager schreibt Block für Block: Am Dateiende steht oft eine Runde, der noch die Hauptblöcke fehlen.
        # Sie darf nicht als „nicht erreichbar“ mit SOC 0 in die Messungen kommen (Befund 2026-12-12).
        self._schreibe(range(0, 40, 10))
        with open(self.pfad, "a") as f:
            f.writelines(_probe_zeilen(40)[:2])                    # nur Block 0 und 0x14, 0x40 fehlt noch
        v = w.lade_tag(self.d, TAG)
        self.assertEqual(len(v.hybrid), 5)                          # die angefangene Runde gilt mit den übrigen Werten der vorigen
        self.assertTrue(all(m.erreichbar and m.soc == 50 for _, m in v.hybrid))
        with open(self.pfad, "a") as f:
            f.writelines(_probe_zeilen(40)[2:])                    # Rest der Runde kommt: jetzt zählt sie
        self.assertEqual(len(w.lade_tag(self.d, TAG).hybrid), 5)

    def test_zaehler_kommt_spaeter_und_wird_nachgetragen(self):
        self._schreibe(range(0, 60, 10))
        leser = w.TagesLeser(self.d, TAG)
        leser.aktualisieren()
        ct = leser.v.hybrid[2][1].netz_w
        _zaehler_datei(self.d, 12, range(0, 60, 3), 800)
        leser.aktualisieren()
        self.assertNotEqual(ct, 800.0)
        self.assertAlmostEqual(leser.v.hybrid[2][1].netz_w, 800.0)
        self.assertAlmostEqual(leser.v.hybrid[2][1].netz_ct_w, ct)

    def test_ersetzte_datei_beginnt_von_vorn(self):
        self._schreibe(range(0, 100, 10))
        leser = w.TagesLeser(self.d, TAG)
        leser.aktualisieren()
        self._schreibe(range(0, 30, 10), modus="w")
        n = len(leser.aktualisieren().hybrid)
        self.assertEqual(n, 2)


if __name__ == "__main__":
    unittest.main()
