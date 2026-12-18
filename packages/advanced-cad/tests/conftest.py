"""Make the new package importable before Goal 3 performs root workspace integration."""

from __future__ import annotations

import sys
from pathlib import Path


PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
if PACKAGE_ROOT not in sys.path:
    sys.path.insert(0, PACKAGE_ROOT)
