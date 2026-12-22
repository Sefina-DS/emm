"""Probe: Das Zähler-Profil `chint-dtsu666.toml` muss genau dieselben Werte liefern wie der heutige Code (`rs485quellen`) auf den echten Aufzeichnungen."""
import gzip, json, os, struct, sys, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, "..", "regler"))
from emm.kern import geraeteprofil as pf                      # noqa: E402  (Dekodierer, gehört zum Regler-Paket)
from emm.hersteller.solax import rs485quellen as rq                      # noqa: E402

PROFIL = os.path.join(HIER, "profile", "chint-dtsu666.toml")
AUFZ = os.environ.get("ZAEHLER_AUFZEICHNUNG", os.path.join(HIER, "..", "..", "sicherung_pi", "poll", "zaehler_2026-12-05.jsonl.gz"))

# alt (rs485quellen) -> neu (Messpunkte)
def alt_nach_neu_werte(w):
    n = {}
    for i, k in enumerate(("ab", "bc", "ca")):
        n["netz_u_%s_v" % k] = w["u_aussen_v"][i]
    for i in range(3):
        n["netz_u_l%d_v" % (i + 1)] = w["u_leiter_v"][i]
        n["netz_i_l%d_a" % (i + 1)] = w["i_a"][i]
    for liste, namen in ((w["p_w"], ("netz_w", "netz_l1_w", "netz_l2_w", "netz_l3_w")), (w["q_var"], ("netz_q_var", "netz_q_l1_var", "netz_q_l2_var", "netz_q_l3_var")),
                         (w["s_va"], ("netz_s_va", "netz_s_l1_va", "netz_s_l2_va", "netz_s_l3_va")), (w["pf"], ("netz_pf", "netz_pf_l1", "netz_pf_l2", "netz_pf_l3"))):
        n.update(zip(namen, liste))
    n["netz_f_hz"] = w["f_hz"]
    return n


def alt_nach_neu_staende(s):
    n = {"zaehler_bezug_kwh": s["bezug_gesamt_kwh"], "zaehler_bezug_summe_phasen_kwh": s["bezug_summe_phasen_kwh"], "zaehler_einspeisung_kwh": s["einspeisung_gesamt_kwh"]}
    for i, x in enumerate(s["bezug_phase_kwh"]):
        n["zaehler_bezug_l%d_kwh" % (i + 1)] = x
    return n


def gleitkomma_regs(werte):
    regs = []
    for x in werte:
        regs += list(struct.unpack(">HH", struct.pack(">f", x)))
    return regs


class ProfilPruefung(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = pf.lade_profil(PROFIL)

    def test_profil_ist_nur_lesend(self):
        self.assertEqual(self.p["profil"]["nur_fc"], [3, 4])
        self.assertNotIn("schreiben", self.p)

    def test_pruefung_lehnt_schreibende_fc_und_doppelte_namen_ab(self):
        import copy
        p = copy.deepcopy(self.p)
        p["profil"]["nur_fc"] = [3, 4, 16]
        with self.assertRaises(pf.ProfilFehler):
            pf.pruefe_profil(p)
        p = copy.deepcopy(self.p)
        p["block"][0]["feld"][1]["messpunkt"] = p["block"][0]["feld"][0]["messpunkt"]
        with self.assertRaises(pf.ProfilFehler):
            pf.pruefe_profil(p)

    def test_vorzeichen_und_einheiten(self):
        f = [0.0] * 35
        f[3], f[4], f[5] = 2250.0, 2230.0, 2290.0         # 0,1 V
        f[9] = 1000.0                                      # Zähler meldet Bezug positiv
        f[34] = 5001.0
        w = pf.dekodiere(self.p, 4, 0x2000, gleitkomma_regs(f))
        self.assertEqual((w["netz_u_l1_v"], w["netz_u_l2_v"], w["netz_u_l3_v"]), (225.0, 223.0, 229.0))
        self.assertEqual(w["netz_w"], -100.0)              # Bezug negativ im einheitlichen Modell
        self.assertEqual(w["netz_f_hz"], 50.01)

    def test_fehllesung_staende_und_kurze_bloecke(self):
        self.assertIsNone(pf.dekodiere(self.p, 4, 0x101E, gleitkomma_regs([-5.0, 0, 0, 0, 0, 0])))
        self.assertIsNone(pf.dekodiere(self.p, 4, 0x101E, [0] * 6))
        self.assertIsNone(pf.dekodiere(self.p, 4, 0x1234, [0] * 12))

    @unittest.skipUnless(os.path.exists(AUFZ), "Aufzeichnung nicht vorhanden: %s" % AUFZ)
    def test_gleiche_werte_wie_der_heutige_code_auf_dem_ganzen_tag(self):
        n_werte = n_staende = n_leer = 0
        with gzip.open(AUFZ, "rt", encoding="utf-8", errors="replace") as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                regs, addr = z.get("regs"), z.get("addr")
                if regs is None or z.get("fc") != 4:
                    continue
                if addr == 0x2000:
                    alt, neu = rq._zaehler_werte_fest(regs), pf.dekodiere(self.p, 4, 0x2000, regs)
                    self.assertEqual(neu, alt_nach_neu_werte(alt) if alt else None, "Zeile %s" % z.get("t"))
                    n_werte += 1
                elif addr == 0x101E:
                    alt, neu = rq._zaehler_staende_fest(regs), pf.dekodiere(self.p, 4, 0x101E, regs)
                    if alt is None:
                        n_leer += 1
                    self.assertEqual(neu, alt_nach_neu_staende(alt) if alt else None, "Zeile %s" % z.get("t"))
                    n_staende += 1
        print("\nverglichen: %d Messblöcke, %d Zählerstandsblöcke (davon %d verworfene Fehllesungen)" % (n_werte, n_staende, n_leer))
        self.assertGreater(n_werte, 1000)
        self.assertGreater(n_staende, 1000)


if __name__ == "__main__":
    unittest.main()
