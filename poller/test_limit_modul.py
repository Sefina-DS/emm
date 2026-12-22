"""Fehler vom 2026-12-18 20:22: Die Schreibwerkzeuge laden `schreiblimit.py` per Pfad. Das Modul importiert `emm.kern.profilsuche`; ein Dienst hat kein
PYTHONPATH, das Laden scheiterte mit `No module named 'emm'` (vor dem ersten Telegramm). Das Laden muss ohne Suchpfad gelingen (nur Linux, die Werkzeuge brauchen termios)."""
import os, subprocess, sys, tempfile, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
MODUL = os.path.abspath(os.path.join(HIER, "..", "regler", "emm", "kern", "schreiblimit.py"))


@unittest.skipUnless(sys.platform != "win32", "braucht termios")
class LimitModulOhnePythonpath(unittest.TestCase):
    def test_laden_ohne_suchpfad(self):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "EMM_PFAD")}
        code = ("import sys; sys.path.insert(0, %r); import rs485_uhr, rs485_schreiben, rs485_einstellung as e; "
                "assert hasattr(rs485_uhr.limit_modul(%r), 'erlaube'); "
                "assert hasattr(rs485_schreiben.limit_pruefer(%r), 'erlaube'); assert hasattr(e.limit_pruefer(%r), 'erlaube')") % (HIER, MODUL, MODUL, MODUL)
        r = subprocess.run([sys.executable, "-c", code], cwd=tempfile.mkdtemp(), env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-600:])


if __name__ == "__main__":
    unittest.main()
