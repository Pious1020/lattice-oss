"""Fail-closed contract tests shared by both public CAD launchers.

The OS launcher is the process boundary, but the parent must first prove that
its paths and bounded JSON configuration are safe to hand to that boundary.
Likewise, a child process exit status always outranks bytes printed on stdout:
untrusted output can describe evidence, but it cannot prove that execution
completed successfully.
"""

from __future__ import annotations

import json
import hashlib
import signal
import sys
from pathlib import Path

import pytest

import cad_runner.runner as runner
from cad_runner.containment import ContainedProcessResult, DEFAULT_LIMITS
from cad_runner.subprocess_entry import CONTAINMENT_SETUP_EXIT


def _script(tmp_path: Path) -> Path:
    path = tmp_path / "part.py"
    path.write_text(
        'import cadquery as cq\n\n\ndef build(params):\n'
        '    return cq.Workplane("XY").box(1, 1, 1)\n'
    )
    return path


def _step(tmp_path: Path, name: str = "part.step") -> Path:
    path = tmp_path / name
    path.write_bytes(b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n")
    return path


def _pair(step_a: Path, step_b: Path) -> dict:
    return {
        "id_a": "cmp-a",
        "body_id_a": "body:a",
        "source_frame_id_a": "frm-a-body-local",
        "target_frame_id_a": "frm-a",
        "step_a": str(step_a),
        "pose_a": {
            "translation_mm": [0.0, 0.0, 0.0],
            "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
        },
        "id_b": "cmp-b",
        "body_id_b": "body:b",
        "source_frame_id_b": "frm-b-body-local",
        "target_frame_id_b": "frm-b",
        "step_b": str(step_b),
        "pose_b": {
            "translation_mm": [0.0, 0.0, 0.0],
            "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
        },
    }


def _process(
    *,
    returncode: int = 0,
    payload: object | None = None,
    stdout: str | None = None,
    stderr: str = "",
    timed_out: bool = False,
    output_truncated: bool = False,
) -> ContainedProcessResult:
    if stdout is None:
        stdout = json.dumps(payload)
    return ContainedProcessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        backend="test",
        output_truncated=output_truncated,
    )


def _part_ok() -> dict:
    return {
        "status": "ok",
        "facts": {"solid_count": 1, "volume_mm3": 42.0, "is_valid": True},
    }


def _part_ok_with_exports(config_path: str | Path) -> dict:
    config = json.loads(Path(config_path).read_text())
    out_dir = Path(config["out_dir"])
    step = out_dir / f"{config['name']}.step"
    stl = out_dir / f"{config['name']}.stl"
    step.write_bytes(b"STEP")
    stl.write_bytes(b"STL")
    payload = _part_ok()
    payload["facts"]["exports"] = {"step": str(step), "stl": str(stl)}
    return payload


def _interference_ok() -> dict:
    return {
        "status": "ok",
        "facts": {
            "interference": [
                {"pair": ["cmp-a", "cmp-b"], "common_volume_mm3": 0.0}
            ]
        },
    }


