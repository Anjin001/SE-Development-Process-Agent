"""Hidden acceptance for G02: run the CLI from the committed workspace."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(os.environ["CASE_WORKSPACE"])
    script = root / "add.js"
    assert script.is_file(), "add.js missing"
    ok = subprocess.run([sys.executable, "-c", "import sys; print(sys.executable)"], capture_output=True)
    node = os.environ.get("NODE_BIN", "node")
    result = subprocess.run([node, "add.js", "2", "3"], cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "5", result.stdout
    bad = subprocess.run([node, "add.js"], cwd=root, capture_output=True, text=True)
    assert bad.returncode != 0, "missing args must fail"
    print("G02 hidden checks passed")


if __name__ == "__main__":
    main()
