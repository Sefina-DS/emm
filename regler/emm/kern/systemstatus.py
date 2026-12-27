"""Netzwerk und Speicher des Rechners für die Einstellungsseite. Nur lesend; was sich nicht lesen lässt, bleibt leer."""
import ipaddress
import json
import os
import re
import shutil
import subprocess

SYS = "/sys/class/net"
MOUNTS = "/proc/mounts"
RESOLV = "/etc/resolv.conf"
PFADE = "/usr/sbin:/usr/bin:/sbin:/bin"


def _lauf(befehl):
    prog = shutil.which(befehl[0], path=PFADE)
    if not prog:
        return ""
    try:
        r = subprocess.run([prog] + befehl[1:], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def _datei(pfad):
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _adressen(lauf):
    """{Schnittstelle: (IPv4-Adresse, Netzmaske)}"""
    try:
        d = json.loads(lauf(["ip", "-j", "-4", "addr", "show"]) or "[]")
        erg = {}
        for i in d:
            a = next((a for a in i.get("addr_info", []) if a.get("local")), None)
            if a:
                erg[i["ifname"]] = (a["local"], str(ipaddress.ip_network("0.0.0.0/%d" % a.get("prefixlen", 32)).netmask))
        return erg
    except (ValueError, KeyError, TypeError):
        return {}


def _gateways(lauf):
    try:
        d = json.loads(lauf(["ip", "-j", "-4", "route", "show", "default"]) or "[]")
        return {r["dev"]: r.get("gateway", "") for r in d}
    except (ValueError, KeyError, TypeError):
        return {}


def dns(pfad=RESOLV):
    return [z.split()[1] for z in _datei(pfad).splitlines() if z.startswith("nameserver ") and len(z.split()) > 1]


def art(name, sys_pfad=SYS):
    """"wlan", "lan", "tunnel" oder None. Im Container (LXC) hat die Netzwerkkarte keinen Eintrag `device`, zählt aber trotzdem als Kabel-Schnittstelle."""
    p = os.path.join(sys_pfad, name)
    if os.path.isdir(os.path.join(p, "wireless")):
        return "wlan"
    if "DEVTYPE=wireguard" in _datei(os.path.join(p, "uevent")):
        return "tunnel"
    if os.path.exists(os.path.join(p, "device")) or (name.startswith(("eth", "en")) and _datei(os.path.join(p, "type")) == "1"):
        return "lan"
    return None


def schnittstellen(sys_pfad=SYS):
    """{"wlan": [Namen], "lan": [...], "tunnel": [...]} der vorhandenen Schnittstellen."""
    erg = {"wlan": [], "lan": [], "tunnel": []}
    try:
        namen = sorted(os.listdir(sys_pfad))
    except OSError:
        return erg
    for n in namen:
        a = art(n, sys_pfad)
        if a:
            erg[a].append(n)
    return erg


def netz(lauf=_lauf, sys_pfad=SYS):
    """(WLAN-Liste, LAN-Liste): nur echte Geräte, keine Tunnel und keine Schleife."""
    wlan, lan = [], []
    try:
        namen = sorted(os.listdir(sys_pfad))
    except OSError:
        return wlan, lan
    ips, gws = _adressen(lauf), _gateways(lauf)
    for n in namen:
        p = os.path.join(sys_pfad, n)
        ip, maske = ips.get(n, ("", ""))
        a = art(n, sys_pfad)
        if a == "wlan":
            link = lauf(["iw", "dev", n, "link"])
            feld = lambda muster: (re.search(muster, link, re.M) or [None, None])[1]
            signal = feld(r"^\s*signal:\s*(-?\d+)")
            sparen = re.search(r"Power save:\s*(on|off)", lauf(["iw", "dev", n, "get", "power_save"]))
            wlan.append({"name": n, "verbunden": _datei(os.path.join(p, "operstate")) == "up", "ip": ip, "maske": maske, "gateway": gws.get(n, ""), "netz": feld(r"^\s*SSID:\s*(.+)$"),
                         "access_point": feld(r"^Connected to ([0-9a-fA-F:]{17})"), "signal_dbm": None if signal is None else int(signal),
                         "stromsparen": None if not sparen else sparen[1] == "on"})
        elif a == "lan":
            lan.append({"name": n, "verbunden": _datei(os.path.join(p, "carrier")) == "1", "ip": ip, "maske": maske, "gateway": gws.get(n, "")})
    return wlan, lan


def speicher(pfad, mounts=MOUNTS):
    """Belegung des Datenträgers, auf dem `pfad` liegt, mit Gerät und Einhängepunkt."""
    try:
        u = shutil.disk_usage(pfad)
    except OSError:
        return None
    echt = os.path.realpath(pfad)
    bester = ("", "", "")
    for zeile in _datei(mounts).splitlines():
        t = [x.replace("\\040", " ") for x in zeile.split()]
        if len(t) > 2 and (echt == t[1] or echt.startswith(t[1].rstrip("/") + "/")) and len(t[1]) >= len(bester[1]):
            bester = (t[0], t[1], t[2])
    return {"gesamt_b": u.total, "belegt_b": u.used, "frei_b": u.free, "geraet": bester[0], "ort": bester[1], "dateisystem": bester[2]}


def laufwerke(daten, lauf=_lauf, mounts=MOUNTS):
    """Angeschlossene USB- und Wechseldatenträger (Partitionen). `nutzung`: "daten" (hier liegen die EMM-Daten), "eingehaengt", "frei" oder "ohne_dateisystem".
    "rohwerte" (Daten-Stick), "sicherung" (Sicherungs-Stick). `verwendbar`: darf als Stick eingerichtet werden (ext4, nicht eingehängt). `formatierbar`: auf dieser Platte ist nichts eingehängt und sie gehört
    zu keinem Verbund; formatiert wird nur auf ausdrückliche Anforderung."""
    try:
        d = json.loads(lauf(["lsblk", "-J", "-b", "-o", "NAME,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINT,TRAN,RM,TYPE"]) or "{}")
    except ValueError:
        return []
    ort = (speicher(daten, mounts) or {}).get("ort")
    erg = []
    for platte in d.get("blockdevices", []):
        if platte.get("type") != "disk" or not (platte.get("tran") == "usb" or platte.get("rm") in (True, "1", 1)) or str(platte.get("name", "")).startswith("mmcblk"):
            continue
        teile = platte.get("children") or [platte]
        belegt = any(t.get("mountpoint") or t.get("children") for t in teile) or bool(platte.get("mountpoint"))
        for t in teile:
            mp, fs = t.get("mountpoint"), t.get("fstype")
            rolle = {"/mnt/emmstick": "rohwerte", "/mnt/emmsicherung": "sicherung"}.get(mp)
            nutzung = rolle or ("daten" if mp and mp == ort else ("eingehaengt" if mp else ("frei" if fs else "ohne_dateisystem")))
            erg.append({"geraet": "/dev/" + t["name"], "groesse_b": int(t.get("size") or 0), "dateisystem": fs, "name": t.get("label"), "uuid": t.get("uuid"),
                        "ort": mp, "nutzung": nutzung, "verwendbar": nutzung == "frei" and fs == "ext4" and bool(t.get("uuid")),
                        "formatierbar": not belegt and fs not in ("swap", "LVM2_member", "linux_raid_member", "crypto_LUKS")})
    return erg


def lesen(daten):
    wlan, lan = netz()
    return {"wlan": wlan, "lan": lan, "dns": dns(), "usb": laufwerke(daten), "daten": speicher(daten), "system": speicher("/")}
