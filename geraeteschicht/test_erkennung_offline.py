"""Offline-Test der Geräteerkennung gegen die Aufzeichnungen (sicherung_pi/). Es wird nichts gesendet und nichts an der Anlage verändert.

Geprüft wird (1) ob jedes Gerät mit seinen echten aufgezeichneten Antworten genau sein Profil trifft (nie ein anderes), (2) ob die Fingerabdrücke
fremde Daten abweisen (alle aufgezeichneten Blöcke aller Geräte, auf Sondenlänge gekürzt), (3) ob die Regeln fehlerhafte Beschreibungen ablehnen und
(4) wie sich die passiv mitgehörten Abfragen (DataHub-Mitschnitt) den Profilen zuordnen lassen.
"""
import glob
import gzip
import json
import os
import struct
import sys
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, "..", "regler"))
from emm.kern import erkennung as er                            # noqa: E402

PROFILE = os.path.join(HIER, "profile")
SICH = os.environ.get("SICHERUNG_PI", os.path.join(HIER, "..", "..", "sicherung_pi"))
TAG = "2026-12-05"
NAMEN = {"zaehler": "chint-dtsu666", "pro": "solax-x3-hyb-g4-pro", "hybrid": "solax-x3-hybrid-g4", "mic": "solax-x3-mic-g2"}


def _jsonl(pfad):
    op = gzip.open if pfad.endswith(".gz") else open
    with op(pfad, "rt", encoding="utf-8", errors="replace") as f:
        for z in f:
            try:
                yield json.loads(z)
            except ValueError:
                continue


def _blockweise(dev, tag=TAG, max_zeilen=None):
    """{(fc, start, n): [Registerlisten]} (gekürzt auf die erste Hälfte der Tageswerte reicht nicht: alle verschiedenen Werte je Block, höchstens 400)."""
    pfad = os.path.join(SICH, "poll", "%s_%s.jsonl.gz" % (dev, tag))
    erg = {}
    for z in _jsonl(pfad):
        if "regs" not in z or not isinstance(z["regs"], list):
            continue
        k = (z["fc"], z["addr"], z["n"])
        lst = erg.setdefault(k, {})
        if len(lst) < 400:
            lst[tuple(z["regs"])] = 1
    return {k: [list(r) for r in v] for k, v in erg.items()}


def _text_regs(text):
    """Registerliste aus einem Text (für nachgebildete Seriennummern: hohes Byte zuerst)."""
    b = text.encode("ascii").ljust(12, b"\0")[:12]
    return [(b[i] << 8) | b[i + 1] for i in range(0, 12, 2)]


class Regeln(unittest.TestCase):
    def test_profile_laden_und_pruefen(self):
        profile = er.lade_profile(PROFILE)
        self.assertEqual(sorted(profile), sorted(NAMEN.values()))
        self.assertEqual(er.sonden_aller_profile(profile), [(3, 0x0000, 6), (3, 0x0300, 6), (4, 0x2000, 6)])   # drei Fragen genügen für vier Geräte

    def test_nur_lesende_sonden_und_saubere_regeln(self):
        gut = {"profil": {"name": "x"}, "erkennung": {"vertrauen": "plausibel", "sonde": [
            {"fc": 3, "start": 0, "anzahl": 6, "kodierung": "uint16", "regel": [{"art": "gleich", "index": 0, "wert": 1}]}]}}
        er.pruefe(gut)
        import copy
        schlecht = []
        for pfad, wert in (("fc", 16), ("fc", 6), ("fc", 5), ("start", 70000), ("anzahl", 0), ("anzahl", 125), ("kodierung", "int32"), ("regel", [])):
            p = copy.deepcopy(gut)
            p["erkennung"]["sonde"][0][pfad] = wert
            schlecht.append(p)
        p = copy.deepcopy(gut); p["erkennung"]["vertrauen"] = "ja"; schlecht.append(p)
        p = copy.deepcopy(gut); p["erkennung"]["sonde"][0]["regel"][0]["art"] = "ausfuehren"; schlecht.append(p)
        p = copy.deepcopy(gut); p["erkennung"]["sonde"][0]["regel"][0]["index"] = 6; schlecht.append(p)
        p = copy.deepcopy(gut); p["erkennung"]["sonde"] = []; schlecht.append(p)
        for p in schlecht:
            with self.assertRaises(ValueError, msg=str(p)):
                er.pruefe(p)

    def test_sonde_weist_falsche_form_ab(self):
        s = {"fc": 3, "start": 0, "anzahl": 6, "kodierung": "uint16", "regel": [{"art": "text_beginnt_mit", "werte": ["10K"]}]}
        self.assertTrue(er.sonde_passt(s, _text_regs("10K000000004")))
        for regs in (None, [], _text_regs("10K000000004") + [0], _text_regs("10K000000004")[:5], ["x"] * 6, [70000] * 6, _text_regs("H34A12345678"), [0] * 6):
            self.assertFalse(er.sonde_passt(s, regs), str(regs))


