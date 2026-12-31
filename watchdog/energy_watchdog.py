#!/usr/bin/env python3
"""Energy-Watchdog: überwacht Datenträger, Netzwerk und Fernzugang (Tunnel) des Pi und greift in Stufen ein.

Ersetzt die früheren Einzelskripte für Datenträger, WLAN und Tunnel. Gleich geblieben sind die Prüfungen und
Stufen; neu sind ein gemeinsames Neustart-Budget (ein Zähler für alle), eine Konfiguration, die in der Oberfläche eingestellt wird
(`/etc/energy-watchdog/einstellungen.json`, wird bei jedem Durchlauf neu gelesen) und eine Zustandsdatei für die Oberfläche.

Prüfungen:
  daten   Datenträger eingehängt, nicht nur lesbar, Schreib-/Lesetest. Defekt über `ausfall_s`: Neustart.
  daten2  Ein weiterer Datenträger, gleiche Prüfung (Standard: aus).
  sd      Systemlaufwerk (SD-Karte): nicht nur lesbar, Schreib-/Lesetest im Prüfordner, Warnung bei knappem Platz (Standard: aus).
  lan     Wie wlan, für die Kabel-Schnittstelle (Standard: aus).
  wlan    Gateway antwortet. Stufe 1 WLAN neu verbinden, Stufe 2 NetworkManager neu starten, dann Wiederholung, nach `neustart_nach_s` Neustart.
  tunnel  Alter des letzten WireGuard-Handshakes. DynDNS neu auflösen, Tunnel neu starten, zuletzt Neustart. Greift nur ein, wenn das Gateway
          antwortet (sonst ist das WLAN zuständig) und die Uhr per NTP gestellt ist.
Der Watchdog läuft überall als root (Neustart, NetworkManager, WireGuard). Jede Prüfung hat in den Einstellungen einen eigenen Schalter.
Alle Zeiten messen mit der monotonen Uhr (der Pi hat keine Echtzeituhr). Zähler und Zustand liegen auf der SD-Karte, nie auf dem Datenstick.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
for _p in (os.environ.get("ENERGY_WATCHDOG_LIB"), os.environ.get("EMM_PFAD"), "/opt/emm", os.path.join(HIER, "..", "regler")):
    if _p and os.path.isdir(os.path.join(_p, "emm")):
        sys.path.insert(0, _p)
        break
from emm.betrieb import watchdog_konfig as K        # noqa: E402
from emm.kern import speicherorte, zeitabgleich      # noqa: E402

ZUSTANDSDIR = os.environ.get("ENERGY_WATCHDOG_STATE", "/var/lib/energy-watchdog")
LOGDATEI = os.path.join(ZUSTANDSDIR, "watchdog.log")
PRUEFUNGEN = ("daten", "daten2", "sd", "wlan", "lan", "tunnel")
HART_NACH_S = 180.0                     # hängt der Neustart, wird er nach so langer Zeit erzwungen
ZUSTAND_ALLE_S = 60.0
SD_SCHREIBPROBE_S = 3600.0              # so selten wird die Karte zur Probe beschrieben; „nur lesbar eingehängt“ wird bei jedem Durchgang geprüft
ZELLEN_ZUSAMMEN_S = 600.0               # Wechsel der WLAN-Funkzelle werden so lange gesammelt und als eine Zeile protokolliert


class System:
    """Alle Zugriffe auf das System. In den Tests durch eine Attrappe ersetzt."""

    sd_probe = None                                   # Zeit der letzten gelungenen Schreibprobe auf der Karte

    def __init__(self):
        self.scan_fehler = False
        self.letzte_zelle = ""
        self.wechsel = 0
        self.wechsel_seit = None

    # --- Grundlagen
    def uhr(self):
        return time.monotonic()

    def uptime(self):
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])

    def schlafen(self, s):
        time.sleep(s)

    def _aus(self, cmd, timeout=10):
        """Ausgabe (stdout) oder None bei Fehler/Zeitüberschreitung."""
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout if r.returncode == 0 else None

    def ausfuehren(self, cmd, timeout=60):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def log(self, text):
        try:
            subprocess.run(["logger", "-t", "energy-watchdog", "--", text], timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            os.makedirs(ZUSTANDSDIR, exist_ok=True)
            with open(LOGDATEI, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%F %T"), text))
        except OSError:
            pass

    def neustart(self, hart=False):
        subprocess.run(["sync"], timeout=20)
        subprocess.run(["systemctl", "reboot", "-ff"] if hart else ["systemctl", "reboot"], timeout=30)

    def melde(self, text):
        """systemd-Benachrichtigung (READY=1, WATCHDOG=1), wenn der Dienst unter systemd mit Type=notify läuft."""
        pfad = os.environ.get("NOTIFY_SOCKET")
        if not pfad:
            return
        import socket
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.sendto(text.encode(), "\0" + pfad[1:] if pfad.startswith("@") else pfad)
        except OSError:
            pass

    # --- Prüfungen
    def daten_pruefen(self, pfad):
        """Leer = in Ordnung, sonst der Grund."""
        if not self.ausfuehren(["mountpoint", "-q", pfad], 10):
            return "nicht eingehängt" if self.in_fstab(pfad) else ""      # ohne Eintrag ist hier kein Datenträger vorgesehen: nie deswegen neu starten
        opts = (self._aus(["findmnt", "-no", "OPTIONS", pfad]) or "").strip().split(",")
        if "ro" in opts or "emergency_ro" in opts:
            return "nur lesbar eingehängt (%s)" % ",".join(opts)
        t = pfad.rstrip("/") + "/.daten-watchdog"
        if not self.ausfuehren(["timeout", "8", "sh", "-c", 'date +%s > "$1"', "sh", t], 12):
            return "Schreibtest fehlgeschlagen"
        v = self._aus(["timeout", "8", "cat", t], 12)
        return "" if v and v.strip() else "Lesetest fehlgeschlagen"

    def in_fstab(self, pfad, fstab="/etc/fstab"):
        try:
            with open(fstab, encoding="utf-8") as f:
                return any(z.split()[1:2] == [pfad.rstrip("/")] for z in f if not z.lstrip().startswith("#"))
        except OSError:
            return True                                                  # im Zweifel wie bisher prüfen

    def sd_pruefen(self, pfad, min_frei_mb):
        """(Grund, Warnung). Grund leer = in Ordnung (Neustart-relevant), Warnung nur bei knappem Platz."""
        if not os.path.isdir(pfad):
            return "Prüfordner %s nicht vorhanden" % pfad, ""
        opts = (self._aus(["findmnt", "-no", "OPTIONS", "-T", pfad]) or "").strip().split(",")
        if "ro" in opts or "emergency_ro" in opts:
            return "nur lesbar eingehängt (%s)" % ",".join(opts), ""
        if self.sd_probe is None or self.uhr() - self.sd_probe >= SD_SCHREIBPROBE_S:
            t = pfad.rstrip("/") + "/.sd-watchdog"
            self.sd_probe = None                      # nach einem Fehler bei jedem Durchgang erneut, bis es wieder klappt
            if not self.ausfuehren(["timeout", "8", "sh", "-c", 'date +%s > "$1" && sync "$1"', "sh", t], 12):
                return "Schreibtest fehlgeschlagen", ""
            v = self._aus(["timeout", "8", "cat", t], 12)
            if not (v and v.strip()):
                return "Lesetest fehlgeschlagen", ""
            self.sd_probe = self.uhr()
        try:
            frei_mb = shutil.disk_usage(pfad).free / 1e6
        except OSError:
            return "", ""
        return "", ("nur noch %d MB frei" % frei_mb) if frei_mb < min_frei_mb else ""

    def gateway(self, ziel=""):
        if not ziel:
            r = self._aus(["ip", "-4", "route", "show", "default"]) or ""
            teile = r.split()
            ziel = teile[2] if len(teile) > 2 else ""
        return bool(ziel) and self.ausfuehren(["ping", "-c", "2", "-W", "2", "-q", ziel], 12)

    def ntp_ok(self):
        return zeitabgleich.synchron(fragen=lambda: self._aus(["timedatectl", "show", "-p", "NTPSynchronized", "--value"]))

    def tunnel_alter(self, iface):
        """Sekunden seit dem letzten Handshake; ohne Handshake oder bei Uhrsprung die Uptime."""
        up = int(self.uptime())
        out = (self._aus(["wg", "show", iface, "latest-handshakes"]) or "").split()
        hs = int(out[1]) if len(out) > 1 and out[1].isdigit() else 0
        if hs == 0:
            return up
        alter = int(time.time()) - hs
        return up if alter < 0 or alter > up else alter

    def tunnel_dns(self, iface, trocken):
        """DynDNS-Name neu auflösen, bei geänderter IP den Endpoint setzen. Rückgabe: Meldungen."""
        try:
            with open("/etc/wireguard/%s.conf" % iface, encoding="utf-8") as f:
                zeilen = [z for z in f if z.strip().startswith("Endpoint")]
        except OSError:
            return ["Endpoint-Konfiguration nicht lesbar"]
        if not zeilen:
            return ["Kein Endpoint in der Konfiguration"]
        ep = zeilen[0].split("=", 1)[1].strip()
        host, _, port = ep.rpartition(":")
        aus = (self._aus(["getent", "ahostsv4", host]) or "").split()
        if not aus:
            return ["DynDNS-Name %s nicht auflösbar" % host]
        ip = aus[0]
        akt = (self._aus(["wg", "show", iface, "endpoints"]) or "").split()
        akt = akt[1] if len(akt) > 1 else ""
        if akt == "%s:%s" % (ip, port):
            return ["DynDNS-Name löst weiter zu %s auf (Endpoint unverändert), Handshake bleibt aus." % ip]
        peer = ((self._aus(["wg", "show", iface, "peers"]) or "").split() or [""])[0]
        if trocken:
            return ["Endpoint hat sich geändert: %s -> %s:%s (%s). [TROCKENLAUF] nichts gesetzt." % (akt, ip, port, host)]
        self.ausfuehren(["wg", "set", iface, "peer", peer, "endpoint", "%s:%s" % (ip, port)], 15)
        return ["Endpoint hat sich geändert: %s -> %s:%s (%s). Neuer Endpoint gesetzt." % (akt, ip, port, host)]

    def zelle(self, iface):
        out = self._aus(["nmcli", "-t", "-f", "ACTIVE,SSID,BSSID,CHAN,SIGNAL", "dev", "wifi", "list", "--rescan", "no"]) or ""
        return next((z for z in out.splitlines() if z.startswith("yes")), "")

    def diagnose(self, iface):
        st = (self._aus(["nmcli", "-t", "-f", "GENERAL.STATE,GENERAL.REASON", "dev", "show", iface]) or "").replace("\n", " ")
        uv = (self._aus(["journalctl", "-k", "-b", "--no-pager", "-q"], 20) or "").lower().count("undervoltage")
        return "Status: %s| Unterspannungs-Meldungen seit Boot: %d" % (st or "unbekannt", uv)

    def wlan_beobachten(self, iface):
        """Nur Beobachtung: Scan-Fehler und Funkzellenwechsel. Rückgabe: Meldungen."""
        meld = []
        j = self._aus(["journalctl", "-t", "wpa_supplicant", "--since", "-90s", "-q", "--no-pager"], 20) or ""
        n = j.count("SCAN-FAILED")
        ap = self.zelle(iface)
        if n >= 10 and not self.scan_fehler:
            self.scan_fehler = True
            meld.append("WLAN-Beobachtung: %d Scan-Fehler in 90 s. Funkzelle: %s. Verbindung steht, Scannen und Roaming sind blockiert. Nur protokolliert." % (n, ap or "unbekannt"))
        elif n == 0 and self.scan_fehler:
            self.scan_fehler = False
            meld.append("WLAN-Beobachtung: Scan-Fehler vorbei. Funkzelle: %s." % (ap or "unbekannt"))
        m = re.search(r"((?:[0-9A-Fa-f]{2}\\:){5}[0-9A-Fa-f]{2})", ap)
        bssid = m.group(1).replace("\\", "") if m else ""
        if bssid and self.letzte_zelle and bssid != self.letzte_zelle:
            self.wechsel += 1
        if bssid:
            self.letzte_zelle = bssid
        jetzt = self.uhr()
        if self.wechsel_seit is None:
            self.wechsel_seit = jetzt
        elif jetzt - self.wechsel_seit >= ZELLEN_ZUSAMMEN_S:
            if self.wechsel:
                meld.append("WLAN-Beobachtung: %d Funkzellenwechsel in %d min. Aktuell: %s." % (self.wechsel, round((jetzt - self.wechsel_seit) / 60), ap or "unbekannt"))
            self.wechsel, self.wechsel_seit = 0, jetzt
        return meld


def _schreibe(pfad, daten):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(daten, f, ensure_ascii=False)
    speicherorte.ersetze(tmp, pfad)


class Waechter:
    def __init__(self, laden, sysm, zdir=ZUSTANDSDIR, wall=time.time):
        self.laden, self.s, self.zdir, self.wall = laden, sysm, zdir, wall
        self.k = laden()
        self.zust = {n: {"aktiv": True, "ok": True, "grund": "", "seit": None, "seit_wall": None, "gemeldet": False, "ausfaelle": 0} for n in PRUEFUNGEN}
        self.stufe = {n: {} for n in PRUEFUNGEN}
        self.naechste = {n: 0.0 for n in PRUEFUNGEN}
        self.neustarts = self._lies_zaehler()
        self.ok_seit = sysm.uhr()
        self.angefordert = None
        self.hart_gemeldet = False
        self.zuletzt_zustand = -1e9
        self.letzter_neustart = self._lies_json("letzter_neustart.json")
        self.cfg_stand = None
        self.beobachtet = -1e9
        if os.path.exists(os.path.join(zdir, "neustart-durch-watchdog")):
            self.log("Dieser Boot wurde vom Watchdog ausgelöst (bisher %d Neustart(s) ohne Erfolg)." % self.neustarts)
            try:
                os.remove(os.path.join(zdir, "neustart-durch-watchdog"))
            except OSError:
                pass

    # --- Hilfen
    def log(self, text):
        self.s.log(text)

    def _lies_json(self, name):
        try:
            with open(os.path.join(self.zdir, name), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _lies_zaehler(self):
        try:
            with open(os.path.join(self.zdir, "neustarts")) as f:
                return int(f.read().strip() or 0)
        except (OSError, ValueError):
            return 0

    def _setze_zaehler(self, n):
        self.neustarts = n
        os.makedirs(self.zdir, exist_ok=True)
        with open(os.path.join(self.zdir, "neustarts"), "w") as f:
            f.write(str(n))
            f.flush()
            os.fsync(f.fileno())                       # der Zähler schützt vor Neustart-Schleifen: sofort auf die Karte

    @property
    def trocken(self):
        return bool(self.k["allgemein"]["trockenlauf"])

    def _tun(self, cmd, timeout=60):
        """Führt einen Befehl aus, im Trockenlauf nur protokolliert."""
        if self.trocken:
            self.log("[TROCKENLAUF] würde ausführen: %s" % " ".join(cmd))
            return True
        return self.s.ausfuehren(cmd, timeout)

    def _neue_konfig(self):
        try:
            neu = self.laden()
        except Exception as e:            # die Konfiguration darf den Watchdog nie stoppen
            self.log("Einstellungen nicht lesbar (%s), bisherige gelten weiter." % type(e).__name__)
            return
        if neu != self.k:
            if self.k["allgemein"] != neu["allgemein"] or any(self.k[n] != neu[n] for n in PRUEFUNGEN):
                self.log("Einstellungen geändert und übernommen.")
            self.k = neu

    # --- Zustand einer Prüfung
    def _bewerte(self, n, now, grund, einheit):
        """Hält Beginn und Ende eines Ausfalls fest. Rückgabe: Dauer des laufenden Ausfalls in s oder None."""
        z = self.zust[n]
        z["aktiv"] = True
        z["grund"] = grund
        if not grund:
            if z["seit"] is not None:
                self.log("%s wieder in Ordnung nach %d s." % (einheit, now - z["seit"]))
            z.update(ok=True, seit=None, seit_wall=None, gemeldet=False)
            self.stufe[n] = {}
            return None
        z["ok"] = False
        if z["seit"] is None:
            z["seit"], z["seit_wall"] = now, self.wall()
            z["ausfaelle"] += 1
            self.stufe[n] = {}
            self.log("%s defekt: %s." % (einheit, grund))
        return now - z["seit"]

    def _neustart(self, n, dauer, grund):
        """Fordert einen Neustart an, wenn Erlaubnis und Budget es zulassen. Rückgabe: True, wenn er ausgelöst (oder im Trockenlauf gemeldet) wurde."""
        z = self.zust[n]
        if z["gemeldet"]:
            return False
        a = self.k["allgemein"]
        if not a["neustart_erlaubt"]:
            z["gemeldet"] = True
            self.log("Neustart wäre nötig (%s seit %d s: %s), ist aber in den Einstellungen nicht erlaubt." % (n, dauer, grund))
            return False
        if self.neustarts >= a["max_neustarts"]:
            z["gemeldet"] = True
            self.log("Neustart-Limit (%d) erreicht, %s seit %d s defekt (%s). Kein weiterer Neustart. Vor Ort prüfen." % (a["max_neustarts"], n, dauer, grund))
            return False
        z["gemeldet"] = True
        if self.trocken:
            self.log("[TROCKENLAUF] Neustart Nr. %d von höchstens %d: %s seit %d s defekt (%s)." % (self.neustarts + 1, a["max_neustarts"], n, dauer, grund))
            return True
        self._setze_zaehler(self.neustarts + 1)
        self.letzter_neustart = {"zeit": time.strftime("%F %T"), "pruefung": n, "grund": grund, "dauer_s": int(dauer), "nr": self.neustarts}
        try:
            _schreibe(os.path.join(self.zdir, "letzter_neustart.json"), self.letzter_neustart)
            open(os.path.join(self.zdir, "neustart-durch-watchdog"), "w").close()
        except OSError:
            pass
        self.log("Neustart Nr. %d von höchstens %d (ohne zwischenzeitlichen Erfolg): %s seit %d s defekt (%s)." % (self.neustarts, a["max_neustarts"], n, dauer, grund))
        self.angefordert = self.s.uhr()
        self.s.neustart()
        return True

    # --- Die drei Prüfungen
    def _daten_pruefung(self, n, now, c, einheit):
        grund = self.s.daten_pruefen(c["pfad"])
        d = self._bewerte(n, now, grund, einheit)
        if d is not None and d >= c["ausfall_s"]:
            self._neustart(n, d, grund)

    def _daten(self, now, c):
        self._daten_pruefung("daten", now, c, "Datenträger")

    def _daten2(self, now, c):
        self._daten_pruefung("daten2", now, c, "Weiterer Datenträger")

    def _sd(self, now, c):
        grund, warnung = self.s.sd_pruefen(c["pfad"], c["min_frei_mb"])
        d = self._bewerte("sd", now, grund, "Systemlaufwerk")
        z = self.zust["sd"]
        if not grund:
            if warnung and z.get("warnung") != warnung:
                self.log("Systemlaufwerk: %s (Warnung, kein Neustart)." % warnung)
            z["warnung"] = warnung
            z["grund"] = warnung
        if d is not None and d >= c["ausfall_s"]:
            self._neustart("sd", d, grund)

    def _wlan(self, now, c):
        self._netz("wlan", now, c, "Netzwerk")

    def _lan(self, now, c):
        self._netz("lan", now, c, "Netzwerk (LAN)")

    def _netz(self, n, now, c, einheit):
        ok = self.s.gateway(c["ziel"])
        grund = "" if ok else "Gateway %s nicht erreichbar" % (c["ziel"] or "(Standardroute)")
        z, st = self.zust[n], self.stufe[n]
        war_aus = z["seit"] is not None
        d = self._bewerte(n, now, grund, einheit)
        if n == "wlan" and now - self.beobachtet >= 30:
            self.beobachtet = now
            for m in self.s.wlan_beobachten(c["schnittstelle"]):
                self.log(m)
        if d is None:
            if war_aus and n == "wlan":
                self.log("Verbunden mit: %s" % self.s.zelle(c["schnittstelle"]))
            return
        if d == 0:
            self.log("Gateway nicht erreichbar. %s" % self.s.diagnose(c["schnittstelle"]))
        verbinden = ["nmcli", "--wait", "15", "device", "connect", c["schnittstelle"]]
        if d >= c["schritt1_s"] and not st.get("s1"):
            st["s1"] = True
            self.log("Stufe 1 nach %d s: %s neu verbinden." % (d, "WLAN" if n == "wlan" else "LAN"))
            self._tun(verbinden, 30)
        if d >= c["schritt2_s"] and not st.get("s2"):
            st["s2"] = True
            st["wiederholt"] = now
            self.log("Stufe 2 nach %d s: NetworkManager neu starten." % d)
            self._tun(["systemctl", "restart", "NetworkManager"], 60)
        if st.get("s2") and now - st["wiederholt"] >= c["wiederholung_s"]:
            st["wiederholt"] = now
            self.log("Wiederholung nach %d s: %s neu verbinden, NetworkManager neu starten." % (d, "WLAN" if n == "wlan" else "LAN"))
            self._tun(verbinden, 30)
            self._tun(["systemctl", "restart", "NetworkManager"], 60)
        if d >= c["neustart_nach_s"]:
            self._neustart(n, d, grund)

    def _netzziel(self):
        """Ping-Ziel für die Tunnel-Prüfung: das der ersten eingeschalteten Netzprüfung (WLAN, sonst LAN)."""
        for n in ("wlan", "lan"):
            if self.k[n]["aktiv"]:
                return self.k[n]["ziel"]
        return self.k["wlan"]["ziel"]

    def _tunnel(self, now, c):
        z, st = self.zust["tunnel"], self.stufe["tunnel"]
        if not self.s.ntp_ok():
            z.update(ok=True, grund="Uhr noch nicht per NTP gestellt")
            return
        alter = self.s.tunnel_alter(c["schnittstelle"])
        if alter < c["dns_s"]:
            self._bewerte("tunnel", now, "", "Tunnel")
            return
        if not self.s.gateway(self._netzziel()):
            z.update(ok=True, grund="Handshake %d s alt, aber Gateway antwortet nicht: Netzwerk zuständig" % alter)
            return
        grund = "letzter Handshake vor %d s" % alter
        d = self._bewerte("tunnel", now, grund, "Tunnel")
        # nur nach tatsächlich beobachteter Ausfalldauer handeln (Schutz vor Uhrsprüngen), nicht nach dem rechnerischen Alter
        alter = min(alter, c["dns_s"] + d)
        if now - st.get("dns", -1e9) >= 60:
            st["dns"] = now
            for m in self.s.tunnel_dns(c["schnittstelle"], self.trocken):
                self.log(m)
        if alter >= c["wg_neu_s"] and now - st.get("wg", -1e9) >= c["wg_neu_s"]:
            st["wg"] = now
            self.log("Stufe 2 nach %d s: wg-quick@%s neu starten." % (alter, c["schnittstelle"]))
            self._tun(["systemctl", "restart", "wg-quick@%s" % c["schnittstelle"]], 60)
        if alter >= c["neustart_nach_s"]:
            self._neustart("tunnel", alter, grund)

    # --- Durchlauf
    def tick(self):
        now = self.s.uhr()
        self._neue_konfig()
        a = self.k["allgemein"]
        if self.s.uptime() < a["karenz_s"]:
            self._zustand(now, "Wartezeit nach dem Booten")
            return
        for n in PRUEFUNGEN:
            c = self.k[n]
            z = self.zust[n]
            if not c["aktiv"]:
                z.update(aktiv=False, ok=True, grund="", seit=None, seit_wall=None, gemeldet=False)
                continue
            if now < self.naechste[n]:
                continue
            self.naechste[n] = now + c["pruef_s"]
            try:
                getattr(self, "_" + n)(now, c)
            except Exception as e:        # eine Prüfung darf die anderen nicht stoppen
                self.log("Fehler in Prüfung %s: %s %s" % (n, type(e).__name__, e))
        if not all(self.zust[n]["ok"] for n in PRUEFUNGEN if self.k[n]["aktiv"]):
            self.ok_seit = now
        elif self.neustarts and now - self.ok_seit >= a["ok_reset_s"]:
            self.log("Alles stabil, Neustart-Zähler zurückgesetzt.")
            self._setze_zaehler(0)
        if self.angefordert is not None and not self.hart_gemeldet and now - self.angefordert >= HART_NACH_S:
            self.hart_gemeldet = True
            self.log("Neustart hängt, erzwinge ihn.")
            self.s.neustart(hart=True)
        self._zustand(now, "")

    def _zustand(self, now, hinweis):
        if now - self.zuletzt_zustand < ZUSTAND_ALLE_S:
            return
        self.zuletzt_zustand = now
        pr = {}
        for n in PRUEFUNGEN:
            z = self.zust[n]
            pr[n] = {"aktiv": bool(self.k[n]["aktiv"]), "ok": z["ok"], "grund": z["grund"], "seit": z["seit_wall"], "ausfaelle": z["ausfaelle"]}
        ram = speicherorte.root_schreibpfad("watchdog.json", None) if self.zdir == "/var/lib/energy-watchdog" else None
        try:
            speicherorte.merken(ram, os.path.join(self.zdir, "zustand.json"),
                      {"stand": self.wall(), "hinweis": hinweis, "trockenlauf": self.trocken, "neustart_erlaubt": bool(self.k["allgemein"]["neustart_erlaubt"]),
                       "neustarts": self.neustarts, "max_neustarts": self.k["allgemein"]["max_neustarts"], "pruefungen": pr, "letzter_neustart": self.letzter_neustart},
                      kern=lambda d: {k: v for k, v in d.items() if k != "stand"}, ensure_ascii=False)
        except OSError:
            pass


def main():
    s = System()
    w = Waechter(K.lade, s)
    a = w.k["allgemein"]
    w.log("Start. Trockenlauf=%s, Neustart erlaubt=%s, Limit %d, Wartezeit nach Boot %d s. Prüfungen: %s" % (
        a["trockenlauf"], a["neustart_erlaubt"], a["max_neustarts"], a["karenz_s"], ", ".join(n for n in PRUEFUNGEN if w.k[n]["aktiv"]) or "keine"))
    s.melde("READY=1")
    while True:
        try:
            w.tick()
        except Exception as e:
            s.log("Fehler im Durchlauf: %s %s" % (type(e).__name__, e))
        s.melde("WATCHDOG=1")
        s.schlafen(1.0)


if __name__ == "__main__":
    main()
