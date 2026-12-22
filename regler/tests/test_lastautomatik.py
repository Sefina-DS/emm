"""Tests der Lastautomatik im Schattenbetrieb (reine Rechnung, es wird nichts geschaltet) und der Sonnenstandsberechnung."""
import datetime
import inspect
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import lastautomatik as la, sonne                      # noqa: E402

T0 = 1_800_000_000.0                                                    # beliebiger Zeitpunkt
CFG = la.Konfig(haltezeit_ein_s=60, haltezeit_aus_s=30, min_an_s=120, min_aus_s=120, reserve_w=200, marge_w=100, bestaendig_s=0.0)       # Beständigkeitsfenster aus (eigene Tests unten)
CFG_BEST = la.Konfig(**dict(CFG.__dict__, bestaendig_s=600.0))
LASTEN = [{"schluessel": "l1", "name": "Flur L1", "nennleistung_w": 1300.0, "prioritaet": 0},
          {"schluessel": "l2", "name": "Flur L2", "nennleistung_w": 1300.0, "prioritaet": 1},
          {"schluessel": "l3", "name": "Flur L3", "nennleistung_w": 1300.0, "prioritaet": 2}]


def eingabe(t, soc=100.0, netz=0.0, akku=0.0, untergang_in_h=5.0, hoehe=30.0, alter=5.0, p_real=0.0, ok=True, prog=None, pv_w=None, haus_w=None):
    return {"t": t, "ok": ok, "alter_s": alter, "soc": soc, "netz_w": netz, "akku_w": akku, "p_lasten_real_w": p_real,
            "untergang": None if untergang_in_h is None else t + untergang_in_h * 3600, "hoehe": hoehe, "prog": prog, "pv_w": pv_w, "haus_w": haus_w}


def prognose_konstant(w, stunden=8, alter=600.0, faktor=1.0, t0=None):
    """Prognose mit konstanter Gesamtleistung `w` für die nächsten `stunden` Stunden ab T0 (Wert der Stunde gilt für die Stunde davor)."""
    t0 = T0 if t0 is None else t0
    p = {"zeiten": [t0 + 3600.0 * (h + 1) for h in range(stunden)], "gesamt_w": [w] * stunden}
    return {"p": p, "alter_s": alter, "faktor_hist": faktor}


def lauf(folge, lasten=LASTEN, cfg=CFG, z=None):
    """Spielt eine Folge von Eingaben (t, Argumente) durch und gibt (Entscheidungen, Zustand) zurück."""
    z = z or la.neuer_zustand()
    out = []
    for t, kw in folge:
        ent, z = la.entscheide(eingabe(T0 + t, **kw), lasten, z, cfg)
        out.append(ent)
    return out, z


def ereignisse(out):
    return [(x["art"], x["last"]) for e in out for x in e["ereignisse"]]


class TestSonne(unittest.TestCase):
    def test_sonnenzeiten(self):
        def hm(dt): return dt.hour * 60 + dt.minute
        for tag, erw_auf, erw_unter in ((datetime.date(2026, 6, 21), 4 * 60 + 43, 21 * 60 + 33), (datetime.date(2026, 12, 21), 8 * 60 + 14, 15 * 60 + 53),
                                        (datetime.date(2026, 3, 20), 6 * 60 + 8, 18 * 60 + 19)):
            auf, unter = sonne.auf_untergang(tag, 52.52, 13.40)
            self.assertAlmostEqual(hm(auf), erw_auf, delta=4)
            self.assertAlmostEqual(hm(unter), erw_unter, delta=4)

    def test_hoehe(self):
        self.assertAlmostEqual(sonne.hoehe_grad(datetime.datetime(2026, 12, 21, 12, 0, tzinfo=sonne.ORTSZEIT), 52.52, 13.40), 14.0, delta=1.5)
        self.assertAlmostEqual(sonne.hoehe_grad(datetime.datetime(2026, 6, 21, 13, 40, tzinfo=sonne.ORTSZEIT), 52.52, 13.40), 61.0, delta=2.0)
        self.assertLess(sonne.hoehe_grad(datetime.datetime(2026, 12, 21, 23, 0, tzinfo=sonne.ORTSZEIT), 52.52, 13.40), -20)

    def test_sommerzeit_regel(self):
        z = sonne._Mitteleuropa()
        self.assertEqual(datetime.datetime(2026, 7, 1, 12, tzinfo=datetime.timezone.utc).astimezone(z).hour, 14)
        self.assertEqual(datetime.datetime(2026, 12, 1, 12, tzinfo=datetime.timezone.utc).astimezone(z).hour, 13)


