"""Fernzugang, Helfer (root): mit Attrappen für Systemaufrufe, in einem Wegwerf-Ordner. Es wird nie ein echter Befehl ausgeführt."""
import json
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
sys.path.insert(0, os.path.join(HIER, "..", "regler"))

import emm_fernzugang as ef                                      # noqa: E402
from emm.betrieb import fernzugang as fb                         # noqa: E402
from emm.kern import fernzugang as fz                            # noqa: E402

PRIVAT = "P" * 43 + "="
OEFFENTLICH = "Q" * 43 + "="
SERVER = "S" * 43 + "="
SSHK = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


def antwort(**ueber):
    z = {"Server-Schluessel": SERVER, "Endpoint": "vpn.example.org:51820", "Adresse": "198.51.100.23/32", "Erlaubt": "198.51.100.2/32"}
    z.update(ueber)
    return fz.KOPF_ANTWORT + "\n" + "\n".join("%s: %s" % (k, v) for k, v in z.items()) + "\n"


class Attrappe:
    def __init__(self):
        self.befehle = []
        self.aktiv = False
        self.handshake = 0
        self.start_geht = True
        self.pakete_gehen = True

    def __call__(self, args, eingabe=None, timeout=300):
        self.befehle.append(list(args))
        if args[:2] == ["wg", "genkey"]:
            return 0, PRIVAT + "\n"
        if args[:2] == ["wg", "pubkey"]:
            assert eingabe.strip() == PRIVAT
            return 0, OEFFENTLICH + "\n"
        if args[:3] == ["systemctl", "enable", "--now"]:
            self.aktiv = self.start_geht
            return (0 if self.start_geht else 1), ""
        if args[:3] == ["systemctl", "disable", "--now"]:
            self.aktiv = False
            return 0, ""
        if args[:2] == ["systemctl", "is-active"]:
            return 0, "active\n" if self.aktiv else "inactive\n"
        if args[:2] == ["wg", "show"]:
            return 0, "%s\t%d\n" % (SERVER, self.handshake)
        if args[0] == "apt-get":
            return (0 if self.pakete_gehen else 100), ""
        return 0, ""