def _interference_facts_for(config_path: str | Path) -> dict:
    """Echo valid interference facts that exactly match a staged config.

    Mirrors the contained driver's own output so the parent's fail-closed facts
    verification accepts it: component/body ownership, runner-computed source
    hashes, and explicit mm / right-handed-z-up semantics per record.
    """
    config = json.loads(Path(config_path).read_text())
    bodies = {body["body_id"]: body for body in config["bodies"]}
    body_facts = []
    for index, body in enumerate(config["bodies"]):
        topology_path = "0"
        identity_seed = (
            f"{body['source_sha256']}:{body['body_id']}:{topology_path}:0"
        )
        body_facts.append(
            {
                "body_id": body["body_id"],
                "component_id": body["component_id"],
                "source_sha256": body["source_sha256"],
                "source_size_bytes": body["source_size_bytes"],
                "source_frame_id": body["source_frame_id"],
                "target_frame_id": body["target_frame_id"],
                "pose": body["pose"],
                "solid_count": 1,
                "solid_policy": "all_relevant_solids",
                "solids": [
                    {
                        "solid_id": (
                            "solid-"
                            + hashlib.sha256(identity_seed.encode()).hexdigest()[:20]
                        ),
                        "topology_path": "root/0",
                        "topology_ordinal": 0,
                        "geometry_fingerprint": hashlib.sha256(
                            f"fingerprint:{body['body_id']}".encode()
                        ).hexdigest(),
                        "source_transform_matrix_3x4": [
                            [1.0, 0.0, 0.0, 0.0],
                            [0.0, 1.0, 0.0, 0.0],
                            [0.0, 0.0, 1.0, 0.0],
                        ],
                        "posed_transform_matrix_3x4": [
                            [1.0, 0.0, 0.0, float(index)],
                            [0.0, 1.0, 0.0, 0.0],
                            [0.0, 0.0, 1.0, 0.0],
                        ],
                        "volume_mm3": 1.0,
                        "posed_bbox_mm": {
                            "min": [float(index), 0.0, 0.0],
                            "max": [float(index + 1), 1.0, 1.0],
                        },
                        "duplicate_geometry_of": None,
                        "coincident_duplicate": False,
                        "is_valid": True,
                    }
                ],
            }
        )
    facts_by_body = {body["body_id"]: body for body in body_facts}
    records = []
    for pair in config["pairs"]:
        body_a = bodies[pair["body_id_a"]]
        body_b = bodies[pair["body_id_b"]]
        facts_a = facts_by_body[body_a["body_id"]]
        facts_b = facts_by_body[body_b["body_id"]]
        records.append(
            {
                "pair": [body_a["component_id"], body_b["component_id"]],
                "body_pair": [body_a["body_id"], body_b["body_id"]],
                "source_sha256_pair": [
                    body_a["source_sha256"],
                    body_b["source_sha256"],
                ],
                "length_unit": "mm",
                "coordinate_convention": "right-handed-z-up",
                "solid_policy": "all_relevant_solids",
                "solid_count_pair": [1, 1],
                "solid_ids_pair": [
                    [facts_a["solids"][0]["solid_id"]],
                    [facts_b["solids"][0]["solid_id"]],
                ],
                "common_volume_mm3": 0.0,
                # The contained runner now also reports the closest approach, so
                # this stub of its output must carry it or the exact-key contract
                # at the containment boundary rejects the record.
                "minimum_distance_mm": None,
            }
        )
    return {
        "status": "ok",
        "facts": {
            "kind": "interference_geometry",
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
            "solid_policy": "all_relevant_solids",
            "bodies": body_facts,
            "interference": records,
        },
    }


def _must_not_launch(*args, **kwargs):
    raise AssertionError("invalid input reached the CAD subprocess boundary")


