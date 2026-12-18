from __future__ import annotations

import runpy
from pathlib import Path


def test_provider_free_universal_engineering_sample() -> None:
    root = Path(__file__).resolve().parents[3]
    namespace = runpy.run_path(
        str(
            root
            / "examples"
            / "universal-engineering-programs"
            / "provider_free_demo.py"
        ),
        run_name="provider_free_demo_test",
    )

    result = namespace["build_demo"]()

    assert result["demonstration_class"] == "provider_free_software_only"
    program = result["engineering_program"]
    assert program["lifecycle_checkpoint_count"] == 15
    assert program["completed_stage_count"] == 0
    assert program["next_stage"] == "need"
    assert program["last_disposition"] == "partial_with_named_unsupported_work"
    assert program["checkpoint_status"] == "blocked"
    assert program["checkpoint_blockers"]
    assert result["calculation"]["result_state"] == "passed_deterministic"
    assert len(result["calculation"]["receipt_hash"]) == 64
    acquisition = result["capability_acquisition"]
    assert acquisition["resume_state"] == "resuming"
    assert acquisition["retained_candidate_count"] == 2
    assert acquisition["held_out_stress_pa"] > 0
    assert len(acquisition["failed_candidate_hash"]) == 64
    assert len(acquisition["installed_package_hash"]) == 64
