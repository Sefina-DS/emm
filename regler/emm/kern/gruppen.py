"""Gruppen (Gebäude, Wohnung, Bereich): Erzeuger, Akkus, Lasten und Zähler zusammenfassen.

`anlage.json` unter "gruppen": {"an": bool, "liste": [{"id", "name", "symbol", "netzpunkt": "1", "hinter_netzzaehler": bool, "zaehler": <Kennung wie beim Netzzähler oder None>,
"in": None}], "haus": {"name", "symbol"}, "mitglieder": {"wr:<Schlüssel>" | "akku:<Schlüssel>" | "last:<Schlüssel>" | "zaehler:<Quelle>": <Gruppen-id>}}.

Stand Stufe 2: die Übersicht zeigt mit Gruppen einen Baum (`rechnen`). Statistik und Regelung lesen die Gruppen noch nicht. `netzpunkt` ist vorgesehen und wird nicht ausgewertet.
Eine Gruppe hängt am eigenen Haus (hinter dem Netzzähler), an einer anderen Gruppe (`in`, Untergruppe) oder hat einen eigenen Netzzähler (`hinter_netzzaehler` falsch).
Die erste Gruppe ist das eigene Haus am Netzzähler ("haus", Name und Symbol änderbar, nicht löschbar): ihr gehört von selbst alles, was in keiner anderen Gruppe ist. Ein Gruppenzähler misst alles dahinter, auch Untergruppen.
Ohne Gruppenzähler zählen nur die einzeln gemessenen Verbraucher. Ein fehlender Wert macht die Summe unbekannt, nicht 0. Der Akku eines Hybrid zählt mit seinem Wechselrichter.
"""
from emm.kern import anlage, geraeteregister, lasten, messpunkte, modell, netzzaehler, treiberregister

SYMBOLE = ("haus", "wohnung", "werkstatt", "garage", "garten", "buero", "stall", "stern")
MAX_GRUPPEN = 30


HAUS = "haus"           # Kennung der ersten Gruppe, des eigenen Hauses


def _lesen(d):
    g = d.get("gruppen")
    g = g if isinstance(g, dict) else {}
    haus = g.get(HAUS) if isinstance(g.get(HAUS), dict) else {}
    return {"an": bool(g.get("an")), HAUS: {"name": haus.get("name") or "Haus", "symbol": haus.get("symbol") if haus.get("symbol") in SYMBOLE else HAUS}, "liste": [x for x in g.get("liste") or [] if isinstance(x, dict) and x.get("id")],
            "mitglieder": dict(g.get("mitglieder") or {})}


def lade(daten):
    return _lesen(anlage.lade(daten))


def mitglieder_moeglich(daten):
    """Was zugeordnet werden kann: [{"kennung", "name", "art": "wr"|"akku"|"last"|"zaehler"}]."""
    d = anlage.lade(daten)
    erg = [{"kennung": "wr:%s" % w["schluessel"], "name": w.get("name") or w.get("art"), "art": "wr"} for w in d.get("wechselrichter") or [] if w.get("schluessel")]
    erg += [{"kennung": "akku:%s" % a["schluessel"], "name": a["name"], "art": "akku"} for a in geraeteregister.akku_paket(daten).get("akkus") or []]
    erg += [{"kennung": "last:%s" % x["schluessel"], "name": x.get("name") or x["schluessel"], "art": "last"} for x in lasten.lade(daten)["lasten"] if x.get("schluessel")]
    erg += [{"kennung": "zaehler:%s" % m["quelle"], "name": m.get("name") or "Zähler", "art": "zaehler"} for m in messpunkte.liste(daten)]
    return erg


def zaehler_moeglich(daten):
    """Zähler, die als Gruppenzähler taugen: Zähler im Haus und die CT-Klemmen der Wechselrichter, nie der Netzzähler der Anlage."""
    d = anlage.lade(daten)
    netz = netzzaehler.gewaehlt(d)
    erg = {m["quelle"]: m.get("name") or "Zähler" for m in messpunkte.liste(daten)}
    for w in d.get("wechselrichter") or []:
        if w.get("schluessel") and treiberregister.ct_muster(w.get("art")):
            erg.setdefault("wr:%s" % w["schluessel"], "CT-Klemmen %s" % (w.get("name") or w.get("art")))
    return [{"quelle": q, "name": n} for q, n in erg.items() if q != netz]


def ansicht(daten):
    g = lade(daten)
    moeglich = mitglieder_moeglich(daten)
    bekannt = {m["kennung"] for m in moeglich}
    g["mitglieder"] = {k: v for k, v in g["mitglieder"].items() if k in bekannt}          # Entfernte Geräte nicht anzeigen
    return dict(g, moeglich=moeglich, zaehler=zaehler_moeglich(daten), symbole=list(SYMBOLE))


def _name(g, name, ausser=None):
    n = anlage._name(name if isinstance(name, str) else "")
    if not n:
        raise anlage.AnlageFehler("Die Gruppe braucht einen Namen")
    alle = [dict(g[HAUS], id=HAUS)] + g["liste"]
    if any(x["name"].lower() == n.lower() for x in alle if x["id"] != ausser):
        raise anlage.AnlageFehler("Eine Gruppe mit diesem Namen gibt es schon")
    return n