class TestEntscheidung(unittest.TestCase):
    def test_akku_hat_vorrang(self):
        # Akku halbvoll, nur 2 Stunden bis Sonnenuntergang: Er braucht fast alles, es bleibt nichts für Lasten
        out, _ = lauf([(i * 15, dict(soc=50.0, netz=3000, akku=3000, untergang_in_h=2.0)) for i in range(20)])
        self.assertEqual(ereignisse(out), [])
        self.assertEqual(out[-1]["zustand"], "akku_vorrang")
        self.assertIn("Der Akku hat Vorrang", out[-1]["erklaerung"])
        self.assertGreater(out[-1]["bedarf_w"], 5000)

    def test_voller_akku_laesst_lasten_zu(self):
        # 3,5 kW Einspeisung, Akku voll: nach der Haltezeit geht die erste Stufe an, dann nach weiterer Haltezeit die zweite
        folge = [(i * 15, dict(soc=100.0, netz=3500 - (1300 if i >= 6 else 0) * 0)) for i in range(40)]
        out, z = lauf(folge)
        ev = ereignisse(out)
        self.assertEqual(ev[0], ("EIN", "Flur L1"))
        self.assertIn(("EIN", "Flur L2"), ev)
        erste = [e["t"] for e in out if e["ereignisse"]][0] - T0
        self.assertGreaterEqual(erste, 60)                      # nicht vor der Haltezeit
        zweite = [e["t"] for e in out if any(x["last"] == "Flur L2" for x in e["ereignisse"])][0] - T0
        self.assertGreaterEqual(zweite - erste, 60)             # Stufe für Stufe, nicht gleichzeitig

    def test_zu_wenig_ueberschuss(self):
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=900)) for i in range(30)])
        self.assertEqual(ereignisse(out), [])
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=1550)) for i in range(30)])        # 1300 + Marge 100 + Reserve 200 = 1600 nötig
        self.assertEqual(ereignisse(out), [])

    def test_netzbezug_schaltet_sofort_ab(self):
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0 - 500, "l2": T0 - 500}
        # Zähler zeigt real +800 W Einspeisung, mit 2600 W virtueller Last wären es -1800 W Bezug: niedrigste Priorität zuerst, bis der Bezug weg ist
        out, z = lauf([(0, dict(soc=100.0, netz=800))], z=z)
        self.assertEqual(ereignisse(out), [("AUS", "Flur L2"), ("AUS", "Flur L1")])
        self.assertEqual(out[0]["zustand"], "import")
        self.assertEqual(z["virt_an"], {})

    def test_einzelner_netzbezug_spitzenwert_loest_nichts_aus(self):
        # Einzelner Ausreißer (Bezug 1 s lang) inmitten stabiler Einspeisung: geglätteter Wert bleibt positiv, nichts wird abgeschaltet
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0 - 500}
        folge = [(0, dict(soc=100.0, netz=1600)), (15, dict(soc=100.0, netz=1600)), (30, dict(soc=100.0, netz=-900)), (45, dict(soc=100.0, netz=1600))]
        out, z = lauf(folge, z=z)
        self.assertEqual([x for x in ereignisse(out) if x[0] == "AUS"], [])
        # Dauerhafter Bezug dagegen schaltet ab
        out, z = lauf([(i * 15, dict(soc=100.0, netz=-900)) for i in range(6)], z={**la.neuer_zustand(), "virt_an": {"l1": T0 - 500}})
        self.assertIn(("AUS", "Flur L1"), ereignisse(out))

    def test_akkubedarf_ist_begrenzt(self):
        out, _ = lauf([(0, dict(soc=40.0, netz=0, akku=0, untergang_in_h=0.3))])
        self.assertLessEqual(out[0]["bedarf_w"], la.Konfig().max_lade_w)

    def test_fremdschaltung_zaehlt_nicht_zum_ueberschuss(self):
        # Ofen L1 läuft von außen (Hausbewohner, Shelly-App) mit 1300 W: Der Überschuss darf diese Leistung nicht als verteilbar ansehen
        lasten = [dict(LASTEN[0], an_real=True, hand=False, leistung_w=1300.0)] + LASTEN[1:]
        out, _ = lauf([(0, dict(soc=100.0, netz=500, p_real=1300.0))], lasten=lasten)
        self.assertEqual(out[0]["p_fremd_w"], 1300)
        self.assertEqual(out[0]["ueberschuss_w"], 500 - int(CFG.reserve_w))
        self.assertTrue(any("von außen" in h.lower() for h in out[0]["hinweise"]))
        # Handschaltung über unsere Oberfläche bleibt dagegen verfügbar (alte Rechnung)
        lasten2 = [dict(LASTEN[0], an_real=True, hand=True, leistung_w=1300.0)] + LASTEN[1:]
        out, _ = lauf([(0, dict(soc=100.0, netz=500, p_real=1300.0))], lasten=lasten2)
        self.assertEqual(out[0]["p_fremd_w"], 0)
        self.assertEqual(out[0]["ueberschuss_w"], 1800 - int(CFG.reserve_w))

    def test_spitze_schaltet_ohne_wartezeit_zu(self):
        # Schwelle: 0,8 x 20250 = 16200 W. Jede Stufe senkt die (virtuelle) Einspeisung um 1300 W, zugeschaltet wird nur, solange sie darüber liegt.
        out, _ = lauf([(0, dict(soc=100.0, netz=17000))])
        self.assertEqual(ereignisse(out), [("EIN", "Flur L1")])                   # sofort, ohne Haltezeit
        self.assertEqual(out[0]["zustand"], "spitze")
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=18000)) for i in range(4)])
        self.assertEqual(len(ereignisse(out)), 2)                                 # 18000 -> 16700 -> 15400: dann reicht es
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=20000)) for i in range(5)])
        self.assertEqual(len(ereignisse(out)), 3)                                 # alle drei Stufen, eine je Durchlauf
    def test_keine_daten_schaltet_alles_aus(self):
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0 - 500}
        out, z = lauf([(0, dict(alter=300.0))], z=z)
        self.assertEqual(out[0]["zustand"], "keine_daten")
        self.assertEqual(ereignisse(out), [("AUS", "Flur L1")])
        out, z = lauf([(0, dict(ok=False))])
        self.assertEqual(out[0]["zustand"], "keine_daten")

    def test_kein_flattern_bei_schwankendem_ueberschuss(self):
        # Überschuss schwankt um die Schwelle (1700 W ± 300): es darf höchstens einmal eingeschaltet und nie abgeschaltet werden
        folge = [(i * 15, dict(soc=100.0, netz=1700 + (300 if i % 2 else -300))) for i in range(80)]
        out, _ = lauf(folge)
        ev = ereignisse(out)
        self.assertLessEqual(len(ev), 1, ev)
        self.assertTrue(all(a == "EIN" for a, _ in ev))

    def test_last_pendelt_nicht_bei_ladendem_akku(self):
        # Wie am 2.12. um 09:21: Akku lädt mit 3,8 kW, der Zähler zeigt nur +260 W. Eine 1,3-kW-Last nimmt dem Akku Ladeleistung weg, sie verursacht keinen
        # Bezug. Vorher wurde sie 15 s nach dem Einschalten wegen „Netzbezug wäre die Folge“ wieder abgeschaltet (Zähler 260 − 1300 < 0).
        folge = [(i * 15, dict(soc=57.0, netz=260, akku=3800, untergang_in_h=5.0)) for i in range(60)]          # 15 Minuten
        out, z = lauf(folge, cfg=la.Konfig(**dict(CFG.__dict__, ein_puffer_w=0.0)))        # ohne Einschaltpuffer, es geht um die Abschaltregel
        ev = ereignisse(out)
        self.assertEqual(ev[0], ("EIN", "Flur L1"), ev)
        self.assertNotIn("AUS", [a for a, _ in ev], ev)                  # kein Pendeln
        self.assertNotEqual(out[-1]["zustand"], "import")

    def test_nach_abschaltung_gesperrt_kein_pendeln_bei_vollem_akku(self):
        # Wie am 12.12. 13:32 bis 13:53: Akku voll, Überschuss bricht ein (EIN, AUS), erholt sich wieder, bricht wieder ein. Es darf nicht erneut zugeschaltet werden.
        cfg = la.Konfig(**dict(CFG.__dict__, haltezeit_ein_s=60, sperre_nach_aus_s=1800.0))
        folge = [(i * 15, dict(soc=100.0, netz=5500)) for i in range(20)]                       # 5 Minuten reichlich Überschuss
        folge += [(300 + i * 15, dict(soc=100.0, netz=150)) for i in range(20)]                   # bricht ein: Bezug durch die Last, AUS
        folge += [(600 + i * 15, dict(soc=100.0, netz=2200)) for i in range(60)]                  # 15 Minuten wieder 2,2 kW
        out, z = lauf(folge, cfg=cfg)
        ev = ereignisse(out)
        self.assertEqual(ev[0], ("EIN", "Flur L1"), ev)
        self.assertIn(("AUS", "Flur L1"), ev)
        i_aus = [i for i, o in enumerate(out) if any(x["art"] == "AUS" and x["last"] == "Flur L1" for x in o["ereignisse"])][0]
        self.assertFalse([x for o in out[i_aus + 1:] for x in o["ereignisse"] if x["art"] == "EIN" and x["last"] == "Flur L1"], "darf nicht erneut einschalten")
        self.assertTrue(any("gesperrt" in h for o in out[i_aus + 1:] for h in o["hinweise"]))
        # Nach Ablauf der Sperre darf sie wieder kommen
        ende, _ = lauf([(2500 + i * 15, dict(soc=100.0, netz=5500)) for i in range(40)], cfg=cfg, z=z)
        self.assertIn(("EIN", "Flur L1"), ereignisse(ende))

    def test_einschaltpuffer_hysterese(self):
        # Reserve 200 + Last 1300 + Marge 100 = 1600 W reichen zum Weiterlaufen, zum Einschalten kommt der Puffer (300 W) dazu
        knapp = [(i * 15, dict(soc=100.0, netz=1850)) for i in range(40)]
        self.assertEqual(ereignisse(lauf(knapp)[0]), [])
        genug = [(i * 15, dict(soc=100.0, netz=2150)) for i in range(40)]
        self.assertEqual(ereignisse(lauf(genug)[0]), [("EIN", "Flur L1")])

    def test_ausblick_bei_vollem_akku_keine_last_wenn_die_prognose_nichts_hergibt(self):
        # Akku voll, Überschuss jetzt 5,5 kW, aber die Prognose der nächsten Stunde ist schwach (Nachmittag, Sonne sinkt): nicht zuschalten
        cfg = la.Konfig(**dict(CFG.__dict__, ausblick_an=True))
        schwach = prognose_konstant(600.0)
        folge = [(i * 15, dict(soc=100.0, netz=5500, prog=schwach)) for i in range(40)]
        out, _ = lauf(folge, cfg=cfg)
        self.assertEqual(ereignisse(out), [])
        self.assertIsNotNone(out[-1]["ausblick"])
        self.assertTrue(any("Ausblick" in h for h in out[-1]["hinweise"]), out[-1]["hinweise"])
        # Mit kräftiger Prognose wird zugeschaltet
        stark = prognose_konstant(6000.0)
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=5500, prog=stark)) for i in range(40)], cfg=cfg)
        self.assertEqual(ereignisse(out)[0], ("EIN", "Flur L1"))

    def test_ausblick_nur_bei_vollem_akku_und_abschaltbar(self):
        schwach = prognose_konstant(600.0)
        an = la.Konfig(**dict(CFG.__dict__, ausblick_an=True))
        out, _ = lauf([(0, dict(soc=100.0, netz=5500, prog=schwach))])
        self.assertIsNone(out[0]["ausblick"])                 # standardmäßig aus (Prognose zu ungenau)
        out, _ = lauf([(0, dict(soc=60.0, netz=5500, prog=schwach))], cfg=an)
        self.assertIsNone(out[0]["ausblick"])                 # bei nicht vollem Akku gilt die Bilanz bis Sonnenuntergang, nicht der Ausblick
        out, _ = lauf([(0, dict(soc=100.0, netz=5500, prog=None))], cfg=an)
        self.assertIsNone(out[0]["ausblick"])                 # ohne Prognose: wie bisher nur der aktuelle Überschuss

    def test_bestaendigkeit_wolke_dann_erholung_schaltet_nicht_zu(self):
        # Wie am 12.12.: Überschuss 5,5 kW, bricht ein, erholt sich auf 2,2 kW. Nach dem Einbruch muss er 10 Minuten durchgehend reichen.
        folge = [(i * 15, dict(soc=100.0, netz=150)) for i in range(20)]                         # 5 min schwach
        folge += [(300 + i * 15, dict(soc=100.0, netz=2300)) for i in range(32)]                  # 8 min gut (zu kurz für 10 min)
        out, _ = lauf(folge, cfg=CFG_BEST)
        self.assertEqual(ereignisse(out), [])
        self.assertTrue(any("nicht durchgehend" in h for o in out for h in o["hinweise"]))
        folge2 = [(780 + i * 15, dict(soc=100.0, netz=2300)) for i in range(20)]                  # weitere 5 min gut: jetzt 13 min durchgehend
        out2, _ = lauf(folge + folge2, cfg=CFG_BEST)
        self.assertEqual(ereignisse(out2), [("EIN", "Flur L1")])

    def test_bestaendigkeit_lasten_kommen_nacheinander_je_nach_vollem_fenster(self):
        # Reichlich Überschuss (14 kW): Die Lasten dürfen nicht alle in aufeinanderfolgenden Minuten zugeschaltet werden (so war es am 12.12. 13:33 bis 13:35)
        cfg = la.Konfig(**dict(CFG.__dict__, bestaendig_s=300.0))
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=14000)) for i in range(120)], cfg=cfg)           # 30 Minuten
        zeiten = [o["t"] - T0 for o in out if o["ereignisse"]]
        self.assertEqual(ereignisse(out), [("EIN", "Flur L1"), ("EIN", "Flur L2"), ("EIN", "Flur L3")])
        self.assertTrue(all(b - a >= 270 for a, b in zip(zeiten, zeiten[1:])), zeiten)               # mindestens fast ein Fenster Abstand

    def test_bestaendigkeit_nach_neustart_wird_das_fenster_erst_gefuellt(self):
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=5500)) for i in range(30)], cfg=CFG_BEST)   # 7,5 min stabil, Fenster noch nicht voll
        self.assertEqual(ereignisse(out), [])
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=5500)) for i in range(50)], cfg=CFG_BEST)   # 12,5 min
        self.assertEqual(ereignisse(out)[0], ("EIN", "Flur L1"))

    def test_einspeisespitze_ignoriert_die_sperre(self):
        z = la.neuer_zustand()
        z["sperre_bis"] = {"l1": T0 + 9999}
        out, _ = lauf([(0, dict(soc=100.0, netz=18000))], z=z)
        self.assertEqual(ereignisse(out), [("EIN", "Flur L1")])

    def test_bezug_wenn_lasten_mehr_brauchen_als_einspeisung_und_ladung(self):
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0 - 500, "l2": T0 - 500}                  # 2600 W virtuelle Last
        out, _ = lauf([(0, dict(soc=60.0, netz=200, akku=500))], z=z)    # nur 700 W Einspeisung plus Ladung: 1900 W Bezug
        self.assertEqual(ereignisse(out), [("AUS", "Flur L2"), ("AUS", "Flur L1")])
        # Lädt der Akku mit 1500 W, deckt er eine einzelne 1300-W-Last: kein Abschalten wegen Bezug
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0 - 500}
        out, _ = lauf([(0, dict(soc=60.0, netz=0, akku=1500))], z=z)
        self.assertNotIn("import", [e["zustand"] for e in out])

    def test_prioritaet_bestimmt_die_reihenfolge(self):
        # Die Zahl in `prioritaet` entscheidet (0 zuerst), nicht die Listenposition
        lasten = [dict(LASTEN[0], name="Radiator", prioritaet=2), dict(LASTEN[1], name="Ofen", prioritaet=0), dict(LASTEN[2], name="Boiler", prioritaet=1)]
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=6500)) for i in range(60)], lasten=lasten)
        self.assertEqual([n for a, n in ereignisse(out) if a == "EIN"][:3], ["Ofen", "Boiler", "Radiator"])
        # Bei Bezug geht die niedrigste Priorität zuerst aus
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0 - 500, "l2": T0 - 500, "l3": T0 - 500}
        out, _ = lauf([(0, dict(soc=100.0, netz=2000))], lasten=lasten, z=z)                 # 3900 W virtuell, 2000 W Einspeisung
        self.assertEqual([n for a, n in ereignisse(out) if a == "AUS"][0], "Radiator")

    def test_satter_ofen_blockiert_die_naechste_last_nicht(self):
        # Ein Nachtspeicherofen ist eingeschaltet, zieht aber nichts (warm genug, Thermostat hat abgeschaltet): Er reserviert keine Leistung,
        # die nächste Last darf zugeschaltet werden.
        lasten = [dict(LASTEN[0], an_real=True, leistung_w=0.0, hand=True), dict(LASTEN[1]), dict(LASTEN[2])]
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=3000, p_real=0.0)) for i in range(30)], lasten=lasten)
        ev = ereignisse(out)
        self.assertEqual(ev[0], ("EIN", "Flur L2"), ev)
        self.assertNotIn("Flur L1", [n for _, n in ev])

    def test_mindest_an_zeit(self):
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0}                            # gerade eingeschaltet
        # Überschuss fällt weg (kein Bezug, nur zu wenig): vor Ablauf der Mindestzeit (120 s) bleibt die Stufe an, danach geht sie aus
        folge = [(i * 15, dict(soc=100.0, netz=1300)) for i in range(0, 13)]       # netz_virt = 0 -> kein Bezug, aber p_virt (1300) > frei (1100) + Marge (100)
        out, z = lauf(folge, z=z)
        ev = [(e["t"] - T0, x["art"]) for e in out for x in e["ereignisse"]]
        self.assertTrue(ev and ev[0][1] == "AUS")
        self.assertGreaterEqual(ev[0][0], 120)

    def test_mindest_aus_zeit(self):
        z = la.neuer_zustand()
        z["aus_seit"] = {"l1": T0 - 30, "l2": T0 - 30, "l3": T0 - 30}      # alle gerade ausgeschaltet
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=6000)) for i in range(8)], z=z)          # bis 105 s nach dem Ausschalten
        self.assertEqual(ereignisse(out), [])

    def test_reale_lasten_zaehlen_zum_ueberschuss_und_werden_nicht_geschaltet(self):
        # Eine Stufe läuft real (von Hand), 1300 W: Der Zähler zeigt dadurch nur noch 2200 W Einspeisung, der Überschuss vor Lasten ist 3500 W
        lasten = [dict(l) for l in LASTEN]
        lasten[0]["an_real"] = True
        lasten[1]["hand"] = True
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=2200, p_real=1300.0)) for i in range(20)], lasten=lasten)
        self.assertEqual([x for x in ereignisse(out) if x[1] in ("Flur L1", "Flur L2")], [])
        self.assertEqual(ereignisse(out)[0], ("EIN", "Flur L3"))

    def test_last_ohne_nennleistung_wird_uebergangen(self):
        lasten = [{"schluessel": "x", "name": "Unbekannt", "nennleistung_w": None, "prioritaet": 0}] + LASTEN
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=3000)) for i in range(20)], lasten=lasten)
        self.assertEqual(ereignisse(out)[0], ("EIN", "Flur L1"))

    def test_nacht(self):
        out, _ = lauf([(i * 15, dict(soc=80.0, netz=0, hoehe=-20.0, untergang_in_h=-5.0)) for i in range(10)])
        self.assertEqual(ereignisse(out), [])
        self.assertEqual(out[-1]["zustand"], "nacht")

    def test_ohne_standort_bleibt_der_akku_zuerst(self):
        out, _ = lauf([(i * 15, dict(soc=60.0, netz=5000, akku=2000, untergang_in_h=None)) for i in range(30)])
        self.assertEqual(ereignisse(out), [])
        self.assertTrue(any("Standort fehlt" in h for h in out[-1]["hinweise"]))
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=5000, untergang_in_h=None)) for i in range(30)])     # voller Akku: Sonnenuntergang nicht nötig
        self.assertTrue(ereignisse(out))

    def test_ueberspringen(self):
        lasten = [{"schluessel": "gross", "name": "Radiator groß", "nennleistung_w": 3000.0, "prioritaet": 0},
                  {"schluessel": "klein", "name": "Radiator klein", "nennleistung_w": 800.0, "prioritaet": 1}]
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=1500)) for i in range(20)], lasten=lasten)
        self.assertEqual(ereignisse(out)[0], ("EIN", "Radiator klein"))
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=1500)) for i in range(20)], lasten=lasten, cfg=la.Konfig(**dict(CFG.__dict__, ueberspringen=False)))
        self.assertEqual(ereignisse(out), [])

    def test_hoehere_prioritaet_verdraengt_niedrigere(self):
        # Erst reicht es nur für die kleine Last (Platz 2), später für die große (Platz 1) nur, wenn die kleine weicht: Die Liste gilt, die kleine geht aus.
        lasten = [{"schluessel": "gross", "name": "Radiator groß", "nennleistung_w": 3000.0, "prioritaet": 0},
                  {"schluessel": "klein", "name": "Radiator klein", "nennleistung_w": 800.0, "prioritaet": 1}]
        folge = [(i * 15, dict(soc=100.0, netz=1500)) for i in range(20)] + [(300 + i * 15, dict(soc=100.0, netz=3800)) for i in range(30)]
        out, z = lauf(folge, lasten=lasten)
        self.assertEqual(ereignisse(out), [("EIN", "Radiator klein"), ("AUS", "Radiator klein"), ("EIN", "Radiator groß")])
        self.assertEqual(list(z["virt_an"]), ["gross"])
        aus_e = [x for e in out for x in e["ereignisse"] if x["art"] == "AUS"][0]
        self.assertIn("höhere Priorität", aus_e["grund"])
        self.assertNotIn("klein", z.get("sperre_bis", {}))              # kein Sperrzeit-Grund, die kleine darf zurück, sobald wieder Platz ist

    def test_verdraengen_nur_wenn_die_hoehere_dann_wirklich_passt(self):
        lasten = [{"schluessel": "gross", "name": "Radiator groß", "nennleistung_w": 3000.0, "prioritaet": 0},
                  {"schluessel": "klein", "name": "Radiator klein", "nennleistung_w": 800.0, "prioritaet": 1}]
        folge = [(i * 15, dict(soc=100.0, netz=1500)) for i in range(20)] + [(300 + i * 15, dict(soc=100.0, netz=3000)) for i in range(40)]
        out, z = lauf(folge, lasten=lasten)
        self.assertEqual(ereignisse(out), [("EIN", "Radiator klein")])   # 3000 W reichen auch ohne die kleine nicht für 3000 + Marge + Puffer: nichts wird verdrängt
        self.assertEqual(list(z["virt_an"]), ["klein"])

    def test_verdraengen_erst_nach_mindestlaufzeit(self):
        lasten = [{"schluessel": "gross", "name": "Radiator groß", "nennleistung_w": 3000.0, "prioritaet": 0},
                  {"schluessel": "klein", "name": "Radiator klein", "nennleistung_w": 800.0, "prioritaet": 1}]
        z = la.neuer_zustand()
        z["virt_an"] = {"klein": T0 - 10}                               # läuft erst seit 10 s, Mindestlaufzeit 120 s
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=4200)) for i in range(4)], lasten=lasten, z=z)
        self.assertEqual(ereignisse(out), [])
        out, _ = lauf([(i * 15, dict(soc=100.0, netz=4200)) for i in range(4, 14)], lasten=lasten, z=z)
        self.assertEqual(ereignisse(out), [("AUS", "Radiator klein"), ("EIN", "Radiator groß")])

    def test_verdraengt_die_unwichtigste_zuerst_und_nur_so_viele_wie_noetig(self):
        lasten = [{"schluessel": "a", "name": "A", "nennleistung_w": 2000.0, "prioritaet": 0},
                  {"schluessel": "b", "name": "B", "nennleistung_w": 800.0, "prioritaet": 1},
                  {"schluessel": "c", "name": "C", "nennleistung_w": 600.0, "prioritaet": 2},
                  {"schluessel": "d", "name": "D", "nennleistung_w": 500.0, "prioritaet": 3}]
        z = la.neuer_zustand()
        z["virt_an"] = {"b": T0 - 1000, "c": T0 - 1000, "d": T0 - 1000}   # laufen zusammen 1900 W
        # frei = 3600 - 200 = 3400: A braucht 2000 + 400 = 2400, dazu ohne Verdrängung 1900 W = 4300 > 3400. Weichen muss D (500), dann C (600): 800 + 2400 = 3200 passt.
        out, z = lauf([(i * 15, dict(soc=100.0, netz=3800)) for i in range(10)], lasten=lasten, z=z)
        self.assertEqual(ereignisse(out), [("AUS", "D"), ("AUS", "C"), ("EIN", "A")])
        self.assertEqual(sorted(z["virt_an"]), ["a", "b"])

    def test_tagesverlauf_ohne_netzbezug_durch_lasten(self):
        # Ein Tag mit Glockenkurve: Überschuss 0 bis 6 kW, Akku ab 10 Uhr voll. Die virtuellen Lasten dürfen nie Netzbezug verursachen.
        import math
        z = la.neuer_zustand()
        t = T0
        bezug_durch_lasten = 0
        for minute in range(7 * 60, 17 * 60, 1):
            stunde = minute / 60.0
            ueber = max(0.0, 6000 * math.sin(math.pi * (stunde - 7) / 10.0))
            soc = min(100.0, 40 + (stunde - 7) * 20)
            akku = 0.0 if soc >= 100 else min(ueber, 3000)
            netz = ueber - akku                                  # was real eingespeist würde
            ent, z = la.entscheide(eingabe(T0 + minute * 60, soc=soc, netz=netz, akku=akku, untergang_in_h=(17 - stunde)), LASTEN, z, la.Konfig())
            # echter Bezug entsteht nur, wenn die Lasten mehr brauchen als Einspeisung plus Akku-Ladeleistung hergeben (sonst lädt der Hybrid weniger)
            if netz + max(akku, 0.0) - ent["p_virt_w"] < -la.Konfig().import_toleranz_w - 1:
                bezug_durch_lasten += 1
        self.assertEqual(bezug_durch_lasten, 0)


