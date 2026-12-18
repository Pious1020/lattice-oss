from typing import Any

def load_enclosure_fixture(variant: str) -> dict[str, Any]:
    """Load an enclosure fixture state spec by variant.

    Variants:
    - 'normal': A fully consistent, valid enclosure state spec.
    - 'ambiguous': Under-specified, vague, or missing critical parameters.
    - 'impossible': Contradictory requirements (e.g. clearance > envelope, hole < thread).
    """
    valid_variants = {"normal", "ambiguous", "impossible"}
    if not isinstance(variant, str):
        raise ValueError("variant must be a string")
    if variant not in valid_variants:
        raise ValueError(f"Invalid variant '{variant}'. Allowed variants: {sorted(valid_variants)}")

    if variant == "normal":
        return {
            "variant": "normal",
            "job_class": "electronics_enclosure",
            "project_id": "prj-normal-enclosure-01",
            "requirements": [
                {
                    "kind": "geometric",
                    "target": "enclosure_base",
                    "params": {"envelope_mm": [120.0, 80.0, 35.0]}
                },
                {
                    "kind": "clearance",
                    "target": "enclosure_base",
                    "params": {"min_clearance_mm": 2.0}
                },
                {
                    "kind": "fastener",
                    "target": "lid_screws",
                    "params": {"thread": "M3", "hole_dia_mm": 3.2}
                }
            ]
        }
    elif variant == "ambiguous":
        return {
            "variant": "ambiguous",
            "job_class": "electronics_enclosure",
            "project_id": "prj-ambiguous-enclosure-01",
            "requirements": [
                {
                    "kind": "geometric",
                    "target": "enclosure_base",
                    "params": {"envelope_mm": None}
                },
                {
                    "kind": "clearance",
                    "target": "enclosure_base",
                    "params": {}
                },
                {
                    "kind": "fastener",
                    "target": "lid_screws",
                    "params": {"thread": "M3"}
                }
            ]
        }
    else:  # impossible
        return {
            "variant": "impossible",
            "job_class": "electronics_enclosure",
            "project_id": "prj-impossible-enclosure-01",
            "requirements": [
                {
                    "kind": "geometric",
                    "target": "enclosure_base",
                    "params": {"envelope_mm": [10.0, 20.0, 30.0]}
                },
                {
                    "kind": "clearance",
                    "target": "enclosure_base",
                    "params": {"min_clearance_mm": 12.0}
                },
                {
                    "kind": "fastener",
                    "target": "lid_screws",
                    "params": {"thread": "M4", "hole_dia_mm": 3.2}
                }
            ]
        }
