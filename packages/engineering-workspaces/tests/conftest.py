from __future__ import annotations

import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[3]
PACKAGE_ROOTS = (
    REPOSITORY / "packages" / "engineering-workspaces",
    REPOSITORY / "packages" / "model-router",
    REPOSITORY / "packages" / "tool-runtime",
    REPOSITORY / "packages" / "virtual-cad",
)
for package_root in PACKAGE_ROOTS:
    if str(package_root) not in sys.path:
        sys.path.insert(0, str(package_root))
