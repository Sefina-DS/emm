"""USB-RS485-Adapter: Liste, Zuordnung zu Abfrager-Diensten, Erkennung aus der Aufzeichnung, vorsichtige Suche an freien Adaptern, Übernahme in die Anlage."""
import datetime
import shutil
import json
import os
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import adapter, anlage, netzzaehler                    # noqa: E402
from emm.transport import rs485


def _regs(text, n=7):
    b = text.encode("ascii").ljust(2 * n, b"\0")
    return [(b[i] << 8) | b[i + 1] for i in range(0, 2 * n, 2)]


def _kennung(serien, hersteller, modul):
    return _regs(serien) + _regs(hersteller) + _regs(modul)


def _z(fc, addr, regs):
    return {"t": "2026-12-06T11:00:00", "fc": fc, "addr": addr, "n": len(regs), "regs": regs}


def _schreibe(daten, art, zeilen):
    os.makedirs(os.path.join(daten, "poll"), exist_ok=True)
    with open(os.path.join(daten, "poll", "%s_%s.jsonl" % (art, datetime.date.today().isoformat())), "w", encoding="utf-8") as f:
        for z in zeilen:
            f.write(json.dumps(z) + "\n")


class Umgebung:
    """Zwei Adapter (einer von einem Dienst bedient, einer frei) in einem Temp-Ordner."""

    def __init__(self):
        self.t = tempfile.TemporaryDirectory()
        self.daten = os.path.join(self.t.name, "daten")
        self.by_id = os.path.join(self.t.name, "by-id")
        self.env = os.path.join(self.t.name, "env")
        for o in (self.daten, self.by_id, self.env):
            os.makedirs(o)
        self.port_a = os.path.join(self.t.name, "ttyA")
        self.port_b = os.path.join(self.t.name, "ttyB")
        for p in (self.port_a, self.port_b):
            open(p, "w").close()
        # by-id-Namen als Dateien: realpath zeigt dann auf sich selbst, deshalb die Ports direkt dort benennen
        self.a = os.path.join(self.by_id, "usb-FTDI_FT232R_USB_UART_BH000DEMO-if00-port0")
        self.b = os.path.join(self.by_id, "usb-FTDI_FT232R_USB_UART_BH999FREI-if00-port0")
        open(self.a, "w").close()
        open(self.b, "w").close()
        with open(os.path.join(self.env, "hybrid.env"), "w") as f:
            f.write("PORT=%s\nBAUD=19200\nSATZ=hybrid\n" % self.a)
        self.env_glob = os.path.join(self.env, "*.env")

    def schliessen(self):
        self.t.cleanup()


class AdapterListe(unittest.TestCase):
    def setUp(self):
        self.u = Umgebung()
        self.addCleanup(self.u.schliessen)

    def test_namen_und_belegung(self):
        liste = adapter.adapter_liste(self.u.by_id)
        self.assertEqual([a["id"] for a in liste], ["BH000DEMO", "BH999FREI"])
        self.assertEqual(liste[0]["name"], "USB RS485 Adapter – BH000DEMO")
        b = adapter.poller_belegung(self.u.env_glob)
        self.assertIn(os.path.realpath(self.u.a), b)
        self.assertNotIn(os.path.realpath(self.u.b), b)
        self.assertEqual(b[os.path.realpath(self.u.a)]["satz"], "hybrid")

    def test_belegung_durch_den_kommunikator(self):
        komm = os.path.join(self.u.t.name, "kommunikator")
        os.makedirs(komm)
        with open(os.path.join(komm, "solax-rs485-09.toml"), "w") as f:
            f.write('port = "%s"\nbaud = 9600\n[[geraet]]\nname = "mic"\nprofil = "x"\n' % self.u.b.replace("\\", "/"))
        b = adapter.poller_belegung(self.u.env_glob, os.path.join(komm, "*.toml"))
        self.assertEqual(b[os.path.realpath(self.u.b)], {"dienst": "emm-kommunikator@solax-rs485-09", "satz": "mic", "baud": 9600})
        self.assertIn(os.path.realpath(self.u.a), b)                               # der Abfrager bleibt daneben erhalten

    def test_kein_ordner_ergibt_leere_liste(self):
        self.assertEqual(adapter.adapter_liste(os.path.join(self.u.t.name, "gibtsnicht")), [])

    def test_erkennung_aus_aufzeichnung_ohne_zu_senden(self):
        _schreibe(self.u.daten, "hybrid", [_z(3, 0, _kennung("H34ASERIE0000000", "Solax", "X3-Hybrid G4")), _z(3, 0xBA, [8000]),
                                           _z(4, 0x14, [4798, 11, 575, 1, 15, 1, 0, 2, 31])])
        st = adapter.status(self.u.daten, self.u.by_id, self.u.env_glob)
        h = st[0]
        self.assertEqual(h["belegt_von"], "emm-poller@hybrid")
        self.assertEqual(h["gerat"]["nennleistung_w"], 8000)
        self.assertTrue(h["gerat"]["akku_erkannt"])
        self.assertEqual(h["gerat"]["soc"], 31)
        self.assertEqual(h["gerat"]["kurz"], "Hybrid · X3-Hybrid G4 · 8 kW · 19200 Bd · Adr. 1")
        self.assertNotIn("SERIE", json.dumps(st))                       # die Seriennummer erscheint nicht in der Anzeige
        self.assertIsNone(st[1]["belegt_von"])
        self.assertIsNone(st[1]["gerat"])

    def test_belegt_aber_ohne_aufzeichnung(self):
        st = adapter.status(self.u.daten, self.u.by_id, self.u.env_glob)
        self.assertIsNone(st[0]["gerat"])
        self.assertIn("Aufzeichnung", st[0]["hinweis"])