class TestPrognoseImSchatten(unittest.TestCase):
    """Die Prognose entscheidet mit: Reicht der erwartete Restertrag nicht für den Akku, bleiben die Lasten aus."""

    def lauf_prog(self, prog, soc=60.0, netz=4000, akku=3000, minuten=10, haus_w=500, untergang_in_h=6.0, z=None, **kw):
        folge = [(i * 15, dict(soc=soc, netz=netz, akku=akku, prog=prog, haus_w=haus_w, untergang_in_h=untergang_in_h, **kw)) for i in range(minuten * 4)]
        return lauf(folge, z=z)

    def test_schlechte_prognose_haelt_lasten_zurueck(self):
        # Akku 60 %: 8,8 kWh fehlen (9,2 mit Verlust), Restertrag 6 h × 2 kW = 12 kWh, Haus 3 kWh, frei = -0,2 kWh. Aktuell 7 kW Überschuss, trotzdem keine Last.
        out, _ = self.lauf_prog(prognose_konstant(2000))
        self.assertEqual(ereignisse(out), [])
        self.assertLess(out[-1]["prognose"]["frei_kwh"], 0)
        self.assertIn("Nach der Prognose", out[-1]["erklaerung"])

    def test_gute_prognose_laesst_lasten_zu(self):
        out, _ = self.lauf_prog(prognose_konstant(4000))
        self.assertEqual(ereignisse(out)[0], ("EIN", "Flur L1"))
        self.assertGreater(out[-1]["prognose"]["frei_kwh"], 5)
        self.assertIn("lässt noch", [x["grund"] for e in out for x in e["ereignisse"]][0])

    def test_veraltete_oder_fehlende_prognose(self):
        out, _ = self.lauf_prog(prognose_konstant(2000, alter=20 * 3600.0))
        self.assertTrue(ereignisse(out))                                     # es gilt der aktuelle Überschuss
        self.assertTrue(any("Keine brauchbare Prognose" in h for h in out[-1]["hinweise"]))
        self.assertIsNone(out[-1]["prognose"])
        out, _ = self.lauf_prog(None)
        self.assertTrue(ereignisse(out))

    def test_voller_akku_ignoriert_die_bilanz_bis_sonnenuntergang(self):
        # Bei vollem Akku zählt die Bilanz bis Sonnenuntergang nicht (nichts mehr zu laden). Ohne Ausblick entscheidet nur der aktuelle Überschuss;
        # mit Ausblick zählt nur noch die nächste Stunde (eigene Tests unten).
        folge = [(i * 15, dict(soc=100.0, netz=4000, akku=0, prog=prognose_konstant(0), haus_w=500, untergang_in_h=6.0)) for i in range(40)]
        out, _ = lauf(folge, cfg=la.Konfig(**dict(CFG.__dict__, ausblick_an=False)))
        self.assertTrue(ereignisse(out))
        out, _ = lauf(folge, cfg=la.Konfig(**dict(CFG.__dict__, ausblick_an=True)))
        self.assertEqual(ereignisse(out), [])                      # Ausblick: Prognose 0 W, nichts zuschalten

    def test_spitze_ignoriert_die_prognose(self):
        out, _ = self.lauf_prog(prognose_konstant(0), soc=50.0, netz=17000, akku=3000, minuten=1)
        self.assertEqual(ereignisse(out)[0], ("EIN", "Flur L1"))

    def test_abschalten_wenn_die_prognose_kippt(self):
        z = la.neuer_zustand()
        z["virt_an"] = {"l1": T0 - 1000}
        # Aktuell genug Überschuss, aber die Prognose ist schlecht: nach der Haltezeit geht die Stufe aus, mit Grund Prognose
        out, z = self.lauf_prog(prognose_konstant(1500), netz=6000, akku=2000, z=z, minuten=3)
        aus = [x for e in out for x in e["ereignisse"] if x["art"] == "AUS"]
        self.assertTrue(aus)
        self.assertIn("Prognose", aus[0]["grund"])

    def test_faktor_aus_dem_heutigen_verlauf(self):
        # Die Prognose erwartet 2 kW, gemessen wird 1 kW: nach einer Stunde liegt der Faktor bei 0,5 und stammt von heute
        prog = prognose_konstant(2000, stunden=10)
        folge = [(i * 15, dict(soc=60.0, netz=0, akku=0, prog=prog, haus_w=500, pv_w=1000.0, untergang_in_h=8.0)) for i in range(241)]
        out, _ = lauf(folge)
        b = out[-1]["prognose"]
        self.assertAlmostEqual(b["faktor"], 0.5, delta=0.02)
        self.assertEqual(b["faktor_quelle"], "heute bisher")
        self.assertAlmostEqual(out[-1]["pv_heute_ist_kwh"], 1.0, delta=0.05)

    def test_faktor_quellen(self):
        out, _ = self.lauf_prog(prognose_konstant(3000, faktor=None), minuten=1)
        self.assertEqual((out[-1]["prognose"]["faktor"], out[-1]["prognose"]["faktor_quelle"]), (0.5, "Startwert"))
        out, _ = self.lauf_prog(prognose_konstant(3000, faktor=0.7), minuten=1)
        self.assertEqual((out[-1]["prognose"]["faktor"], out[-1]["prognose"]["faktor_quelle"]), (0.7, "letzte Tage"))

    def test_tageswechsel_setzt_die_zaehler_zurueck(self):
        z = la.neuer_zustand()
        prog = prognose_konstant(2000, stunden=30)
        out, z = lauf([(i * 15, dict(soc=60.0, prog=prog, haus_w=500, pv_w=1000.0, untergang_in_h=8.0)) for i in range(40)], z=z)
        self.assertGreater(z["ist_kwh"], 0)
        ent, z = la.entscheide(eingabe(T0 + 30 * 3600, soc=60.0, prog=prog, haus_w=500, pv_w=1000.0), LASTEN, z, CFG)
        self.assertEqual(z["ist_kwh"], 0.0)


