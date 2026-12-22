"""Fernzugang für Betreuer (WireGuard): Dateiformate, Prüfregeln und die erzeugten Konfigurationen. Reine Funktionen, nichts hier verändert das System.

Modell (siehe `werkzeuge/installation/FERNZUGANG.md`): Der Pi baut den Tunnel nach außen auf, danach geht die Kommunikation nur vom Betreuer zum Pi.
Der Pi sieht weder andere Pis noch das Netz des Betreuers: Auf dem Pi sind als erlaubte Adressen nur einzelne Verwaltungsadressen eingetragen (Host-Adressen,
nie ein Netz und nie `0.0.0.0/0`), und die Firewall auf dem Tunnel lässt nur SSH und die Oberfläche von diesen Adressen herein und nur Antworten hinaus.
Der private Schlüssel entsteht auf dem Pi und verlässt ihn nie; die Beitrittsdatei enthält nur den öffentlichen.

Beitrittsdatei (Pi -> Betreuer)            Antwortdatei (Betreuer -> Pi), je eine Angabe pro Zeile
  EMM-Fernzugang-Beitritt 1                  EMM-Fernzugang-Antwort 1
  Instanz: <zufällige Kennung>               Server-Schluessel: <öffentlicher Schlüssel des Servers>
  Name: <Name der Instanz>                   Endpoint: <Host:Port des Servers>
  Oeffentlicher-Schluessel: <Schlüssel>      Adresse: <Tunnel-Adresse dieses Pi, als /32>
                                             Erlaubt: <Verwaltungsadresse(n), je als /32, mit Komma getrennt>
                                             Preshared: <optional>
                                             SSH-Benutzer: <Benutzer auf dem Pi, optional>
                                             SSH-Schluessel-1 ... -4: <öffentlicher SSH-Schlüssel eines Rechners des Betreuers, optional>

Die SSH-Zeilen sind gemeinsam optional: Mit ihnen trägt der Pi die Schlüssel für den genannten Benutzer ein, nur zulässig von den Verwaltungsadressen, und entfernt sie
beim Ausschalten wieder. Es werden keine Passwörter übertragen.
"""
import ipaddress
import re

KOPF_BEITRITT = "EMM-Fernzugang-Beitritt 1"
KOPF_ANTWORT = "EMM-Fernzugang-Antwort 1"
SCHNITTSTELLE = "emm0"
MAX_ERLAUBT = 4
MAX_SSH = 4
MAX_TEXT = 4096
SCHLUESSEL = re.compile(r"^[A-Za-z0-9+/]{43}=$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$")
KENNUNG = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
BENUTZER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
SSH_SCHLUESSEL = re.compile(r"^(ssh-ed25519|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|ssh-rsa) ([A-Za-z0-9+/]{40,800}={0,2})(?: ([A-Za-z0-9._@-]{1,40}))?$")
MARKE = "emm-fernzugang-"                                                  # Kennzeichen im Kommentar der eingetragenen Schlüssel, damit EMM nur seine eigenen entfernt
HOST = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")


class FernzugangFehler(ValueError):
    pass


def _zeilen(text, kopf):
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise FernzugangFehler("Der Text ist zu lang oder ungültig")
    z = [x.strip() for x in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if x.strip()]
    if not z or z[0] != kopf:
        raise FernzugangFehler("Das ist keine passende Datei (erste Zeile muss „%s“ lauten)" % kopf)
    erg = {}
    for x in z[1:]:
        if ":" not in x:
            raise FernzugangFehler("Zeile ohne Doppelpunkt: %s" % x[:40])
        k, v = x.split(":", 1)
        k, v = k.strip(), v.strip()
        if k in erg:
            raise FernzugangFehler("Angabe doppelt: %s" % k[:40])
        erg[k] = v
    return erg


def schluessel_pruefen(wert, was="Schlüssel"):
    if not isinstance(wert, str) or not SCHLUESSEL.match(wert):
        raise FernzugangFehler("%s ist kein gültiger WireGuard-Schlüssel (44 Zeichen, Base64)" % was)
    return wert


def name_pruefen(name):
    if not isinstance(name, str) or not NAME.match(name.strip()):
        raise FernzugangFehler("Der Name darf nur Buchstaben, Ziffern, Leerzeichen, Punkt, Binde- und Unterstrich enthalten (höchstens 40 Zeichen)")
    return name.strip()


def beitritt_text(instanz, name, oeffentlicher_schluessel):
    """Text der Beitrittsdatei. Enthält nur Nichtgeheimes."""
    if not isinstance(instanz, str) or not KENNUNG.match(instanz):
        raise FernzugangFehler("Ungültige Instanzkennung")
    return "%s\nInstanz: %s\nName: %s\nOeffentlicher-Schluessel: %s\n" % (KOPF_BEITRITT, instanz, name_pruefen(name), schluessel_pruefen(oeffentlicher_schluessel, "Der öffentliche Schlüssel"))


