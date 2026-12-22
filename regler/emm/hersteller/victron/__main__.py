"""`python -m emm.hersteller.victron <Adresse> [Port]`: listet alles, was ein Victron GX über Modbus TCP lesbar anbietet (nur Lesen, nichts wird geschrieben)."""
import sys

from emm.hersteller.victron import gx


def main(argv):
    if len(argv) < 2:
        print("Aufruf: python -m emm.hersteller.victron <Adresse> [Port]")
        return 2
    host, port = argv[1], int(argv[2]) if len(argv) > 2 else 502
    beschr = {n: d.get("beschreibung") for n, d in gx.geraetetypen().items()}
    for e in gx.uebersicht(host, port):
        print("Unit %d" % e["unit"])
        for name, r in e["typen"].items():
            print("  Gerätetyp %s (%s): Seriennummer %s, CustomName %s%s" % (name, beschr.get(name), r["seriennr"], r["name"],
                                                                        ", nicht lesbar: " + ", ".join(r["nicht_lesbar"]) if r["nicht_lesbar"] else ""))
            for k, v in sorted(r["werte"].items()):
                print("      %-30s %s" % (k, v))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