def _assert_policy_failure(result, *error_type_fragments: str) -> None:
    assert not result.ok
    assert result.status == "policy_error"
    error_type = (result.error_type or "").lower()
    assert error_type
    assert any(fragment.lower() in error_type for fragment in error_type_fragments), (
        result.error_type,
        result.error,
    )


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "../part",
        "nested/part",
        r"nested\part",
        "part\nforged",
        "part\x00forged",
        "part\x7fforged",
    ],
)
def test_output_name_is_a_plain_control_free_basename(
    monkeypatch, tmp_path: Path, name: str
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out", name=name)

    _assert_policy_failure(result, "name")


@pytest.mark.parametrize("kind", ["missing", "directory", "symlink"])
def test_part_script_must_be_an_existing_regular_non_symlink_file(
    monkeypatch, tmp_path: Path, kind: str
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)
    if kind == "missing":
        script = tmp_path / "missing.py"
    elif kind == "directory":
        script = tmp_path / "script-dir"
        script.mkdir()
    else:
        target = _script(tmp_path)
        script = tmp_path / "linked.py"
        try:
            script.symlink_to(target)
        except OSError as exc:  # pragma: no cover - restricted Windows hosts
            pytest.skip(f"host cannot create symlinks: {exc}")

    result = runner.run_part_script(script, {}, tmp_path / "out")

    _assert_policy_failure(result, "script", "path")


def test_part_execution_rejects_preexisting_exact_output_bytes(monkeypatch, tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "requested.step").write_bytes(b"stale exact STEP")
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_part_script(
        _script(tmp_path), {}, out_dir, name="requested"
    )

    _assert_policy_failure(result, "output", "path")


def _deep_value(depth: int) -> object:
    value: object = "leaf"
    for _ in range(depth):
        value = {"child": value}
    return value


@pytest.mark.parametrize(
    "params",
    [
        {"not_json": object()},
        {"not_finite": float("nan")},
        {"too_deep": _deep_value(80)},
        {"too_large": "x" * (2 * 1024 * 1024)},
    ],
    ids=["non-json", "non-finite", "depth", "bytes"],
)
def test_part_params_are_bounded_strict_json(
    monkeypatch, tmp_path: Path, params: dict
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_part_script(_script(tmp_path), params, tmp_path / "out")

    _assert_policy_failure(result, "config", "json", "param", "limit")


def test_part_probe_count_is_bounded_before_serialization(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)
    probe = {
        "id": "probe",
        "kind": "material_present",
        "origin": [0.0, 0.0, 0.0],
    }

    result = runner.run_part_script(
        _script(tmp_path),
        {},
        tmp_path / "out",
        hole_probes=[probe] * 20_000,
    )

    _assert_policy_failure(result, "probe", "count", "config", "limit")


@pytest.mark.parametrize(
    ("params", "probes"),
    [
        ([], []),
        ({}, {}),
        ({}, ["not-an-object"]),
    ],
    ids=["params-not-object", "probes-not-array", "probe-not-object"],
)
def test_part_config_container_types_are_strict(
    monkeypatch, tmp_path: Path, params: object, probes: object
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_part_script(
        _script(tmp_path),
        params,
        tmp_path / "out",
        hole_probes=probes,
    )

    _assert_policy_failure(result, "config", "param", "probe", "type")


def test_interference_pair_count_is_bounded_before_serialization(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)
    pair = _pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))

    result = runner.run_interference([pair] * 20_000)

    _assert_policy_failure(result, "pair", "count", "config", "limit")


@pytest.mark.parametrize("pairs", [{}, [], ["not-an-object"]])
def test_interference_pair_container_types_are_strict(
    monkeypatch, tmp_path: Path, pairs: object
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_interference(pairs)

    _assert_policy_failure(result, "config", "pair", "type")


@pytest.mark.parametrize("kind", ["missing", "directory", "symlink"])
@pytest.mark.parametrize("field", ["step_a", "step_b"])
def test_interference_inputs_are_existing_regular_non_symlink_step_files(
    monkeypatch, tmp_path: Path, kind: str, field: str
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)
    pair = _pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))
    if kind == "missing":
        invalid = tmp_path / "missing.step"
    elif kind == "directory":
        invalid = tmp_path / "step-dir"
        invalid.mkdir()
    else:
        target = tmp_path / str(pair[field])
        invalid = tmp_path / f"linked-{field}.step"
        try:
            invalid.symlink_to(target)
        except OSError as exc:  # pragma: no cover - restricted Windows hosts
            pytest.skip(f"host cannot create symlinks: {exc}")
    pair[field] = str(invalid)

    result = runner.run_interference([pair])

    _assert_policy_failure(result, "step", "path", "input")


@pytest.mark.parametrize("field", ["step_a", "step_b"])
def test_interference_rejects_regular_files_that_are_not_step_inputs(
    monkeypatch, tmp_path: Path, field: str
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)
    pair = _pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))
    not_step = tmp_path / "geometry.txt"
    not_step.write_bytes(b"ISO-10303-21; not admitted under a misleading suffix")
    pair[field] = str(not_step)

    result = runner.run_interference([pair])

    _assert_policy_failure(result, "step", "suffix", "input")


@pytest.mark.parametrize(
    "pose",
    [
        None,
        {},
        {"translation_mm": [0.0, 0.0, 0.0]},
        {
            "translation_mm": [0.0, 0.0],
            "rotation_quat": [1.0, 0.0, 0.0, 0.0],
        },
        {
            "translation_mm": [0.0, 0.0, 0.0],
            "rotation_quat": [2.0, 0.0, 0.0, 0.0],
        },
        {
            "translation_mm": [True, 0.0, 0.0],
            "rotation_quat": [1.0, 0.0, 0.0, 0.0],
        },
    ],
    ids=[
        "missing",
        "implicit-identity",
        "missing-rotation",
        "short-translation",
        "nonunit-quaternion",
        "boolean-coordinate",
    ],
)
@pytest.mark.parametrize("field", ["pose_a", "pose_b"])
def test_interference_pose_is_explicit_finite_and_unit_before_execution(
    monkeypatch, tmp_path: Path, field: str, pose: object
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)
    pair = _pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))
    pair[field] = pose

    result = runner.run_interference([pair])

    _assert_policy_failure(result, "interferencepose")


