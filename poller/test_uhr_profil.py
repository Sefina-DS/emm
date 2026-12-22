"""Uhr- und Entsperr-Telegramme aus dem Geräteprofil müssen Byte für Byte die festen ergeben; ohne oder mit kaputter Datei gelten die festen Angaben."""
import datetime, os, sys, tempfile, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import rs485_uhr as ru                                             # noqa: E402


def _fest_rahmen(g, zeit):
    f = ru.GERAETE_FEST[g]
    import struct
    werte = [zeit.second, zeit.minute, zeit.hour, zeit.day, zeit.month, zeit.year % 100]
    return ru.rahmen(struct.pack(">BBHHB", 1, 16, f["uhr"], 6, 12) + b"".join(struct.pack(">H", w) for w in werte))


def _fest_entsperr(g):
    import struct
    return ru.rahmen(struct.pack(">BBHH", 1, 6, ru.GERAETE_FEST[g]["entsperr"], ru.ENTSPERR_WERT))


class UhrProfil(unittest.TestCase):
    def test_angaben_aus_dem_profil(self):
        p = ru._geraete()
        for g, fest in ru.GERAETE_FEST.items():
            for k, v in fest.items():
                self.assertEqual(p[g][k], v, "%s %s" % (g, k))
            self.assertEqual(p[g]["entsperr_wert"], ru.ENTSPERR_WERT)
            self.assertEqual(p[g]["felder"], list(ru.UHR_FELDER))
            self.assertIsNotNone(ru._geraet_aus_profil(g), "Profil für %s nicht gefunden" % g)

    def test_telegramme_gleich(self):
        zeiten = [datetime.datetime(2026, 11, 29, 11, 23, 9), datetime.datetime(2000, 1, 1, 0, 0, 0), datetime.datetime(2099, 12, 31, 23, 59, 59),
                  datetime.datetime(2028, 2, 29, 12, 0, 1)]
        zeiten += [datetime.datetime(2026, 1, 1) + datetime.timedelta(hours=7 * i + 3, minutes=i % 60, seconds=(i * 13) % 60) for i in range(0, 1200)]
        for g in ru.GERAETE_FEST:
            for z in zeiten:
                self.assertEqual(ru.uhr_rahmen(g, z), _fest_rahmen(g, z), (g, z))
            self.assertEqual(ru.entsperr_rahmen(g), _fest_entsperr(g), g)

    def test_rueckfall_ohne_und_mit_kaputter_datei(self):
        alt = list(ru.PROFIL_SUCHE)
        try:
            ru.PROFIL_SUCHE[:] = ["/gibt/es/nicht"]
            for g in ru.GERAETE_FEST:
                self.assertIsNone(ru._geraet_aus_profil(g))
            self.assertEqual(ru._geraete()["pro"]["uhr"], 0)
            schlecht = ['[schreiben]\ngeraet = "pro"\n',                                                     # Abschnitte fehlen
                        '[schreiben]\ngeraet = "pro"\n[schreiben.uhr]\nfc = 6\nstart = 0\nfelder = ["sekunde","minute","stunde","tag","monat","jahr_2"]\nlimit_schluessel = "0x0"\n'
                        '[schreiben.entsperren]\nfc = 6\nregister = 0\nwert = 6868\nlimit_schluessel = "0x10000"\n',   # Uhr mit FC6
                        '[schreiben]\ngeraet = "pro"\n[schreiben.uhr]\nfc = 16\nstart = 0\nfelder = ["minute","minute","stunde","tag","monat","jahr_2"]\nlimit_schluessel = "0x0"\n'
                        '[schreiben.entsperren]\nfc = 6\nregister = 0\nwert = 6868\nlimit_schluessel = "0x10000"\n',   # doppeltes Feld
                        '[schreiben]\ngeraet = "pro"\n[schreiben.uhr]\nfc = 16\nstart = 99999\nfelder = ["sekunde","minute","stunde","tag","monat","jahr_2"]\nlimit_schluessel = "0x0"\n'
                        '[schreiben.entsperren]\nfc = 6\nregister = 0\nwert = 6868\nlimit_schluessel = "0x10000"\n',   # Register außerhalb
                        'kein toml [[[']
            for text in schlecht:
                with tempfile.TemporaryDirectory() as d:
                    with open(os.path.join(d, ru.PROFIL_DATEI["pro"]), "w", encoding="utf-8") as f:
                        f.write(text)
                    ru.PROFIL_SUCHE[:] = [d]
                    self.assertIsNone(ru._geraet_aus_profil("pro"), text)
                    self.assertEqual(ru._geraete()["pro"]["uhr"], 0)
        finally:
            ru.PROFIL_SUCHE[:] = alt

    def test_falsches_geraet_wird_nicht_benutzt(self):
        alt = list(ru.PROFIL_SUCHE)
        try:
            with tempfile.TemporaryDirectory() as d:
                with open(os.path.join(d, ru.PROFIL_DATEI["pro"]), "w", encoding="utf-8") as f:
                    f.write('[schreiben]\ngeraet = "mic"\n[schreiben.uhr]\nfc = 16\nstart = 4117\nfelder = ["sekunde","minute","stunde","tag","monat","jahr_2"]\n'
                            'limit_schluessel = "0x1015"\n[schreiben.entsperren]\nfc = 6\nregister = 1536\nwert = 6868\nlimit_schluessel = "0x10600"\n')
                ru.PROFIL_SUCHE[:] = [d]
                self.assertIsNone(ru._geraet_aus_profil("pro"))
        finally:
            ru.PROFIL_SUCHE[:] = alt


if __name__ == "__main__":
    unittest.main()
