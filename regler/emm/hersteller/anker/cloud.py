"""Anker-Cloud lesen: anmelden, Anlagen auflisten, Startseite einer Anlage lesen. Nur Lesen, es wird nichts verstellt.

Anker hat dafür keine offizielle Schnittstelle. Anmeldeverfahren, Pfade und Feldnamen nach dem Projekt `anker-solix-api` von thomluther (MIT-Lizenz,
https://github.com/thomluther/anker-solix-api); die Feldnamen der Startseite sind zusätzlich an der Antwort einer echten Anlage geprüft (29.12.2026).

Das Passwort verlässt den Rechner nur verschlüsselt (ECDH + AES, über HTTPS). Das Token wird in `sitzung_pfad` (Rechte 600) wiederverwendet. Nach einer
abgelehnten Anmeldung wird `SPERRE_S` lang nicht neu versucht, damit ein falsches Passwort das Konto nicht sperrt."""
import base64
import datetime
import hashlib
import json
import re
import os
import time
import urllib.error
import urllib.request

SERVER = {"eu": "https://ankerpower-api-eu.anker.com", "com": "https://ankerpower-api.anker.com"}
LAENDER_COM = ("DZ", "LB", "SY", "EG", "LY", "TN", "MA", "JO", "PS", "AR", "AU", "BR", "HK", "IN", "MX", "NG", "NZ", "RU", "ZA", "KR", "TW", "US", "CA")
SCHLUESSEL_SERVER = ("04c5c00c4f8d1197cc7c3167c52bf7acb054d722f0ef08dcd7e0883236e0d72a3868d9750cb47fa4619248f3d83f0f662671dadc6e2d31c2f41db0161651c7c076")
PFAD_ANMELDEN = "passport/login"
PFAD_ANLAGEN = "power_service/v1/site/get_site_list"
PFAD_STARTSEITE = "power_service/v1/site/get_scen_info"
PFAD_GERAETE = "power_service/v1/app/get_relate_and_bind_devices"      # Geräteliste mit den in der App vergebenen Namen; nur für das Konto des Eigentümers (nach `anker-solix-api`)
CODES_TOKEN = (401, 10004, 10007, 100053)
SPERRE_S = 3600.0


class CloudFehler(Exception):
    """`art`: "anmeldung" (Zugangsdaten abgelehnt), "netz", "antwort" oder "paket" (Verschlüsselungspaket fehlt)."""

    def __init__(self, art, text):
        super().__init__(text)
        self.art = art


def server_fuer(land):
    return SERVER["com" if land in LAENDER_COM else "eu"]


def passwort_verschluesseln(passwort):
    """(öffentlicher Schlüssel als Hex, Passwort verschlüsselt als Base64). Braucht das Paket `cryptography` (Debian: python3-cryptography)."""
    try:
        from cryptography.hazmat.primitives import padding, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        raise CloudFehler("paket", "Für die Anker-Cloud fehlt das Paket python3-cryptography")
    eigen = ec.generate_private_key(ec.SECP256R1())
    gemeinsam = eigen.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), bytes.fromhex(SCHLUESSEL_SERVER)))
    oeffentlich = eigen.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint).hex()
    fueller = padding.PKCS7(128).padder()
    klar = fueller.update(passwort.encode("utf-8")) + fueller.finalize()
    v = Cipher(algorithms.AES(gemeinsam), modes.CBC(gemeinsam[:16])).encryptor()
    return oeffentlich, base64.b64encode(v.update(klar) + v.finalize()).decode("ascii")


def _senden(url, daten, kopf, timeout):
    req = urllib.request.Request(url, data=json.dumps(daten).encode("utf-8"), headers=kopf, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(2000000).decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"code": e.code, "msg": "HTTP %s" % e.code}
    except (OSError, ValueError) as e:
        raise CloudFehler("netz", "Die Anker-Cloud ist nicht erreichbar (%s)" % type(e).__name__)


