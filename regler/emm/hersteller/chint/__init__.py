"""CHINT: Netzzähler DTSU666 (nur Lesen). Meldet seinen Messtreiber im Treiber-Register an."""
from emm.hersteller.chint.messtreiber import treiber as _treiber

TREIBER = _treiber()
