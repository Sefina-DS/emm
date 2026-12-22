"""SolaX: Register, Telegramme, Treiber, Dongle. Meldet seine Messtreiber (hybrid, pro, mic) im Treiber-Register an."""
from emm.hersteller.solax.messtreiber import treiber as _treiber

TREIBER = _treiber()