@pytest.mark.parametrize(
    "payload",
    [
        [],
        "ok",
        {},
        {"status": 1, "facts": {}},
        {"status": "unknown", "facts": {}},
        {"status": "ok"},
        {"status": "ok", "facts": []},
        {"status": "error", "error_type": []},
    ],
    ids=[
        "list",
        "string",
        "missing-status",
        "non-string-status",
        "unknown-status",
        "missing-facts",
        "non-dict-facts",
        "malformed-error",
    ],
)
@pytest.mark.parametrize("launcher", ["part", "interference"])
def test_both_launchers_enforce_the_same_dict_status_and_facts_protocol(
    monkeypatch, tmp_path: Path, payload: object, launcher: str
) -> None:
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _process(payload=payload),
    )

    if launcher == "part":
        result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")
    else:
        result = runner.run_interference(
            [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
        )

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type


@pytest.mark.parametrize(
    ("launcher", "facts"),
    [
        ("part", {"solid_count": "1", "volume_mm3": 42.0}),
        ("part", {"solid_count": 1.5, "volume_mm3": 42.0}),
        ("part", {"solid_count": 1, "volume_mm3": float("nan")}),
        ("part", {"solid_count": 1, "volume_mm3": float("inf")}),
        (
            "part",
            {"solid_count": 1, "volume_mm3": 42.0, "is_valid": "true"},
        ),
        ("interference", {"interference": {}}),
        ("interference", {"interference": ["not-an-object"]}),
        (
            "interference",
            {"interference": [{"pair": ["a"], "common_volume_mm3": 1.0}]},
        ),
        (
            "interference",
            {
                "interference": [
                    {
                        "pair": ["cmp-a", "cmp-b"],
                        "common_volume_mm3": float("inf"),
                    }
                ]
            },
        ),
        (
            "interference",
            {
                "interference": [
                    {"pair": ["cmp-a", "cmp-b"], "common_volume_mm3": -1.0}
                ]
            },
        ),
    ],
    ids=[
        "part-solid-count-type",
        "part-solid-count-not-integral",
        "part-non-finite-volume",
        "part-infinite-volume",
        "part-is-valid-type",
        "interference-not-list",
        "interference-item-not-object",
        "interference-pair-shape",
        "interference-non-finite-volume",
        "interference-negative-volume",
    ],
)
def test_launcher_specific_facts_schema_is_fail_closed(
    monkeypatch, tmp_path: Path, launcher: str, facts: dict
) -> None:
    def contained(command, **kwargs):
        if launcher == "part":
            payload = _part_ok_with_exports(command[-1])
            payload["facts"].update(facts)
        else:
            payload = {"status": "ok", "facts": facts}
        return _process(payload=payload)

    monkeypatch.setattr(runner, "_run_contained", contained)

    if launcher == "part":
        result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")
    else:
        result = runner.run_interference(
            [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
        )

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type


@pytest.mark.parametrize(
    "records",
    [
        [],
        [{"pair": ["other-a", "other-b"], "common_volume_mm3": 0.0}],
        [
            {"pair": ["cmp-a", "cmp-b"], "common_volume_mm3": 0.0},
            {"pair": ["cmp-a", "cmp-b"], "common_volume_mm3": 0.0},
        ],
        [{"pair": ["cmp-b", "cmp-a"], "common_volume_mm3": 0.0}],
    ],
    ids=["empty", "mismatched", "duplicate", "reordered-ids"],
)
def test_interference_results_exactly_cover_requested_ordered_pairs(
    monkeypatch, tmp_path: Path, records: list[dict]
) -> None:
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _process(
            payload={"status": "ok", "facts": {"interference": records}}
        ),
    )
    pair = _pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))

    result = runner.run_interference([pair])

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type


