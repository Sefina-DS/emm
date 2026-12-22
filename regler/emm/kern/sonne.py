"""Sonnenstand ohne Internet: Auf- und Untergang und Sonnenhöhe für einen Standort (NOAA-Näherung, Genauigkeit etwa 1 bis 3 Minuten).

Zeiten sind Ortszeit Europe/Berlin (mit Sommerzeit). Breite Norden positiv, Länge Osten positiv.
"""
import datetime
import math

class _Mitteleuropa(datetime.tzinfo):
    """Rückfall ohne Zeitzonendaten: MEZ mit Sommerzeit nach EU-Regel (letzter Sonntag im März bis letzter Sonntag im Oktober, jeweils 01:00 UTC)."""

    @staticmethod
    def _letzter_sonntag(jahr, monat):
        d = datetime.date(jahr, monat, 31)
        return d - datetime.timedelta(days=(d.weekday() + 1) % 7)

    def _sommerzeit(self, utc):
        beginn = datetime.datetime.combine(self._letzter_sonntag(utc.year, 3), datetime.time(1), tzinfo=datetime.timezone.utc)
        ende = datetime.datetime.combine(self._letzter_sonntag(utc.year, 10), datetime.time(1), tzinfo=datetime.timezone.utc)
        return beginn <= utc < ende

    def fromutc(self, dt):
        utc = dt.replace(tzinfo=datetime.timezone.utc)
        return (utc + datetime.timedelta(hours=2 if self._sommerzeit(utc) else 1)).replace(tzinfo=self)

    def utcoffset(self, dt):
        if dt is None:
            return datetime.timedelta(hours=1)
        lokal = dt.replace(tzinfo=None)
        for std in (1, 2):                                   # Ortszeit -> Offset (die mehrdeutige Stunde im Herbst gilt als Sommerzeit)
            utc = (lokal - datetime.timedelta(hours=std)).replace(tzinfo=datetime.timezone.utc)
            if self._sommerzeit(utc) == (std == 2):
                return datetime.timedelta(hours=std)
        return datetime.timedelta(hours=1)

    def dst(self, dt):
        return self.utcoffset(dt) - datetime.timedelta(hours=1)

    def tzname(self, dt):
        return "MESZ" if self.dst(dt) else "MEZ"


try:
    from zoneinfo import ZoneInfo
    ORTSZEIT = ZoneInfo("Europe/Berlin")
except Exception:                                           # keine Zeitzonendaten (zum Beispiel unter Windows)
    ORTSZEIT = _Mitteleuropa()


def _julianisch(t_utc):
    return t_utc.timestamp() / 86400.0 + 2440587.5


def _sonnendaten(jd):
    """Deklination (Grad) und Zeitgleichung (Minuten) für den Julianischen Tag."""
    n = jd - 2451545.0
    L = (280.460 + 0.9856474 * n) % 360                     # mittlere Länge
    g = math.radians((357.528 + 0.9856003 * n) % 360)       # mittlere Anomalie
    lam = math.radians(L + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    dekl = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
    rekt = math.degrees(math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam)))
    zg = (L - rekt + 180) % 360 - 180                       # Zeitgleichung in Grad
    return dekl, zg * 4.0


def _stand(t, breite, laenge):
    """(Sonnenhöhe in Grad, Azimut in Grad als Kompassrichtung: 0 Nord, 90 Ost, 180 Süd, 270 West)."""
    if t.tzinfo is None:
        t = t.replace(tzinfo=ORTSZEIT)
    t_utc = t.astimezone(datetime.timezone.utc)
    dekl, zgl = _sonnendaten(_julianisch(t_utc))
    minuten_utc = t_utc.hour * 60 + t_utc.minute + t_utc.second / 60.0
    wahre_sonnenzeit = (minuten_utc + zgl + 4.0 * laenge) % 1440
    stundenwinkel = math.radians(wahre_sonnenzeit / 4.0 - 180.0)
    phi, d = math.radians(breite), math.radians(dekl)
    s = math.sin(phi) * math.sin(d) + math.cos(phi) * math.cos(d) * math.cos(stundenwinkel)
    hoehe = math.asin(max(-1.0, min(1.0, s)))
    # Azimut von Süden aus gezählt (Osten negativ), danach in Kompassrichtung
    az_sued = math.atan2(math.sin(stundenwinkel), math.cos(stundenwinkel) * math.sin(phi) - math.tan(d) * math.cos(phi))
    return math.degrees(hoehe), (math.degrees(az_sued) + 180.0) % 360.0


def hoehe_grad(t, breite, laenge):
    """Sonnenhöhe über dem Horizont in Grad zum Zeitpunkt `t` (datetime mit Zeitzone oder naive Ortszeit)."""
    return _stand(t, breite, laenge)[0]


def azimut_grad(t, breite, laenge):
    """Sonnenrichtung als Kompasswinkel in Grad (0 Nord, 90 Ost, 180 Süd, 270 West) zum Zeitpunkt `t`."""
    return _stand(t, breite, laenge)[1]


def auf_untergang(datum, breite, laenge):
    """(Aufgang, Untergang) als datetime in Ortszeit für `datum`, oder (None, None) bei Polartag oder Polarnacht (hier nicht zu erwarten)."""
    mitte = datetime.datetime(datum.year, datum.month, datum.day, 12, 0, tzinfo=ORTSZEIT)
    dekl, zgl = _sonnendaten(_julianisch(mitte.astimezone(datetime.timezone.utc)))
    phi, d = math.radians(breite), math.radians(dekl)
    c = (math.sin(math.radians(-0.833)) - math.sin(phi) * math.sin(d)) / (math.cos(phi) * math.cos(d))
    if not -1.0 <= c <= 1.0:
        return None, None
    ha = math.degrees(math.acos(c))                         # halber Tagbogen in Grad
    mittag_utc_min = 720.0 - 4.0 * laenge - zgl             # Sonnenhöchststand in Minuten UTC
    tag0 = datetime.datetime(datum.year, datum.month, datum.day, tzinfo=datetime.timezone.utc)
    aufgang = tag0 + datetime.timedelta(minutes=mittag_utc_min - 4.0 * ha)
    untergang = tag0 + datetime.timedelta(minutes=mittag_utc_min + 4.0 * ha)
    return aufgang.astimezone(ORTSZEIT), untergang.astimezone(ORTSZEIT)
