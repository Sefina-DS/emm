import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import fernzugang as fz

K1 = "A" * 43 + "="
K2 = "B" * 43 + "="
K3 = "C" * 43 + "="
ID = "123e4567-e89b-42d3-a456-426614174000"


def antwort(**ueber):
    z = {"Server-Schluessel": K2, "Endpoint": "vpn.example.org:51820", "Adresse": "198.51.100.23/32", "Erlaubt": "198.51.100.2/32"}
    z.update(ueber)
    return fz.KOPF_ANTWORT + "\n" + "\n".join("%s: %s" % (k, v) for k, v in z.items() if v is not None) + "\n"


class Beitritt(unittest.TestCase):
    def test_hin_und_zurueck_ohne_geheimes(self):
        t = fz.beitritt_text(ID, "Haus Mustermann", K1)
        self.assertEqual(fz.beitritt_lesen(t), {"instanz": ID, "name": "Haus Mustermann", "oeffentlicher_schluessel": K1})
        self.assertNotIn("PrivateKey", t)

    def test_ungueltiges(self):
        for args in ((ID, "x" * 41, K1), (ID, "ok", "kurz"), ("keine-kennung", "ok", K1), (ID, "", K1), (ID, "a\nb", K1)):
            with self.assertRaises(fz.FernzugangFehler):
                fz.beitritt_text(*args)
        for t in ("", "irgendwas", fz.KOPF_BEITRITT + "\nInstanz: " + ID, fz.KOPF_BEITRITT + "\nInstanz: %s\nName: a\nOeffentlicher-Schluessel: %s\nZusatz: x\n" % (ID, K1)):
            with self.assertRaises(fz.FernzugangFehler):
                fz.beitritt_lesen(t)


class Antwort(unittest.TestCase):
    def test_gueltige_antwort(self):
        a = fz.antwort_lesen(antwort(Erlaubt="198.51.100.2/32, 198.51.100.3/32", Preshared=K3))
        self.assertEqual(a["erlaubt"], ["198.51.100.2/32", "198.51.100.3/32"])
        self.assertEqual((a["adresse"], a["endpoint"], a["preshared"]), ("198.51.100.23/32", "vpn.example.org:51820", K3))
        self.assertIsNone(fz.antwort_lesen(antwort())["preshared"])
        self.assertIsNotNone(fz.antwort_lesen(antwort().replace("\n", "\r\n")))                   # Dateien von Windows
        self.assertEqual(fz.antwort_lesen(antwort(Endpoint="[2001:db8::1]:51820"))["endpoint"], "[2001:db8::1]:51820")
        self.assertEqual(fz.antwort_lesen(antwort(Endpoint="192.0.2.7:51820"))["endpoint"], "192.0.2.7:51820")

    def test_zu_weite_erlaubte_adressen_werden_abgelehnt(self):
        for erlaubt in ("0.0.0.0/0", "::/0", "198.51.100.0/24", "198.51.100.2/31", "198.51.100.2/32, 203.0.113.0/24", "198.51.100.2/32, 198.51.100.2/32", "127.0.0.1/32", "224.0.0.1/32", "",
                        "198.51.100.2/32, 198.51.100.3/32, 198.51.100.4/32, 198.51.100.5/32, 198.51.100.6/32"):
            with self.assertRaises(fz.FernzugangFehler, msg=erlaubt):
                fz.antwort_lesen(antwort(Erlaubt=erlaubt))

    def test_weitere_fehler(self):
        for ueber in ({"Adresse": "198.51.100.0/24"}, {"Adresse": "198.51.100.2/32"}, {"Server-Schluessel": "zukurz"}, {"Preshared": "nein"}, {"Endpoint": "kein port"}, {"Endpoint": "host:0"},
                      {"Endpoint": "host:70000"}, {"Endpoint": "a b:51820"}, {"Endpoint": "host:1:2"}, {"Endpoint": "[nichtipv6]:51820"}, {"Endpoint": None}, {"Unbekannt": "x"}):
            with self.assertRaises(fz.FernzugangFehler, msg=str(ueber)):
                fz.antwort_lesen(antwort(**ueber))
        for t in ("", "x" * 5000, fz.KOPF_ANTWORT + "\nohne doppelpunkt", antwort() + "Endpoint: noch.einer:1\n", None, 5):
            with self.assertRaises(fz.FernzugangFehler):
                fz.antwort_lesen(t)

    def test_beschreibung_nennt_wer_zugreifen_darf(self):
        t = fz.beschreibung(fz.antwort_lesen(antwort()))
        self.assertIn("vpn.example.org:51820", t)
        self.assertIn("198.51.100.2", t)
        self.assertIn("nichts anderes", t)