def beitritt_lesen(text):
    """Liest eine Beitrittsdatei (für den Betreuer-Server oder zur Kontrolle)."""
    d = _zeilen(text, KOPF_BEITRITT)
    for k in ("Instanz", "Name", "Oeffentlicher-Schluessel"):
        if k not in d:
            raise FernzugangFehler("Es fehlt die Angabe „%s“" % k)
    if set(d) - {"Instanz", "Name", "Oeffentlicher-Schluessel"}:
        raise FernzugangFehler("Unbekannte Angabe in der Beitrittsdatei")
    if not KENNUNG.match(d["Instanz"]):
        raise FernzugangFehler("Ungültige Instanzkennung")
    return {"instanz": d["Instanz"], "name": name_pruefen(d["Name"]), "oeffentlicher_schluessel": schluessel_pruefen(d["Oeffentlicher-Schluessel"], "Der öffentliche Schlüssel")}


def _endpoint(wert):
    if wert.startswith("["):                                              # [IPv6]:Port
        m = re.match(r"^\[([0-9A-Fa-f:.]+)\]:(\d{1,5})$", wert)
        if not m:
            raise FernzugangFehler("Endpoint ungültig (Form: Host:Port)")
        host, port = m.group(1), m.group(2)
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise FernzugangFehler("Endpoint ungültig (IPv6-Adresse)")
    else:
        if wert.count(":") != 1:
            raise FernzugangFehler("Endpoint ungültig (Form: Host:Port)")
        host, port = wert.split(":")
        if not HOST.match(host):
            raise FernzugangFehler("Endpoint ungültig (Rechnername oder Adresse)")
    if not (port.isdigit() and 1 <= int(port) <= 65535):
        raise FernzugangFehler("Endpoint ungültig (Port 1 bis 65535)")
    return wert


def _host_adresse(wert, was):
    """Eine einzelne Adresse als /32 (IPv4) oder /128 (IPv6); ein Netz wird abgelehnt."""
    try:
        n = ipaddress.ip_network(wert, strict=True)
    except ValueError:
        raise FernzugangFehler("%s ist keine gültige Adresse (Form 198.51.100.5/32)" % was)
    if n.prefixlen != n.max_prefixlen:
        raise FernzugangFehler("%s muss eine einzelne Adresse sein (/%d), kein Netz: so kann der Pi nichts anderes im Tunnelnetz erreichen" % (was, n.max_prefixlen))
    if n.network_address.is_unspecified or n.network_address.is_loopback or n.network_address.is_multicast:
        raise FernzugangFehler("%s ist nicht zulässig" % was)
    return str(n)


def antwort_lesen(text):
    """Prüft eine Antwortdatei streng und gibt die Angaben zurück. Zu weite erlaubte Adressen (ein Netz, `0.0.0.0/0`) werden **abgelehnt**."""
    d = _zeilen(text, KOPF_ANTWORT)
    erlaubt_keys = {"Server-Schluessel", "Endpoint", "Adresse", "Erlaubt", "Preshared", "SSH-Benutzer"} | {"SSH-Schluessel-%d" % i for i in range(1, MAX_SSH + 1)}
    if set(d) - erlaubt_keys:
        raise FernzugangFehler("Unbekannte Angabe: %s" % sorted(set(d) - erlaubt_keys)[0][:40])
    for k in ("Server-Schluessel", "Endpoint", "Adresse", "Erlaubt"):
        if not d.get(k):
            raise FernzugangFehler("Es fehlt die Angabe „%s“" % k)
    erlaubt = [x.strip() for x in d["Erlaubt"].split(",") if x.strip()]
    if not 1 <= len(erlaubt) <= MAX_ERLAUBT:
        raise FernzugangFehler("Erlaubt: 1 bis %d Verwaltungsadressen" % MAX_ERLAUBT)
    erlaubt = [_host_adresse(x, "Erlaubte Adresse „%s“" % x[:40]) for x in erlaubt]
    if len(set(erlaubt)) != len(erlaubt):
        raise FernzugangFehler("Erlaubt: eine Adresse steht doppelt")
    adresse = _host_adresse(d["Adresse"], "Die Tunnel-Adresse des Pi")
    if adresse in erlaubt:
        raise FernzugangFehler("Die Tunnel-Adresse des Pi darf nicht zugleich eine Verwaltungsadresse sein")
    erg = {"server_schluessel": schluessel_pruefen(d["Server-Schluessel"], "Der Schlüssel des Servers"), "endpoint": _endpoint(d["Endpoint"]), "adresse": adresse, "erlaubt": erlaubt,
           "preshared": None}
    if d.get("Preshared"):
        erg["preshared"] = schluessel_pruefen(d["Preshared"], "Der Preshared-Schlüssel")
    erg["ssh_benutzer"], erg["ssh_schluessel"] = _ssh_lesen(d)
    return erg