@pytest.mark.parametrize(
    ("returncode", "error_fragment"),
    [(9, "exit"), (-signal.SIGKILL, "signal")],
)
@pytest.mark.parametrize("launcher", ["part", "interference"])
def test_process_failure_precedes_forged_success_json(
    monkeypatch,
    tmp_path: Path,
    launcher: str,
    returncode: int,
    error_fragment: str,
) -> None:
    payload = _part_ok() if launcher == "part" else _interference_ok()
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _process(returncode=returncode, payload=payload),
    )

    if launcher == "part":
        result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")
    else:
        result = runner.run_interference(
            [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
        )

    assert not result.ok
    assert result.status == "exec_error"
    assert error_fragment in (result.error_type or "").lower()
    assert result.facts == {}


@pytest.mark.parametrize("launcher", ["part", "interference"])
def test_bootstrap_failure_is_not_misclassified_as_design_execution(
    monkeypatch, tmp_path: Path, launcher: str
) -> None:
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _process(
            returncode=CONTAINMENT_SETUP_EXIT,
            stdout="",
            stderr="containment setup failed: seccomp_load",
        ),
    )

    if launcher == "part":
        result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")
    else:
        result = runner.run_interference(
            [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
        )

    assert not result.ok
    assert result.status == "containment_error"
    assert result.error_type == "ContainmentSetupError"
    assert result.facts == {}


@pytest.mark.parametrize("launcher", ["part", "interference"])
def test_output_budget_violation_precedes_forged_success_json(
    monkeypatch, tmp_path: Path, launcher: str
) -> None:
    payload = _part_ok() if launcher == "part" else _interference_ok()
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _process(
            payload=payload,
            output_truncated=True,
        ),
    )

    if launcher == "part":
        result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")
    else:
        result = runner.run_interference(
            [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
        )

    assert not result.ok
    assert result.status == "protocol_error"
    assert "output" in (result.error_type or "").lower()
    assert result.facts == {}


@pytest.mark.parametrize("launcher", ["part", "interference"])
def test_timeout_precedes_forged_success_json(
    monkeypatch, tmp_path: Path, launcher: str
) -> None:
    payload = _part_ok() if launcher == "part" else _interference_ok()
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _process(payload=payload, timed_out=True),
    )

    if launcher == "part":
        result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")
    else:
        result = runner.run_interference(
            [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
        )

    assert not result.ok
    assert result.status == "timeout"
    assert result.facts == {}


@pytest.mark.parametrize("launcher", ["part", "interference"])
def test_deep_json_is_a_bounded_protocol_failure_not_recursion_error(
    monkeypatch, tmp_path: Path, launcher: str
) -> None:
    # Keep the byte count tiny while crossing CPython's normal JSON recursion
    # threshold. The public runner must contain parser implementation errors,
    # just as it contains malformed child output.
    depth = 2_000
    stdout = '{"status":"ok","facts":' + "[" * depth + "0" + "]" * depth + "}"
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _process(stdout=stdout),
    )

    if launcher == "part":
        result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")
    else:
        result = runner.run_interference(
            [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
        )

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type in {"BadJSON", "InvalidPayload"}
    assert len((result.error or "").encode()) <= 4096


def test_huge_integer_part_volume_is_structured_invalid_facts(
    monkeypatch, tmp_path: Path
) -> None:
    huge_volume = 10**999

    def contained(command, **kwargs):
        payload = _part_ok_with_exports(command[-1])
        payload["facts"]["volume_mm3"] = huge_volume
        return _process(payload=payload)

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type == "InvalidFacts"
    assert len((result.error or "").encode()) <= 4096


def test_huge_integer_interference_volume_is_structured_invalid_facts(
    monkeypatch, tmp_path: Path
) -> None:
    def contained(command, **kwargs):
        payload = _interference_facts_for(command[-1])
        payload["facts"]["interference"][0]["common_volume_mm3"] = 10**999
        return _process(payload=payload)

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_interference(
        [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))]
    )

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type == "InvalidInterferenceFacts"
    assert len((result.error or "").encode()) <= 4096


def test_part_and_interference_use_the_identical_containment_router(
    monkeypatch, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], dict]] = []

    def contained(command, **kwargs):
        calls.append((list(command), kwargs))
        if "cad_runner.driver" in command:
            return _process(payload=_part_ok_with_exports(command[-1]))
        assert "cad_runner.interference" in command
        return _process(payload=_interference_facts_for(command[-1]))

    monkeypatch.setattr(runner, "_run_contained", contained)
    part = runner.run_part_script(
        _script(tmp_path),
        {},
        tmp_path / "out",
        timeout_s=17,
    )
    interference = runner.run_interference(
        [_pair(_step(tmp_path, "a.step"), _step(tmp_path, "b.step"))],
        timeout_s=19,
    )

    assert part.ok, part.error
    assert interference.ok, interference.error
    assert len(calls) == 2
    assert calls[0][0][:4] == [sys.executable, "-I", "-m", "cad_runner.driver"]
    assert calls[0][1]["timeout_s"] == 17
    assert calls[1][1]["timeout_s"] == 19
    assert calls[0][1]["trust_mode"] == "trusted_codegen"
    assert calls[1][1]["trust_mode"] == "trusted_codegen"
    assert calls[0][1].get("limits", DEFAULT_LIMITS) == DEFAULT_LIMITS
    assert calls[1][1].get("limits", DEFAULT_LIMITS) == DEFAULT_LIMITS


