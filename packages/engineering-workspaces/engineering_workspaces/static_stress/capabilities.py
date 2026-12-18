"""Truthful capability detection for the real Gmsh/CalculiX workflow."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class StaticStressCapability:
    available: bool
    gmsh_binary: Path | None
    calculix_binary: Path | None
    reason: str | None
    backend: str = "gmsh-calculix"

    def as_mapping(self) -> dict[str, str | bool | None]:
        return {
            "available": self.available,
            "backend": self.backend,
            "reason": self.reason,
        }


def detect_static_stress_capability(
    *,
    containment_available: bool,
    which: Callable[[str], str | None] = shutil.which,
) -> StaticStressCapability:
    """Report unavailable unless both fixed backends and containment are real."""

    gmsh = which("gmsh")
    calculix = which("ccx") or which("calculix")
    if not containment_available:
        return StaticStressCapability(False, None, None, "strong containment is unavailable")
    missing = [name for name, value in (("gmsh", gmsh), ("ccx/calculix", calculix)) if value is None]
    if missing:
        return StaticStressCapability(
            False,
            Path(gmsh).resolve() if gmsh else None,
            Path(calculix).resolve() if calculix else None,
            f"missing required executable(s): {', '.join(missing)}",
        )
    return StaticStressCapability(
        True,
        Path(gmsh).resolve(),
        Path(calculix).resolve(),
        None,
    )
