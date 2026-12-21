"""Bootstrap for the isolated, bundled Python interpreter."""

import sys
import traceback
from pathlib import Path

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root))
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        from se_agent.desktop import main

        main(preview_index=root.parent / "PreviewIndex")
    except BaseException as exc:
        print("ERROR " + str(exc).replace("\n", " ")[:550], flush=True)
        traceback.print_exc()
        sys.exit(1)