def test_contained_configs_canonicalize_exact_input_paths(
    monkeypatch, tmp_path: Path
) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    script = _script(tmp_path)
    step_a = _step(tmp_path, "a.step")
    step_b = _step(tmp_path, "b.step")
    noncanonical_script = nested / ".." / script.name
    noncanonical_a = nested / ".." / step_a.name
    captured: list[dict] = []
    staged_scripts: list[tuple[Path, Path, str]] = []

    def contained(command, **kwargs):
        config = json.loads(Path(command[-1]).read_text())
        captured.append(config)
        if "cad_runner.driver" in command:
            staged_script = Path(config["script"])
            staged_scripts.append(
                (
                    staged_script,
                    staged_script.resolve(strict=True),
                    staged_script.read_text(),
                )
            )
            return _process(payload=_part_ok_with_exports(command[-1]))
        return _process(payload=_interference_facts_for(command[-1]))

    monkeypatch.setattr(runner, "_run_contained", contained)

    part = runner.run_part_script(noncanonical_script, {}, tmp_path / "out")
    interference = runner.run_interference([_pair(noncanonical_a, step_b)])

    assert part.ok, part.error
    assert interference.ok, interference.error
    assert staged_scripts == [
        (
            Path(captured[0]["script"]),
            Path(captured[0]["script"]),
            script.read_text(),
        )
    ]
    # Both drivers stage canonical copies into their sandbox config roots, so
    # the pre-stage paths are not echoed back. Canonicalization is proven by the
    # non-canonical `..` inputs being accepted, the part source retaining exact
    # content, and interference resolving exactly two distinct staged bodies.
    interference_config = captured[1]
    assert len(interference_config["bodies"]) == 2
    assert len(interference_config["pairs"]) == 1
    staged_dir = Path(interference_config["bodies"][0]["source_path"]).parent
    for body in interference_config["bodies"]:
        assert Path(body["source_path"]).parent == staged_dir


def test_part_facts_cannot_claim_stale_sibling_exports(
    monkeypatch, tmp_path: Path
) -> None:
    def contained(command, **kwargs):
        config = json.loads(Path(command[-1]).read_text())
        out_dir = Path(config["out_dir"])
        stale_step = out_dir / "stale.step"
        stale_stl = out_dir / "stale.stl"
        stale_step.write_bytes(b"STALE STEP")
        stale_stl.write_bytes(b"STALE STL")
        payload = _part_ok()
        payload["facts"]["exports"] = {
            "step": str(stale_step),
            "stl": str(stale_stl),
        }
        return _process(payload=payload)

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_part_script(
        _script(tmp_path), {}, tmp_path / "out", name="requested"
    )

    assert not result.ok
    assert result.status == "protocol_error"
    assert "export" in (result.error_type or "").lower()


@pytest.mark.parametrize("empty_kind", ["step", "stl"])
def test_part_facts_cannot_claim_empty_cad_exports(
    monkeypatch, tmp_path: Path, empty_kind: str
) -> None:
    def contained(command, **kwargs):
        config = json.loads(Path(command[-1]).read_text())
        out_dir = Path(config["out_dir"])
        paths = {
            "step": out_dir / f"{config['name']}.step",
            "stl": out_dir / f"{config['name']}.stl",
        }
        for kind, path in paths.items():
            path.write_bytes(b"" if kind == empty_kind else kind.upper().encode())
        payload = _part_ok()
        payload["facts"]["exports"] = {
            kind: str(path) for kind, path in paths.items()
        }
        return _process(payload=payload)

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")

    assert not result.ok
    assert result.status == "protocol_error"
    assert "export" in (result.error_type or "").lower()