class TestPrognoseHilfen(unittest.TestCase):
    def test_leistung_bei_und_rest(self):
        from emm.kern import prognose
        p = {"zeiten": [3600.0 * 10, 3600.0 * 11, 3600.0 * 12], "gesamt_w": [1000, 2000, 3000]}
        self.assertEqual(prognose.leistung_bei(p, 3600 * 9.5), 1000.0)         # Wert zu 10:00 gilt für 09:00 bis 10:00
        self.assertEqual(prognose.leistung_bei(p, 3600 * 10.5), 2000.0)
        self.assertEqual(prognose.leistung_bei(p, 3600 * 20), 0.0)
        self.assertAlmostEqual(prognose.rest_kwh(p, 3600 * 9.5, 3600 * 11.5), 0.5 * 1.0 + 1.0 * 2.0 + 0.5 * 3.0, places=6)    # anteilig
        self.assertAlmostEqual(prognose.rest_kwh(p, 0, 1e9), 6.0, places=6)

    def test_faktor_aus_abgleich(self):
        from emm.kern import prognose
        d = tempfile.mkdtemp()
        try:
            self.assertIsNone(prognose.faktor_aus_abgleich(d))
            os.makedirs(os.path.join(d, "bericht"))
            with open(os.path.join(d, "bericht", "prognose_abgleich.jsonl"), "w") as f:
                for tag, v, erw in (("2026-11-28", 0.3, 20), ("2026-11-29", 0.5, 20), ("2026-11-30", 2.5, 20), ("2026-12-01", 0.9, 1.0)):
                    f.write(json.dumps({"tag": tag, "gesamt": {"erwartet_kwh": erw, "gemessen_kwh": v * erw, "verhaeltnis": v}}) + "\n")
            self.assertEqual(prognose.faktor_aus_abgleich(d), 0.5)              # Median von 0,3 0,5 und 1,2 (2,5 begrenzt, der Tag mit zu wenig Prognose zählt nicht)
        finally:
            shutil.rmtree(d, ignore_errors=True)

