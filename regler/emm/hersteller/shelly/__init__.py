"""Shelly: Profile (Komponenten, Messwerte, Modellinfo) über HTTP-RPC. Meldet das Profil-Modul als Dienst `shelly-rpc-http` im Register an."""
from emm.hersteller.shelly import shellyprofil

DIENSTE = {shellyprofil.PROTOKOLL: shellyprofil}
