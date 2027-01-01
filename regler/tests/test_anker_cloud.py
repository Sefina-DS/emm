"""Anker-Cloud: Anmeldung, Auswertung, Konto, Funde, Einrichten, Abfrage. Ohne Netz (Attrappe); die Antwort hat den Aufbau der Startseite einer echten Anlage."""
import json
import os
import tempfile
import time
import types
import unittest

from emm.betrieb import kommunikator_http as kh
from emm.hersteller.anker import cloud, lesen
from emm.kern import anlage, cloudkonto, geraeteregister, wiedergabe, zugaenge
from emm.oberflaeche import gui

STARTSEITE = {
    "solarbank_info": {"solarbank_list": [
        {"device_pn": "AE103", "device_sn": "SNSPEICHER1", "device_name": "Solarbank Eins", "battery_power": "10", "photovoltaic_power": "420", "bat_charge_power": "300",
         "bat_discharge_power": "0", "output_power": "100", "sub_package_num": 1, "output_cutoff_data": 10},
        {"device_pn": "A17C1", "device_sn": "SNSPEICHER2", "device_name": "Solarbank Zwei", "battery_power": "48", "photovoltaic_power": "0", "bat_charge_power": "0",
         "bat_discharge_power": "150", "output_power": "150", "sub_package_num": 3}]},
    "grid_info": {"grid_list": [{"device_pn": "AE1X0", "device_sn": "SNZAEHLER", "device_name": "Smart Meter"}], "grid_to_home_power": "2035", "photovoltaic_to_grid_power": "0"},
    "combiner_box_info": {"combiner_box_list": [{"device_pn": "AE100", "device_sn": "SNDOCK", "device_name": "Power Dock"}]}}


class Attrappe:
    def __init__(self):
        self.anmeldungen, self.abfragen, self.ablehnen, self.token_ungueltig = 0, 0, False, 0

    def __call__(self, url, daten, kopf, timeout):
        if url.endswith(cloud.PFAD_ANMELDEN):
            self.anmeldungen += 1
            if self.ablehnen:
                return {"code": 26006, "msg": "password wrong"}
            return {"code": 0, "data": {"auth_token": "T%d" % self.anmeldungen, "user_id": "U1", "token_expires_at": 4000000000}}
        self.abfragen += 1
        if self.token_ungueltig:
            self.token_ungueltig -= 1
            return {"code": 401, "msg": "token"}
        if url.endswith(cloud.PFAD_ANLAGEN):
            return {"code": 0, "data": {"site_list": [{"site_id": "S1", "site_name": "Haus"}]}}
        return {"code": 0, "data": STARTSEITE}


def klar(passwort):
    return "04", "geheim"