class TestSchattenLauf(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.daten, ignore_errors=True)

    def test_schritt_schreibt_status_und_protokoll(self):
        jetzt = lambda d: {"fluss": {"soc": 100, "netz": 3500, "akku": 0, "pv": 6000, "haus": 800}, "alter_hybrid_s": 4}
        live = lambda d: [{"schluessel": "l1", "name": "Flur L1", "nennleistung_w": 1300.0, "erreichbar": True, "an": False, "leistung_w": 0.0}]
        z, letzte, ev = la.neuer_zustand(), 0.0, []
        for i in range(80):                                     # 20 Minuten: das Beständigkeitsfenster (10 min) muss sich erst füllen
            z, letzte = la.schritt(self.daten, z, ev, letzte, jetzt_fn=jetzt, live_fn=live, t=T0 + i * 15)
        s = la.status_lesen(self.daten, max_alter_s=1e12)
        self.assertEqual(s["entscheidung"]["virt_an"], ["Flur L1"])
        self.assertEqual(s["ereignisse"][0]["art"], "EIN")
        self.assertIn("Schattenbetrieb", s["hinweis"])
        logs = [f for f in os.listdir(os.path.join(self.daten, "bericht")) if f.startswith("last_schatten_") and f.endswith(".jsonl")]
        self.assertEqual(len(logs), 1)
        zeilen = [json.loads(x) for x in open(os.path.join(self.daten, "bericht", logs[0]), encoding="utf-8")]
        self.assertTrue(any(z_["ereignisse"] for z_ in zeilen))

    def test_ausfall_der_messwerte_wird_zu_keine_daten(self):
        def kaputt(d): raise OSError("weg")
        z, letzte, ev = la.neuer_zustand(), 0.0, []
        z, letzte = la.schritt(self.daten, z, ev, letzte, jetzt_fn=kaputt, live_fn=lambda d: [], t=T0)
        self.assertEqual(la.status_lesen(self.daten, 1e12)["entscheidung"]["zustand"], "keine_daten")

    def test_veraltet(self):
        la.schreibe_status(self.daten, {"t": time_alt()}, la.neuer_zustand(), [], la.Konfig())
        self.assertTrue(la.status_lesen(self.daten)["veraltet"])