@unittest.skipUnless(os.path.isdir(os.path.join(SICH, "poll")), "Aufzeichnungen nicht vorhanden")
class GegenAufzeichnungen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = er.lade_profile(PROFILE)
        cls.daten = {d: _blockweise(d) for d in NAMEN}

    def test_zaehler_wird_erkannt_an_allen_aufgezeichneten_werten(self):
        """Jeder verschiedene aufgezeichnete Stand der Zähler-Messwerte (erste 6 Register) trifft genau das Zähler-Profil."""
        n = 0
        for regs in self.daten["zaehler"][(4, 0x2000, 70)]:
            status, treffer = er.erkenne(self.profile, lambda fc, st, an: regs[:6] if (fc, st, an) == (4, 0x2000, 6) else None)
            self.assertEqual((status, treffer), ("erkannt", ["chint-dtsu666"]), regs[:6])
            n += 1
        self.assertGreater(n, 100)

    def test_pro_wird_erkannt_an_der_echten_leseprobe(self):
        proben = sorted(glob.glob(os.path.join(SICH, "bericht", "uhrtest_pro_*.json")))
        self.assertTrue(proben, "keine Leseprobe des PRO vorhanden")
        for pfad in proben:
            regs = json.load(open(pfad))["uhr_vorher"]
            status, treffer = er.erkenne(self.profile, lambda fc, st, an: regs if (fc, st, an) == (3, 0, 6) else None)
            self.assertEqual((status, treffer), ("erkannt", ["solax-x3-hyb-g4-pro"]), pfad)

    def test_nachgebaute_seriennummern_hybrid_und_mic(self):
        """Hybrid und MIC sind am RS485 noch nicht aufgezeichnet: hier nur die Form (Anfang der Seriennummer wie in den Unterlagen), keine echte Probe."""
        h = _text_regs("H34A12345678")
        m = _text_regs("MC205T123456")
        self.assertEqual(er.erkenne(self.profile, lambda fc, st, an: h if (fc, st, an) == (3, 0, 6) else None), ("erkannt", ["solax-x3-hybrid-g4"]))
        self.assertEqual(er.erkenne(self.profile, lambda fc, st, an: m if (fc, st, an) == (3, 0x300, 6) else None), ("erkannt", ["solax-x3-mic-g2"]))

    def test_leere_leitung_und_gemischte_antworten(self):
        self.assertEqual(er.erkenne(self.profile, lambda *a: None), ("unbekannt", []))
        # ein Gerät, das auf alles mit denselben Bytes antwortet, darf nie als bestimmtes Gerät gelten
        for regs in ([0] * 6, [65535] * 6, [0x3030] * 6):
            self.assertEqual(er.erkenne(self.profile, lambda fc, st, an: list(regs))[0], "unbekannt", regs)

    def test_fremde_daten_werden_abgewiesen(self):
        """Alle aufgezeichneten Blöcke ALLER Geräte, auf die Sondenlänge gekürzt (und ab jedem Registerversatz), dürfen keine Sonde eines anderen
        Geräts erfüllen. Bei den eigenen Werten des Zählers gilt dasselbe für alle Blöcke außer dem Messwerteblock."""
        sonden = {}
        for name, p in self.profile.items():
            for s in p["erkennung"]["sonde"]:
                sonden[(name, s["start"])] = s
        falsch = []
        pruefungen = 0
        for dev, bloecke in self.daten.items():
            for (fc, start, n), listen in bloecke.items():
                eigener_messblock = (dev == "zaehler" and (fc, start) == (4, 0x2000))
                for regs in listen[:150]:
                    for versatz in range(0, max(1, len(regs) - 5)):
                        stueck = regs[versatz:versatz + 6]
                        if len(stueck) < 6:
                            continue
                        for (name, _), s in sonden.items():
                            pruefungen += 1
                            if er.sonde_passt(dict(s, anzahl=6), stueck):
                                if eigener_messblock and name == "chint-dtsu666" and versatz == 0:
                                    continue
                                falsch.append((dev, (fc, start, n), versatz, name, stueck))
        self.assertGreater(pruefungen, 100000)
        self.assertEqual(falsch[:5], [])


