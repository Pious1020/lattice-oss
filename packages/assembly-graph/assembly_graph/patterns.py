"""Shared pattern-position expansion — THE single source of hole positions.

Consumed by: cad_ir builders, probe derivation, validator edge checks, preview
markers. Replaces the per-example `hole_probes_for` copies and the validator's
private `_pattern_hole_positions`. Positions are in-plane (x, y) relative to the
interface's `origin_in_frame`, mm.

Spec keys (see lattice_ops/DATA_MODEL.md "Pattern spec conventions"):
  rect:     nx, ny, dx_mm, dy_mm [, center_mm]
  line:     n, pitch_mm, axis ("x"|"y") [, center_mm]
  circular: n, radius_mm [, start_deg] [, center_mm]
  points:   explicit [[x, y], ...] coordinates
  none:     single position at center_mm (default (0,0))

Legacy records that predate the explicit ``pattern`` discriminator are
inferred as ``rect`` when they carry nx/ny and as ``line`` when they carry n.
Keeping that compatibility here prevents validators and CAD builders from
silently disagreeing about the same stored interface.
"""

from __future__ import annotations

import math
from typing import Any

Vec2 = tuple[float, float]


def expand_pattern(spec: dict[str, Any]) -> list[Vec2]:
    cx, cy = spec.get("center_mm", (0.0, 0.0))
    pattern = spec.get("pattern")
    if pattern is None and all(
        key in spec for key in ("nx", "ny", "dx_mm", "dy_mm")
    ):
        pattern = "rect"
    elif pattern is None and all(key in spec for key in ("n", "pitch_mm")):
        pattern = "line"
    if pattern == "rect":
        nx, ny = int(spec["nx"]), int(spec["ny"])
        dx, dy = float(spec["dx_mm"]), float(spec["dy_mm"])
        return [
            (cx + (i - (nx - 1) / 2) * dx, cy + (j - (ny - 1) / 2) * dy)
            for i in range(nx) for j in range(ny)
        ]
    if pattern == "line":
        n, pitch = int(spec["n"]), float(spec["pitch_mm"])
        axis = spec.get("axis", "x")
        return [
            (cx + (i - (n - 1) / 2) * pitch, cy) if axis == "x"
            else (cx, cy + (i - (n - 1) / 2) * pitch)
            for i in range(n)
        ]
    if pattern == "circular":
        n, r = int(spec["n"]), float(spec["radius_mm"])
        start = math.radians(float(spec.get("start_deg", 0.0)))
        return [
            (cx + r * math.cos(start + 2 * math.pi * i / n),
             cy + r * math.sin(start + 2 * math.pi * i / n))
            for i in range(n)
        ]
    if pattern == "points":
        points = spec.get("points", [])
        if not isinstance(points, list) or not points:
            raise ValueError("points pattern requires a non-empty points list")
        out: list[Vec2] = []
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError("each points pattern entry must be [x, y]")
            out.append((float(point[0]), float(point[1])))
        return out
    if pattern is None:
        return [(cx, cy)]
    raise ValueError(f"unknown pattern kind: {pattern!r}")
