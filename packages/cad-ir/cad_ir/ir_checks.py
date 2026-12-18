import math
from typing import Any, Dict, List

from .model import BaseBox, BasePlate, Boss, Hole, PartIR


def validate_ir(ir: PartIR) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []

    # Rule 1: Exactly one base feature
    try:
        base = ir.base()
    except ValueError as e:
        issues.append({"severity": "error", "feature": "base", "message": str(e)})
        base = None

    # Rule 2: Duplicate feature ids
    seen_ids = set()
    for f in ir.features:
        if f.id in seen_ids:
            issues.append(
                {"severity": "error", "feature": f.id, "message": f"Duplicate feature id: {f.id}"}
            )
        seen_ids.add(f.id)

    # Rule 3: Any non-finite float anywhere in feature dumps
    def check_finite(obj: Any, feature_id: str, path: str = ""):
        if isinstance(obj, float) and not math.isfinite(obj):
            issues.append(
                {
                    "severity": "error",
                    "feature": feature_id,
                    "message": f"Non-finite float at {path}",
                }
            )
        elif isinstance(obj, dict):
            for k, v in obj.items():
                check_finite(v, feature_id, f"{path}.{k}" if path else k)
        elif isinstance(obj, list) or isinstance(obj, tuple):
            for i, v in enumerate(obj):
                check_finite(v, feature_id, f"{path}[{i}]" if path else str(i))

    for f in ir.features:
        check_finite(f.model_dump(), f.id)

    # Rule 4 & 6 & 7
    if base:
        if isinstance(base, BasePlate):
            base_size_x = base.size_x_mm
            base_size_y = base.size_y_mm
            base_center = base.center
            base_min_z = 0.0
            base_max_z = base.thickness_mm
        elif isinstance(base, BaseBox):
            base_size_x = base.size_x_mm
            base_size_y = base.size_y_mm
            base_center = (0.0, 0.0)
            base_min_z = 0.0
            base_max_z = base.height_mm
        else:
            # Should not happen if base() returns BasePlate or BaseBox, but just in case
            base_size_x = 0.0
            base_size_y = 0.0
            base_center = (0.0, 0.0)
            base_min_z = 0.0
            base_max_z = 0.0

        for f in ir.features:
            # Rule 4: Holes/bosses whose position falls outside the base footprint
            if isinstance(f, (Hole, Boss)):
                pos_x, pos_y = f.position
                dx = abs(pos_x - base_center[0])
                dy = abs(pos_y - base_center[1])
                # > size_x/2 means outside
                if dx > base_size_x / 2 or dy > base_size_y / 2:
                    issues.append(
                        {
                            "severity": "error",
                            "feature": f.id,
                            "message": "Position outside base footprint",
                        }
                    )

            # Rule 6: Hole dia <= 0 or >= min(base dims)
            if isinstance(f, Hole):
                min_base_dim = min(base_size_x, base_size_y)
                if f.dia_mm <= 0 or f.dia_mm >= min_base_dim:
                    issues.append(
                        {
                            "severity": "error",
                            "feature": f.id,
                            "message": f"Invalid hole diameter: {f.dia_mm}",
                        }
                    )

        # Rule 7: Envelope declared and base exceeds it
        if ir.envelope_min and ir.envelope_max:
            env_min_x, env_min_y, env_min_z = ir.envelope_min
            env_max_x, env_max_y, env_max_z = ir.envelope_max
            base_min_x = base_center[0] - base_size_x / 2
            base_max_x = base_center[0] + base_size_x / 2
            base_min_y = base_center[1] - base_size_y / 2
            base_max_y = base_center[1] + base_size_y / 2
            
            # Using simple float comparison with small epsilon could be needed, but strictly > or < should suffice for now
            if (
                base_min_x < env_min_x
                or base_max_x > env_max_x
                or base_min_y < env_min_y
                or base_max_y > env_max_y
                or base_min_z < env_min_z
                or base_max_z > env_max_z
            ):
                # Advisory only: a base exceeding its envelope still builds valid
                # geometry, so this is a design contradiction (not a generation
                # blocker). The deterministic hard validator chk-bbox owns
                # enforcement and fails the run gracefully post-build; raising
                # here would abort generation and prevent that graceful failure.
                issues.append(
                    {"severity": "warning", "feature": base.id, "message": "Base exceeds envelope"}
                )

    # Rule 5: Two holes on the same face whose circles overlap (distance < sum of radii)
    holes_by_face = {"top": [], "bottom": []}
    for f in ir.features:
        if isinstance(f, Hole):
            holes_by_face[f.from_face].append(f)

    for face, holes in holes_by_face.items():
        for i in range(len(holes)):
            for j in range(i + 1, len(holes)):
                h1, h2 = holes[i], holes[j]
                dist = math.hypot(
                    h1.position[0] - h2.position[0], h1.position[1] - h2.position[1]
                )
                sum_radii = (h1.dia_mm + h2.dia_mm) / 2
                if dist < sum_radii:
                    # Report warning
                    issues.append(
                        {
                            "severity": "warn",
                            "feature": h1.id,
                            "message": f"Hole {h1.id} overlaps with hole {h2.id}",
                        }
                    )

    return issues
