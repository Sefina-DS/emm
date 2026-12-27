"""Akkuwerte aus MQTT: Lesen gegen eine MQTT-Attrappe, kWh-Bildung, Vorrang vor dem Handeintrag und der Hinweis bei Widerspruch."""
import json
import os
import socket
import struct
import tempfile
import threading
import unittest

from emm.hersteller.victron import mqtt
from emm.kern import akkuwerte, geraeteregister, lastautomatik, stoerungen
from emm.transport import mqtt_lesen

WERTE = {"System/MinVoltageCellId": "C15", "System/MinCellVoltage": 3.195, "InstalledCapacity": 280.0, "ConsumedAmphours": 87.04, "SocBms": 92, "System/NrOfCellsPerBattery": 16, "Info/MaxChargeVoltage": 55.2}


def paket(kopf, rumpf):
    return bytes([kopf]) + mqtt_lesen._laenge(len(rumpf)) + rumpf


def veroeffentlichung(thema, wert):
    return paket(0x30, mqtt_lesen._text(thema) + json.dumps({"value": wert}).encode())


class Attrappe:
    """Antwortet auf CONNECT, auf das erste Abonnement mit der Portal-Kennung und auf `keepalive` mit den Werten."""

    def __init__(self, werte, code=0):
        self.werte, self.code, self.gesendet = werte, code, []
        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        self.s.listen(1)
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self._lauf, daemon=True).start()

    def _lauf(self):
        try:
            c, _ = self.s.accept()
        except OSError:
            return
        with c:
            leser = mqtt_lesen.Verbindung("x")
            leser._s = c
            erstes = True
            while True:
                try:
                    p = leser._paket(float("inf") if False else __import__("time").monotonic() + 3)
                except OSError:
                    return
                if p is None:
                    return
                art, rumpf = p
                if art == 1:
                    c.sendall(paket(0x20, bytes([0, self.code])))
                elif art == 8 and erstes:
                    erstes = False
                    c.sendall(veroeffentlichung("N/abc/system/0/Serial", "abc"))
                elif art == 3:
                    n = struct.unpack(">H", rumpf[:2])[0]
                    self.gesendet.append(rumpf[2:2 + n].decode())
                    c.sendall(b"".join(veroeffentlichung("N/abc/battery/2/" + k, v) for k, v in self.werte.items()))

    def zu(self):
        self.s.close()


class Lesen(unittest.TestCase):
    def test_liest_alle_werte_und_bildet_kwh(self):
        a = Attrappe(WERTE)
        self.addCleanup(a.zu)
        w = mqtt.lese("127.0.0.1", 2, a.port, warten_s=2.0)
        self.assertEqual((w["installiert_ah"], w["soc_bms"], w["installiert_kwh"]), (280.0, 92.0, 14.34))
        self.assertEqual(a.gesendet, ["R/abc/keepalive"])          # sonst wird nichts veröffentlicht
        self.assertEqual((w["zelle_min"], w["zelle_min_v"]), ("C15", 3.195))

    def test_abgelehnte_anmeldung(self):
        a = Attrappe(WERTE, code=5)
        self.addCleanup(a.zu)
        with self.assertRaises(mqtt_lesen.MqttFehler):
            mqtt.lese("127.0.0.1", 2, a.port, warten_s=1.0)

    def test_ohne_mqtt_leer(self):
        mqtt._cache.clear()
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        alt, mqtt.PORT = mqtt.PORT, port
        lese = mqtt.lese
        mqtt.lese = lambda h, i: lese(h, i, port, 0.5)
        try:
            self.assertEqual(mqtt.zusatz("127.0.0.1", 2), {})
        finally:
            mqtt.lese, mqtt.PORT = lese, alt
            mqtt._cache.clear()

    def test_kein_kwh_ohne_passende_zellchemie(self):
        self.assertIsNone(mqtt.installiert_kwh(280, 14, 58.8))     # 4,2 V je Zelle: kein LiFePO4
        self.assertIsNone(mqtt.installiert_kwh(280, None, 55.2))


class Verwendung(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        os.makedirs(os.path.join(self.d, "konfig"))
        self.reg = {"geraete": {"g:2:battery": {"name": "Akku", "angebot": ["akku"], "akku": {"zustand": "aktiv", "kapazitaet_kwh": 16.0, "quelle": "manuell"}}}}
        self._alt = geraeteregister.lade
        geraeteregister.lade = lambda daten: self.reg
        self.addCleanup(setattr, geraeteregister, "lade", self._alt)

    def merke(self, soc=25.0, t=1000):
        akkuwerte.merke(self.d, [{"name": "Akku", "soc": soc, "installiert_ah": 280.0, "installiert_kwh": 14.34, "entnommen_ah": 87.04, "soc_bms": 92}], t)

    def test_ohne_gelesenen_wert_gilt_der_handeintrag(self):
        self.assertIsNone(akkuwerte.kapazitaet_kwh(self.d))
        self.assertEqual(lastautomatik.konfig_aus_anlage({"akku": {"kapazitaet_kwh": 16.0}}, self.d).kapazitaet_kwh, 16.0)

    def test_gelesener_wert_hat_vorrang(self):
        self.merke()
        self.assertEqual(akkuwerte.kapazitaet_kwh(self.d), 14.34)
        self.assertEqual(lastautomatik.konfig_aus_anlage({"akku": {"kapazitaet_kwh": 16.0}}, self.d).kapazitaet_kwh, 14.34)

    def test_zweiter_akku_ohne_wert_laesst_den_handeintrag_gelten(self):
        self.reg["geraete"]["h"] = {"name": "Zweiter", "angebot": ["akku"], "akku": {"zustand": "aktiv", "kapazitaet_kwh": 5.0, "quelle": "manuell"}}
        self.merke()
        self.assertIsNone(akkuwerte.kapazitaet_kwh(self.d))

    def test_ladestand_des_geraets_gilt_ohne_warnung(self):
        self.merke()
        self.assertEqual(akkuwerte.hinweise(self.d, 1100), [])                     # Ah des BMS passen nicht: kein Hinweis
        d = akkuwerte.details(self.d, 1100)[0]
        self.assertEqual((d["soc"], d["soc_nach_ah"], d["soc_bms"]), (25.0, 69, 92))
        akkuwerte.merke(self.d, [{"name": "Akku", "soc": 50.0, "installiert_ah": 280.0, "sperrt_laden": 1.0}], 1000)
        self.assertEqual(akkuwerte.hinweise(self.d, 1100), ["Akku Akku: Das BMS sperrt gerade das Laden."])
        self.assertEqual(akkuwerte.hinweise(self.d, 5000), [])                     # veraltet
        self.assertIn("hinweis", [m["stufe"] for m in stoerungen.aktuell(self.d, 1100)])


if __name__ == "__main__":
    unittest.main()