class FakeBus:
    """Antwortet wie ein Gerät; merkt sich jede Anfrage."""
    anfragen = []
    geraet = {}                                             # (fc, start, anzahl) -> Register

    def __init__(self, pfad=None, baud=19200, fd=None):
        self.fd = fd

    def schliessen(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        FakeBus.anfragen.append((adresse, fc, start, anzahl))
        regs = FakeBus.geraet.get((fc, start, anzahl))
        if regs is None:
            raise rs485.BusFehler("keine Antwort")
        return list(regs)


def _oeffnen_still(port, baud):
    r, w = os.pipe()
    os.close(w)
    return r


def _lauscher_still(fd, sekunden):
    return 0


def _lauscher_verkehr(fd, sekunden):
    return 3


class Suche(unittest.TestCase):
    def setUp(self):
        FakeBus.anfragen = []
        FakeBus.geraet = {}

    def test_hybrid_wird_erkannt(self):
        FakeBus.geraet = {(3, 0, 6): _kennung("H34ATEST00000", "Solax", "X3-Hybrid G4")[:6], (3, 0, 21): _kennung("H34ATEST00000", "Solax", "X3-Hybrid G4"), (3, 0xBA, 1): [8000]}
        r = adapter.suche_an_adapter("x", _oeffnen_still, FakeBus, lauschen_s=0.2, pause_s=0, lauscher=_lauscher_still)
        self.assertEqual(r["gerat"]["art"], "hybrid")
        self.assertEqual((r["gerat"]["nennleistung_w"], r["gerat"]["modell"], r["gerat"]["baud"]), (8000, "X3-Hybrid G4", 19200))
        self.assertTrue(FakeBus.anfragen)
        self.assertTrue(all(fc in (3, 4) for _, fc, _, _ in FakeBus.anfragen))     # nur Lesen

    def test_verkehr_auf_der_leitung_bricht_ab(self):
        r = adapter.suche_an_adapter("x", _oeffnen_still, FakeBus, lauschen_s=0.5, pause_s=0, lauscher=_lauscher_verkehr)
        self.assertIn("Verkehr", r["fehler"])
        self.assertEqual(FakeBus.anfragen, [])                                      # es wurde nichts gesendet

    def test_nichts_antwortet_beide_baudraten(self):
        r = adapter.suche_an_adapter("x", _oeffnen_still, FakeBus, lauschen_s=0.2, pause_s=0, lauscher=_lauscher_still)
        self.assertIn("Kein bekanntes Gerät", r["fehler"])
        self.assertTrue(all(a == 1 for a, _, _, _ in FakeBus.anfragen))

    def test_scan_starten_lehnt_belegten_adapter_ab(self):
        u = Umgebung()
        self.addCleanup(u.schliessen)
        ok, text = adapter.scan_starten("BH000DEMO", u.by_id, u.env_glob)
        self.assertFalse(ok)
        self.assertIn("Abfrager", text)
        ok, text = adapter.scan_starten("GIBTSNICHT", u.by_id, u.env_glob)
        self.assertFalse(ok)

    def test_scan_freier_adapter_im_hintergrund(self):
        u = Umgebung()
        self.addCleanup(u.schliessen)
        FakeBus.geraet = {(3, 0, 6): _kennung("10K0TEST0000", "Solax", "X3-HYB-G4 PRO")[:6], (3, 0, 21): _kennung("10K0TEST0000", "Solax", "X3-HYB-G4 PRO"), (3, 0xBA, 1): [15000]}
        ok, _ = adapter.scan_starten("BH999FREI", u.by_id, u.env_glob, oeffnen=_oeffnen_still, bus_klasse=FakeBus, warten=True, lauscher=_lauscher_still, pause_s=0)
        self.assertTrue(ok)
        st = adapter.status(u.daten, u.by_id, u.env_glob)[1]
        self.assertFalse(st["scan"]["laeuft"])
        self.assertEqual(st["gerat"]["art"], "pro")
        self.assertEqual(st["gerat"]["nennleistung_w"], 15000)
        g = adapter.gefundenes_geraet(u.daten, "BH999FREI", u.by_id, u.env_glob)
        self.assertEqual(g["seriennr"], "10K0TEST0000")


class MehrereAdressen(unittest.TestCase):
    class Leitung:
        """Hybrid-Geräte an den Adressen 1 und 5, alle anderen Adressen bleiben stumm."""
        anfragen = []

        def __init__(self, pfad=None, baud=19200, fd=None):
            self.fd, self.baud = fd, baud

        def schliessen(self):
            os.close(self.fd)

        def lesen(self, adresse, fc, start, anzahl, timeout=0.5):
            type(self).anfragen.append((self.baud, adresse, fc, start, anzahl))
            serie = {1: "H34ATEST00001", 5: "H34ATEST00005"}.get(adresse)
            daten = {} if serie is None else {(3, 0, 6): _kennung(serie, "Solax", "X3-Hybrid G4")[:6], (3, 0, 21): _kennung(serie, "Solax", "X3-Hybrid G4"), (3, 0xBA, 1): [8000]}
            if (fc, start, anzahl) not in daten:
                raise OSError("keine Antwort")
            return daten[(fc, start, anzahl)]

    def setUp(self):
        self.Leitung.anfragen = []

    def suche(self, **kw):
        return adapter.suche_an_adapter("x", _oeffnen_still, self.Leitung, lauschen_s=0.1, pause_s=0, lauscher=_lauscher_still, **kw)

    def test_vorgabe_fragt_nur_adresse_1(self):
        r = self.suche()
        self.assertEqual([g["adresse"] for g in r["gerate"]], [1])
        self.assertEqual({a for _, a, _, _, _ in self.Leitung.anfragen}, {1})

    def test_bereich_findet_alle_auch_mit_luecke(self):
        stand = []
        r = self.suche(adressen=range(1, 9), fortschritt=lambda *x: stand.append(x))
        self.assertEqual([(g["adresse"], g["seriennr"]) for g in r["gerate"]], [(1, "H34ATEST00001"), (5, "H34ATEST00005")])
        self.assertEqual({b for b, _, _, _, _ in self.Leitung.anfragen}, {19200})          # an einer Leitung gilt eine Baudrate
        self.assertEqual(sum(1 for _, a, _, _, _ in self.Leitung.anfragen if a == 3), adapter.STILL_GENUG)
        self.assertEqual(stand[-1][1:], (8, 8, 2))

    def test_stumme_leitung_meldet_den_umfang(self):
        r = self.suche(adressen=range(2, 4))
        self.assertIn("2 Adressen", r["fehler"])


class Adapterwahl(unittest.TestCase):
    def test_speichern_ueberlebt_die_andere_auswahl(self):
        global geraetesuche
        from emm.kern import geraetesuche
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(geraetesuche.lade_adapterwahl(d), {})
        geraetesuche.speichere_adapterwahl(d, {"BH1": {"alle": True}})
        geraetesuche.speichere_auswahl(d, {"shelly": False})
        geraetesuche.speichere_adapterwahl(d, {"BH1": {"an": False}})
        self.assertEqual(geraetesuche.lade_adapterwahl(d), {"BH1": {"an": False, "alle": True}})
        self.assertFalse(geraetesuche.lade_auswahl(d)["shelly"])
        with self.assertRaises(geraetesuche.SuchFehler):
            geraetesuche.speichere_adapterwahl(d, {"BH1": {"alle": "ja"}})


class AnlageVerknuepfung(unittest.TestCase):
    def setUp(self):
        self.u = Umgebung()
        self.addCleanup(self.u.schliessen)
        _schreibe(self.u.daten, "hybrid", [_z(3, 0, _kennung("H34ASERIE0000", "Solax", "X3-Hybrid G4")), _z(3, 0xBA, [8000])])

    def test_hinzufuegen_ohne_dongle(self):
        anlage.adapter_uebernehmen(self.u.daten, "BH000DEMO", None, self.u.by_id, self.u.env_glob)
        w = anlage.lade(self.u.daten)["wechselrichter"][0]
        self.assertEqual((w["name"], w["art"], w["adapter"], w["ip"], w["nennleistung_w"]), ("X3-Hybrid G4 8 kW", "hybrid", "BH000DEMO", None, 8000))
        self.assertEqual(w["schnittstelle"]["baud"], 19200)
        self.assertEqual(len(w["eingaenge"]), 2)
        with self.assertRaises(anlage.AnlageFehler):
            anlage.adapter_uebernehmen(self.u.daten, "BH000DEMO", "Noch einer", self.u.by_id, self.u.env_glob)       # doppelt

    def test_entfernen_und_wieder_hinzufuegen_behaelt_die_eingaenge(self):
        anlage.adapter_uebernehmen(self.u.daten, "BH000DEMO", None, self.u.by_id, self.u.env_glob)
        d = anlage.lade(self.u.daten)
        w = d["wechselrichter"][0]
        w["eingaenge"][0].update({"module": 8, "modul_wp": 460, "neigung_grad": 30.0, "azimut_grad": 188.0, "verschattung_profil": {"punkte": [[180.0, 50.0]], "hoehe_voll": 17.0, "hoehe_null": 35.0}})
        anlage._speichere(self.u.daten, d)
        anlage.entfernen(self.u.daten, w["schluessel"])
        self.assertEqual(anlage.lade(self.u.daten)["wechselrichter"], [])
        self.assertTrue(anlage.adapter_uebernehmen(self.u.daten, "BH000DEMO", None, self.u.by_id, self.u.env_glob))      # True: Eingänge wiederhergestellt
        e = anlage.lade(self.u.daten)["wechselrichter"][0]["eingaenge"][0]
        self.assertEqual((e["module"], e["azimut_grad"]), (8, 188.0))
        self.assertIn("verschattung_profil", e)

    def test_ohne_erkanntes_geraet_kein_hinzufuegen(self):
        with self.assertRaises(anlage.AnlageFehler):
            anlage.adapter_uebernehmen(self.u.daten, "BH999FREI", None, self.u.by_id, self.u.env_glob)

    def test_bestehendes_geraet_wird_nach_seriennummer_verknuepft(self):
        d = anlage.lade(self.u.daten)
        d["wechselrichter"].append({"schluessel": "H34ASERIE0000", "seriennr": "H34ASERIE0000", "name": "Hybrid 8 kW", "modell": "X3-Hybrid G4", "art": "hybrid",
                                    "eingaenge": []})
        anlage._speichere(self.u.daten, d)
        self.assertEqual(anlage.adapter_verknuepfen(self.u.daten, self.u.by_id, self.u.env_glob), {"Hybrid 8 kW": "BH000DEMO"})
        self.assertEqual(anlage.lade(self.u.daten)["wechselrichter"][0]["adapter"], "BH000DEMO")
        self.assertEqual(anlage.adapter_verknuepfen(self.u.daten, self.u.by_id, self.u.env_glob), {})               # zweiter Lauf ändert nichts
        d = anlage.lade(self.u.daten)                                                  # über den WLAN-Dongle eingerichtet: der Weg wechselt nie von selbst
        d["wechselrichter"][0].pop("adapter")
        d["wechselrichter"][0].update({"ip": "192.0.2.212", "transport": {"art": "modbus-tcp", "aktiv": True, "host": "192.0.2.212", "port": 502}})
        anlage._speichere(self.u.daten, d)
        self.assertEqual(anlage.adapter_verknuepfen(self.u.daten, self.u.by_id, self.u.env_glob), {})


class Netzzaehler(unittest.TestCase):
    def test_kandidaten_auswahl_und_nullwerte(self):
        import time
        u = Umgebung()
        self.addCleanup(u.schliessen)
        jetzt = time.time()
        d = datetime.datetime.fromtimestamp(jetzt).strftime("%Y-%m-%dT%H:%M:%S")
        def zeile(addr, regs, dt=0):
            return {"t": d, "ts": jetzt - dt, "fc": 4, "addr": addr, "n": len(regs), "regs": regs}
        # Hybrid-CT: -190, -150, -100 W (Bezug), PRO-CT: nur Nullwerte
        def i32(w):
            w &= 0xFFFFFFFF
            return [w & 0xFFFF, w >> 16]
        _schreibe(u.daten, "hybrid", [zeile(0x82, i32(-190) + i32(-150) + i32(-100))])
        _schreibe(u.daten, "pro", [zeile(0x82, [0] * 6)])
        anl = {"wechselrichter": [{"schluessel": "H1", "name": "Hybrid", "art": "hybrid"}, {"schluessel": "P1", "name": "PRO", "art": "pro"}, {"schluessel": "M1", "name": "MIC", "art": "mic"}]}
        k = {x["id"]: x for x in netzzaehler.kandidaten(u.daten, anl, [])}
        self.assertEqual(set(k), {"wr:H1", "wr:P1"})                      # MIC hat keine CT-Messung
        self.assertEqual(k["wr:H1"]["messung"]["w"], -440)
        self.assertTrue(k["wr:H1"]["messung"]["liefert_werte"])
        self.assertFalse(k["wr:P1"]["messung"]["liefert_werte"])
        self.assertTrue(k["wr:H1"]["nutzbar"])
        self.assertTrue(k["wr:P1"]["nutzbar"])
        anlage.netzzaehler_waehlen(u.daten, "wr:H1", list(k))
        self.assertEqual(netzzaehler.gewaehlt(anlage.lade(u.daten)), "wr:H1")
        with self.assertRaises(anlage.AnlageFehler):
            anlage.netzzaehler_waehlen(u.daten, "adapter:GIBTSNICHT", list(k))
        anlage.netzzaehler_waehlen(u.daten, None, list(k))
        self.assertIsNone(netzzaehler.gewaehlt(anlage.lade(u.daten)))


class NetzquelleTest(unittest.TestCase):
    def test_netzquelle_aus_der_anlage(self):
        from emm.kern import wiedergabe
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(wiedergabe.netzquelle(d), "extern")                        # keine Datei
            anlage._speichere(d, dict(anlage.lade(d), netzzaehler={"quelle": "adapter:BH000NETZ"}))
            self.assertEqual(wiedergabe.netzquelle(d), "extern")
            anlage._speichere(d, dict(anlage.lade(d), netzzaehler={"quelle": "wr:H34A"}))
            self.assertEqual(wiedergabe.netzquelle(d), "extern")                         # Gerät nicht in der Anlage: Rückfall
            anlage._speichere(d, dict(anlage.lade(d), netzzaehler={"quelle": "wr:H34A"}, wechselrichter=[{"schluessel": "H34A", "art": "hybrid", "name": "H"}]))
            self.assertEqual(wiedergabe.netzquelle(d), "ct")
            anlage._speichere(d, dict(anlage.lade(d), netzzaehler={"quelle": "wr:10K0"}, wechselrichter=[{"schluessel": "10K0", "art": "pro", "name": "P"}]))
            self.assertEqual(wiedergabe.netzquelle(d), "ct_pro")

    def test_pro_ct_wird_eingesetzt(self):
        from emm.kern import wiedergabe
        from emm.hersteller.solax import rs485quellen as rq
        if rq._pro_profil() is None:
            self.skipTest("Profil nicht gefunden")
        def i32(w):
            w &= 0xFFFFFFFF
            return [w & 0xFFFF, w >> 16]
        zeilen = [json.dumps({"t": "2026-12-06T12:00:00", "ts": 1000.0, "fc": 4, "addr": 0x82, "n": 6, "regs": i32(-100) + i32(-50) + i32(-30)}),
                  json.dumps({"t": "2026-12-06T12:00:10", "ts": 1010.0, "fc": 4, "addr": 0x82, "n": 6, "regs": i32(20) + i32(0) + i32(0)}),
                  json.dumps({"t": "x", "ts": 1020.0, "fc": 4, "addr": 0x82, "n": 4, "regs": [1, 2, 3, 4]})]
        liste = wiedergabe._pro_ct_aus_poller(zeilen)
        self.assertEqual([(round(t), w) for t, w in liste], [(1000, -180.0), (1010, 20.0)])
        class M:
            netz_w = 7.0
        v = wiedergabe.Verlaeufe()
        v.hybrid = [(1001.0, M()), (1011.0, M()), (2000.0, M())]
        wiedergabe._zaehler_einsetzen(v, liste=liste)
        self.assertEqual([m.netz_w for _, m in v.hybrid], [-180.0, 20.0, 7.0])           # Lücke über 10 s: Hybrid-Wert bleibt


if __name__ == "__main__":
    unittest.main()
