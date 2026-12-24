"""Nachweis der Netzbegrenzung als PDF (BK6-22-300 Anlage 1, Ziffer 7.2), ohne Zusatzpakete."""
import datetime
import os
import struct
import zlib

from emm.kern import einspeisung, eebus_konfig, netzgrenze, netzschalten, stammdaten

BREITE, HOEHE, RAND = 595, 842, 50                      # A4 in Punkt
ARTEN = {"wallbox": "Wallbox", "waermepumpe": "Wärmepumpe", "kuehlung": "Klimaanlage / Kühlung", "speicher": "Speicher", "sonstiges": "Sonstiges"}
ZUSTAND = {"init": "wartet auf die Steuerbox", "gefuehrt": "Steuerbox verbunden", "failsafe": "Steuerbox fehlt", "autonom": "ohne Steuerbox", "aus": "ausgeschaltet"}
TEIL = {"begrenzt": "begrenzt", "aus": "aus", "nicht_stellbar": "nicht stellbar"}
TEXT = {"dienst_start": "Dienst gestartet", "dienst_ende": "Dienst beendet", "empfang_ein": "Empfang läuft", "empfang_aus": "Empfang beendet",
        "verbunden": "Steuerbox verbunden", "getrennt": "Verbindung zur Steuerbox verloren", "gekoppelt": "Steuerbox per QR-Code gekoppelt",
        "entkoppelt": "Steuerbox entkoppelt", "kopplung_abgelehnt": "Kopplungsanfrage abgelehnt", "ski_eingetragen": "Kennung der Steuerbox übernommen",
        "ski_gespeichert": "Kennung der Steuerbox gespeichert", "trennen": "Steuerbox in der Oberfläche getrennt"}


def watt(w):
    return "-" if w is None else "{:,.0f} W".format(w).replace(",", ".")


def ereignis(x):
    """(Text, Wert) einer Protokollzeile."""
    art = x.get("art")
    if art == "grenze":
        text = "Vorgabe der Steuerbox " + ("angenommen" if x.get("angenommen") else "abgelehnt")
        if not x.get("aktiv"):
            text += " (Begrenzung aufgehoben)"
        elif x.get("dauer_s"):
            text += " für %d Min." % round(x["dauer_s"] / 60)
        return text, watt(x.get("wert_w")) if x.get("aktiv") else "-"
    if art == "zustand":
        s = x.get("status") or {}
        g = s.get("grenze_w")
        return "Zustand: %s, %s" % (ZUSTAND.get(s.get("zustand"), s.get("zustand")), "unbegrenzt" if g is None else "begrenzt"), watt(g)
    if art == "einspeisegrenze":
        text = "Einspeisevorgabe der Steuerbox " + ("angenommen" if x.get("angenommen") else "abgelehnt")
        return text + ("" if x.get("aktiv") else " (Begrenzung aufgehoben)"), watt(x.get("wert_w")) if x.get("aktiv") else "-"
    if art == "zustand_einspeisung":
        s = x.get("status") or {}
        g = s.get("grenze_w")
        return "Einspeisung: %s, %s" % (ZUSTAND.get(s.get("zustand"), s.get("zustand")), "unbegrenzt" if g is None else "begrenzt"), watt(g)
    if art == "failsafe_einspeisung":
        return "Ersatzwert Einspeisung von der Steuerbox gesetzt", watt(x.get("wert_w"))
    if art == "luecke":
        return "EMM war nicht erreichbar (Ausfall oder Neustart) seit %s %s" % _wann(x.get("von")), ""
    if art == "schalter":
        return "Empfang in der Oberfläche " + ("eingeschaltet" if x.get("an") else "ausgeschaltet"), ""
    if art == "failsafe":
        return "Ersatzwert von der Steuerbox gesetzt", watt(x.get("wert_w"))
    if art == "probe_start":
        return "PROBE gestartet: %s für %s Minuten" % (watt(x.get("grenze_w")), x.get("minuten"))
    if art == "probe_ende":
        return "PROBE von Hand beendet"
    if art == "ersatzwert":
        return "Ersatzwert aus der Geräteliste", watt(x.get("wert_w"))
    if art == "einstellung":
        return "Einstellung der Steuerbox " + ("angenommen" if x.get("angenommen") else "abgelehnt"), ""
    return TEXT.get(art, str(art)), ""


