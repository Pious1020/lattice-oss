from design_state import ValidationResult, parse_entity


def test_validation_result_schema_round_trip():
    evidence = ValidationResult(
        id="vr-clearance-001",
        check="min_clearance",
        severity="hard",
        target={"component": "cmp-bracket", "interface": "ifc-mount"},
        status="pass",
        measured={
            "metric": "clearance_mm",
            "value": 1.25,
            "threshold_mm": 0.5,
            "samples": [
                {"location": "corner-a", "clearance_mm": 1.31},
                {"location": "corner-b", "clearance_mm": 1.28},
            ],
        },
        message="clearance verified",
        suggested_fix=None,
        run="run-0001",
        state_version="ver-0001",
    )

    dumped = evidence.model_dump()
    again = parse_entity(dumped)

    assert again == evidence
    assert dumped["type"] == "validation_result"
    assert dumped["check"] == "min_clearance"
    assert dumped["severity"] == "hard"
    assert dumped["status"] == "pass"
    assert dumped["target"] == {"component": "cmp-bracket", "interface": "ifc-mount"}
    assert dumped["measured"]["samples"][0]["location"] == "corner-a"


def test_validation_result_depends_on_target_values():
    evidence = ValidationResult(
        id="vr-fit-001",
        check="fit_check",
        severity="soft",
        target={"component": "cmp-panel", "frame": "frm-world"},
        status="warn",
        measured={"observed": "near_limit"},
    )

    assert evidence.depends_on() == ["cmp-panel", "frm-world"]