def time_alt():
    return 1.0


class TestGuiAutomatik(unittest.TestCase):
    def setUp(self):
        import http.server
        import threading
        from emm.oberflaeche import gui
        self.daten = tempfile.mkdtemp()
        gui.Handler.daten = self.daten
        gui.Handler.anmeldung = False
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.basis = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def holen(self, pfad):
        import urllib.request
        with urllib.request.urlopen(self.basis + pfad, timeout=5) as r:
            return json.loads(r.read())

    def test_ohne_status_und_mit_status(self):
        self.assertIsNone(self.holen("/api/lasten/automatik"))
        self.assertIn("automatik", self.holen("/api/lasten"))
        e = {"t": 1000.0, "zustand": "normal", "ereignisse": [], "hinweise": [], "erklaerung": "Test"}       # weit in der Vergangenheit: gilt als veraltet
        la.schreibe_status(self.daten, e, la.neuer_zustand(), [], la.Konfig())
        s = self.holen("/api/lasten/automatik")
        self.assertEqual(s["entscheidung"]["erklaerung"], "Test")
        self.assertTrue(s["veraltet"])

    def test_es_gibt_keinen_schreibweg(self):
        import urllib.request
        r = urllib.request.Request(self.basis + "/api/lasten/automatik", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=5)
        self.assertEqual(cm.exception.code, 404)