def _wann(t):
    """(Datum, Uhrzeit) aus Sekunden oder ISO-Text, Ortszeit des Geräts."""
    try:
        d = datetime.datetime.fromisoformat(t) if isinstance(t, str) else datetime.datetime.fromtimestamp(t)
    except (ValueError, TypeError, OSError, OverflowError):
        return "?", "?"
    return d.strftime("%d.%m.%Y"), d.strftime("%H:%M:%S")


def _png(pfad):
    """(Breite, Höhe, RGB, Alpha) eines 8-Bit-RGBA-PNG ohne Zeilensprung, sonst None."""
    try:
        with open(pfad, "rb") as f:
            d = f.read()
        b, h, tiefe, farbe, _, _, sprung = struct.unpack(">IIBBBBB", d[16:29])
        if (tiefe, farbe, sprung) != (8, 6, 0):
            return None
        i, roh = 8, b""
        while i < len(d):
            n = struct.unpack(">I", d[i:i + 4])[0]
            if d[i + 4:i + 8] == b"IDAT":
                roh += d[i + 8:i + 8 + n]
            i += 12 + n
        roh = zlib.decompress(roh)
        zb, vor, bild = b * 4, bytearray(b * 4), bytearray()
        for y in range(h):
            p = y * (zb + 1)
            art, z = roh[p], bytearray(roh[p + 1:p + 1 + zb])
            for x in range(zb):
                l, o, lo = z[x - 4] if x >= 4 else 0, vor[x], vor[x - 4] if x >= 4 else 0
                if art == 1:
                    z[x] = (z[x] + l) & 255
                elif art == 2:
                    z[x] = (z[x] + o) & 255
                elif art == 3:
                    z[x] = (z[x] + (l + o) // 2) & 255
                elif art == 4:
                    s = l + o - lo
                    pa, pb, pc = abs(s - l), abs(s - o), abs(s - lo)
                    z[x] = (z[x] + (l if pa <= pb and pa <= pc else o if pb <= pc else lo)) & 255
            bild += z
            vor = z
        rgb = bytearray(b * h * 3)
        for k in range(3):
            rgb[k::3] = bild[k::4]
        return b, h, bytes(rgb), bytes(bild[3::4])
    except (OSError, ValueError, IndexError, struct.error, zlib.error):
        return None


def _zk(text):
    """Text für eine PDF-Zeichenkette."""
    return text.encode("cp1252", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


class _Blatt:
    def __init__(self):
        self.seiten, self.y = [], 0
        self.kopf = None                                # Spaltenkopf der laufenden Tabelle

    def neu(self):
        self.seiten.append([])
        self.y = HOEHE - RAND

    def text(self, x, y, text, groesse=9, fett=False):
        self.seiten[-1].append(b"BT /F%d %d Tf %d %d Td (%s) Tj ET" % (2 if fett else 1, groesse, x, y, _zk(text)))

    def linie(self, y):
        self.seiten[-1].append(b"0.6 G 0.5 w %d %d m %d %d l S 0 G" % (RAND, y, BREITE - RAND, y))

    def platz(self, hoehe):
        if self.y - hoehe < RAND + 20:
            self.neu()
            if self.kopf:
                self.zeile(*self.kopf, fett=True)

    def zeile(self, breiten, zellen, fett=False):
        """Eine Tabellenzeile; lange Texte werden umgebrochen (grob nach Zeichenzahl, Helvetica 9 pt)."""
        spalten = []
        for b, z in zip(breiten, zellen):
            n, teile = max(int(b / 5.0), 1), [""]
            for wort in str(z).split():
                while len(wort) > n:
                    teile.append(wort[:n])
                    wort = wort[n:]
                if teile[-1] and len(teile[-1]) + 1 + len(wort) > n:
                    teile.append(wort)
                else:
                    teile[-1] = (teile[-1] + " " + wort).strip()
            spalten.append([t for t in teile if t] or [""])
        hoehe = 12 * max(len(s) for s in spalten) + 2
        self.platz(hoehe)
        x = RAND
        for b, s in zip(breiten, spalten):
            for i, t in enumerate(s):
                self.text(x, self.y - 9 - 12 * i, t, 9, fett)
            x += b
        self.y -= hoehe

    def abschnitt(self, titel):
        self.kopf = None
        self.platz(60)                                  # Überschrift nie allein am Seitenende
        self.y -= 14
        self.text(RAND, self.y - 11, titel, 11, True)
        self.linie(self.y - 16)
        self.y -= 22

    def absatz(self, text):
        self.zeile([BREITE - 2 * RAND], [text])

    def tabelle(self, breiten, kopf, zeilen):
        self.platz(30)
        self.zeile(breiten, kopf, fett=True)
        self.kopf = (breiten, kopf)
        for z in zeilen:
            self.zeile(breiten, z)
        self.kopf = None


def _datei(seiten, bild):
    obj = [b"<< /Type /Catalog /Pages 2 0 R >>", None,
           b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
           b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"]

    def strom(kopf, daten):
        d = zlib.compress(daten)
        obj.append(b"<< %s /Filter /FlateDecode /Length %d >>\nstream\n%s\nendstream" % (kopf, len(d), d))
        return len(obj)

    bilder = b""
    if bild:
        b, h, rgb, alpha = bild
        maske = strom(b"/Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray /BitsPerComponent 8" % (b, h), alpha)
        nr = strom(b"/Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB /BitsPerComponent 8 /SMask %d 0 R" % (b, h, maske), rgb)
        bilder = b" /XObject << /Icon %d 0 R >>" % nr
    kinder = []
    for befehle in seiten:
        inhalt = strom(b"", b"\n".join(befehle))
        obj.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Resources << /Font << /F1 3 0 R /F2 4 0 R >>%s >> /Contents %d 0 R >>" % (BREITE, HOEHE, bilder, inhalt))
        kinder.append(len(obj))
    obj[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kinder), b" ".join(b"%d 0 R" % k for k in kinder))
    aus, stellen = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
    for i, o in enumerate(obj, 1):
        stellen.append(len(aus))
        aus += b"%d 0 obj\n%s\nendobj\n" % (i, o)
    tafel = len(aus)
    aus += b"xref\n0 %d\n0000000000 65535 f \n" % (len(obj) + 1) + b"".join(b"%010d 00000 n \n" % s for s in stellen)
    aus += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(obj) + 1, tafel)
    return bytes(aus)


def _datum(t):
    """Tag eines Protokolleintrags als JJJJ-MM-TT."""
    if isinstance(t, str):
        return t[:10]
    try:
        return datetime.date.fromtimestamp(t).isoformat()
    except (ValueError, TypeError, OSError, OverflowError):
        return ""


def stoerung(x):
    """Ist diese Protokollzeile eine Störung oder Unterbrechung?"""
    art = x.get("art")
    if art in ("getrennt", "luecke", "kopplung_abgelehnt"):
        return True
    if art in ("zustand", "zustand_einspeisung"):
        return (x.get("status") or {}).get("zustand") == "failsafe"
    return art in ("grenze", "einspeisegrenze") and not x.get("angenommen")


def tage_mit_empfang(protokoll, heute):
    """Abgeschlossene Tage, an denen der Empfang eingeschaltet war."""
    an, tag, erg = False, None, set()
    for x in protokoll:
        d = _datum(x.get("t"))
        if not d:
            continue
        while an and tag and tag < d:                       # Tage ohne jeden Eintrag zählen mit
            tag = (datetime.date.fromisoformat(tag) + datetime.timedelta(days=1)).isoformat()
            erg.add(tag)
        tag = d
        art = x.get("art")
        if art in ("empfang_ein", "zustand", "luecke", "verbunden"):
            an = True
            erg.add(d)
        elif art in ("empfang_aus", "dienst_ende"):
            an = False
    while an and tag and tag < heute:
        tag = (datetime.date.fromisoformat(tag) + datetime.timedelta(days=1)).isoformat()
        erg.add(tag)
    return sorted(t for t in erg if t < heute)


def ablegen(daten, anlage, icon=None, jetzt=None):
    """Legt für jeden abgeschlossenen Tag mit eingeschaltetem Empfang einmal `bericht/nachweise/emm_nachweis_<Tag>.pdf` ab. Gibt die neuen Tage zurück.
    Ohne eingeschalteten Empfang entsteht nichts. Vorhandene Nachweise werden nie überschrieben."""
    heute = (jetzt or datetime.datetime.now()).date().isoformat()
    ordner = os.path.join(daten, "bericht", "nachweise")
    neu = []
    for tag in tage_mit_empfang(eebus_konfig.protokoll(daten), heute):
        pfad = os.path.join(ordner, "emm_nachweis_%s.pdf" % tag)
        if os.path.exists(pfad):
            continue
        os.makedirs(ordner, exist_ok=True)
        with open(pfad + ".tmp", "wb") as f:
            f.write(erzeugen(daten, anlage, icon, jetzt, tag))
        os.replace(pfad + ".tmp", pfad)
        neu.append(tag)
    return neu


def erzeugen(daten, anlage, icon=None, jetzt=None, tag=None):
    """Das PDF als Bytes: Kopf, Geräte, Störungen, Ereignisse und Berechnungen. `anlage`: Name der Anlage, `icon`: Pfad zur PNG-Datei,
    `tag`: nur dieser Tag (JJJJ-MM-TT), sonst alles Aufgezeichnete."""
    jetzt = jetzt or datetime.datetime.now()
    protokoll = [x for x in eebus_konfig.protokoll(daten) if tag is None or _datum(x.get("t")) == tag]
    rechnung = [x for x in netzgrenze.nachweis(daten) if tag is None or _datum(x.get("t")) == tag]
    geraete, fehler = netzgrenze.geraete_lesen(daten)
    mindest = netzgrenze.mindestleistung(geraete)

    bild = _png(icon) if icon else None
    s = _Blatt()
    s.neu()
    links = RAND
    if bild:
        s.seiten[-1].append(b"q 48 0 0 48 %d %d cm /Icon Do Q" % (RAND, s.y - 48))
        links += 62
    s.text(links, s.y - 18, "EMM - Energy Management Module", 16, True)
    wer = stammdaten.lesen(daten)
    s.text(links, s.y - 34, "Anlage: " + (wer["anlage"] or anlage), 11)
    tage = [_wann(tag + "T00:00:00")[0]] * 2 if tag else [_wann(x.get("t"))[0] for x in protokoll[:1] + protokoll[-1:]]
    s.text(links, s.y - 48, "Nachweis Netzbegrenzung (§ 14a EnWG)" + (", %s bis %s" % (tage[0], tage[1]) if tage else ""), 9)
    s.y -= 56
    nummern = [t + ": " + wer[k] for t, k in (("Zählernummer", "zaehlernummer"), ("Marktlokation", "marktlokation")) if wer[k]]
    eigen = stammdaten.eebus_kennung(daten)
    if eigen:
        nummern += ["Seriennummer EMM: " + eigen["seriennummer"], "SHIP-ID: " + eigen["ship_id"]]
    for zeile in [wer["name"], wer["strasse"], wer["ort"]] + nummern:
        if zeile:
            s.text(RAND, s.y - 9, zeile, 10)
            s.y -= 13
    s.y -= 4
    s.absatz("Erstellt am %s um %s. Die Zeiten sind die Ortszeit des Geräts." % _wann(jetzt.timestamp()))

    s.abschnitt("So arbeitet EMM")
    s.absatz("Die Steuerbox des Messstellenbetreibers gibt über EEBUS vor, wie viel Leistung die steuerbaren Geräte aus dem Netz beziehen dürfen. "
             "EMM empfängt die Vorgabe, protokolliert sie und berechnet, wie sie sich auf die Geräte verteilt. Fehlt die Steuerbox, gilt ein Ersatzwert.")
    if netzschalten.eingeschaltet(daten):
        s.absatz("Umsetzung: EMM schaltet die verknüpften Ein/Aus-Lasten ab, wenn die Vorgabe es verlangt. Geräte ohne Verknüpfung oder mit Stufen "
                 "oder Leistungsvorgabe schaltet EMM nicht.")
    else:
        s.absatz("Umsetzung: Das Schalten ist ausgeschaltet. Dieses Dokument belegt dann den Empfang und die Berechnung, nicht die Umsetzung an den Geräten.")

    s.abschnitt("Geräte")
    if geraete:
        s.tabelle([220, 130, 80, 65], ["Name", "Art", "Anschluss", "§ 14a"],
                  [[g["name"], ARTEN.get(g["kategorie"], g["kategorie"]), watt(g["anschluss_w"]), "ja" if g["steuve"] else "nein"] for g in geraete])
    else:
        s.absatz("Die Geräteliste ist nicht lesbar." if fehler else "Noch keine Geräte eingetragen.")
    if mindest["w"] is not None:
        s.absatz("Zugesicherte Mindestleistung aus dem Netz (BK6-22-300, Anlage 1, Ziffer 4.5.2): " + watt(mindest["w"]))

    grenze = einspeisung.fest_grenze_w(daten)[0]
    if grenze is not None:
        s.absatz("Eingetragene Einspeisegrenze (§ 9 EEG): " + watt(grenze))

    s.abschnitt("Störungen und Unterbrechungen")
    stoerungen = [x for x in protokoll if stoerung(x)]
    if stoerungen:
        s.tabelle([65, 55, 305, 70], ["Datum", "Uhrzeit", "Störung", "Wert"], [list(_wann(x.get("t"))) + list(ereignis(x)) for x in stoerungen])
    else:
        s.absatz("Keine Störung aufgezeichnet.")

    s.abschnitt("Ereignisse")
    if protokoll:
        s.tabelle([65, 55, 305, 70], ["Datum", "Uhrzeit", "Ereignis", "Wert"], [list(_wann(x.get("t"))) + list(ereignis(x)) for x in protokoll])
    else:
        s.absatz("Noch keine Ereignisse.")

    geschaltet = [x for x in netzschalten.protokoll(daten) if tag is None or _datum(x.get("t")) == tag]
    s.abschnitt("Was EMM geschaltet hat")
    befehle = [x for x in geschaltet if x.get("art") in ("AUS", "WIEDER_EIN")]
    if befehle:
        s.tabelle([65, 55, 375], ["Datum", "Uhrzeit", "Schaltbefehl"],
                  [list(_wann(x.get("t"))) + [x.get("name", "?") + (" ausgeschaltet" if x["art"] == "AUS" else " wieder eingeschaltet")
                                              + ("" if x.get("ok") else " (FEHLGESCHLAGEN)") + (" (PROBE)" if x.get("probe") else "")] for x in befehle])
    else:
        s.absatz("Nichts.")
    messung = [x for x in geschaltet if x.get("art") == "MESSUNG"]
    if messung:
        s.abschnitt("Messwerte während der Begrenzung (jede Minute)")
        s.tabelle([65, 55, 100, 120, 155], ["Datum", "Uhrzeit", "Vorgabe", "Netzbezug Haus", "Verbrauch dieser Geräte"],
                  [list(_wann(x.get("t"))) + [watt(x.get("grenze_w")) + (" (PROBE)" if x.get("probe") else ""), watt(x.get("bezug_w")), watt(x.get("geraete_w"))] for x in messung])

    s.abschnitt("Was EMM daraus berechnet hat")
    if rechnung:
        zeilen = []
        for x in rechnung:
            teil = ", ".join("%s %s" % (z["name"], TEIL.get(z["art"], z["art"])) for z in x.get("zuteilung", []) if z.get("art") != "frei")
            zeilen.append(list(_wann(x.get("t"))) + ["frei" if x.get("grenze_w") is None else watt(x["grenze_w"]), teil or "keine Einschränkung"])
        s.tabelle([65, 55, 70, 305], ["Datum", "Uhrzeit", "Vorgabe", "Zuteilung"], zeilen)
    else:
        s.absatz("Noch keine Berechnung.")

    for nr, befehle in enumerate(s.seiten, 1):
        befehle.append(b"BT /F1 8 Tf %d 30 Td (%s) Tj ET" % (BREITE - RAND - 60, _zk("Seite %d von %d" % (nr, len(s.seiten)))))
    return _datei(s.seiten, bild)
