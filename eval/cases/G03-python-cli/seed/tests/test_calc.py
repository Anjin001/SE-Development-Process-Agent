import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CalcCliTest(unittest.TestCase):
    def test_multiplies(self):
        result = subprocess.run([sys.executable, "calc.py", "2", "3"], cwd=ROOT,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "6")

    def test_missing_args(self):
        result = subprocess.run([sys.executable, "calc.py"], cwd=ROOT,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
