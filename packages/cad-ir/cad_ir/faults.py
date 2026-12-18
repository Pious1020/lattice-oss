"""Generic IR-level fault injection for break/repair demos and repair-efficacy evals.

Faults mutate a COPY of the IR (the generated geometry lies); postconditions and
probes always derive from the CLEAN IR (the intent). The validator must catch
every injected fault — that is the point.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from .model import PartIR


class Fault(BaseModel):
    kind: Literal[
        "shift_holes",
        "wrong_diameter",
        "drop_feature",
        "thin_base",
        "rotate_pattern",
        "oversize_boss",
        "shift_cutout",
        "shrink_base",
    ]
    interface: str | None = None   # target features realizing this interface
    feature_id: str | None = None  # or one specific feature
    dx_mm: float = 0.0
    dy_mm: float = 0.0
    dia_mm: float | None = None
    scale: float | None = None     # thin_base: thickness multiplier
    angle_deg: float = 0.0
    du_mm: float = 0.0


def _targets(ir: PartIR, fault: Fault) -> list[str]:
    if fault.feature_id:
        return [fault.feature_id]
    if fault.interface:
        return [f.id for f in ir.features if f.provenance.interface == fault.interface]
    return []


def apply_fault(ir: PartIR, fault: Fault) -> PartIR:
    ids = set(_targets(ir, fault))
    features: list[Any] = []
    
    # Calculate centroid of target hole/boss features for rotate_pattern
    cx, cy = 0.0, 0.0
    if fault.kind == "rotate_pattern":
        target_features = [f for f in ir.features if f.id in ids and f.kind in ("hole", "boss")]
        if target_features:
            cx = sum(f.position[0] for f in target_features) / len(target_features)
            cy = sum(f.position[1] for f in target_features) / len(target_features)

    for f in ir.features:
        if (
            f.id not in ids
            and not (fault.kind == "thin_base" and f.kind in ("base_plate", "base_box"))
            and not (fault.kind == "shrink_base" and f.kind in ("base_plate", "base_box"))
        ):
            features.append(f)
            continue
        if fault.kind == "shift_holes" and f.kind in ("hole", "boss"):
            features.append(f.model_copy(update={
                "position": (f.position[0] + fault.dx_mm, f.position[1] + fault.dy_mm)}))
        elif fault.kind == "wrong_diameter" and f.kind == "hole":
            features.append(f.model_copy(update={"dia_mm": fault.dia_mm or f.dia_mm * 0.6}))
        elif fault.kind == "drop_feature":
            continue  # feature silently omitted — classic generation bug
        elif fault.kind == "thin_base" and f.kind == "base_plate":
            features.append(f.model_copy(update={
                "thickness_mm": f.thickness_mm * (fault.scale or 0.3)}))
        elif fault.kind == "thin_base" and f.kind == "base_box":
            features.append(f.model_copy(update={"wall_mm": f.wall_mm * (fault.scale or 0.3)}))
        elif fault.kind == "rotate_pattern" and f.kind in ("hole", "boss"):
            import math
            theta = math.radians(fault.angle_deg)
            cos_t = math.cos(theta)
            sin_t = math.sin(theta)
            dx = f.position[0] - cx
            dy = f.position[1] - cy
            nx = cx + dx * cos_t - dy * sin_t
            ny = cy + dx * sin_t + dy * cos_t
            features.append(f.model_copy(update={"position": (nx, ny)}))
        elif fault.kind == "oversize_boss" and f.kind == "boss":
            scale = fault.scale if fault.scale is not None else 1.5
            features.append(f.model_copy(update={"od_mm": f.od_mm * scale}))
        elif fault.kind == "shift_cutout" and f.kind == "cutout":
            features.append(f.model_copy(update={"center_u_mm": f.center_u_mm + fault.du_mm}))
        elif fault.kind == "shrink_base" and f.kind == "base_plate":
            scale = fault.scale if fault.scale is not None else 0.9
            features.append(f.model_copy(update={
                "size_x_mm": f.size_x_mm * scale,
                "size_y_mm": f.size_y_mm * scale,
            }))
        elif fault.kind == "shrink_base" and f.kind == "base_box":
            scale = fault.scale if fault.scale is not None else 0.9
            features.append(f.model_copy(update={
                "size_x_mm": f.size_x_mm * scale,
                "size_y_mm": f.size_y_mm * scale,
            }))
        else:
            features.append(f)
    return ir.model_copy(update={"features": features})
