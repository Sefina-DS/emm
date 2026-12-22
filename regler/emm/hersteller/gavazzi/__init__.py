"""Carlo Gavazzi: Energiezähler EM24 (Ethernet, Modbus TCP). Nur lesend; Register aus `REGISTER_EM24.md` (Herstellerdokument Revision 1.3, noch nicht am Gerät geprüft).
Die Kennungsprobe meldet sich bei der Modbus-Suche an."""
from emm.hersteller.gavazzi import em24
from emm.kern import modbus_suche

if em24.erkennen not in modbus_suche.PROBEN:
    modbus_suche.PROBEN.append(em24.erkennen)