class TestTageszaehler(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_speichern_laden_gleicher_tag(self):
        z = la.neuer_zustand()
        z.update({"tag": datetime.datetime.fromtimestamp(T0, sonne.ORTSZEIT).date().isoformat(), "ist_kwh": 3.25, "soll_kwh": 4.5, "haus_ema": 410.0})
        la.tageszaehler_speichern(self.d, z, T0)
        z2 = la.neuer_zustand()
        self.assertTrue(la.tageszaehler_laden(self.d, z2, T0 + 600))
        self.assertEqual((z2["ist_kwh"], z2["soll_kwh"], z2["haus_ema"], z2["t_alt"]), (3.25, 4.5, 410.0, None))

    def test_anderer_tag_wird_nicht_uebernommen(self):
        z = la.neuer_zustand()
        z.update({"tag": datetime.datetime.fromtimestamp(T0, sonne.ORTSZEIT).date().isoformat(), "ist_kwh": 3.25, "soll_kwh": 4.5})
        la.tageszaehler_speichern(self.d, z, T0)
        z2 = la.neuer_zustand()
        self.assertFalse(la.tageszaehler_laden(self.d, z2, T0 + 2 * 86400))
        self.assertEqual(z2["ist_kwh"], 0.0)

    def test_hoechstens_einmal_pro_minute_und_ohne_tag_nichts(self):
        z = la.neuer_zustand()
        la.tageszaehler_speichern(self.d, z, T0)                       # Tag noch None
        self.assertFalse(os.path.exists(os.path.join(self.d, "bericht", la.TAGES_DATEI)))
        z.update({"tag": "x", "ist_kwh": 1.0, "soll_kwh": 1.0})
        la.tageszaehler_speichern(self.d, z, T0)
        z["ist_kwh"] = 2.0
        la.tageszaehler_speichern(self.d, z, T0 + 30)                  # zu früh
        z["ist_kwh"] = 3.0
        la.tageszaehler_speichern(self.d, z, T0 + 61)
        with open(os.path.join(self.d, "bericht", la.TAGES_DATEI)) as f:
            self.assertEqual(json.load(f)["ist_kwh"], 3.0)

    def test_kaputte_oder_fehlende_datei(self):
        z = la.neuer_zustand()
        self.assertFalse(la.tageszaehler_laden(self.d, z, T0))
        os.makedirs(os.path.join(self.d, "bericht"))
        with open(os.path.join(self.d, "bericht", la.TAGES_DATEI), "w") as f:
            f.write("{kaputt")
        self.assertFalse(la.tageszaehler_laden(self.d, z, T0))
        self.assertEqual(z["ist_kwh"], 0.0)


class TestKeinSchalten(unittest.TestCase):
    def test_modul_enthaelt_keinen_schaltbefehl(self):
        quelle = inspect.getsource(la)
        for verboten in ("Switch.Set", "Switch.Toggle", "_schalten", "handschalten", "analyse_starten", "urlopen", "socket", "sendall"):
            self.assertNotIn(verboten, quelle, "Das Schattenmodul darf nicht schalten oder senden: %s" % verboten)


if __name__ == "__main__":
    unittest.main()