class Helfer(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.zeit = [1_800_000_000.0]
        self.a = Attrappe()
        self.programme = {"wg", "nft"}
        self.f = ef.Fernzugang(wurzel=self.t, ausfuehren=self.a, jetzt=lambda: self.zeit[0], gui_port=8080, verfuegbar=lambda p: "/x/" + p if p in self.programme else None)
        self.f.vorbereiten()
        ef.PBKDF_RUNDEN = 1000                                    # nur im Test: schnell
        self.code = self.f.code_neu()

    def anfordern(self, art, **kw):
        fb.schreibe(self.f.p["anforderung"], dict({"art": art, "ts": self.zeit[0]}, **kw))
        self.f.durchlauf()
        return fb.lies(self.f.p["status"], {})

    def test_code_selbst_festlegen_und_aendern_ohne_terminal(self):
        os.remove(self.f.f["code"])
        os.remove(self.f.p["code_marke"])
        self.assertFalse(fb.status(self.f.zustand)["code_gesetzt"])
        s = self.anfordern("code_setzen", code_neu="kurz")
        self.assertIn("mindestens 8", s["letzter_fehler"])
        self.anfordern("code_setzen", code_neu="Mein Haus 2026")
        self.assertTrue(fb.status(self.f.zustand)["code_gesetzt"])
        self.assertNotIn("Mein Haus 2026", self.alles_text())
        s = self.anfordern("aktivieren", name="Haus", code="Mein Haus 2026")      # der selbst gewählte Code gilt
        self.assertEqual(s["zustand"], "schluessel_bereit")
        self.anfordern("zuruecksetzen")
        s = self.anfordern("code_setzen", code_neu="Anderer Code 77")            # Ändern ohne den alten: abgelehnt
        self.assertIn("Freigabecode", s["letzter_fehler"])
        s = self.anfordern("code_setzen", code_alt="falsch falsch", code_neu="Anderer Code 77")
        self.assertIn("stimmt nicht", s["letzter_fehler"])
        self.anfordern("code_setzen", code_alt="Mein Haus 2026", code_neu="Anderer Code 77")
        s = self.anfordern("aktivieren", name="Haus", code="Anderer Code 77")
        self.assertEqual(s["zustand"], "schluessel_bereit")

    def test_ssh_schluessel_eintragen_und_beim_ausschalten_entfernen(self):
        home = os.path.join(self.t, "home", "betreuer")
        os.makedirs(os.path.join(home, ".ssh"))
        ak = os.path.join(home, ".ssh", "authorized_keys")
        with open(ak, "w") as fh:
            fh.write("ssh-ed25519 AAAAEIGENER besitzer\n")
        self.f.benutzer = lambda n: (home, os.getuid() if hasattr(os, "getuid") else 0, os.getgid() if hasattr(os, "getgid") else 0) if n == "betreuer" else None
        self.anfordern("aktivieren", name="Haus", code=self.code)
        k = SSHK
        text = antwort() + "SSH-Benutzer: betreuer\nSSH-Schluessel-1: %s desktop\nSSH-Schluessel-2: %s laptop\n" % (k, k.replace("IOMq", "IOMr"))
        s = self.anfordern("antwort", code=self.code, text=text)
        self.assertEqual(s["zustand"], "verbinde")
        inhalt = open(ak).read().splitlines()
        self.assertEqual(inhalt[0], "ssh-ed25519 AAAAEIGENER besitzer")                      # fremde Schlüssel bleiben
        self.assertEqual(len([z for z in inhalt if "emm-fernzugang-" in z]), 2)
        self.assertTrue(all(z.startswith('from="') for z in inhalt[1:]))
        self.anfordern("abschalten")
        self.assertEqual(open(ak).read().splitlines(), ["ssh-ed25519 AAAAEIGENER besitzer"])
        self.anfordern("einschalten", code=self.code)
        self.assertEqual(len([z for z in open(ak).read().splitlines() if "emm-fernzugang-" in z]), 2)
        self.anfordern("zuruecksetzen")
        self.assertEqual(open(ak).read().splitlines(), ["ssh-ed25519 AAAAEIGENER besitzer"])

    def test_unbekannter_ssh_benutzer_wird_abgelehnt_ohne_tunnel(self):
        self.f.benutzer = lambda n: None
        self.anfordern("aktivieren", name="Haus", code=self.code)
        s = self.anfordern("antwort", code=self.code, text=antwort() + "SSH-Benutzer: gibtsnicht\nSSH-Schluessel-1: %s\n" % SSHK)
        self.assertIn("gibt es auf diesem Gerät nicht", s["letzter_fehler"])
        self.assertFalse(os.path.exists(self.f.f["konf"]))

    def alles_text(self):
        t = ""
        for w, _, fs in os.walk(self.t):
            for n in fs:
                if n in ("schluessel.key", "emm0.conf"):
                    continue                                        # dort darf der private Schlüssel stehen
                with open(os.path.join(w, n), encoding="utf-8", errors="replace") as fh:
                    t += fh.read()
        return t

    def einrichten(self):
        self.anfordern("aktivieren", code=self.code, name="Haus Test")
        return self.anfordern("antwort", code=self.code, text=antwort())

    def test_aktivieren_erzeugt_schluessel_und_beitrittsdatei_ohne_geheimes(self):
        s = self.anfordern("aktivieren", code=self.code, name="Haus Test")
        self.assertEqual(s["zustand"], "schluessel_bereit")
        b = fz.beitritt_lesen(fb.lies(self.f.p["beitritt"])["text"])
        self.assertEqual((b["name"], b["oeffentlicher_schluessel"]), ("Haus Test", OEFFENTLICH))
        self.assertNotIn(PRIVAT, self.alles_text())
        if os.name != "nt":
            self.assertEqual(oct(os.stat(self.f.f["schluessel"]).st_mode & 0o777), "0o600")
        self.assertFalse(os.path.exists(self.f.p["anforderung"]))             # Anforderung wird verbraucht

    def test_ohne_oder_mit_falschem_code_passiert_nichts(self):
        for code in (None, "", "FALSCH-CODE"):
            s = self.anfordern("aktivieren", code=code, name="Haus Test")
            self.assertEqual(s["zustand"], "aus")
            self.assertIn("letzter_fehler", s)
        self.assertFalse(os.path.exists(self.f.f["schluessel"]))
        self.assertFalse([b for b in self.a.befehle if b[0] in ("wg", "apt-get") or b[:2] == ["systemctl", "enable"]])

    def test_sperre_nach_fuenf_falschen_codes_auch_fuer_den_richtigen(self):
        for _ in range(5):
            self.anfordern("aktivieren", code="FALSCH-CODE", name="Haus Test")
        s = self.anfordern("aktivieren", code=self.code, name="Haus Test")
        self.assertIn("Gesperrt", s["letzter_fehler"])
        self.zeit[0] += ef.SPERRE_S + 5
        self.assertEqual(self.anfordern("aktivieren", code=self.code, name="Haus Test")["zustand"], "schluessel_bereit")

    def test_antwort_schreibt_konfiguration_und_startet_den_tunnel(self):
        s = self.einrichten()
        self.assertEqual(s["zustand"], "verbinde")
        konf = open(self.f.f["konf"], encoding="utf-8").read()
        self.assertIn("PrivateKey = " + PRIVAT, konf)
        self.assertIn("AllowedIPs = 198.51.100.2/32", konf)
        if os.name != "nt":
            self.assertEqual(oct(os.stat(self.f.f["konf"]).st_mode & 0o777), "0o600")
        self.assertIn("tcp dport { 22, 8080 }", open(self.f.f["regeln"], encoding="utf-8").read())
        self.assertIn(["systemctl", "enable", "--now", "wg-quick@emm0"], self.a.befehle)
        self.assertNotIn(PRIVAT, self.alles_text())

    def test_zu_weite_antwort_wird_abgelehnt_und_nichts_eingerichtet(self):
        self.anfordern("aktivieren", code=self.code, name="Haus Test")
        for erlaubt in ("0.0.0.0/0", "198.51.100.0/24"):
            s = self.anfordern("antwort", code=self.code, text=antwort(Erlaubt=erlaubt))
            self.assertIn("letzter_fehler", s)
        self.assertFalse(os.path.exists(self.f.f["konf"]))
        self.assertNotIn(["systemctl", "enable", "--now", "wg-quick@emm0"], self.a.befehle)

    def test_tunnel_startet_nicht_dann_wird_zurueckgenommen(self):
        self.anfordern("aktivieren", code=self.code, name="Haus Test")
        self.a.start_geht = False
        s = self.anfordern("antwort", code=self.code, text=antwort())
        self.assertIn("startet nicht", s["letzter_fehler"])
        self.assertIn(["systemctl", "disable", "--now", "wg-quick@emm0"], self.a.befehle)

    def test_status_verbunden_nicht_verbunden_und_ausgeschaltet(self):
        self.einrichten()
        self.a.handshake = int(self.zeit[0]) - 20
        self.zeit[0] += ef.STATUS_ABSTAND_S + 1
        self.f.durchlauf()
        s = fb.lies(self.f.p["status"])
        self.assertEqual((s["zustand"], s["handshake_s"]), ("verbunden", 36))
        self.assertEqual(s["erlaubt"], ["198.51.100.2"])
        self.a.handshake = 0
        self.zeit[0] += ef.STATUS_ABSTAND_S + 1
        self.f.durchlauf()
        self.assertEqual(fb.lies(self.f.p["status"])["zustand"], "nicht_verbunden")
        s = self.anfordern("abschalten")                                      # ohne Code
        self.assertEqual(s["zustand"], "ausgeschaltet")
        self.assertFalse(self.a.aktiv)
        self.assertIn(["nft", "delete", "table", "inet", "emm_fernzugang"], self.a.befehle)

    def test_einschalten_braucht_wieder_den_code(self):
        self.einrichten()
        self.anfordern("abschalten")
        s = self.anfordern("einschalten", code="FALSCH-CODE")
        self.assertIn("letzter_fehler", s)
        self.assertFalse(self.a.aktiv)
        self.assertEqual(self.anfordern("einschalten", code=self.code)["zustand"], "verbinde")
        self.assertTrue(self.a.aktiv)

    def test_zuruecksetzen_loescht_alles_und_braucht_keinen_code(self):
        self.einrichten()
        s = self.anfordern("zuruecksetzen")
        self.assertEqual(s["zustand"], "aus")
        for k in ("konf", "schluessel", "antwort", "regeln", "instanz"):
            self.assertFalse(os.path.exists(self.f.f[k]), k)
        self.assertFalse(os.path.exists(self.f.p["beitritt"]))
        self.assertTrue(os.path.exists(self.f.f["code"]))                      # der Code bleibt: er gehört dem Pi

    def test_pakete_fehlen_und_internet_fehlt(self):
        self.programme = set()
        self.a.pakete_gehen = False
        s = self.anfordern("aktivieren", code=self.code, name="Haus Test")
        self.assertIn("lassen sich nicht installieren", s["letzter_fehler"])
        self.assertEqual(s["zustand"], "aus")
        self.a.pakete_gehen = True
        self.programme = {"wg", "nft"}
        self.assertEqual(self.anfordern("aktivieren", code=self.code, name="Haus Test")["zustand"], "schluessel_bereit")

    def test_protokoll_hat_zeiten_und_keine_geheimnisse(self):
        self.einrichten()
        self.anfordern("aktivieren", code="FALSCH-CODE", name="x y")
        p = open(self.f.p["protokoll"], encoding="utf-8").read()
        self.assertIn("aktiviert", p)
        self.assertIn("Antwortdatei eingespielt", p)
        self.assertIn("falscher Freigabecode", p)
        self.assertNotIn(PRIVAT, p)
        self.assertNotIn(self.code.replace("-", ""), p.replace("-", ""))

    def test_kaputte_oder_unbekannte_anforderung_stoert_nicht(self):
        os.makedirs(os.path.dirname(self.f.p["anforderung"]), exist_ok=True)
        with open(self.f.p["anforderung"], "w") as fh:
            fh.write("{kaputt")
        self.f.durchlauf()
        self.assertFalse(os.path.exists(self.f.p["anforderung"]))
        s = self.anfordern("zerstoere_alles")
        self.assertIn("letzter_fehler", s)

    def test_die_befehle_sind_fest_und_enthalten_nie_eingaben_der_oberflaeche(self):
        self.anfordern("aktivieren", code=self.code, name="Haus; rm -rf /")                      # Name ungültig
        self.anfordern("aktivieren", code=self.code, name="Haus Test")
        self.anfordern("antwort", code=self.code, text=antwort(Endpoint="vpn.example.org:51820"))
        for b in self.a.befehle:
            self.assertIn(b[0], ("wg", "systemctl", "nft", "apt-get"))
            for teil in b:
                self.assertNotIn("rm -rf", teil)
                self.assertNotIn("vpn.example.org", teil)


if __name__ == "__main__":
    unittest.main()