class Basis(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.daten = t.name
        os.makedirs(os.path.join(self.daten, "konfig"))
        self.web = Attrappe()
        self.kw = {"senden": self.web, "verschluesseln": klar}

    def anbinden(self, **kw):
        return cloudkonto.anbinden(self.daten, "anker", "a@example.de", "passwort1", "DE", **dict(self.kw, **kw))


class Auswertung(unittest.TestCase):
    def test_speicher_zaehler_dock(self):
        g = {x["sn"]: x for x in cloud.geraete_aus_startseite(STARTSEITE)}
        self.assertEqual(["speicher", "speicher", "zaehler", "dock"], [x["art"] for x in g.values()])
        self.assertEqual((420.0, 10.0, 300.0, 1), tuple(g["SNSPEICHER1"][k] for k in ("pv_w", "soc", "akku_w", "zusatzakkus")))
        self.assertEqual(-150.0, g["SNSPEICHER2"]["akku_w"])
        self.assertEqual((10.048, 6.4), (g["SNSPEICHER1"]["kapazitaet_kwh"], g["SNSPEICHER2"]["kapazitaet_kwh"]))
        self.assertEqual(2035.0, g["SNZAEHLER"]["netz_w"])
        self.assertEqual("Power Dock", g["SNDOCK"]["modell"])

    def test_leere_antwort(self):
        self.assertEqual([], cloud.geraete_aus_startseite({"solarbank_info": None, "grid_info": {}}))

    def test_verbund_nennt_nur_summen(self):
        leer = {"photovoltaic_power": "0", "bat_charge_power": "0", "bat_discharge_power": "0"}
        d = {"solarbank_info": {"total_charging_power": "1621", "battery_discharge_power": "0", "solarbank_list": [
            dict(leer, device_pn="AE103", device_sn="A", pv_power={"pv1": "390", "total": "390"}, sub_package_num=0),
            dict(leer, device_pn="A17C1", device_sn="B", pv_power={"total": "351"}, sub_package_num=3)]}}
        g = {x["sn"]: x for x in cloud.geraete_aus_startseite(d)}
        self.assertEqual((390.0, 351.0), (g["A"]["pv_w"], g["B"]["pv_w"]))
        self.assertAlmostEqual(1621.0, g["A"]["akku_w"] + g["B"]["akku_w"], delta=0.2)
        self.assertEqual((1270.0, 351.0), (g["A"]["akku_w"], g["B"]["akku_w"]))      # der DC-Speicher lädt höchstens seine eigene PV
        d["solarbank_info"].update(total_charging_power="0", battery_discharge_power="500")
        self.assertAlmostEqual(-500.0, sum(x["akku_w"] for x in cloud.geraete_aus_startseite(d)), delta=0.2)

    def test_verbund_mit_altem_pv_wert_und_dc_speicher(self):
        """Antwort der Anlage am 30.12.2026 14:51: `photovoltaic_power` stand seit über einer Stunde, `pv_power` und die Gesamtwerte liefen."""
        sb = [("AE103", "A", "310", "80", "390"), ("AE103", "B", "0", "0", "700"), ("A17C1", "C", "367", "47", "5")]
        d = {"solarbank_info": {"total_charging_power": "0", "battery_discharge_power": "537", "solarbank_list": [
            {"device_pn": p, "device_sn": s, "photovoltaic_power": alt, "pv_power": {"total": pv}, "output_power": aus, "bat_charge_power": "0", "bat_discharge_power": "0"}
            for p, s, alt, pv, aus in sb]}}
        g = {x["sn"]: x for x in cloud.geraete_aus_startseite(d)}
        self.assertEqual((80.0, 0.0, 47.0), (g["A"]["pv_w"], g["B"]["pv_w"], g["C"]["pv_w"]))
        self.assertEqual(0.0, g["C"]["akku_w"])
        self.assertAlmostEqual(-537.0 * 310 / 1010, g["A"]["akku_w"], delta=0.1)
        self.assertAlmostEqual(-537.0 * 700 / 1010, g["B"]["akku_w"], delta=0.1)

    def test_land_bestimmt_server(self):
        self.assertIn("-eu.", cloud.server_fuer("DE"))
        self.assertNotIn("-eu.", cloud.server_fuer("US"))


class Sitzung(Basis):
    def test_token_wird_wiederverwendet_und_bei_401_erneuert(self):
        pfad = os.path.join(self.daten, "zugaenge", "s.json")
        c = cloud.Client("a@example.de", "x", "DE", sitzung_pfad=pfad, **self.kw)
        c.anlagen(), c.anlagen()
        self.assertEqual(1, self.web.anmeldungen)
        cloud.Client("a@example.de", "x", "DE", sitzung_pfad=pfad, **self.kw).anlagen()
        self.assertEqual(1, self.web.anmeldungen)
        self.web.token_ungueltig = 1
        self.assertEqual("Haus", c.anlagen()[0]["name"])
        self.assertEqual(2, self.web.anmeldungen)

    def test_abgelehnt_sperrt_weitere_versuche_nur_fuer_dieses_passwort(self):
        pfad = os.path.join(self.daten, "s.json")
        self.web.ablehnen = True
        for _ in range(3):
            with self.assertRaises(cloud.CloudFehler):
                cloud.Client("a@example.de", "falsch", "DE", sitzung_pfad=pfad, **self.kw).anlagen()
        self.assertEqual(1, self.web.anmeldungen)
        self.web.ablehnen = False
        cloud.Client("a@example.de", "richtig", "DE", sitzung_pfad=pfad, **self.kw).anlagen()
        self.assertEqual(2, self.web.anmeldungen)


class Konto(Basis):
    def test_anbinden_speichert_passwort_nur_in_zugaengen(self):
        self.assertEqual(4, len(self.anbinden()))
        self.assertEqual("a@example.de", cloudkonto.konto(self.daten)["email"])
        with open(os.path.join(self.daten, "konfig", "cloud.json"), encoding="utf-8") as f:
            self.assertNotIn("passwort1", f.read())
        self.assertEqual(("a@example.de", "passwort1"), zugaenge.lesen(cloudkonto.ZUGANG, zugaenge.pfad_fuer(self.daten)))

    def test_abgelehnt_speichert_nichts(self):
        self.web.ablehnen = True
        with self.assertRaises(cloudkonto.CloudKontoFehler):
            self.anbinden()
        self.assertIsNone(cloudkonto.konto(self.daten))
        self.assertIsNone(zugaenge.lesen(cloudkonto.ZUGANG, zugaenge.pfad_fuer(self.daten)))

    def test_eingaben_werden_geprueft(self):
        for email, pw, land in (("ohne", "x", "DE"), ("a@example.de", "", "DE"), ("a@example.de", "x", "Deutschland")):
            with self.assertRaises(cloudkonto.CloudKontoFehler):
                cloudkonto.anbinden(self.daten, "anker", email, pw, land, **self.kw)
        self.assertEqual(0, self.web.anmeldungen)

    def test_werte_fragen_hoechstens_einmal_je_minute(self):
        self.anbinden(jetzt=lambda: 1000.0)
        n = self.web.abfragen
        cloudkonto.werte(self.daten, jetzt=lambda: 1030.0, **self.kw)
        self.assertEqual(n, self.web.abfragen)
        self.assertEqual(1070.0, cloudkonto.werte(self.daten, jetzt=lambda: 1070.0, **self.kw)["ts"])
        self.assertEqual(n + 1, self.web.abfragen)

    def test_trennen(self):
        self.anbinden()
        cloudkonto.trennen(self.daten)
        self.assertIsNone(cloudkonto.konto(self.daten))
        self.assertIsNone(zugaenge.lesen(cloudkonto.ZUGANG, zugaenge.pfad_fuer(self.daten)))


class Register(Basis):
    def setUp(self):
        super().setUp()
        geraeteregister.funde_eintragen(self.daten, geraeteregister.funde_cloud("anker", "Anker SOLIX", self.anbinden()))
        self.k = "cloud:anker:SNSPEICHER1"

    def eintrag(self, k):
        geraeteregister.aufbauen(self.daten)
        return next(x for x in geraeteregister.geraete(self.daten) if x["schluessel"] == k)

    def test_gateway_mit_vier_geraeten(self):
        kinder = [x for x in geraeteregister.geraete(self.daten) if x.get("gateway") == "cloud:anker"]
        self.assertEqual(4, len(kinder))
        self.assertEqual(["akku", "erzeuger"], [f["funktion"] for f in self.eintrag(self.k)["funktionen"]])
        self.assertEqual([], self.eintrag("cloud:anker:SNZAEHLER")["funktionen"])

    def test_erzeuger_und_akku_einzeln(self):
        geraeteregister.einrichten(self.daten, self.k, "erzeuger")
        f = {x["funktion"]: x for x in self.eintrag(self.k)["funktionen"]}
        self.assertEqual(("aktiv", True), (f["erzeuger"]["zustand"], f["erzeuger"]["eingerichtet"]))
        self.assertEqual(("aktiv", True), (f["akku"]["zustand"], f["akku"]["eingerichtet"]), "ein Speicher ist beides: der Akku kommt mit")
        geraeteregister.schalten(self.daten, self.k, "akku", False)
        self.assertEqual("inaktiv", geraeteregister.zustand(self.daten, self.k, "akku"))
        geraeteregister.schalten(self.daten, self.k, "akku", True)
        self.assertEqual("aktiv", geraeteregister.zustand(self.daten, self.k, "akku"))
        geraeteregister.schalten(self.daten, self.k, "erzeuger", False)
        self.assertEqual([], anlage.lade(self.daten)["wechselrichter"])
        geraeteregister.schalten(self.daten, self.k, "erzeuger", True)
        self.assertEqual("anker-cloud", anlage.lade(self.daten)["wechselrichter"][0]["art"])

    def test_kapazitaet_kommt_aus_der_cloud(self):
        geraeteregister.einrichten(self.daten, self.k, "erzeuger")
        a = geraeteregister.akku_paket(self.daten)
        self.assertEqual((10.048, "geraet"), (a["akkus"][0]["kapazitaet_kwh"], a["akkus"][0]["kapazitaet_quelle"]))

    def test_lade_und_entladeleistung_in_watt(self):
        geraeteregister.einrichten(self.daten, self.k, "erzeuger")
        geraeteregister.akku_leistung_setzen(self.daten, self.k, 1200, 800)
        a = geraeteregister.akku_paket(self.daten)["akkus"][0]
        self.assertEqual((1200, 800), (a["max_laden_w"], a["max_entladen_w"]))
        with self.assertRaises(geraeteregister.RegisterFehler):
            geraeteregister.akku_leistung_setzen(self.daten, self.k, -5, None)

    def test_entladegrenze_kommt_aus_der_cloud(self):
        geraeteregister.einrichten(self.daten, self.k, "erzeuger")
        info = gui._cloud_entladegrenze(self.daten, {"entlade_min_soc": 25, "entlade_quelle": "fest"})
        self.assertEqual((10.0, "cloud"), (info["entlade_min_soc"], info["entlade_quelle"]))

    def test_cloud_entfernen_schaltet_vorher_aus(self):
        geraeteregister.einrichten(self.daten, self.k, "erzeuger")
        geraeteregister.cloud_entfernen(self.daten, "anker")
        self.assertEqual([], [k for k in geraeteregister.lade(self.daten)["geraete"] if k.startswith("cloud:")])
        from emm.kern import anlage
        self.assertEqual([], [w for w in anlage.lade(self.daten)["wechselrichter"] if w.get("art") == "anker-cloud"])
        self.assertEqual([], geraeteregister.akku_paket(self.daten)["akkus"])

    def test_dienst_und_kommunikator(self):
        geraeteregister.einrichten(self.daten, self.k, "erzeuger")
        w = anlage.lade(self.daten)["wechselrichter"][0]
        self.assertEqual("emm-kommunikator@anker-cloud-01", anlage.dienst_soll(w))
        out = os.path.join(self.daten, "poll")
        os.makedirs(out)
        k = kh.konfig_aus_dict({"transport": "http-rpc", "treiber": "anker", "out": out, "intervall_s": 30, "timeout_s": 10,
                                "quellen": {"anlage": os.path.join(self.daten, "konfig", "anlage.json")}})
        kom = kh.HttpKommunikator(k, probe=True, modul=lesen)
        z = kom.runde()
        self.assertEqual("anker", z["dev"])
        self.assertEqual((420.0, 10.0, 300.0), tuple(z["erzeuger"][0][x] for x in ("w", "soc", "akku_w")))
        self.assertEqual("anker", wiedergabe.GEMESSENE_ERZEUGER["anker-cloud"])

    def test_akkus_stehen_in_der_uebersicht(self):
        geraeteregister.einrichten(self.daten, self.k, "erzeuger")
        out = os.path.join(self.daten, "poll")
        os.makedirs(out)
        k = kh.konfig_aus_dict({"transport": "http-rpc", "treiber": "anker", "out": out, "intervall_s": 30, "timeout_s": 10,
                                "quellen": {"anlage": os.path.join(self.daten, "konfig", "anlage.json")}})
        kh.HttpKommunikator(k, modul=lesen).runde()
        a = gui._akkus_gx(self.daten)
        self.assertEqual([(10.0, 300.0, True)], [(x["soc"], x["w"], x["online"]) for x in a])
        einzeln, kwh = gui._akkus_einzeln(self.daten, a)
        self.assertEqual((10.048, 10.048), (einzeln[0]["kapazitaet_kwh"], kwh))
        v = types.SimpleNamespace()
        wiedergabe.lade_akku_gx(self.daten, time.strftime("%Y-%m-%d"), v)
        self.assertEqual(1, len(v.akku_gx))

    def test_veraltete_werte_sind_kein_messwert(self):
        g = {"schluessel": self.k, "name": "S", "sn": "SNSPEICHER1", "daten": self.daten}
        zugaenge.loeschen(cloudkonto.ZUGANG, zugaenge.pfad_fuer(self.daten))
        with open(os.path.join(self.daten, "cloud", "anker.json"), encoding="utf-8") as f:
            ts = json.load(f)["ts"]
        e, fehler = lesen.lese_eintrag(g, 1.0, jetzt=lambda: ts + 400)
        self.assertEqual((None, "Cloud"), (e["w"], fehler))


class GleicheNamen(unittest.TestCase):
    """Zwei gleiche Speicher bekommen unterscheidbare Namen und so viele Eingänge, wie die Cloud nennt."""

    def test_namen_und_eingaenge(self):
        import shutil
        import tempfile
        from emm.kern import anlage, erzeuger, geraeteregister
        x = {"art": "speicher", "name": "Speicher X", "modell": "X", "pv_eingaenge": 4}
        funde = geraeteregister.funde_cloud("anker", "Anker", [dict(x, sn="SN000001"), dict(x, sn="SN000002")])
        self.assertEqual([f["name"] for f in funde[1:]], ["Speicher X (1)", "Speicher X (2)"])
        daten = tempfile.mkdtemp()
        try:
            geraeteregister.funde_eintragen(daten, funde)
            from emm.oberflaeche import gui
            r = gui._einbinden(daten, {"schluessel": "cloud:anker"})
            self.assertEqual(anlage.lade(daten)["wechselrichter"], [])          # erst aufgenommen, nichts eingerichtet
            for f in funde:
                if "erzeuger" in f["angebot"]:
                    geraeteregister.einrichten(daten, f["schluessel"], "erzeuger")
            wr = anlage.lade(daten)["wechselrichter"]
            self.assertEqual([len(w["eingaenge"]) for w in wr], [4, 4])
            self.assertEqual(erzeuger.cloud_eingaenge_nachziehen(daten, funde), 0)
            benannt = [dict(f, name="Dach") if f["schluessel"].endswith("0002") else f for f in funde]
            d = anlage.lade(daten)
            d["wechselrichter"][1]["name"] = "X"                     # wie ein Modellname
            anlage._speichere(daten, d)
            self.assertEqual(erzeuger.cloud_eingaenge_nachziehen(daten, benannt), 1)
            self.assertEqual(anlage.lade(daten)["wechselrichter"][1]["name"], "Dach")
            d = anlage.lade(daten)
            d["wechselrichter"][1]["name"] = "Speicher X (2)"
            anlage._speichere(daten, d)
            d = anlage.lade(daten)
            d["wechselrichter"][0].update(name="Keller", eingaenge=d["wechselrichter"][0]["eingaenge"][:1])
            anlage._speichere(daten, d)
            self.assertEqual(erzeuger.cloud_eingaenge_nachziehen(daten, funde), 1)
            self.assertEqual(sorted(a["name"] for a in geraeteregister.akku_paket(daten)["akkus"]), ["Keller", "Speicher X (2)"])
        finally:
            shutil.rmtree(daten, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