def _ssh_lesen(d):
    """SSH-Benutzer und Schlüssel (alles oder nichts). Gibt (None, []) zurück, wenn keine SSH-Zeilen da sind."""
    benutzer = d.get("SSH-Benutzer")
    namen = ["SSH-Schluessel-%d" % i for i in range(1, MAX_SSH + 1) if d.get("SSH-Schluessel-%d" % i)]
    if not benutzer and not namen:
        return None, []
    if not benutzer or not namen:
        raise FernzugangFehler("SSH: Benutzer und mindestens ein Schlüssel gehören zusammen (SSH-Benutzer und SSH-Schluessel-1)")
    if not BENUTZER.match(benutzer):
        raise FernzugangFehler("SSH-Benutzer „%s“ ist ungültig" % benutzer[:40])
    erg, gesehen = [], set()
    for n in namen:
        m = SSH_SCHLUESSEL.match(d[n])
        if not m:
            raise FernzugangFehler("%s ist kein gültiger öffentlicher SSH-Schlüssel (ssh-ed25519, ecdsa oder ssh-rsa, ohne Optionen)" % n)
        if m.group(2) in gesehen:
            raise FernzugangFehler("%s: derselbe Schlüssel steht doppelt" % n)
        gesehen.add(m.group(2))
        erg.append({"typ": m.group(1), "schluessel": m.group(2), "kommentar": m.group(3) or "betreuer-%s" % n[-1]})
    return benutzer, erg


def ssh_zeilen(a):
    """Die Zeilen für `authorized_keys`: nur von den Verwaltungsadressen, mit Kennzeichen zum späteren Entfernen."""
    quellen = ",".join(x.split("/")[0] for x in a["erlaubt"])
    return ['from="%s" %s %s %s%s' % (quellen, k["typ"], k["schluessel"], MARKE, k["kommentar"]) for k in a.get("ssh_schluessel") or []]


def beschreibung(a):
    """Der Inhalt einer geprüften Antwortdatei in verständlichen Worten (für die Bestätigung in der Oberfläche)."""
    t = ("Der Pi verbindet sich mit %s und bekommt im Tunnel die Adresse %s. Zugreifen dürfen nur: %s (SSH und die EMM-Oberfläche). "
         "Der Pi selbst kann im Tunnel nichts anderes erreichen." % (a["endpoint"], a["adresse"].split("/")[0], ", ".join(x.split("/")[0] for x in a["erlaubt"])))
    if a.get("ssh_schluessel"):
        t += (" Zusätzlich dürfen sich %d Rechner (%s) per SSH-Schlüssel als Benutzer „%s“ anmelden, nur von diesen Adressen und nur, solange der Fernzugang eingeschaltet ist."
              % (len(a["ssh_schluessel"]), ", ".join(k["kommentar"] for k in a["ssh_schluessel"]), a["ssh_benutzer"]))
    return t


def wg_konfiguration(privater_schluessel, a, regeldatei, schnittstelle=SCHNITTSTELLE):
    """Inhalt der wg-quick-Datei. Der private Schlüssel steht nur hier (Datei mit Rechten 600, Eigentümer root). Es gibt keine Standardroute (`Table` bleibt Vorgabe,
    es werden nur Host-Routen zu den erlaubten Adressen gesetzt)."""
    schluessel_pruefen(privater_schluessel, "Der private Schlüssel")
    z = ["[Interface]", "PrivateKey = %s" % privater_schluessel, "Address = %s" % a["adresse"],
         "PostUp = nft -f %s" % regeldatei, "PostDown = nft delete table inet emm_fernzugang || true",
         "", "[Peer]", "PublicKey = %s" % a["server_schluessel"]]
    if a.get("preshared"):
        z.append("PresharedKey = %s" % a["preshared"])
    z += ["Endpoint = %s" % a["endpoint"], "AllowedIPs = %s" % ", ".join(a["erlaubt"]), "PersistentKeepalive = 25", ""]
    return "\n".join(z)


def firewall_regeln(a, gui_port=80, ssh_port=22, schnittstelle=SCHNITTSTELLE):
    """nftables-Regeln für den Tunnel: herein nur SSH und Oberfläche von den Verwaltungsadressen und Antworten darauf, hinaus nur Antworten, keine Weiterleitung."""
    v4 = [x for x in a["erlaubt"] if ":" not in x]
    v6 = [x for x in a["erlaubt"] if ":" in x]
    herein = []
    if v4:
        herein.append("    iifname \"%s\" ip saddr { %s } tcp dport { %d, %d } ct state new accept" % (schnittstelle, ", ".join(v4), ssh_port, gui_port))
    if v6:
        herein.append("    iifname \"%s\" ip6 saddr { %s } tcp dport { %d, %d } ct state new accept" % (schnittstelle, ", ".join(v6), ssh_port, gui_port))
    z = ["table inet emm_fernzugang {",
         "  chain eingang {", "    type filter hook input priority -10; policy accept;",
         "    iifname \"%s\" ct state established,related accept" % schnittstelle] + herein + [
         "    iifname \"%s\" drop" % schnittstelle, "  }",
         "  chain ausgang {", "    type filter hook output priority -10; policy accept;",
         "    oifname \"%s\" ct state established,related accept" % schnittstelle,
         "    oifname \"%s\" drop" % schnittstelle, "  }",
         "  chain weiter {", "    type filter hook forward priority -10; policy accept;",
         "    iifname \"%s\" drop" % schnittstelle, "    oifname \"%s\" drop" % schnittstelle, "  }",
         "}", ""]
    return "\n".join(z)
