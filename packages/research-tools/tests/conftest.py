from __future__ import annotations

import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = PACKAGE_ROOT.parents[1]
PACKAGE_ROOTS = (
    PACKAGE_ROOT,
    REPOSITORY / "packages" / "model-router",
    REPOSITORY / "packages" / "tool-runtime",
)
for package_root in PACKAGE_ROOTS:
    if str(package_root) not in sys.path:
        sys.path.insert(0, str(package_root))
