"""Hidden acceptance for G03."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(os.environ["CASE_WORKSPACE"])
    script = root / "calc.py"
    assert script.is_file(), "calc.py missing"
    result = subprocess.run([sys.executable, "calc.py", "2", "3"], cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "6", result.stdout
    bad = subprocess.run([sys.executable, "calc.py"], cwd=root, capture_output=True, text=True)
    assert bad.returncode != 0, "missing args must fail"
    print("G03 hidden checks passed")


if __name__ == "__main__":
    main()
