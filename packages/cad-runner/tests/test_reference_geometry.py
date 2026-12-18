"""Admission and protocol contract for measured reference STEP geometry.

Reference geometry is customer-controlled data, not declared engineering truth.
The parent process may admit and hash the bytes, but only a contained CadQuery
process may import, pose, and measure them.  These tests keep that boundary
explicit and require every returned fact to remain owned by the exact input,
datum, transform, and target frame supplied by the caller.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest

import cad_runner.runner as runner
from cad_runner.containment import ContainedProcessResult


def _step(
    tmp_path: Path, name: str = "reference.step", data: bytes | None = None
) -> Path:
    path = tmp_path / name
    path.write_bytes(
        data
        if data is not None
        else b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
    )
    return path


def _kwargs(path: Path) -> dict:
    data = path.read_bytes()
    return {
        "artifact_id": "inp-reference-pcb",
        "body_id": "body:cmp-pcb:solid:0",
        "expected_sha256": hashlib.sha256(data).hexdigest(),
        "expected_size_bytes": len(data),
        "source_datum_id": "frm-pcb-origin",
        "target_frame_id": "frm-enclosure-interior",
        "transform_id": "xf-pcb-to-enclosure",
        "translation_mm": [100.0, 200.0, 300.0],
        "rotation_quat_wxyz": [math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)],
    }


def _facts(kwargs: dict, **overrides) -> dict:
    bbox = {
        "min": [90.0, 195.0, 285.0],
        "max": [110.0, 205.0, 315.0],
    }
    center = [100.0, 200.0, 300.0]
    obb = {
        "center_mm": center,
        "axes": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        "size_mm": [20.0, 10.0, 30.0],
        "method": "occ_optimal_obb",
        "method_version": "occ-step-measurement/v2",
        "uncertainty_mm": 1e-7,
    }
    solids = [
        {
            "solid_id": "solid-0123456789abcdef0123",
            "body_id": f"{kwargs['body_id']}:member:0",
            "topology_ordinal": 0,
            "source_transform_matrix_3x4": [
                [1.0, 0.0, 0.0, 0.0],
                [0.0, 1.0, 0.0, 0.0],
                [0.0, 0.0, 1.0, 0.0],
            ],
            "volume_mm3": 6000.0,
            "bbox_mm": bbox,
            "center_of_mass_mm": center,
            "is_valid": True,
        }
    ]
    facts = {
        "kind": "reference_step_geometry",
        "artifact_id": kwargs["artifact_id"],
        "body_id": kwargs["body_id"],
        "source_sha256": kwargs["expected_sha256"],
        "source_size_bytes": kwargs["expected_size_bytes"],
        "source_datum_id": kwargs["source_datum_id"],
        "target_frame_id": kwargs["target_frame_id"],
        "transform_id": kwargs["transform_id"],
        "pose": {
            "translation_mm": kwargs["translation_mm"],
            "rotation_quat_wxyz": kwargs["rotation_quat_wxyz"],
        },
        "posed_export": None,
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_count": 1,
        "solid_policy": "all_relevant_solids",
        "solids": solids,
        "is_valid": True,
        "volume_mm3": 6000.0,
        "bbox_mm": bbox,
        "obb_mm": obb,
        "center_of_mass_mm": center,
    }
    facts.update(overrides)
    return facts


def _process(
    payload: object, *, backend: str = "test-contained"
) -> ContainedProcessResult:
    return ContainedProcessResult(
        returncode=0,
        stdout=json.dumps(payload),
        stderr="",
        timed_out=False,
        backend=backend,
    )


def _must_not_launch(*args, **kwargs):
    raise AssertionError("invalid reference geometry reached the CAD subprocess")


def _assert_closed(result, *error_fragments: str) -> None:
    assert not result.ok
    assert result.status in {"policy_error", "protocol_error", "containment_error"}
    assert result.facts == {}
    rendered = f"{result.error_type or ''} {result.error or ''}".lower()
    assert any(fragment.lower() in rendered for fragment in error_fragments), rendered


def test_reference_step_uses_contained_measurement_with_full_ownership_config(
    monkeypatch, tmp_path: Path
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    observed: dict = {}

    def contained(command, **launcher_kwargs):
        observed["command"] = command
        observed.update(launcher_kwargs)
        config = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
        assert set(config) == {
            "source_path",
            "artifact_id",
            "body_id",
            "source_sha256",
            "source_size_bytes",
            "source_datum_id",
            "target_frame_id",
            "transform_id",
            "pose",
            "posed_export_path",
            "hole_probes",
            "length_unit",
            "coordinate_convention",
        }
        staged = Path(config["source_path"])
        assert staged != step.resolve()
        assert staged.read_bytes() == step.read_bytes()
        assert config | {"source_path": "<staged>"} == {
            "source_path": "<staged>",
            "artifact_id": kwargs["artifact_id"],
            "body_id": kwargs["body_id"],
            "source_sha256": kwargs["expected_sha256"],
            "source_size_bytes": kwargs["expected_size_bytes"],
            "source_datum_id": kwargs["source_datum_id"],
            "target_frame_id": kwargs["target_frame_id"],
            "transform_id": kwargs["transform_id"],
            "pose": {
                "translation_mm": kwargs["translation_mm"],
                "rotation_quat_wxyz": kwargs["rotation_quat_wxyz"],
            },
            "posed_export_path": None,
            "hole_probes": [],
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
        }
        return _process({"status": "ok", "facts": _facts(kwargs)})

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_reference_step_facts(step, **kwargs)

    assert result.ok
    assert observed["command"][:3] == [
        runner.sys.executable,
        "-m",
        "cad_runner.reference_geometry",
    ]
    assert observed["trust_mode"] == "trusted_codegen"
    assert observed["timeout_s"] == 60
    assert step.parent not in {Path(path) for path in observed["writable_paths"]}
    assert result.containment_backend == "test-contained"


def _posed_export_facts(kwargs: dict, path: Path, content: bytes) -> dict:
    measured = _facts(kwargs)
    return {
        "path": str(path),
        "sha256": hashlib.sha256(content).hexdigest(),
        "size_bytes": len(content),
        "source_sha256": kwargs["expected_sha256"],
        "source_size_bytes": kwargs["expected_size_bytes"],
        "target_frame_id": kwargs["target_frame_id"],
        "pose": measured["pose"],
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_count": 1,
        "solid_policy": measured["solid_policy"],
        "solids": measured["solids"],
        "is_valid": True,
        "reimport_verified": True,
        "volume_mm3": measured["volume_mm3"],
        "bbox_mm": measured["bbox_mm"],
        "obb_mm": measured["obb_mm"],
        "center_of_mass_mm": measured["center_of_mass_mm"],
    }


def test_requested_posed_export_is_hash_size_and_provenance_verified(
    monkeypatch, tmp_path: Path
) -> None:
    step = _step(tmp_path, "source.step")
    output = tmp_path / "posed.step"
    kwargs = _kwargs(step)
    output_bytes = b"ISO-10303-21;\nPOSED FIXED DRIVER OUTPUT\nEND-ISO-10303-21;\n"

    def contained(command, **launcher_kwargs):
        config = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
        assert config["posed_export_path"] == str(output)
        assert output.parent in {Path(path) for path in launcher_kwargs["writable_paths"]}
        output.write_bytes(output_bytes)
        facts = _facts(
            kwargs,
            posed_export=_posed_export_facts(kwargs, output, output_bytes),
        )
        return _process({"status": "ok", "facts": facts})

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_reference_step_facts(
        step, posed_output_path=output, **kwargs
    )

    assert result.ok, (result.status, result.error_type, result.error)
    assert output.read_bytes() == output_bytes
    assert result.facts["posed_export"]["sha256"] == hashlib.sha256(
        output_bytes
    ).hexdigest()
    assert result.facts["posed_export"]["reimport_verified"] is True


@pytest.mark.parametrize(
    "path_kind",
    ["preexisting", "wrong-suffix", "missing-parent", "symlink-parent"],
)
def test_posed_export_path_fails_closed_before_launch(
    monkeypatch, tmp_path: Path, path_kind: str
) -> None:
    step = _step(tmp_path, "source.step")
    kwargs = _kwargs(step)
    output = tmp_path / "posed.step"
    if path_kind == "preexisting":
        output.write_bytes(b"do not overwrite")
    elif path_kind == "wrong-suffix":
        output = tmp_path / "posed.stp"
    elif path_kind == "missing-parent":
        output = tmp_path / "missing" / "posed.step"
    else:
        real_parent = tmp_path / "real-parent"
        real_parent.mkdir()
        linked_parent = tmp_path / "linked-parent"
        try:
            linked_parent.symlink_to(real_parent, target_is_directory=True)
        except OSError as exc:  # pragma: no cover - restricted Windows hosts
            pytest.skip(f"host cannot create symlinks: {exc}")
        output = linked_parent / "posed.step"
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_reference_step_facts(
        step, posed_output_path=output, **kwargs
    )

    _assert_closed(result, "output", "path", "suffix", "parent", "symlink")
    if path_kind == "preexisting":
        assert output.read_bytes() == b"do not overwrite"


def test_posed_export_tamper_after_child_claim_is_rejected_and_not_published(
    monkeypatch, tmp_path: Path
) -> None:
    step = _step(tmp_path, "source.step")
    output = tmp_path / "posed.step"
    kwargs = _kwargs(step)
    claimed = b"ISO-10303-21;\nCLAIMED POSED\nEND-ISO-10303-21;\n"

    def contained(command, **launcher_kwargs):
        output.write_bytes(claimed)
        facts = _facts(
            kwargs,
            posed_export=_posed_export_facts(kwargs, output, claimed),
        )
        output.write_bytes(claimed + b"TAMPERED")
        return _process({"status": "ok", "facts": facts})

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_reference_step_facts(
        step, posed_output_path=output, **kwargs
    )

    _assert_closed(result, "export", "provenance", "bytes")
    assert not output.exists()


@pytest.mark.parametrize(
    "kind", ["missing", "empty", "directory", "wrong-suffix", "symlink"]
)
def test_reference_step_path_is_existing_nonempty_regular_nonsymlink_step(
    monkeypatch, tmp_path: Path, kind: str
) -> None:
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)
    target = _step(tmp_path)
    if kind == "missing":
        path = tmp_path / "missing.step"
    elif kind == "empty":
        path = _step(tmp_path, "empty.step", b"")
    elif kind == "directory":
        path = tmp_path / "directory.step"
        path.mkdir()
    elif kind == "wrong-suffix":
        path = _step(tmp_path, "reference.stl")
    else:
        path = tmp_path / "linked.step"
        try:
            path.symlink_to(target)
        except OSError as exc:  # pragma: no cover - restricted Windows hosts
            pytest.skip(f"host cannot create symlinks: {exc}")
    kwargs = _kwargs(target)

    result = runner.run_reference_step_facts(path, **kwargs)

    _assert_closed(result, "step", "input", "path", "empty")


@pytest.mark.parametrize(
    ("field", "value", "fragment"),
    [
        ("expected_sha256", "0" * 64, "sha"),
        ("expected_sha256", "not-a-digest", "sha"),
        ("expected_sha256", "A" * 64, "sha"),
        ("expected_size_bytes", 1, "size"),
        ("expected_size_bytes", 0, "size"),
        ("expected_size_bytes", True, "size"),
    ],
)
def test_reference_bytes_must_match_full_expected_digest_and_size_before_launch(
    monkeypatch, tmp_path: Path, field: str, value: object, fragment: str
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    kwargs[field] = value
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, fragment, "digest", "hash")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("artifact_id", ""),
        ("artifact_id", "inp-bad\nforged"),
        ("body_id", "cmp-pcb"),
        ("source_datum_id", None),
        ("target_frame_id", ""),
        ("transform_id", 42),
    ],
)
def test_reference_ownership_ids_are_required_bounded_strings(
    monkeypatch, tmp_path: Path, field: str, value: object
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    kwargs[field] = value
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, field.replace("_", " "), "id", "config")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("translation_mm", None),
        ("translation_mm", [0.0, 0.0]),
        ("translation_mm", [0.0, 0.0, float("nan")]),
        ("translation_mm", [0.0, 0.0, True]),
        ("rotation_quat_wxyz", None),
        ("rotation_quat_wxyz", [1.0, 0.0, 0.0]),
        ("rotation_quat_wxyz", [0.0, 0.0, 0.0, 0.0]),
        ("rotation_quat_wxyz", [2.0, 0.0, 0.0, 0.0]),
        ("rotation_quat_wxyz", [1.0, 0.0, 0.0, float("inf")]),
    ],
)
def test_reference_pose_is_explicit_finite_and_unit_normalized(
    monkeypatch, tmp_path: Path, field: str, value: object
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    kwargs[field] = value
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, "pose", "translation", "quaternion", "config")


@pytest.mark.parametrize("missing", ["translation_mm", "rotation_quat_wxyz"])
def test_reference_pose_has_no_implicit_identity(tmp_path: Path, missing: str) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    del kwargs[missing]

    with pytest.raises(TypeError):
        runner.run_reference_step_facts(step, **kwargs)


def test_reference_hole_probes_require_a_posed_output_before_launch(
    monkeypatch, tmp_path: Path
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_reference_step_facts(
        step,
        hole_probes=[
            {
                "id": "ifc-pcb-holes-0",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [0.0, 0.0, 0.0],
                "diameter_mm": 3.4,
            }
        ],
        **kwargs,
    )

    _assert_closed(result, "output", "probe")


@pytest.mark.parametrize("timeout_s", [0, -1, True, 1.5])
def test_reference_timeout_is_a_positive_integer_before_launch(
    monkeypatch, tmp_path: Path, timeout_s: object
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    monkeypatch.setattr(runner, "_run_contained", _must_not_launch)

    result = runner.run_reference_step_facts(step, timeout_s=timeout_s, **kwargs)

    _assert_closed(result, "timeout", "config")


@pytest.mark.parametrize(
    ("field", "forged"),
    [
        ("artifact_id", "inp-foreign"),
        ("body_id", "body:cmp-foreign:solid:0"),
        ("source_sha256", "f" * 64),
        ("source_size_bytes", 1),
        ("source_datum_id", "frm-other"),
        ("target_frame_id", "frm-other"),
        ("transform_id", "xf-other"),
        ("kind", "declared_geometry"),
        ("length_unit", "inch"),
        ("coordinate_convention", "left-handed-y-up"),
    ],
)
def test_reference_child_facts_cannot_cross_resolve_ownership_or_convention(
    monkeypatch, tmp_path: Path, field: str, forged: object
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    facts = _facts(kwargs)
    facts[field] = forged
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kw: _process({"status": "ok", "facts": facts}),
    )

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, "facts", "ownership", "reference", field)


@pytest.mark.parametrize(
    "pose",
    [
        {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0]},
        {
            "translation_mm": [100.0, 200.0, 300.0],
            "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
        },
        {
            "translation_mm": [100.0, 200.0, 300.0],
            "rotation_quat_wxyz": [math.sqrt(0.5), 0.0, 0.0, -math.sqrt(0.5)],
        },
    ],
)
def test_reference_child_pose_must_exactly_match_requested_transform(
    monkeypatch, tmp_path: Path, pose: dict
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    facts = _facts(kwargs, pose=pose)
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kw: _process({"status": "ok", "facts": facts}),
    )

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, "pose", "facts", "ownership")


@pytest.mark.parametrize("mutation", ["missing", "extra"])
def test_reference_facts_schema_is_exact_not_extensible_by_child(
    monkeypatch, tmp_path: Path, mutation: str
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    facts = _facts(kwargs)
    if mutation == "missing":
        del facts["center_of_mass_mm"]
    else:
        facts["unverified_claim"] = "child-controlled"
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kw: _process({"status": "ok", "facts": facts}),
    )

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, "facts", "schema", "reference")


def test_reference_source_digest_is_rechecked_after_contained_execution(
    monkeypatch, tmp_path: Path
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)

    def contained(command, **launcher_kwargs):
        # Model a caller replacing or mutating the admitted source while the
        # kernel import is in flight.  A child claim about the old staged bytes
        # must not be accepted after those exact bytes have changed.
        config = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
        staged = Path(config["source_path"])
        staged.write_bytes(staged.read_bytes() + b"\nTAMPERED-AFTER-IMPORT\n")
        return _process({"status": "ok", "facts": _facts(kwargs)})

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, "sha", "digest", "changed", "input")


@pytest.mark.parametrize(
    "overrides",
    [
        {"solid_count": True},
        {"solid_count": 0},
        {"solid_count": 2},
        {"is_valid": False},
        {"is_valid": "true"},
        {"volume_mm3": 0.0},
        {"volume_mm3": float("inf")},
        {"bbox_mm": {"min": [0.0, 0.0], "max": [1.0, 1.0]}},
        {"bbox_mm": {"min": [1.0, 0.0, 0.0], "max": [0.0, 1.0, 1.0]}},
        {"center_of_mass_mm": [0.0, float("nan"), 0.0]},
    ],
)
def test_reference_measured_facts_are_strict_finite_all_solid_geometry(
    monkeypatch, tmp_path: Path, overrides: dict
) -> None:
    step = _step(tmp_path)
    kwargs = _kwargs(step)
    facts = _facts(kwargs, **overrides)
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kw: _process({"status": "ok", "facts": facts}),
    )

    result = runner.run_reference_step_facts(step, **kwargs)

    _assert_closed(result, "facts", "geometry", "solid", "reference")