def _gruppe(g, kennung):
    x = next((x for x in g["liste"] if x["id"] == kennung), None)
    if not x:
        raise anlage.AnlageFehler("Diese Gruppe gibt es nicht")
    return x


def _symbol(symbol):
    if symbol not in SYMBOLE:
        raise anlage.AnlageFehler("Unbekanntes Symbol")
    return symbol


def aendern(daten, anfrage):
    """Eine Änderung aus der Oberfläche. `aktion`: an, anlegen, speichern, loeschen, zuordnen."""
    d = anlage.lade(daten)
    g = _lesen(d)
    aktion = anfrage.get("aktion")
    if aktion == "an":
        g["an"] = anfrage.get("an") is True
    elif aktion == "anlegen":
        if len(g["liste"]) >= MAX_GRUPPEN:
            raise anlage.AnlageFehler("Mehr Gruppen sind nicht vorgesehen")
        nr = 1 + max((int(x["id"][1:]) for x in g["liste"] if x["id"][1:].isdigit()), default=0)
        g["liste"].append({"id": "g%d" % nr, "name": _name(g, anfrage.get("name")), "symbol": _symbol(anfrage.get("symbol") or "haus"), "netzpunkt": "1",
                           "hinter_netzzaehler": True, "zaehler": None, "in": None})
    elif aktion == "speichern" and anfrage.get("id") == HAUS:         # das eigene Haus: nur Name und Symbol, es hängt immer am Netzzähler
        if "name" in anfrage:
            g[HAUS]["name"] = _name(g, anfrage["name"], HAUS)
        if "symbol" in anfrage:
            g[HAUS]["symbol"] = _symbol(anfrage["symbol"])
    elif aktion == "speichern":
        x = _gruppe(g, anfrage.get("id"))
        if "name" in anfrage:
            x["name"] = _name(g, anfrage["name"], x["id"])
        if "symbol" in anfrage:
            x["symbol"] = _symbol(anfrage["symbol"])
        if "haengt_an" in anfrage:                      # "" eigenes Haus, "eigen" eigener Netzzähler, sonst die Gruppe darüber
            ziel = anfrage["haengt_an"] or ""
            if ziel in ("", HAUS, "eigen"):
                x["in"], x["hinter_netzzaehler"] = None, ziel != "eigen"
            else:
                y = _gruppe(g, ziel)
                ueber = y
                for _ in g["liste"]:
                    if ueber and ueber["id"] == x["id"]:
                        raise anlage.AnlageFehler("Eine Gruppe kann nicht unter sich selbst hängen")
                    ueber = next((z for z in g["liste"] if ueber and z["id"] == ueber.get("in")), None)
                x["in"], x["hinter_netzzaehler"] = y["id"], True
        if "zaehler" in anfrage:
            q = anfrage["zaehler"] or None
            if q and q not in {z["quelle"] for z in zaehler_moeglich(daten)}:
                raise anlage.AnlageFehler("Dieser Zähler kann kein Gruppenzähler sein")
            if q and any(a["zaehler"] == q for a in g["liste"] if a["id"] != x["id"]):
                raise anlage.AnlageFehler("Dieser Zähler misst schon eine andere Gruppe")
            x["zaehler"] = q
            g["mitglieder"].pop("zaehler:%s" % q, None)                 # der Gruppenzähler ist nicht zugleich Verbraucher
    elif aktion == "loeschen":
        x = _gruppe(g, anfrage.get("id"))
        g["liste"].remove(x)
        for y in g["liste"]:                            # Untergruppen rücken eine Ebene hoch
            if y.get("in") == x["id"]:
                y["in"], y["hinter_netzzaehler"] = x.get("in"), x.get("hinter_netzzaehler", True)
        g["mitglieder"] = {k: v for k, v in g["mitglieder"].items() if v != x["id"]}
    elif aktion == "zuordnen":
        k = anfrage.get("kennung")
        if k not in {m["kennung"] for m in mitglieder_moeglich(daten)}:
            raise anlage.AnlageFehler("Dieses Gerät ist nicht bekannt")
        if anfrage.get("id") in (None, HAUS):              # zurück ins eigene Haus
            g["mitglieder"].pop(k, None)
        else:
            x = _gruppe(g, anfrage["id"])
            if k.startswith("zaehler:") and any(a["zaehler"] == k[len("zaehler:"):] for a in g["liste"]):
                raise anlage.AnlageFehler("Dieser Zähler ist schon Gruppenzähler")
            g["mitglieder"][k] = x["id"]
    else:
        raise anlage.AnlageFehler("Ungültige Anfrage")
    d["gruppen"] = g
    anlage._speichere(daten, d)
    return ansicht(daten)