@unittest.skipUnless(os.path.isdir(os.path.join(SICH, "capture")), "Mitschnitt nicht vorhanden")
class PassivAusDemMitschnitt(unittest.TestCase):
    """Stufe 1 ohne Senden: aus den CRC-gültigen Telegrammen die Abfragen ablesen und den Profilen zuordnen."""

    @classmethod
    def setUpClass(cls):
        cls.profile = er.lade_profile(PROFILE)
        cls.bloecke = {}
        for n, name in NAMEN.items():
            import tomllib
            with open(os.path.join(PROFILE, name + ".toml"), "rb") as f:
                p = tomllib.load(f)
            cls.bloecke[name] = {(b["fc"], b["start"], b["anzahl"]) for b in p["block"]}
        cls.erg = {}
        for lab in ("mic", "port3", "zaehler", "port1"):
            dateien = sorted(glob.glob(os.path.join(SICH, "capture", "%s_20261129_1*.jsonl*" % lab)))[:3]
            if not dateien:
                continue
            cls.erg[lab] = cls._lies(dateien)

    @staticmethod
    def _crc(d):
        c = 0xFFFF
        for b in d:
            c ^= b
            for _ in range(8):
                c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
        return c

    @classmethod
    def _lies(cls, dateien):
        reqs, adressen, gesamt, gueltig = {}, {}, 0, 0
        for pfad in dateien:
            for z in _jsonl(pfad):
                if z.get("type") != "frame":
                    continue
                gesamt += 1
                try:
                    h = bytes.fromhex(z["hex"])
                except ValueError:
                    continue
                if len(h) < 4 or cls._crc(h[:-2]) != int.from_bytes(h[-2:], "little"):
                    continue
                gueltig += 1
                adressen[h[0]] = adressen.get(h[0], 0) + 1
                if z["dir"] == "req" and h[1] in (3, 4) and len(h) == 8:
                    k = (h[1],) + struct.unpack(">HH", h[2:6])
                    reqs[k] = reqs.get(k, 0) + 1
        return {"reqs": reqs, "adressen": adressen, "gesamt": gesamt, "gueltig": gueltig}

    def test_telegramme_sind_crc_gueltig_und_adresse_1(self):
        for lab, e in self.erg.items():
            if not e["gesamt"]:
                continue
            self.assertGreater(e["gueltig"] / e["gesamt"], 0.98, lab)
            # Adresse 0 sind Rundsendungen (der DataHub stellt so die Uhr); ein Suchlauf darf sie nicht als Gerät zählen
            # Seltene andere Adressen sind Zufallstreffer der CRC bei Störungen (vereinzelt bei der Zählerleitung beobachtet); ein Suchlauf muss
            # eine Adresse darum erst nach mehreren gültigen Telegrammen annehmen.
            self.assertGreater(e["adressen"].get(1, 0) + e["adressen"].get(0, 0), 0.97 * e["gueltig"], "%s: %s" % (lab, e["adressen"]))
            self.assertGreater(e["adressen"].get(1, 0), 0, lab)

    def test_hybrid_leitung_nur_zur_information(self):
        e = self.erg.get("port1")
        if not e or not e["reqs"]:
            self.skipTest("kein Mitschnitt der Hybrid-Leitung")
        reqs = set(e["reqs"])
        w = sorted(((len(reqs & b) / len(reqs), n) for n, b in self.bloecke.items()), reverse=True)
        print("  passiv port1   %s" % ", ".join("%s %.2f" % (n.split("-")[-1], x) for x, n in w))

    def test_zuordnung_der_abfragen_zu_profilen(self):
        """Welches Profil deckt die mitgehörten Abfragen einer Leitung am besten ab? Die Leitung `zaehler` gehört dem Zähler, `mic` dem MIC, `port3` dem PRO."""
        soll = {"zaehler": "chint-dtsu666", "mic": "solax-x3-mic-g2", "port3": "solax-x3-hyb-g4-pro"}
        for lab, name in soll.items():
            reqs = set(self.erg[lab]["reqs"])
            self.assertTrue(reqs, lab)
            wertung = sorted(((len(reqs & b) / len(reqs), n) for n, b in self.bloecke.items()), reverse=True)
            print("  passiv %-7s %s" % (lab, ", ".join("%s %.2f" % (n.split("-")[-1], w) for w, n in wertung)))
            self.assertEqual(wertung[0][1], name, "%s: %s" % (lab, wertung))
            self.assertGreater(wertung[0][0], wertung[1][0], "%s: knapp, nicht eindeutig: %s" % (lab, wertung))


if __name__ == "__main__":
    unittest.main(verbosity=2)