def _zeitzone_ms(jetzt):
    return int(datetime.datetime.fromtimestamp(jetzt).astimezone().utcoffset().total_seconds() * 1000)


class Client:
    def __init__(self, email, passwort, land, sitzung_pfad=None, senden=_senden, jetzt=time.time, timeout=10.0, verschluesseln=passwort_verschluesseln):
        self.email, self.passwort, self.land = email, passwort, land
        self.sitzung_pfad, self.senden, self.jetzt, self.timeout, self.verschluesseln = sitzung_pfad, senden, jetzt, timeout, verschluesseln
        self._sitzung = None
        # Fingerabdruck der Zugangsdaten: ein gemerktes Token oder eine Sperre gilt nur für dasselbe Konto mit demselben Passwort
        self._konto = hashlib.sha256(("%s\n%s\n%s" % (email, passwort, land)).encode("utf-8")).hexdigest()

    def _kopf(self, sitzung=None):
        ms = _zeitzone_ms(self.jetzt())
        kopf = {"content-type": "application/json", "model-type": "DESKTOP", "app-name": "anker_power", "os-type": "android", "country": self.land,
                "timezone": "GMT%s%02d:%02d" % ("+" if ms >= 0 else "-", abs(ms) // 3600000, abs(ms) // 60000 % 60)}
        if sitzung:
            kopf.update({"x-auth-token": sitzung["token"], "gtoken": sitzung["gtoken"]})
        return kopf

    def _gemerkt(self):
        try:
            with open(self.sitzung_pfad, encoding="utf-8") as f:
                s = json.load(f)
            return s if isinstance(s, dict) and s.get("konto") == self._konto else None
        except (OSError, ValueError, TypeError):
            return None

    def _merken(self, s):
        if not self.sitzung_pfad:
            return
        os.makedirs(os.path.dirname(self.sitzung_pfad), mode=0o700, exist_ok=True)
        tmp = "%s.%d.tmp" % (self.sitzung_pfad, os.getpid())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(s, f)
        os.replace(tmp, self.sitzung_pfad)

    def anmelden(self):
        oeffentlich, geheim = self.verschluesseln(self.passwort)
        jetzt = self.jetzt()
        antwort = self.senden("%s/%s" % (server_fuer(self.land), PFAD_ANMELDEN),
                              {"ab": self.land, "client_secret_info": {"public_key": oeffentlich}, "enc": 0, "email": self.email, "password": geheim,
                               "time_zone": _zeitzone_ms(jetzt), "transaction": str(int(jetzt * 1000))}, self._kopf(), self.timeout)
        d = antwort.get("data") or {}
        if antwort.get("code") != 0 or not d.get("auth_token") or not d.get("user_id"):
            text = "Anker hat die Anmeldung abgelehnt: %s (Code %s)" % (antwort.get("msg"), antwort.get("code"))
            code = antwort.get("code")
            if isinstance(code, int) and not 500 <= code < 600 and code != 429:          # Serverstörung sperrt nicht
                self._merken({"konto": self._konto, "gesperrt_bis": jetzt + SPERRE_S, "text": text})
                raise CloudFehler("anmeldung", text)
            raise CloudFehler("netz", text)
        self._sitzung = {"konto": self._konto, "token": d["auth_token"], "gtoken": hashlib.md5(str(d["user_id"]).encode("utf-8")).hexdigest(),
                         "ablauf": float(d.get("token_expires_at") or jetzt + 86400)}
        self._merken(self._sitzung)
        return self._sitzung

    def sitzung(self):
        s = self._sitzung or self._gemerkt()
        if s and s.get("gesperrt_bis", 0) > self.jetzt():
            raise CloudFehler("anmeldung", s.get("text") or "Anmeldung abgelehnt")
        if s and s.get("token") and s.get("ablauf", 0) > self.jetzt() + 600:
            self._sitzung = s
            return s
        return self.anmelden()

    def anfrage(self, pfad, daten):
        for versuch in (1, 2):
            s = self.sitzung()
            antwort = self.senden("%s/%s" % (server_fuer(self.land), pfad), daten, self._kopf(s), self.timeout)
            code = antwort.get("code")
            if code == 0:
                return antwort.get("data") or {}
            if code in CODES_TOKEN and versuch == 1:
                self._sitzung = None
                self._merken({})
                continue
            raise CloudFehler("antwort", "Anker-Cloud: %s (Code %s)" % (antwort.get("msg"), code))

    def anlagen(self):
        """[{"site_id", "name"}] aller eigenen und freigegebenen Anlagen."""
        return [{"site_id": str(x["site_id"]), "name": str(x.get("site_name") or "Anlage")}
                for x in self.anfrage(PFAD_ANLAGEN, {}).get("site_list") or [] if isinstance(x, dict) and x.get("site_id")]

    def geraetenamen(self):
        """{Seriennummer: in der App vergebener Name}."""
        return {str(x["device_sn"]): str(x["alias_name"]).strip()[:40] for x in self.anfrage(PFAD_GERAETE, {}).get("data") or []
                if isinstance(x, dict) and x.get("device_sn") and str(x.get("alias_name") or "").strip()}

    def startseite(self, site_id):
        return self.anfrage(PFAD_STARTSEITE, {"site_id": site_id})


def _zahl(x):
    try:
        return None if x is None or x == "" or isinstance(x, bool) else float(x)
    except (TypeError, ValueError):
        return None


MODELLE = {"AE103": "Solarbank 4 E5000 Pro", "A17C1": "Solarbank 2 E1600 Pro", "AE100": "Power Dock", "AE1X0": "Smart Meter Gen 2"}
# Speicherkapazität je Block in Wh nach Modell (Tabelle aus `anker-solix-api`). Die Cloud nennt nur die Zahl der Zusatzakkus; sie werden gleich groß wie der
# Grundblock angenommen (bei Solarbank 2 und 4 so, gemischte Größen sind damit nicht erfasst).
NUR_DC = ("A17C0", "A17C1", "A17C3")          # Solarbank ohne AC-Eingang: lädt nur über die eigene PV
KAPAZITAET_WH = {"A17C0": 1600, "A17C1": 1600, "A17C2": 1600, "A17C3": 1600, "A17C5": 2688, "AE103": 5024}


def _anteile(summe, speicher):
    """Gewichte, nach denen die Summe auf die Speicher geht. Entladen: nach dem, was jeder über seine PV hinaus ausgibt. Laden: ein reiner DC-Speicher
    bekommt höchstens seine eigene PV abzüglich Ausgang, den Rest teilen die anderen nach Kapazität."""
    frei = [(e["pv_w"] or 0.0) - (e["ausgang_w"] or 0.0) for e in speicher]
    kap = [e["kapazitaet_kwh"] or 0.0 for e in speicher]
    if not all(kap):
        kap = [1.0] * len(speicher)
    if summe < 0:
        aus = [max(-f, 0.0) for f in frei]
        return [a / sum(aus) for a in aus] if sum(aus) else [k / sum(kap) for k in kap]
    dc = [e["produkt"] in NUR_DC for e in speicher]
    if all(dc) or not any(dc):
        return [k / sum(kap) for k in kap]
    fest = [min(max(f, 0.0), summe) if d else 0.0 for f, d in zip(frei, dc)]
    rest = max(summe - sum(fest), 0.0)
    ac = sum(k for k, d in zip(kap, dc) if not d)
    return [(x if d else rest * k / ac) / summe for x, k, d in zip(fest, kap, dc)]


def _summe_verteilen(info, speicher):
    """Im Verbund am Power Dock stehen Laden und Entladen je Speicher auf 0, die Cloud nennt nur die Summe (am Gerät gesehen 30.12.2026: je Speicher 0,
    zusammen 1621 W Laden, wie in der App). Dann wird die Summe auf die Speicher verteilt (`_anteile`): zusammen stimmt sie, je Speicher ist sie geschätzt."""
    if not speicher or any(e["akku_w"] for e in speicher):
        return
    laden, entladen = _zahl(info.get("total_charging_power")), _zahl(info.get("battery_discharge_power"))
    summe = (laden or 0.0) - (entladen or 0.0)
    if not summe:
        return
    for e, anteil in zip(speicher, _anteile(summe, speicher)):
        e["akku_w"] = round(summe * anteil, 1)


def geraete_aus_startseite(d):
    """[{"sn", "art": "speicher" | "zaehler" | "dock", "name", "modell", "produkt", Messwerte}] aus der Antwort der Startseite. Werte, die fehlen, sind None.
    Speicher: "pv_w", "soc", "akku_w" (+ lädt, − entlädt), "ausgang_w", "zusatzakkus", "entlade_min_soc" (%, None wenn die Cloud 0 oder nichts nennt). Zähler: "netz_w" (+ Bezug, − Einspeisung)."""
    erg = []

    def kopf(x, art):
        if not isinstance(x, dict) or not x.get("device_sn"):
            return None
        p = str(x.get("device_pn") or "")
        return {"sn": str(x["device_sn"]), "art": art, "produkt": p, "modell": MODELLE.get(p, p or "Anker-Gerät"), "name": str(x.get("device_name") or MODELLE.get(p, p))}

    for x in (d.get("solarbank_info") or {}).get("solarbank_list") or []:
        e = kopf(x, "speicher")
        if e:
            laden, entladen = _zahl(x.get("bat_charge_power")), _zahl(x.get("bat_discharge_power"))
            pv = _zahl(x.get("photovoltaic_power"))
            strings = x.get("pv_power")                  # Verbund am Power Dock: hier steht die laufende PV je Eingang; `photovoltaic_power` bleibt 0 oder
            if isinstance(strings, dict) and _zahl(strings.get("total")) is not None:       # steht auf einem alten Wert (gesehen 30.12.2026: 367 W statt 47 W)
                pv = _zahl(strings.get("total"))
            eingaenge = [k for k in (strings or {}) if re.fullmatch(r"pv\d+", str(k))] if isinstance(strings, dict) else []
            watt = [_zahl(strings[k]) for k in sorted(eingaenge, key=lambda k: int(k[2:]))]
            zusatz = _zahl(x.get("sub_package_num"))
            e.update(pv_eingaenge=len(watt) or None, eingaenge_w=watt if any(watt) else [], pv_w=pv, soc=_zahl(x.get("battery_power")), ausgang_w=_zahl(x.get("output_power")), zusatzakkus=None if zusatz is None else int(zusatz),
                     kapazitaet_kwh=round(KAPAZITAET_WH[e["produkt"]] * (1 + int(zusatz or 0)) / 1000.0, 3) if e["produkt"] in KAPAZITAET_WH else None,
                     entlade_min_soc=_zahl(x.get("output_cutoff_data")) or None,
                     akku_w=None if laden is None and entladen is None else (laden or 0.0) - (entladen or 0.0))
            erg.append(e)
    _summe_verteilen(d.get("solarbank_info") or {}, erg)
    netz = d.get("grid_info") or {}
    for x in netz.get("grid_list") or []:
        e = kopf(x, "zaehler")
        if e:
            bezug, einsp = _zahl(netz.get("grid_to_home_power")), _zahl(netz.get("photovoltaic_to_grid_power"))
            e["netz_w"] = None if bezug is None and einsp is None else (bezug or 0.0) - (einsp or 0.0)
            erg.append(e)
    for x in (d.get("combiner_box_info") or {}).get("combiner_box_list") or []:
        e = kopf(x, "dock")
        if e:
            erg.append(e)
    return erg