class Konfiguration(unittest.TestCase):
    def setUp(self):
        self.a = fz.antwort_lesen(antwort(Erlaubt="198.51.100.2/32, 2001:db8::2/128", Preshared=K3))

    def test_wg_konfiguration_ohne_standardroute(self):
        c = fz.wg_konfiguration(K1, self.a, "/etc/emm/fernzugang/regeln.nft")
        self.assertIn("AllowedIPs = 198.51.100.2/32, 2001:db8::2/128", c)
        self.assertIn("PersistentKeepalive = 25", c)
        self.assertIn("PresharedKey = " + K3, c)
        self.assertNotIn("0.0.0.0/0", c)
        self.assertNotIn("Table", c)
        self.assertIn("Address = 198.51.100.23/32", c)
        with self.assertRaises(fz.FernzugangFehler):
            fz.wg_konfiguration("kein-schluessel", self.a, "x")

    def test_firewall_nur_ssh_und_oberflaeche_herein_nur_antworten_hinaus(self):
        r = fz.firewall_regeln(self.a, gui_port=8080)
        self.assertIn("ip saddr { 198.51.100.2/32 } tcp dport { 22, 8080 } ct state new accept", r)
        self.assertIn("ip6 saddr { 2001:db8::2/128 } tcp dport { 22, 8080 }", r)
        self.assertIn('oifname "emm0" ct state established,related accept', r)
        self.assertIn('oifname "emm0" drop', r)
        self.assertIn('iifname "emm0" drop', r)
        self.assertIn("hook forward", r)                                                       # keine Weiterleitung in oder aus dem Tunnel
        self.assertEqual(r.count("table inet emm_fernzugang"), 1)


SSHK = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


class SshZeilen(unittest.TestCase):
    def antwort(self, *extra):
        k = "A" * 43 + "="
        return "\n".join([fz.KOPF_ANTWORT, "Server-Schluessel: " + k, "Endpoint: 192.0.2.1:51820", "Adresse: 198.51.100.5/32", "Erlaubt: 198.51.100.1/32, 198.51.100.2/32"] + list(extra)) + "\n"

    def test_ohne_ssh_zeilen_wie_bisher(self):
        a = fz.antwort_lesen(self.antwort())
        self.assertEqual((a["ssh_benutzer"], a["ssh_schluessel"]), (None, []))
        self.assertNotIn("SSH-Schl", fz.beschreibung(a))

    def test_ein_und_zwei_schluessel(self):
        a = fz.antwort_lesen(self.antwort("SSH-Benutzer: root", "SSH-Schluessel-1: " + SSHK))
        self.assertEqual(a["ssh_schluessel"][0]["kommentar"], "betreuer-1")
        z = fz.ssh_zeilen(a)
        self.assertEqual(len(z), 1)
        self.assertTrue(z[0].startswith('from="198.51.100.1,198.51.100.2" ssh-ed25519 '))
        self.assertTrue(z[0].endswith(" " + fz.MARKE + "betreuer-1"))
        a = fz.antwort_lesen(self.antwort("SSH-Benutzer: admin", "SSH-Schluessel-1: " + SSHK + " desktop", "SSH-Schluessel-2: " + SSHK.replace("IOMq", "IOMr") + " laptop"))
        self.assertEqual([k["kommentar"] for k in a["ssh_schluessel"]], ["desktop", "laptop"])
        self.assertIn("desktop, laptop", fz.beschreibung(a))
        self.assertIn("„admin“", fz.beschreibung(a))

    def test_ungueltiges_wird_abgelehnt(self):
        for extra in (("SSH-Benutzer: root",), ("SSH-Schluessel-1: " + SSHK,), ("SSH-Benutzer: Root;x", "SSH-Schluessel-1: " + SSHK),
                      ("SSH-Benutzer: root", "SSH-Schluessel-1: command=\"id\" " + SSHK), ("SSH-Benutzer: root", "SSH-Schluessel-1: ssh-dss AAAA"),
                      ("SSH-Benutzer: root", "SSH-Schluessel-1: " + SSHK, "SSH-Schluessel-2: " + SSHK),
                      ("SSH-Benutzer: root", "SSH-Schluessel-5: " + SSHK), ("SSH-Benutzer: root", "SSH-Schluessel-1: " + SSHK + " a b")):
            with self.assertRaises(fz.FernzugangFehler, msg=str(extra)):
                fz.antwort_lesen(self.antwort(*extra))


if __name__ == "__main__":
    unittest.main()