def oben(g, x):
    """Die oberste Gruppe über `x` (oder `x` selbst)."""
    nach, gesehen = {y["id"]: y for y in g["liste"]}, set()
    while x.get("in") in nach and x["id"] not in gesehen:
        gesehen.add(x["id"])
        x = nach[x["in"]]
    return x


def _mitglieder(g, ids):
    return {k for k, v in g["mitglieder"].items() if v in ids}


def innen(g):
    """Kennungen aller Geräte, die in irgendeiner Gruppe stecken: die Übersicht zeigt sie dort und nicht beim eigenen Haus."""
    return _mitglieder(g, {x["id"] for x in g["liste"]}) if g["an"] else set()


def aussen(g):
    """Kennungen der Geräte in Gruppen mit eigenem Netzzähler (samt Untergruppen): sie zählen in keiner Summe der Anlage mit."""
    if not g["an"]:
        return set()
    return _mitglieder(g, {x["id"] for x in g["liste"] if not oben(g, x).get("hinter_netzzaehler", True)})


def _summe(werte):
    return None if not werte or any(w is None for w in werte) else round(sum(werte))


def rechnen(g, geraete, verbraucher, zaehlerwerte):
    """Werte je Gruppe. `geraete`: {Kennung: Gerät im Modell (modell.geraet)} der Wechselrichter und Akkus; `verbraucher`: {Kennung: {"name", "w"}} der Lasten und
    Zähler im Haus; `zaehlerwerte`: {Quelle: Bezug in W (Einspeisung negativ) oder None}. Je Gruppe: {"id", "name", "symbol", "eltern", "eigen" (eigener
    Netzzähler), "zaehler" (ob es einen gibt), "netz" (Bezug am Gruppenzähler), "w" (ihr Haus ohne Lasten und Untergruppen), "gesamt" (alles dahinter), "solar",
    "akku", "soc", "lasten" (nur die eigenen Geräte), "teile": [{"name", "w"}], "abzug" (was vom Haus darüber abzuziehen ist, ohne Lasten)}."""
    erg, fertig = [], {}

    def knoten(x):
        if x["id"] in fertig:
            return fertig[x["id"]]
        k = fertig[x["id"]] = {"id": x["id"], "beitraegt": False, "gesamt": None, "lasten_alle": None, "geraete": []}     # Schutz gegen Kreise
        kinder = [knoten(c) for c in g["liste"] if c.get("in") == x["id"] and c["id"] != x["id"]]
        eigene = _mitglieder(g, {x["id"]})
        teile = [dict(verbraucher[n], last=n.startswith("last:")) for n in sorted(eigene) if n in verbraucher]
        dabei = [geraete[n] for n in sorted(eigene) if n in geraete]
        alle = dabei + [d for c in kinder for d in c["geraete"]]
        lasten = [t["w"] for t in teile if t["last"]]
        lw = _summe(lasten) if lasten else 0
        zaehlt = [c for c in kinder if c["beitraegt"]]
        q = x.get("zaehler")
        netz = zaehlerwerte.get(q) if q else None
        if q:                                           # der Zähler misst alles dahinter, auch die Untergruppen
            liste = alle + [modell.geraet("netz:" + q, "zaehler", netz is not None, netz_w=None if netz is None else -netz, rollen=("netzzaehler",))]
            gesamt = modell.summen(liste)["haus"]
            unten = _summe([c["gesamt"] for c in zaehlt]) if zaehlt else 0
            w = None if gesamt is None or unten is None or lw is None else max(0, gesamt - unten - lw)
        else:
            w = _summe([t["w"] for t in teile if not t["last"]])
            gesamt = _summe([t["w"] for t in teile] + [c["gesamt"] for c in zaehlt])
        alle_lasten = [lw] + [c["lasten_alle"] for c in zaehlt]
        lasten_alle = None if any(v is None for v in alle_lasten) else sum(alle_lasten)
        beitraegt = bool(q or teile or zaehlt)
        abzug = 0 if not beitraegt else (None if gesamt is None or lasten_alle is None else max(0, gesamt - lasten_alle))
        s = modell.summen(dabei)
        hat_solar = any("erzeuger" in d["rollen"] for d in dabei)
        hat_akku = any("speicher" in d["rollen"] for d in dabei)
        k.update(name=x["name"], symbol=x["symbol"], eltern=x.get("in"), eigen=not x.get("in") and not x.get("hinter_netzzaehler", True), zaehler=bool(q),
                 netz=None if netz is None else round(netz), w=w, gesamt=gesamt, solar=s["pv"] if hat_solar else None, hat_solar=hat_solar,
                 akku=s["akku"] if hat_akku else None, hat_akku=hat_akku, soc=s["soc"] if hat_akku else None, lasten=lw if lasten else None,
                 hat_lasten=bool(lasten), teile=[{"name": t["name"], "w": t["w"]} for t in teile], abzug=abzug, beitraegt=beitraegt, lasten_alle=lasten_alle, geraete=alle)
        return k

    for x in g["liste"]:
        k = knoten(x)
        erg.append({n: v for n, v in k.items() if n not in ("geraete", "beitraegt", "lasten_alle")})
    return erg
