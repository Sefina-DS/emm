"""Quelle für emm-update: GitHub-Releases (Release-Plan R1.7). Nur Standardbibliothek.

* `pruefen(kanal)` fragt nur die Versionsliste ab (`GET /repos/<repo>/releases`) und lädt nichts herunter.
* `beschaffen(fund)` lädt Archiv und Prüfsummendatei in den Ordner `bereit`, prüft die Prüfsumme und gibt `(Archivpfad, Prüfsumme)` zurück.
* Release gehört zu `beta`, wenn es als Pre-release markiert ist, sonst zu `stable`. Die Version steht im Tag (`v0.2.0` oder `0.2.0`) und muss zum
  Anhang `emm-<version>.tar.gz` passen; ein Tag mit anderer Version oder ein Pre-release mit Stable-Version (und umgekehrt) wird übergangen.
* Zugang: Datei `token_datei` (JSON `{"token": "..."}`, Rechte 600, Eigentümer root). Der Token geht nur an den API-Host, wird nie protokolliert und
  nie in eine Fehlermeldung geschrieben. Bei einer Weiterleitung auf einen anderen Host (Speicher der Anhänge) wird er entfernt.
* Entwürfe (`draft`) werden ignoriert. Heruntergeladen wird höchstens `MAX_BYTES`.
"""
import hashlib
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
for _k in (os.path.join(HIER, "..", "regler"), "/opt/emm"):
    if os.path.isdir(os.path.join(_k, "emm")):
        sys.path.insert(0, _k)
        break
from emm import version as ver                                    # noqa: E402

API_STANDARD = "https://api.github.com"
MAX_BYTES = 200 * 1024 * 1024
MAX_LISTE_BYTES = 8 * 1024 * 1024
TIMEOUT_S = 30
REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
TAG = re.compile(r"^v?(\d.*)$")


class QuellenFehler(Exception):
    """Fehler beim Abruf; die Meldung enthält nie den Token."""


