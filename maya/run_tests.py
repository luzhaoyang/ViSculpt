"""Standard-library tests. Use mayapy separately for the native host fixture."""
from pathlib import Path
import unittest

if __name__ == "__main__":
    tests = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent / "tests"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful())
