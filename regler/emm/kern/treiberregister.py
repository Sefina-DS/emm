"""Register der Messtreiber (P4 Schritt 2d, `PLAN.md` §6b). Der Kern fragt hier nach der Bauart; welcher Hersteller dahinter steht, weiß nur das Hersteller-Paket.

Anmeldung: jedes Paket `emm/hersteller/<name>/` darf in seiner `__init__.py` eine Liste `TREIBER` (Instanzen von `Messtreiber`) bereitstellen. `lade_hersteller()`
findet alle Pakete und meldet ihre Treiber an. Die Importe geschehen dynamisch über den Paketnamen, der Kern nennt keinen Hersteller.
"""
import importlib
import pkgutil

from emm.kern.treiber_schnittstelle import ROLLE_NETZZAEHLER

_treiber = {}
_dienste = {}
_geladen = False


def registriere(treiber):
    """Meldet einen Treiber an. Zwei Treiber für dieselbe Bauart sind ein Fehler."""
    if not getattr(treiber, "art", None):
        raise ValueError("Treiber ohne Bauart")
    if treiber.art in _treiber and _treiber[treiber.art] is not treiber:
        raise ValueError("Bauart %r ist schon angemeldet (%s)" % (treiber.art, _treiber[treiber.art].hersteller))
    _treiber[treiber.art] = treiber


def abmelden(art):
    _treiber.pop(art, None)


def lade_hersteller(nur_einmal=True):
    """Importiert alle Pakete unter `emm.hersteller` und meldet deren `TREIBER` an."""
    global _geladen
    if _geladen and nur_einmal:
        return
    _geladen = True
    paket = importlib.import_module("emm.hersteller")
    for info in pkgutil.iter_modules(paket.__path__):
        if not info.ispkg:
            continue
        modul = importlib.import_module("%s.%s" % (paket.__name__, info.name))
        for t in getattr(modul, "TREIBER", []):
            registriere(t)
        _dienste.update(getattr(modul, "DIENSTE", {}))


def dienst(name):
    """Hilfsmodul eines Hersteller-Pakets für ein Protokoll (Paket-Attribut `DIENSTE = {name: modul}`), zum Beispiel `"shelly-rpc-http"`; `None`, wenn es keins gibt."""
    lade_hersteller()
    return _dienste.get(name)


class _DienstProxy:
    """Stellvertreter, der erst beim Zugriff das Modul des Dienstes holt (so bleibt `shellyprofil.funktion(...)` im Kern lesbar und im Test ersetzbar)."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attr):
        d = dienst(self._name)
        if d is None:
            raise AttributeError("Dienst %r ist nicht angemeldet (%s)" % (self._name, attr))
        return getattr(d, attr)


def dienst_proxy(name):
    return _DienstProxy(name)


def treiber_fuer(art):
    """Der Treiber der Bauart oder `None`."""
    lade_hersteller()
    return _treiber.get(art)


def alle():
    """Alle angemeldeten Treiber (Bauart -> Treiber)."""
    lade_hersteller()
    return dict(_treiber)


def mit_rolle(rolle):
    """Alle Treiber einer Rolle, in der Reihenfolge der Anmeldung."""
    lade_hersteller()
    return [t for t in _treiber.values() if getattr(t, "rolle", None) == rolle]


def netzzaehler():
    """Der (erste) Netzzähler-Treiber oder `None`."""
    z = mit_rolle(ROLLE_NETZZAEHLER)
    return z[0] if z else None


def wechselrichter_arten():
    """Bauarten aller Wechselrichter-Treiber in der Reihenfolge der Anmeldung (Standardausstattung einer Anlage ohne Angabe)."""
    from emm.kern.treiber_schnittstelle import ROLLE_WECHSELRICHTER
    return tuple(t.art for t in mit_rolle(ROLLE_WECHSELRICHTER))


def standard_ac_arten():
    """Bauarten, deren AC-Leistung aus den Abfragedateien gelesen wird (ohne die mit eigener Messung wie der Hybrid)."""
    from emm.kern.treiber_schnittstelle import ROLLE_WECHSELRICHTER
    return tuple(t.art for t in mit_rolle(ROLLE_WECHSELRICHTER) if t.ac_block_start() is not None)


def ct_muster(art):
    t = treiber_fuer(art)
    return t.ct_muster if t else None


def online_schwelle(rolle, standard=45.0):
    """Online-Schwelle (s) der Treiber einer Rolle (der erste zählt)."""
    t = mit_rolle(rolle)
    return t[0].online_schwelle_s if t else standard


def rs485_ab(art):
    """Zeitpunkt (epoch), ab dem die Werte der Bauart aus RS485 kommen, sonst `None` (nie Dongle)."""
    t = treiber_fuer(art)
    return t.rs485_ab() if t else None


def hat_messpunkt(art, name):
    t = treiber_fuer(art)
    return bool(t) and name in t.messpunkte
