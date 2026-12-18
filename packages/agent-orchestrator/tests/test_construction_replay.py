from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from agent_orchestrator.construction_replay import (
    CONSTRUCTION_RECORD_CONTRACT_VERSION,
    CONSTRUCTION_REPLAY_HAUSDORFF_TOLERANCE_MM,
    construction_record_bytes,
    create_construction_record,
    replay_construction_record,
)
from cad_runner import run_generated_part_source


_DETERMINISTIC_SOURCE = """\
import cadquery as cq


def build(params):
    return cq.Workplane("XY").box(params["width_mm"], 10.0, 10.0)
"""

_NONDETERMINISTIC_SOURCE = """\
import cadquery as cq


def build(params):
    values = {
        "a", "bb", "ccc", "dddd", "eeeee", "ffffff",
        "ggggggg", "hhhhhhhh", "iiiiiiiii", "jjjjjjjjjj",
        "kkkkkkkkkkk", "llllllllllll",
    }
    width = 10.0
    factor = 0.1
    for value in values:
        width = width + len(value) * factor
        factor = factor * 0.1
    return cq.Workplane("XY").box(width, 10.0, 10.0)
"""


def _generate_record(
    tmp_path: Path,
    *,
    source: str = _DETERMINISTIC_SOURCE,
    parameters: dict[str, object] | None = None,
    name: str = "original",
) -> tuple[dict[str, object], Path]:
    actual_parameters = {"width_mm": 10.0} if parameters is None else parameters
    output = tmp_path / name
    output.mkdir()
    generated = run_generated_part_source(
        source,
        actual_parameters,
        output,
        name=name,
    )
    assert generated.ok, (generated.status, generated.error_type, generated.error)
    step_path = Path(generated.facts["exports"]["step"])
    payload = step_path.read_bytes()
    return (
        create_construction_record(
            source=source,
            parameters=actual_parameters,
            artifact_sha256=hashlib.sha256(payload).hexdigest(),
            artifact_size_bytes=len(payload),
        ),
        step_path,
    )


def test_construction_record_schema_and_clean_exact_replay(tmp_path: Path) -> None:
    record, step_path = _generate_record(tmp_path)

    assert record["contract_version"] == CONSTRUCTION_RECORD_CONTRACT_VERSION
    assert record["artifact"]["sha256"] == hashlib.sha256(
        step_path.read_bytes()
    ).hexdigest()
    assert record["recipe"]["source"] == _DETERMINISTIC_SOURCE
    assert record["parameters"] == {"width_mm": 10.0}
    assert record["runtime"]["cad_kernel"] == {
        "distribution": "cadquery-ocp",
        "name": "OpenCascade",
        "version": record["runtime"]["libraries"]["cadquery-ocp"],
    }
    assert json.loads(construction_record_bytes(record)) == record

    replay = replay_construction_record(record, step_path)

    assert replay.outcome == "exact_digest_match"
    assert replay.admissible is True
    assert replay.claim_verdict == "replay_verified"
    assert replay.comparison_strength == "exact_canonical_step_digest"
    assert replay.canonical_digest_match is True


def test_parameter_byte_mutation_is_caught_as_replay_divergence(
    tmp_path: Path,
) -> None:
    record, step_path = _generate_record(tmp_path)
    original = construction_record_bytes(record)
    mutated = original.replace(b'"width_mm":10.0', b'"width_mm":11.0', 1)
    assert len(original) == len(mutated)
    assert sum(left != right for left, right in zip(original, mutated, strict=True)) == 1
    mutated_record = json.loads(mutated)

    replay = replay_construction_record(mutated_record, step_path)

    assert replay.outcome == "replay_digest_mismatch"
    assert replay.admissible is False
    assert replay.claim_verdict == "could_not_verify"
    assert replay.canonical_digest_match is False
    assert replay.hausdorff_distance_mm is not None
    assert replay.hausdorff_distance_mm > CONSTRUCTION_REPLAY_HAUSDORFF_TOLERANCE_MM


def test_artifact_byte_mutation_is_caught_before_replay(tmp_path: Path) -> None:
    record, step_path = _generate_record(tmp_path)
    mutated_payload = bytearray(step_path.read_bytes())
    mutated_payload[-10] ^= 1
    mutated_path = tmp_path / "mutated.step"
    mutated_path.write_bytes(mutated_payload)

    replay = replay_construction_record(record, mutated_path)

    assert replay.outcome == "artifact_binding_mismatch"
    assert replay.admissible is False
    assert replay.claim_verdict == "could_not_verify"
    assert replay.replayed_step_sha256 == hashlib.sha256(mutated_payload).hexdigest()


def test_nondeterministic_recipe_is_caught_by_replay_divergence(
    tmp_path: Path,
) -> None:
    record, step_path = _generate_record(
        tmp_path,
        source=_NONDETERMINISTIC_SOURCE,
        parameters={},
        name="nondeterministic",
    )

    replay = replay_construction_record(record, step_path)

    assert replay.outcome == "replay_digest_mismatch"
    assert replay.admissible is False
    assert replay.claim_verdict == "could_not_verify"
    assert replay.hausdorff_distance_mm is not None
    assert replay.hausdorff_distance_mm > CONSTRUCTION_REPLAY_HAUSDORFF_TOLERANCE_MM


def test_different_kernel_pin_has_distinct_named_outcome(tmp_path: Path) -> None:
    record, step_path = _generate_record(tmp_path)
    recorded_version = record["runtime"]["cad_kernel"]["version"]
    replacement = ("8" if recorded_version[0] != "8" else "7") + recorded_version[1:]
    record["runtime"]["cad_kernel"]["version"] = replacement
    record["runtime"]["libraries"]["cadquery-ocp"] = replacement

    replay = replay_construction_record(record, step_path)

    assert replay.outcome == "kernel_version_mismatch"
    assert replay.admissible is False
    assert replay.claim_verdict == "could_not_verify"
    assert replay.recorded_kernel_version == replacement
    assert replay.available_kernel_version == recorded_version


def test_digest_mismatch_uses_explicit_weaker_hausdorff_outcome(
    tmp_path: Path,
) -> None:
    record, step_path = _generate_record(tmp_path)
    changed_header = step_path.read_bytes().replace(b"('Author')", b"('Writer')", 1)
    assert changed_header != step_path.read_bytes()
    rebound_path = tmp_path / "rebound.step"
    rebound_path.write_bytes(changed_header)
    record["artifact"]["sha256"] = hashlib.sha256(changed_header).hexdigest()
    record["artifact"]["size_bytes"] = len(changed_header)

    replay = replay_construction_record(record, rebound_path)

    assert replay.outcome == "tessellated_hausdorff_match"
    assert replay.admissible is True
    assert replay.claim_verdict == "replay_verified"
    assert replay.comparison_strength == "weaker_tessellated_hausdorff"
    assert replay.canonical_digest_match is False
    assert replay.hausdorff_distance_mm == pytest.approx(0.0)
    assert replay.hausdorff_tolerance_mm == 0.01
