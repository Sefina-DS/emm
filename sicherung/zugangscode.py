"""Erzeugt einen Zugangscode (EMM1:…) für die Sicherung, am eigenen PC.

    python zugangscode.py

Abgefragt werden Link, Benutzer, Passwort, Zielordner und Anlagen-ID. Gespeichert wird nichts; der Code steht nur auf dem Bildschirm.
Er enthält das Passwort, nur verpackt und nicht sicher verschlüsselt: wie ein Passwort behandeln.
"""
import getpass
import os
import re
import sys

sys.dont_write_bytecode = True
_HIER = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(_HIER, "..", "regler"), os.path.join(_HIER, "..")):     # Projektordner oder veröffentlichtes Paket
    if os.path.isdir(os.path.join(_p, "emm")):
        sys.path.insert(0, os.path.abspath(_p))
        break
from emm.betrieb import sicherung_konfig as K


def link_deuten(text):
    """QuickConnect-ID, Link von quickconnect.to oder eigene Adresse (https://name:port). Rückgabe: NAS-Felder."""
    t = str(text or "").strip().rstrip("/")
    m = re.match(r"^(?:https?://)?(?:www\.)?quickconnect\.to/([A-Za-z0-9-]+)$", t, re.I)
    if m:
        return {"quickconnect_id": m.group(1), "adresse": ""}
    if "." in t or ":" in t:
        return {"quickconnect_id": "", "adresse": t if "://" in t else "https://" + t}
    return {"quickconnect_id": t, "adresse": ""}


def main(ein=input, geheim=getpass.getpass, aus=print):
    vorgabe = K.vorgaben()["nas"]
    nas = link_deuten(ein("Link oder QuickConnect-ID: "))
    nas["benutzer"] = ein("Benutzer [%s]: " % vorgabe["benutzer"]).strip() or vorgabe["benutzer"]
    passwort = geheim("Passwort (wird nicht angezeigt): ")
    nas["zielordner"] = ein("Zielordner [%s]: " % vorgabe["zielordner"]).strip() or vorgabe["zielordner"]
    anlage = ein("Anlagen-ID (leer, wenn der Code für mehrere ist): ").strip()
    try:
        code = K.code_erstellen({"nas": nas}, passwort, anlage)
    except ValueError as e:
        aus("Nicht erstellt: %s" % e)
        return 1
    aus("\n%s\n" % code)
    return 0


if __name__ == "__main__":
    sys.exit(main())
