from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
for source_root in (ROOT / "algorithm" / "src", ROOT / "viewer" / "src", ROOT / "host"):
    value = str(source_root)
    if value not in sys.path:
        sys.path.insert(0, value)