class _OhneToken(urllib.request.HTTPRedirectHandler):
    """Folgt Weiterleitungen, entfernt dabei aber `Authorization`, sobald sich der Host ändert."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        neu = super().redirect_request(req, fp, code, msg, headers, newurl)
        if neu is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            for k in list(neu.headers):
                if k.lower() == "authorization":
                    del neu.headers[k]
            for k in list(neu.unredirected_hdrs):
                if k.lower() == "authorization":
                    del neu.unredirected_hdrs[k]
        return neu


def token_lesen(datei):
    """Der Token oder None (keine Datei). Wirft `QuellenFehler`, wenn die Datei für andere lesbar ist oder nicht zu lesen."""
    if not datei:
        return None
    try:
        st = os.stat(datei)
    except FileNotFoundError:
        return None
    except OSError:
        raise QuellenFehler("Token-Datei nicht lesbar")
    if os.name != "nt" and st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise QuellenFehler("Token-Datei hat zu weite Rechte (erwartet 600)")
    try:
        with open(datei, encoding="utf-8") as f:
            t = json.load(f).get("token")
    except (OSError, ValueError, AttributeError):
        raise QuellenFehler("Token-Datei ist kein gültiges JSON mit \"token\"")
    if t is None:
        return None
    if not isinstance(t, str) or not re.match(r"^[A-Za-z0-9_\-.]{10,255}$", t):
        raise QuellenFehler("Token hat ein ungültiges Format")
    return t


def aenderungen(body, maximal=10):
    """Aufzählungspunkte (`- ` oder `* `) aus dem Text des Releases, gekürzt; nur Anzeigetext."""
    erg = []
    for z in str(body or "").splitlines():
        z = z.strip()
        if z[:2] in ("- ", "* "):
            erg.append(re.sub(r"[\x00-\x1f]", " ", z[2:].strip())[:200])
        if len(erg) >= maximal:
            break
    return erg


class GitHubQuelle:
    def __init__(self, repo, bereit, token_datei=None, api=API_STANDARD, opener=None):
        if not isinstance(repo, str) or not REPO.match(repo) or any(t in (".", "..") for t in repo.split("/")):
            raise QuellenFehler("Repository muss die Form besitzer/name haben")
        teile = urllib.parse.urlsplit(api)
        lokal = teile.hostname in ("127.0.0.1", "localhost", "::1")
        if teile.scheme != "https" and not (teile.scheme == "http" and lokal):
            raise QuellenFehler("Die Adresse der Schnittstelle muss https sein")
        self.repo, self.bereit, self.token_datei, self.api = repo, bereit, token_datei, api.rstrip("/")
        self.opener = opener or urllib.request.build_opener(_OhneToken)

    # --- Abruf ---
    def _anfrage(self, url, akzeptiert, maximal):
        if urllib.parse.urlsplit(url).netloc != urllib.parse.urlsplit(self.api).netloc:
            raise QuellenFehler("Unerwarteter Host in der Antwort")
        kopf = {"Accept": akzeptiert, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "emm-update"}
        t = token_lesen(self.token_datei)
        if t:
            kopf["Authorization"] = "Bearer " + t
        try:
            with self.opener.open(urllib.request.Request(url, headers=kopf), timeout=TIMEOUT_S) as r:
                roh = r.read(maximal + 1)
        except urllib.error.HTTPError as e:
            e.close()
            hinweis = {401: "Zugang abgelehnt (Token fehlt oder ist ungültig)", 403: "Zugriff verweigert oder Abruflimit erreicht", 404: "Repository oder Anhang nicht gefunden (bei privaten Repositories auch: Token ohne Zugriff)"}
            raise QuellenFehler("GitHub antwortet mit %d: %s" % (e.code, hinweis.get(e.code, "Fehler")))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise QuellenFehler("Keine Verbindung zu GitHub (%s)" % type(getattr(e, "reason", e)).__name__)
        if len(roh) > maximal:
            raise QuellenFehler("Antwort zu groß")
        return roh

    def releases(self):
        roh = self._anfrage("%s/repos/%s/releases?per_page=30" % (self.api, self.repo), "application/vnd.github+json", MAX_LISTE_BYTES)
        try:
            liste = json.loads(roh.decode("utf-8"))
        except ValueError:
            raise QuellenFehler("Antwort von GitHub ist kein JSON")
        if not isinstance(liste, list):
            raise QuellenFehler("Unerwartete Antwort von GitHub")
        return liste

    def pruefen(self, kanal):
        """Die neueste erlaubte Version oder None. Wirft `QuellenFehler` bei Verbindungs- und Antwortfehlern."""
        beste = None
        for r in self.releases():
            if not isinstance(r, dict) or r.get("draft"):
                continue
            m = TAG.match(str(r.get("tag_name") or ""))
            try:
                v = m.group(1)
                ver.zerlege(v)
            except (AttributeError, ValueError):
                continue
            if bool(r.get("prerelease")) != (ver.kanal(v) == "beta") or ver.kanal(v) == "dev" or not ver.kanal_erlaubt(v, kanal):
                continue
            if beste and not ver.ist_neuer(v, beste["version"]):
                continue
            ap = {a.get("name"): a for a in (r.get("assets") or []) if isinstance(a, dict)}
            name = "emm-%s.tar.gz" % v
            if name not in ap or name + ".sha256" not in ap:
                continue
            ref = {k: ap[n].get("url") for k, n in (("archiv", name), ("summe", name + ".sha256"))}
            if not all(isinstance(u, str) for u in ref.values()):
                continue
            beste = {"version": v, "archiv": None, "summe": None, "aenderungen": aenderungen(r.get("body")), "ref": ref, "name": name}
        return beste

    def beschaffen(self, fund):
        """Lädt Archiv und Prüfsumme nach `bereit`, prüft sie und gibt `(Archivpfad, Prüfsumme)` zurück."""
        os.makedirs(self.bereit, exist_ok=True)
        ref = fund.get("ref") or {}
        name = fund.get("name") or "emm-%s.tar.gz" % fund["version"]
        if name != "emm-%s.tar.gz" % fund["version"]:
            raise QuellenFehler("Ungültiger Dateiname")
        zeile = self._anfrage(ref["summe"], "application/octet-stream", 4096).decode("utf-8", "replace").split()
        if not zeile or not re.match(r"^[0-9a-fA-F]{64}$", zeile[0]):
            raise QuellenFehler("Prüfsummendatei ist ungültig")
        summe = zeile[0].lower()
        daten = self._anfrage(ref["archiv"], "application/octet-stream", MAX_BYTES)
        if hashlib.sha256(daten).hexdigest() != summe:
            raise QuellenFehler("Prüfsumme des heruntergeladenen Archivs stimmt nicht")
        pfad = os.path.join(self.bereit, name)
        tmp = pfad + ".laden"
        with open(tmp, "wb") as f:
            f.write(daten)
        os.replace(tmp, pfad)
        with open(pfad + ".sha256", "w", encoding="utf-8") as f:
            f.write("%s  %s\n" % (summe, name))
        return pfad, summe


class Mehrere:
    """Fragt mehrere Quellen ab; gilt die neueste Version. Fällt eine aus, zählen die anderen; der Fehler wird gemerkt."""

    def __init__(self, quellen):
        self.quellen, self.fehler = quellen, None

    def pruefen(self, kanal):
        beste, self.fehler = None, None
        for q in self.quellen:
            try:
                f = q.pruefen(kanal)
            except QuellenFehler as e:
                self.fehler = str(e)
                continue
            if f and (not beste or ver.ist_neuer(f["version"], beste["version"])):
                beste = dict(f, quelle=q)
        return beste

    def beschaffen(self, fund):
        q = fund.get("quelle")
        return q.beschaffen(fund) if hasattr(q, "beschaffen") else (fund["archiv"], fund.get("summe"))
