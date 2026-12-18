from __future__ import annotations

import hashlib
import inspect
import json
import stat

import cadquery as cq
import pytest

import cad_runner.verifier_validator as verifier_module
from cad_runner import verify_run
from cad_runner.compiler_artifacts import finalize_compilation_artifacts
from cad_runner.verifier_validator import _validated_checks


@pytest.fixture(autouse=True)
def _thaw_frozen_test_directories(tmp_path):
    yield
    for path in sorted(
        (item for item in tmp_path.rglob("*") if item.is_dir()),
        key=lambda item: len(item.parts),
        reverse=True,
    ):
        path.chmod(0o755)


def _freeze_shape(tmp_path, shape, *, name="artifacts"):
    artifact_dir = tmp_path / name
    artifact_dir.mkdir()
    step = artifact_dir / "raw_geometry.step"
    stl = artifact_dir / "raw_geometry.stl"
    cq.exporters.export(shape, str(step))
    cq.exporters.export(shape, str(stl))
    metadata = finalize_compilation_artifacts(
        artifact_dir, started_at_ns=10, finished_at_ns=15
    )
    return artifact_dir, step, metadata


def _passing_config():
    return {
        "constraints": {
            "bounding_box": {
                "x_size": {"min": 9.999, "max": 10.001},
                "y_size": {"min": 7.999, "max": 8.001},
                "z_size": {"min": 1.999, "max": 2.001},
            },
            "volume_mm3": {"min": 159.99, "max": 160.01},
            "minimum_wall_thickness_mm": 1.999,
            "boundary": {
                "min_mm": [-5.001, -4.001, -1.001],
                "max_mm": [5.001, 4.001, 1.001],
            },
        }
    }


def _canonical_fake_report(
    verified,
    *,
    approved,
    measurements,
    checks,
    run_config_snapshot,
):
    canonical_measurements = json.loads(json.dumps(measurements))
    canonical_checks = json.loads(json.dumps(checks))
    return {
        "approved": approved,
        "checks": canonical_checks,
        "decision": "approved" if approved else "rejected",
        "measurements": canonical_measurements,
        "report_schema_version": 1,
        "signature_links": verifier_module._expected_signature_links(
            verified,
            run_config_snapshot,
        ),
        "visualization": verifier_module._expected_report_visualization(
            canonical_measurements,
            canonical_checks,
        ),
    }


def test_real_frozen_geometry_is_measured_approved_and_ledgered(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, step, metadata = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    original_step_sha256 = hashlib.sha256(step.read_bytes()).hexdigest()

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "approved", result
    assert result.approved is True
    assert result.report is not None and result.report["decision"] == "approved"
    assert all(check["status"] == "pass" for check in result.checks)
    assert (output_dir / "validation_report.json").is_file()
    assert (output_dir / "validation_ledger.jsonl").is_file()
    assert json.loads((output_dir / "validation_report.json").read_text()) == result.report
    assert hashlib.sha256(step.read_bytes()).hexdigest() == original_step_sha256
    assert stat.S_IMODE(artifact_dir.stat().st_mode) == 0o555
    assert stat.S_IMODE(step.stat().st_mode) == 0o444
    assert metadata["bounding_box_mm"] is None
    assert metadata["measurements_performed"] is False
    config_snapshot = verifier_module._validated_run_config(_passing_config())
    config_binding = result.report["signature_links"]["run_config"]
    assert config_binding == {
        "canonicalization": "lattice-run-config-json-v1",
        "sha256": hashlib.sha256(config_snapshot).hexdigest(),
        "size_bytes": len(config_snapshot),
    }
    assert config_binding["sha256"] != hashlib.sha256(
        config_snapshot + b"\n"
    ).hexdigest()
    assert result.report["visualization"]["check_summary"] == {
        "by_kind": {
            "boundary": {"failed": 0, "passed": 1},
            "bounding_box": {"failed": 0, "passed": 3},
            "volume": {"failed": 0, "passed": 1},
            "wall_thickness": {"failed": 0, "passed": 1},
        },
        "failed": 0,
        "hard_failed": 0,
        "passed": 6,
        "soft_failed": 0,
        "total": 6,
    }


def test_real_overlap_rejects_and_never_appends_approval_ledger(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    config = _passing_config()
    config["constraints"]["keepouts"] = [
        {
            "id": "pcb",
            "kind": "box",
            "center_mm": [0.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
            "minimum_clearance_mm": 0.0,
        }
    ]

    result = verify_run(artifact_dir, config, output_directory=output_dir)

    assert result.status == "rejected", result
    assert result.approved is False
    assert any(check["status"] == "fail" for check in result.checks)
    assert (output_dir / "validation_report.json").is_file()
    assert not (output_dir / "validation_ledger.jsonl").exists()
    assert result.report["signature_links"]["run_config"]["sha256"] == hashlib.sha256(
        verifier_module._validated_run_config(config)
    ).hexdigest()


def test_hash_mismatch_aborts_before_loader_and_writes_no_outputs(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, step, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    step.chmod(0o600)
    raw = step.read_bytes()
    step.write_bytes(b"x" + raw[1:])
    step.chmod(0o444)
    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.approved is False
    assert result.error_type == "SignatureVerificationError"
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_signed_but_corrupt_step_returns_safe_verification_error(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    (artifact_dir / "raw_geometry.step").write_bytes(b"not a STEP document\n")
    (artifact_dir / "raw_geometry.stl").write_bytes(b"not an STL document\n")
    finalize_compilation_artifacts(
        artifact_dir, started_at_ns=10, finished_at_ns=15
    )
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.approved is False
    assert result.error_type == "GeometryLoadError"
    assert isinstance(result.error, str) and result.error
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_output_directory_cannot_be_frozen_input_directory(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=artifact_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "outside the frozen artifact directory" in result.error

    artifact_dir.chmod(0o755)
    nested = artifact_dir / "nested-output"
    nested.mkdir()
    artifact_dir.chmod(0o555)
    descendant = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=nested,
    )
    assert descendant.status == "verification_error"
    assert descendant.error_type == "VerifierValidatorError"


def test_public_pipeline_does_not_allow_loader_override():
    assert "loader" not in inspect.signature(verify_run).parameters


@pytest.mark.parametrize("hostile_argument", ["run_directory", "output_directory"])
def test_public_paths_reject_custom_pathlike_without_dispatch_or_fd_leak(
    tmp_path,
    monkeypatch,
    hostile_argument,
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    coerced = False
    admitted_descriptors = []
    real_admit = verifier_module._admit_directory_identity

    class HostilePathLike:
        def __fspath__(self):
            nonlocal coerced
            coerced = True
            raise BaseException("hostile path coercion escaped")

    hostile_path = HostilePathLike()

    def tracking_admit(path, *, label):
        identity, descriptor = real_admit(path, label=label)
        admitted_descriptors.append(descriptor)
        return identity, descriptor

    monkeypatch.setattr(
        verifier_module,
        "_admit_directory_identity",
        tracking_admit,
    )

    result = verify_run(
        hostile_path if hostile_argument == "run_directory" else artifact_dir,
        {"constraints": {"volume_mm3": {"min": 1.0}}},
        output_directory=(
            hostile_path
            if hostile_argument == "output_directory"
            else output_dir
        ),
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "built-in string or concrete Path" in result.error
    assert coerced is False
    for descriptor in admitted_descriptors:
        with pytest.raises(OSError):
            verifier_module.os.fstat(descriptor)
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize(
    "invalid_path",
    ["malformed-\ud800-path", "malformed\x00path"],
    ids=["surrogate", "nul"],
)
def test_malformed_builtin_path_is_a_bounded_protocol_error(
    tmp_path,
    invalid_path,
):
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    result = verify_run(
        invalid_path,
        {"constraints": {}},
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert result.error.encode("utf-8")
    assert list(output_dir.iterdir()) == []


def test_unknown_run_config_and_missing_metadata_fail_before_loader(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    step = artifact_dir / "raw_geometry.step"
    step.write_bytes(b"signed later")
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    invalid_config = verify_run(
        artifact_dir,
        {"constraints": {"volume_mm3": {"min": 1}}, "unknown": True},
        output_directory=output_dir,
    )
    step.chmod(0o444)
    artifact_dir.chmod(0o555)
    missing_metadata = verify_run(
        artifact_dir,
        {"constraints": {"volume_mm3": {"min": 1}}},
        output_directory=output_dir,
    )

    assert invalid_config.status == "verification_error"
    assert invalid_config.error_type == "VerifierValidatorError"
    assert missing_metadata.status == "verification_error"
    assert missing_metadata.error_type == "ValidationAuditError"


def test_preexisting_report_is_preserved_and_no_ledger_is_written(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    report_path = output_dir / "validation_report.json"
    report_path.write_bytes(b"operator-owned")

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "ValidationReportError"
    assert report_path.read_bytes() == b"operator-owned"
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_identical_approved_retry_is_idempotent(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    first = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    report_before = report_path.read_bytes()
    ledger_before = ledger_path.read_bytes()

    second = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert first.status == "approved", first
    assert second.status == "approved", second
    assert second.report == first.report
    assert report_path.read_bytes() == report_before
    assert ledger_path.read_bytes() == ledger_before
    assert len(ledger_before.splitlines()) == 1


def test_exact_report_with_missing_ledger_is_recovered(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    first = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    report_before = report_path.read_bytes()
    ledger_before = ledger_path.read_bytes()
    report_inode = report_path.stat().st_ino
    ledger_path.unlink()

    recovered = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert first.status == "approved", first
    assert recovered.status == "approved", recovered
    assert recovered.report == json.loads(report_before)
    assert report_path.read_bytes() == report_before
    assert report_path.stat().st_ino == report_inode
    assert ledger_path.read_bytes() == ledger_before


@pytest.mark.parametrize("ledger_variant", ["partial", "unrelated"])
def test_invalid_partial_ledger_preserves_existing_evidence(
    tmp_path, ledger_variant
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape, name="primary-artifacts")
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    first = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    report_before = report_path.read_bytes()
    original_ledger = ledger_path.read_bytes()

    if ledger_variant == "partial":
        invalid_ledger = original_ledger[: max(1, len(original_ledger) // 2)]
    else:
        unrelated_artifacts, _, _ = _freeze_shape(
            tmp_path,
            shape,
            name="unrelated-artifacts",
        )
        unrelated_output = tmp_path / "unrelated-verification"
        unrelated_output.mkdir()
        unrelated_config = _passing_config()
        unrelated_config["constraints"]["volume_mm3"]["min"] = 159.98
        unrelated = verify_run(
            unrelated_artifacts,
            unrelated_config,
            output_directory=unrelated_output,
        )
        assert unrelated.status == "approved", unrelated
        invalid_ledger = (
            unrelated_output / "validation_ledger.jsonl"
        ).read_bytes()
        assert invalid_ledger != original_ledger

    ledger_path.chmod(0o600)
    ledger_path.write_bytes(invalid_ledger)
    ledger_path.chmod(0o400)

    retry = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert first.status == "approved", first
    assert retry.status == "verification_error", retry
    assert report_path.read_bytes() == report_before
    assert ledger_path.read_bytes() == invalid_ledger


def test_changed_config_cannot_reuse_an_existing_report(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    first = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    report_before = report_path.read_bytes()
    ledger_before = ledger_path.read_bytes()
    changed_config = _passing_config()
    changed_config["constraints"]["volume_mm3"]["min"] = 159.98

    changed = verify_run(
        artifact_dir,
        changed_config,
        output_directory=output_dir,
    )

    assert first.status == "approved", first
    assert changed.status == "verification_error", changed
    assert report_path.read_bytes() == report_before
    assert ledger_path.read_bytes() == ledger_before


def test_recovery_uses_the_canonical_run_config_binding(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    first_config = _passing_config()
    first = verify_run(
        artifact_dir,
        first_config,
        output_directory=output_dir,
    )
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    report_before = report_path.read_bytes()
    ledger_before = ledger_path.read_bytes()
    ledger_path.unlink()
    reordered_config = {
        "wall_probes": (),
        "constraints": {
            key: first_config["constraints"][key]
            for key in reversed(first_config["constraints"])
        },
        "hole_probes": (),
    }

    recovered = verify_run(
        artifact_dir,
        reordered_config,
        output_directory=output_dir,
    )

    assert first.status == "approved", first
    assert recovered.status == "approved", recovered
    assert verifier_module._validated_run_config(
        first_config
    ) == verifier_module._validated_run_config(reordered_config)
    assert report_path.read_bytes() == report_before
    assert ledger_path.read_bytes() == ledger_before
    assert recovered.report["signature_links"]["run_config"] == first.report[
        "signature_links"
    ]["run_config"]


def test_missing_or_failed_physical_evidence_rejects_without_ledger(tmp_path):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    result = verify_run(
        artifact_dir,
        {"constraints": {"minimum_wall_thickness_mm": 3.0}},
        output_directory=output_dir,
    )

    assert result.status == "rejected"
    assert result.approved is False
    assert result.checks[0]["id"] == "minimum-wall-thickness"
    assert result.checks[0]["status"] == "fail"
    assert result.report["visualization"]["failure_markers"]
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_output_directory_must_be_explicit_and_cannot_be_a_symlink(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()

    missing = verify_run(
        artifact_dir,
        {"constraints": {"volume_mm3": {"min": 1.0}}},
    )

    real_output = tmp_path / "real-output"
    real_output.mkdir()
    linked_output = tmp_path / "linked-output"
    linked_output.symlink_to(real_output, target_is_directory=True)
    symlinked = verify_run(
        artifact_dir,
        {"constraints": {"volume_mm3": {"min": 1.0}}},
        output_directory=linked_output,
    )

    assert missing.status == "verification_error"
    assert missing.error_type == "VerifierValidatorError"
    assert "explicit output_directory" in missing.error
    assert symlinked.status == "verification_error"
    assert symlinked.error_type == "VerifierValidatorError"
    assert "must not be a symlink" in symlinked.error


@pytest.mark.parametrize("probe_field", ["hole_probes", "wall_probes"])
def test_probe_cardinality_is_rejected_before_geometry_admission(
    tmp_path, probe_field
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    result = verify_run(
        artifact_dir,
        {
            "constraints": {"volume_mm3": {"min": 1.0}},
            probe_field: [{} for _ in range(257)],
        },
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert f"{probe_field} count exceeds" in result.error


@pytest.mark.parametrize("invalid_value", [True, 10**4000])
def test_unsafe_config_scalar_is_rejected_before_geometry_admission(
    tmp_path, invalid_value
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    result = verify_run(
        artifact_dir,
        {"constraints": {"volume_mm3": {"min": invalid_value}}},
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "run config" in result.error


@pytest.mark.parametrize(
    "invalid_config",
    [
        {"constraints": {"label": "\ud800"}},
        {"constraints": {"\udfff": 1.0}},
    ],
    ids=["surrogate-value", "surrogate-key"],
)
def test_lone_surrogate_config_is_a_bounded_protocol_error(
    tmp_path,
    monkeypatch,
    invalid_config,
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    def geometry_admission_must_not_run(*_args, **_kwargs):
        raise AssertionError("geometry admission ran for malformed UTF-8 config")

    monkeypatch.setattr(
        verifier_module,
        "load_verified_geometry",
        geometry_admission_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        invalid_config,
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "run config" in result.error
    assert result.error.encode("utf-8")
    assert list(output_dir.iterdir()) == []


def test_canonical_json_encoder_normalizes_utf8_serializer_failure():
    with pytest.raises(
        verifier_module.VerifierValidatorError,
        match="canonical UTF-8 JSON",
    ):
        verifier_module._canonical_json_bytes(
            {"constraints": {"label": "\ud800"}},
            label="run config",
        )


def test_deep_or_cyclic_config_is_rejected_without_recursion_escape(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    nested = []
    current = nested
    for _ in range(40):
        child = []
        current.append(child)
        current = child
    cyclic = []
    cyclic.append(cyclic)

    deep_result = verify_run(
        artifact_dir,
        {"constraints": {"deep": nested}},
        output_directory=output_dir,
    )
    cyclic_result = verify_run(
        artifact_dir,
        {"constraints": {"cycle": cyclic}},
        output_directory=output_dir,
    )

    assert deep_result.status == "verification_error"
    assert deep_result.error_type == "VerifierValidatorError"
    assert "nesting limit" in deep_result.error
    assert cyclic_result.status == "verification_error"
    assert cyclic_result.error_type == "VerifierValidatorError"
    assert "container cycle" in cyclic_result.error


def test_custom_config_subclasses_are_rejected_without_iteration(
    tmp_path, monkeypatch
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    class HostileMapping(dict):
        def __iter__(self):
            raise AssertionError("custom mapping was iterated")

        def __len__(self):
            raise AssertionError("custom mapping length was read")

        def items(self):
            raise AssertionError("custom mapping items were read")

    class HostileList(list):
        def __iter__(self):
            raise AssertionError("custom list was iterated")

        def __len__(self):
            raise AssertionError("custom list length was read")

    class HostileString(str):
        def __str__(self):
            raise AssertionError("custom string was coerced")

        def encode(self, *_args, **_kwargs):
            raise AssertionError("custom string was encoded")

    class HostileInt(int):
        def __int__(self):
            raise AssertionError("custom integer was coerced")

    class HostileFloat(float):
        def __float__(self):
            raise AssertionError("custom float was coerced")

    hostile_root = HostileMapping()
    dict.__setitem__(hostile_root, "constraints", {})
    hostile_nested = HostileMapping()
    dict.__setitem__(hostile_nested, "volume_mm3", {"min": 1.0})
    configs = (
        hostile_root,
        {"constraints": hostile_nested},
        {"constraints": {}, "hole_probes": HostileList([{}])},
        {"constraints": {"label": HostileString("unsafe")}},
        {"constraints": {"minimum": HostileInt(1)}},
        {"constraints": {"minimum": HostileFloat(1.0)}},
    )

    def geometry_admission_must_not_run(*_args, **_kwargs):
        raise AssertionError("geometry admission ran for a hostile config")

    monkeypatch.setattr(
        verifier_module,
        "load_verified_geometry",
        geometry_admission_must_not_run,
    )

    for config in configs:
        result = verify_run(
            artifact_dir,
            config,
            output_directory=output_dir,
        )
        assert result.status == "verification_error"
        assert result.error_type == "VerifierValidatorError"
        assert "run config" in result.error


def test_oversized_config_string_fails_before_encoding_or_measurement(
    tmp_path, monkeypatch
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    oversized = "x" * 1_000_000
    real_encoded_json_size = verifier_module._encoded_json_size

    def guarded_encoded_json_size(value, *, label):
        if type(value) is str and len(value) > 4_096:
            raise AssertionError("oversized string reached canonical encoding")
        return real_encoded_json_size(value, label=label)

    def later_stage_must_not_run(*_args, **_kwargs):
        raise AssertionError("a later verification stage ran")

    monkeypatch.setattr(
        verifier_module,
        "_encoded_json_size",
        guarded_encoded_json_size,
    )
    monkeypatch.setattr(
        verifier_module,
        "load_verified_geometry",
        later_stage_must_not_run,
    )
    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        later_stage_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        {"constraints": {"label": oversized}},
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "string exceeds its byte limit" in result.error


def test_physical_check_cardinality_is_bounded_before_normalization():
    check = {
        "fail_coordinate_mm": None,
        "id": "bounded",
        "kind": "volume",
        "measured": {"volume_mm3": 1.0},
        "requirement": {"minimum_mm3": 1.0},
        "severity": "hard",
        "status": "pass",
        "target": {"geometry": "raw_geometry.step"},
    }

    with pytest.raises(ValueError, match="check count exceeds"):
        _validated_checks([check] * 4097)


@pytest.mark.parametrize(
    ("envelope_mutation", "error_fragment"),
    [
        ("extra_field", "missing or unexpected fields"),
        ("missing_field", "missing or unexpected fields"),
        ("kind_subclass", "invalid kind"),
        ("evidence_subclass", "must be a non-empty built-in object"),
    ],
)
def test_physical_check_envelope_is_strict_without_custom_dispatch(
    tmp_path,
    monkeypatch,
    envelope_mutation,
    error_fragment,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_evaluate = verifier_module.evaluate_physical_postconditions
    dispatched = False

    class HostileString(str):
        def __eq__(self, _other):
            nonlocal dispatched
            dispatched = True
            raise BaseException("hostile physical-check string was compared")

        def __hash__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("hostile physical-check string was hashed")

        def __str__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("hostile physical-check string was coerced")

    class HostileMapping(dict):
        def __iter__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("hostile physical-check mapping was iterated")

        def __len__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("hostile physical-check mapping length was read")

    class HostileIgnoredField:
        def __str__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("extra physical-check field was coerced")

    def malformed_checks(loaded, measurements, constraints, *, wall_probes):
        checks = real_evaluate(
            loaded,
            measurements,
            constraints,
            wall_probes=wall_probes,
        )
        first = dict(checks[0])
        if envelope_mutation == "extra_field":
            first["ignored"] = HostileIgnoredField()
        elif envelope_mutation == "missing_field":
            first.pop("target")
        elif envelope_mutation == "kind_subclass":
            first["kind"] = HostileString(first["kind"])
        else:
            first["measured"] = HostileMapping(first["measured"])
        checks[0] = first
        return checks

    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        malformed_checks,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert error_fragment in result.error
    assert dispatched is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_validation_error_failure_check_remains_a_rejection(
    tmp_path,
    monkeypatch,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    def validation_error_check(*_args, **_kwargs):
        return [
            {
                "fail_coordinate_mm": None,
                "id": "physical-validation-config",
                "kind": "validation_error",
                "measured": {
                    "error": "constraint could not be evaluated",
                    "error_type": "PhysicalCheckError",
                },
                "requirement": {"evaluable": True},
                "severity": "hard",
                "status": "fail",
                "target": {"geometry": "raw_geometry.step"},
            }
        ]

    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        validation_error_check,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "rejected", result
    assert result.approved is False
    assert result.checks[0]["kind"] == "validation_error"
    assert result.checks[0]["status"] == "fail"
    assert (output_dir / "validation_report.json").is_file()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_all_physical_check_record_variants_are_admitted_and_forged_passes_rejected():
    shape = (
        cq.Workplane("XY")
        .box(10.0, 8.0, 2.0)
        .faces(">Z")
        .workplane()
        .hole(2.0)
    )
    measurements = verifier_module._measurement_facts(
        verifier_module.measure_loaded_shape(
            shape,
            hole_probes=[],
            wall_probes=[],
        )
    )
    volume = measurements["volume_mm3"]
    constraints = {
        "boundary": {
            "max_mm": [5.1, 4.1, 1.1],
            "min_mm": [-5.1, -4.1, -1.1],
        },
        "bounding_box": {"x_size": {"min": 9.9, "max": 10.1}},
        "clashes": [
            {
                "center_mm": [0.0, 0.0, 0.0],
                "id": "overlap",
                "kind": "box",
                "minimum_clearance_mm": 0.0,
                "size_mm": [2.0, 2.0, 2.0],
            },
            {
                "center_mm": [12.0, 0.0, 0.0],
                "id": "invalid",
                "kind": "sphere",
                "minimum_clearance_mm": 0.0,
            },
        ],
        "expected_holes": [
            {
                "center_mm": [0.0, 0.0, 0.0],
                "diameter_mm": 2.0,
                "id": "center",
            }
        ],
        "keepouts": [
            {
                "center_mm": [20.0, 0.0, 0.0],
                "id": "far",
                "kind": "box",
                "minimum_clearance_mm": 0.0,
                "size_mm": [2.0, 2.0, 2.0],
            }
        ],
        "minimum_wall_thickness_mm": 0.5,
        "volume_mm3": {"max": volume + 1.0, "min": volume - 1.0},
    }
    producer_checks = verifier_module.evaluate_physical_postconditions(
        shape,
        verifier_module._physical_measurement_projection(measurements),
        constraints,
        wall_probes=[],
    )
    admitted = _validated_checks(producer_checks)
    validation_error = verifier_module.evaluate_physical_postconditions(
        shape,
        verifier_module._physical_measurement_projection(measurements),
        {},
        wall_probes=[],
    )
    _validated_checks(validation_error)

    assert {check["kind"] for check in admitted} == {
        "boundary",
        "bounding_box",
        "clash_clearance",
        "hole",
        "volume",
        "wall_thickness",
    }
    assert any(
        check["kind"] == "clash_clearance" and "error" in check["measured"]
        for check in admitted
    )
    assert any(
        check["kind"] == "clash_clearance"
        and "common_volume_mm3" in check["measured"]
        for check in admitted
    )

    by_kind = {check["kind"]: check for check in admitted}
    numeric_clash = next(
        check
        for check in admitted
        if check["kind"] == "clash_clearance"
        and "common_volume_mm3" in check["measured"]
        and check["status"] == "fail"
    )
    error_clash = next(
        check
        for check in admitted
        if check["kind"] == "clash_clearance" and "error" in check["measured"]
    )
    forged_checks = []

    forged = json.loads(json.dumps(by_kind["bounding_box"]))
    forged["measured"]["value_mm"] = 0.0
    forged_checks.append(forged)
    forged = json.loads(json.dumps(by_kind["volume"]))
    forged["measured"]["volume_mm3"] = 0.0
    forged_checks.append(forged)
    forged = json.loads(json.dumps(by_kind["wall_thickness"]))
    forged["measured"]["minimum_wall_thickness_mm"] = 0.0
    forged_checks.append(forged)
    forged = json.loads(json.dumps(by_kind["hole"]))
    forged["measured"]["center_error_mm"] += 1.0
    forged_checks.append(forged)
    forged = json.loads(json.dumps(by_kind["boundary"]))
    forged["measured"]["max_mm"][0] = 100.0
    forged_checks.append(forged)
    forged = json.loads(json.dumps(numeric_clash))
    forged["status"] = "pass"
    forged["fail_coordinate_mm"] = None
    forged_checks.append(forged)
    forged = json.loads(json.dumps(error_clash))
    forged["status"] = "pass"
    forged["fail_coordinate_mm"] = None
    forged_checks.append(forged)
    forged = json.loads(json.dumps(validation_error[0]))
    forged["status"] = "pass"
    forged_checks.append(forged)

    for forged in forged_checks:
        with pytest.raises(
            ValueError,
            match="status|passing|inconsistent|contradicts|geometrically",
        ):
            _validated_checks([forged])

    dispatched = False

    class HostileFloat(float):
        def __float__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("hostile check number was coerced")

        def __abs__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("hostile check number was inspected")

    hostile = json.loads(json.dumps(by_kind["volume"]))
    hostile["measured"]["volume_mm3"] = HostileFloat(volume)
    with pytest.raises(ValueError, match="custom container or unsupported value"):
        _validated_checks([hostile])
    assert dispatched is False


@pytest.mark.parametrize("protocol_stage", ["measurement", "physical_check"])
def test_worker_dict_keys_are_rejected_without_custom_dispatch(
    tmp_path,
    monkeypatch,
    protocol_stage,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    armed = False
    dispatched = False
    real_measure = verifier_module.measure_loaded_shape
    real_evaluate = verifier_module.evaluate_physical_postconditions

    class HostileStringKey(str):
        def __hash__(self):
            nonlocal dispatched
            if armed:
                dispatched = True
                raise BaseException("hostile key hashing escaped")
            return str.__hash__(self)

        def __eq__(self, other):
            nonlocal dispatched
            if armed:
                dispatched = True
                raise BaseException("hostile key equality escaped")
            return str.__eq__(self, other)

    def hostile_measurement(loaded, *, hole_probes, wall_probes):
        nonlocal armed
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        volume = facts.pop("volume_mm3")
        facts[HostileStringKey("volume_mm3")] = volume
        armed = True
        return {"status": "ok", "facts": facts}

    def hostile_physical_checks(loaded, measurements, constraints, *, wall_probes):
        nonlocal armed
        checks = real_evaluate(
            loaded,
            measurements,
            constraints,
            wall_probes=wall_probes,
        )
        first = dict(checks[0])
        status = first.pop("status")
        first[HostileStringKey("status")] = status
        checks[0] = first
        armed = True
        return checks

    if protocol_stage == "measurement":
        monkeypatch.setattr(
            verifier_module,
            "measure_loaded_shape",
            hostile_measurement,
        )
    else:
        monkeypatch.setattr(
            verifier_module,
            "evaluate_physical_postconditions",
            hostile_physical_checks,
        )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "keys must be built-in strings" in result.error
    assert dispatched is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize("envelope_mutation", ["missing_facts", "extra_field"])
def test_measurement_success_envelope_has_an_exact_shape(
    tmp_path,
    monkeypatch,
    envelope_mutation,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape
    dispatched = False

    class HostileIgnoredField:
        def __str__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("ignored measurement field was coerced")

    def malformed_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        if envelope_mutation == "missing_facts":
            result.pop("facts")
        else:
            result["ignored"] = HostileIgnoredField()
        return result

    def checks_must_not_run(*_args, **_kwargs):
        raise AssertionError("checks ran for a malformed measurement envelope")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        malformed_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        checks_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "measurement success result" in result.error
    assert dispatched is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_measurement_fact_schema_allows_optional_probe_evidence_to_be_absent_or_present():
    required_facts = {
        "bounding_box_mm": {
            "x_max": 1.0,
            "x_min": 0.0,
            "x_size": 1.0,
            "y_max": 1.0,
            "y_min": 0.0,
            "y_size": 1.0,
            "z_max": 1.0,
            "z_min": 0.0,
            "z_size": 1.0,
        },
        "center_of_mass_mm": [0.5, 0.5, 0.5],
        "coordinate_convention": "right-handed-z-up",
        "is_valid": True,
        "kind": "verified_step_measurements",
        "length_unit": "mm",
        "solid_count": 1,
        "volume_mm3": 1.0,
    }
    optional_facts = {
        "hole_probe_results": [],
        "holes": [],
        "minimum_wall_thickness_coordinate_mm": None,
        "minimum_wall_thickness_mm": None,
        "wall_thickness_evidence_complete": False,
        "wall_thickness_probes": [],
        "wall_thickness_scope": "configured_probes",
    }

    without_optional = verifier_module._measurement_facts(
        {"status": "ok", "facts": dict(required_facts)}
    )
    with_optional = verifier_module._measurement_facts(
        {"status": "ok", "facts": {**required_facts, **optional_facts}}
    )

    assert set(without_optional) == set(required_facts)
    assert set(with_optional) == set(required_facts) | set(optional_facts)
    for scope in {
        "complete_axis_aligned_box_face_centers",
        "complete_axis_aligned_z_prismatic_boundary_pairs",
        "configured_probes",
        "incomplete_automatic_face_centers",
    }:
        scoped_facts = {**required_facts, **optional_facts}
        scoped_facts["wall_thickness_scope"] = scope
        if scope in {
            "complete_axis_aligned_box_face_centers",
            "complete_axis_aligned_z_prismatic_boundary_pairs",
        }:
            scoped_facts["wall_thickness_evidence_complete"] = True
            scoped_facts["minimum_wall_thickness_mm"] = 1.0
            scoped_facts["minimum_wall_thickness_coordinate_mm"] = [
                0.0,
                0.0,
                0.0,
            ]
            scoped_facts["wall_thickness_probes"] = [
                {
                    "end_mm": [0.0, 0.0, 1.0],
                    "id": "face-normal-0000",
                    "normal": [0.0, 0.0, 1.0],
                    "point_mm": [0.0, 0.0, 0.0],
                    "source": (
                        "automatic_brep_boundary_pair"
                        if scope
                        == "complete_axis_aligned_z_prismatic_boundary_pairs"
                        else "automatic_face_normal"
                    ),
                    "status": "measured",
                    "thickness_mm": 1.0,
                }
            ]
        verifier_module._measurement_facts(
            {"status": "ok", "facts": scoped_facts}
        )


def test_real_optional_measurement_records_match_coordinator_contract():
    holed_shape = (
        cq.Workplane("XY")
        .box(10.0, 8.0, 2.0)
        .faces(">Z")
        .workplane()
        .hole(2.0)
    )
    hole_probe = {
        "axis": [0.0, 0.0, 1.0],
        "center_mm": [0.0, 0.0, 0.0],
        "diameter_mm": 2.0,
        "id": "center-hole",
    }
    wall_probes = [
        {
            "id": "top-wall",
            "normal": [0.0, 0.0, -1.0],
            "point_mm": [3.0, 0.0, 1.0],
        },
        {
            "id": "outside-wall",
            "normal": [0.0, 0.0, -1.0],
            "point_mm": [0.0, 0.0, 2.0],
        },
    ]

    measured = verifier_module._measurement_facts(
        verifier_module.measure_loaded_shape(
            holed_shape,
            hole_probes=[
                hole_probe,
                {
                    **hole_probe,
                    "center_mm": [0.0, 0.0, 0.05],
                    "id": "axially-shifted-hole",
                },
            ],
            wall_probes=wall_probes,
        )
    )
    no_hole = verifier_module._measurement_facts(
        verifier_module.measure_loaded_shape(
            cq.Workplane("XY").box(10.0, 8.0, 2.0),
            hole_probes=[hole_probe],
            wall_probes=[],
        )
    )
    axially_shifted = verifier_module._measurement_facts(
        verifier_module.measure_loaded_shape(
            holed_shape,
            hole_probes=[
                {
                    **hole_probe,
                    "axial_tolerance_mm": 0.0,
                    "center_mm": [0.0, 0.0, 0.05],
                    "id": "inside-cylinder-length",
                }
            ],
            wall_probes=[],
        )
    )

    assert measured["holes"]
    assert measured["hole_probe_results"][0]["matched"] is True
    assert measured["hole_probe_results"][0]["actual"] in measured["holes"]
    assert measured["hole_probe_results"][1]["center_error_mm"] == 0.0
    assert {item["status"] for item in measured["wall_thickness_probes"]} == {
        "measured",
        "not_evaluable",
    }
    assert {item["source"] for item in measured["wall_thickness_probes"]} == {
        "run_config"
    }
    assert no_hole["hole_probe_results"] == [
        {
            "actual": None,
            "axial_tolerance_mm": 0.1,
            "center_error_mm": None,
            "expected_center_mm": [0.0, 0.0, 0.0],
            "expected_diameter_mm": 2.0,
            "id": "center-hole",
            "matched": False,
        }
    ]
    assert axially_shifted["hole_probe_results"][0]["matched"] is True
    assert axially_shifted["hole_probe_results"][0]["axial_tolerance_mm"] == 0.0

    independent_tolerances = json.loads(json.dumps(measured))
    independent_result = independent_tolerances["hole_probe_results"][0]
    independent_result["axial_tolerance_mm"] = 0.0
    independent_result["center_error_mm"] = 0.05
    independent_result["expected_center_mm"] = [0.05, 0.0, 0.0]
    independent_result["expected_diameter_mm"] = 2.05
    admitted_independent = verifier_module._measurement_facts(
        {"status": "ok", "facts": independent_tolerances}
    )
    assert admitted_independent["hole_probe_results"][0][
        "axial_tolerance_mm"
    ] == 0.0

    automatic_face_failure = json.loads(json.dumps(measured))
    solid_id = automatic_face_failure["solids"][0]["solid_id"]
    failed_probe = {
        "error": "face inspection failed",
        "id": "face-normal-9999",
        "normal": None,
        "point_mm": None,
        "source": "automatic_face_normal",
        "status": "not_evaluable",
    }
    automatic_face_failure["wall_thickness_probes"] = [
        {**failed_probe, "solid_id": solid_id}
    ]
    automatic_face_failure["wall_thickness_scope"] = (
        "incomplete_automatic_face_centers"
    )
    summary = automatic_face_failure["wall_thickness_solid_summaries"][0]
    summary["wall_thickness_probes"] = [failed_probe]
    summary["wall_thickness_scope"] = "incomplete_automatic_face_centers"
    summary["coverage"] = {
        "adequate": False,
        "bounded": True,
        "method": "incomplete_automatic_face_centers",
        "sample_count": 1,
    }
    summary["wall_thickness_coverage"] = {
        "adequate": False,
        "bounded": True,
        "coverage_fraction": 0.0,
        "critical_zone_ids": [],
        "evaluated_sample_count": 0,
        "maximum_sample_spacing_mm": None,
        "requested_sample_count": 1,
        "required_coverage_fraction": 1.0,
        "scope": "incomplete_automatic_face_centers",
    }
    admitted_failure = verifier_module._measurement_facts(
        {"status": "ok", "facts": automatic_face_failure}
    )
    assert admitted_failure["wall_thickness_probes"][0]["point_mm"] is None
    assert admitted_failure["wall_thickness_probes"][0]["normal"] is None


@pytest.mark.parametrize(
    (
        "wall_probes",
        "expected_scope",
        "expected_complete",
        "expected_coverage",
    ),
    [
        (
            [
                {
                    "coverage_fraction": 0.95,
                    "critical_zone_id": "zone-a",
                    "id": "zone-a",
                    "normal": [0.0, 0.0, -1.0],
                    "point_mm": [3.0, 0.0, 1.0],
                    "required_coverage_fraction": 0.9,
                    "sample_spacing_mm": 0.5,
                }
            ],
            "configured_critical_zones",
            True,
            {
                "coverage_fraction": 0.95,
                "critical_zone_ids": ["zone-a"],
                "evaluated_sample_count": 1,
                "maximum_sample_spacing_mm": 0.5,
                "requested_sample_count": 1,
                "required_coverage_fraction": 0.9,
            },
        ),
        (
            [
                {
                    "coverage_fraction": 0.75,
                    "critical_zone_id": "zone-a",
                    "id": "zone-a",
                    "normal": [0.0, 0.0, -1.0],
                    "point_mm": [3.0, 0.0, 1.0],
                    "required_coverage_fraction": 0.9,
                    "sample_spacing_mm": 0.5,
                },
                {
                    "coverage_fraction": 0.8,
                    "critical_zone_id": "zone-b",
                    "id": "zone-b",
                    "normal": [0.0, 0.0, -1.0],
                    "point_mm": [0.0, 0.0, 2.0],
                    "required_coverage_fraction": 0.85,
                    "sample_spacing_mm": 1.25,
                },
            ],
            "incomplete_configured_sampling",
            False,
            {
                "coverage_fraction": 0.75,
                "critical_zone_ids": ["zone-a", "zone-b"],
                "evaluated_sample_count": 1,
                "maximum_sample_spacing_mm": 1.25,
                "requested_sample_count": 2,
                "required_coverage_fraction": 0.9,
            },
        ),
    ],
)
def test_real_configured_wall_coverage_matches_split_verifier_contract(
    wall_probes,
    expected_scope,
    expected_complete,
    expected_coverage,
):
    admitted = verifier_module._measurement_facts(
        verifier_module.measure_loaded_shape(
            cq.Workplane("XY").box(10.0, 8.0, 2.0),
            hole_probes=[],
            wall_probes=wall_probes,
        )
    )

    assert admitted["wall_thickness_scope"] == expected_scope
    assert admitted["wall_thickness_evidence_complete"] is expected_complete
    summary = admitted["wall_thickness_solid_summaries"][0]
    assert summary["wall_thickness_scope"] == expected_scope
    assert summary["wall_thickness_evidence_complete"] is expected_complete
    for key, expected in expected_coverage.items():
        assert summary["wall_thickness_coverage"][key] == expected


def test_configured_wall_coverage_rejects_invalid_or_forged_claims():
    measured = verifier_module.measure_loaded_shape(
        cq.Workplane("XY").box(10.0, 8.0, 2.0),
        hole_probes=[],
        wall_probes=[
            {
                "coverage_fraction": 0.95,
                "critical_zone_id": "zone-a",
                "id": "zone-a",
                "normal": [0.0, 0.0, -1.0],
                "point_mm": [3.0, 0.0, 1.0],
                "required_coverage_fraction": 0.9,
                "sample_spacing_mm": 0.5,
            }
        ],
    )

    invalid_record = json.loads(json.dumps(measured))
    invalid_record["facts"]["wall_thickness_probes"][0][
        "coverage_fraction"
    ] = 1.1
    with pytest.raises(
        verifier_module.VerifierValidatorError,
        match="coverage fraction must be a bounded non-negative number",
    ):
        verifier_module._measurement_facts(invalid_record)

    falsely_complete = json.loads(json.dumps(measured))
    falsely_complete["facts"]["wall_thickness_probes"][0][
        "coverage_fraction"
    ] = 0.8
    falsely_complete["facts"]["wall_thickness_solid_summaries"][0][
        "wall_thickness_probes"
    ][0]["coverage_fraction"] = 0.8
    with pytest.raises(
        verifier_module.VerifierValidatorError,
        match="configured coverage is inconsistent",
    ):
        verifier_module._measurement_facts(falsely_complete)

    forged_summary = json.loads(json.dumps(measured))
    forged_summary["facts"]["wall_thickness_solid_summaries"][0][
        "wall_thickness_coverage"
    ]["coverage_fraction"] = 0.5
    with pytest.raises(
        verifier_module.VerifierValidatorError,
        match="detailed coverage is inconsistent",
    ):
        verifier_module._measurement_facts(forged_summary)


@pytest.mark.parametrize(
    ("automatic_scope", "automatic_source"),
    [
        (
            "complete_axis_aligned_box_face_centers",
            "automatic_face_normal",
        ),
        (
            "complete_axis_aligned_z_prismatic_boundary_pairs",
            "automatic_brep_boundary_pair",
        ),
    ],
)
def test_configured_wall_metadata_cannot_impersonate_automatic_provenance(
    automatic_scope,
    automatic_source,
):
    spoofed = verifier_module.measure_loaded_shape(
        cq.Workplane("XY").box(10.0, 8.0, 2.0),
        hole_probes=[],
        wall_probes=[
            {
                "coverage_fraction": 0.95,
                "critical_zone_id": "zone-a",
                "id": "zone-a",
                "normal": [0.0, 0.0, -1.0],
                "point_mm": [3.0, 0.0, 1.0],
                "required_coverage_fraction": 0.9,
                "sample_spacing_mm": 0.5,
            }
        ],
    )
    facts = spoofed["facts"]
    facts["wall_thickness_scope"] = automatic_scope
    facts["wall_thickness_probes"][0]["source"] = automatic_source
    summary = facts["wall_thickness_solid_summaries"][0]
    summary["wall_thickness_scope"] = automatic_scope
    summary["wall_thickness_probes"][0]["source"] = automatic_source
    summary["coverage"]["method"] = automatic_scope
    summary["wall_thickness_coverage"]["scope"] = automatic_scope

    with pytest.raises(
        verifier_module.VerifierValidatorError,
        match="configured metadata requires run-config provenance",
    ):
        verifier_module._measurement_facts(spoofed)


def test_rich_wall_summary_schema_rejects_detached_or_forged_solid_evidence():
    measured = verifier_module.measure_loaded_shape(
        cq.Workplane("XY").box(10.0, 8.0, 2.0),
        hole_probes=[],
        wall_probes=[],
    )
    verifier_module._measurement_facts(measured)
    cases = []

    extra_field = json.loads(json.dumps(measured))
    extra_field["facts"]["wall_thickness_solid_summaries"][0]["unexpected"] = None
    cases.append((extra_field, "summary 0 has missing or unexpected fields"))

    wrong_solid = json.loads(json.dumps(measured))
    wrong_solid["facts"]["wall_thickness_solid_summaries"][0]["solid_id"] = (
        "solid-00000000000000000000"
    )
    cases.append((wrong_solid, "summary 0 cites the wrong solid"))

    detached_flat_record = json.loads(json.dumps(measured))
    detached_flat_record["facts"]["wall_thickness_probes"][0]["id"] = (
        "face-normal-9999"
    )
    cases.append((detached_flat_record, "flat wall evidence does not match"))

    forged_coverage = json.loads(json.dumps(measured))
    forged_coverage["facts"]["wall_thickness_solid_summaries"][0]["coverage"][
        "sample_count"
    ] += 1
    cases.append((forged_coverage, "summary 0 coverage is inconsistent"))

    for result, error_fragment in cases:
        with pytest.raises(
            verifier_module.VerifierValidatorError,
            match=error_fragment,
        ):
            verifier_module._measurement_facts(result)


@pytest.mark.parametrize("fact_mutation", ["missing_required", "unexpected"])
def test_measurement_fact_schema_rejects_missing_or_unexpected_fields_before_checks(
    tmp_path,
    monkeypatch,
    fact_mutation,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape
    dispatched = False

    class HostileUnexpectedField:
        def __str__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("unexpected measurement fact was coerced")

    def malformed_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        if fact_mutation == "missing_required":
            facts.pop("bounding_box_mm")
        else:
            facts["unexpected"] = HostileUnexpectedField()
        return {"status": "ok", "facts": facts}

    def checks_must_not_run(*_args, **_kwargs):
        raise AssertionError("checks ran for malformed measurement facts")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        malformed_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        checks_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "missing or unexpected fields" in result.error
    assert dispatched is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize(
    ("semantic_mutation", "error_fragment"),
    [
        ("protocol_subclass", "invalid kind"),
        ("bbox_extra", "bounding box has missing or unexpected fields"),
        ("bbox_numeric_subclass", "bounding box contains an invalid component"),
        ("bbox_incoherent", "bounding box is geometrically inconsistent"),
        ("center_subclass", "center of mass must contain three coordinates"),
        ("center_outside", "center of mass coordinate"),
    ],
)
def test_base_measurement_semantics_reject_before_checks_without_custom_dispatch(
    tmp_path,
    monkeypatch,
    semantic_mutation,
    error_fragment,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape
    dispatched = False

    class HostileString(str):
        def __eq__(self, _other):
            nonlocal dispatched
            dispatched = True
            raise BaseException("measurement protocol string was compared")

        def __str__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("measurement protocol string was coerced")

    class HostileFloat(float):
        def __float__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("measurement component was coerced")

        def __abs__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("measurement component absolute value was read")

    class HostileList(list):
        def __iter__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("measurement center was iterated")

        def __len__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("measurement center length was read")

    class HostileIgnoredValue:
        def __str__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("extra bounding-box value was coerced")

    def malformed_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        bounding_box = dict(facts["bounding_box_mm"])
        if semantic_mutation == "protocol_subclass":
            facts["kind"] = HostileString(facts["kind"])
        elif semantic_mutation == "bbox_extra":
            bounding_box["unexpected"] = HostileIgnoredValue()
        elif semantic_mutation == "bbox_numeric_subclass":
            bounding_box["x_size"] = HostileFloat(bounding_box["x_size"])
        elif semantic_mutation == "bbox_incoherent":
            bounding_box["x_size"] += 1.0
        elif semantic_mutation == "center_subclass":
            facts["center_of_mass_mm"] = HostileList(
                facts["center_of_mass_mm"]
            )
        else:
            facts["center_of_mass_mm"] = [100.0, 0.0, 0.0]
        facts["bounding_box_mm"] = bounding_box
        return {"status": "ok", "facts": facts}

    def checks_must_not_run(*_args, **_kwargs):
        raise AssertionError("checks ran for semantically invalid measurements")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        malformed_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        checks_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert error_fragment in result.error
    assert dispatched is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize(
    ("optional_mutation", "error_fragment"),
    [
        ("hole_partial", "hole evidence must be wholly present or absent"),
        ("holes_subclass", "measurement holes must be a built-in list"),
        ("hole_item_subclass", "holes item 0 must be a built-in object"),
        ("wall_partial", "wall evidence must be wholly present or absent"),
        ("scope_subclass", "wall evidence has an invalid scope"),
        ("minimum_subclass", "minimum wall thickness is invalid"),
        ("coordinate_subclass", "must be null or contain three coordinates"),
        ("complete_without_minimum", "requires a measured minimum"),
    ],
)
def test_optional_measurement_semantics_reject_before_checks_without_dispatch(
    tmp_path,
    monkeypatch,
    optional_mutation,
    error_fragment,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape
    dispatched = False

    class HostileList(list):
        def __iter__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement list was iterated")

        def __len__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement list length was read")

    class HostileMapping(dict):
        def __iter__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement mapping was iterated")

        def __len__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement mapping length was read")

    class HostileString(str):
        def __eq__(self, _other):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement string was compared")

        def __hash__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement string was hashed")

    class HostileFloat(float):
        def __float__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement number was coerced")

        def __abs__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("optional measurement number was inspected")

    def malformed_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        if optional_mutation == "hole_partial":
            facts.pop("hole_probe_results")
        elif optional_mutation == "holes_subclass":
            facts["holes"] = HostileList(facts["holes"])
        elif optional_mutation == "hole_item_subclass":
            facts["holes"] = [HostileMapping()]
        elif optional_mutation == "wall_partial":
            facts.pop("wall_thickness_scope")
        elif optional_mutation == "scope_subclass":
            facts["wall_thickness_scope"] = HostileString(
                facts["wall_thickness_scope"]
            )
        elif optional_mutation == "minimum_subclass":
            facts["minimum_wall_thickness_mm"] = HostileFloat(
                facts["minimum_wall_thickness_mm"]
            )
        elif optional_mutation == "coordinate_subclass":
            facts["minimum_wall_thickness_coordinate_mm"] = HostileList(
                facts["minimum_wall_thickness_coordinate_mm"]
            )
        else:
            facts["minimum_wall_thickness_mm"] = None
            facts["minimum_wall_thickness_coordinate_mm"] = None
        return {"status": "ok", "facts": facts}

    def checks_must_not_run(*_args, **_kwargs):
        raise AssertionError("checks ran for invalid optional measurement evidence")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        malformed_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        checks_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert error_fragment in result.error
    assert dispatched is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_measurement_record_semantics_reject_before_checks_without_dispatch(
    tmp_path, monkeypatch
):
    shape = (
        cq.Workplane("XY")
        .box(10.0, 8.0, 2.0)
        .faces(">Z")
        .workplane()
        .hole(2.0)
    )
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    config = _passing_config()
    config["hole_probes"] = [
        {
            "axis": [0.0, 0.0, 1.0],
            "center_mm": [0.0, 0.0, 0.0],
            "diameter_mm": 2.0,
            "id": "center-hole",
        }
    ]
    config["wall_probes"] = [
        {
            "id": "top-wall",
            "normal": [0.0, 0.0, -1.0],
            "point_mm": [3.0, 0.0, 1.0],
        },
        {
            "id": "outside-wall",
            "normal": [0.0, 0.0, -1.0],
            "point_mm": [0.0, 0.0, 2.0],
        },
    ]
    real_measure = verifier_module.measure_loaded_shape
    active_mutation = ""
    dispatched = False

    class HostileString(str):
        def __eq__(self, _other):
            nonlocal dispatched
            dispatched = True
            raise BaseException("record string subclass was compared")

        def encode(self, *_args, **_kwargs):
            nonlocal dispatched
            dispatched = True
            raise BaseException("record string subclass was encoded")

    class HostileFloat(float):
        def __float__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("record number subclass was coerced")

        def __abs__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("record number subclass was inspected")

    class HostileList(list):
        def __iter__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("record coordinate subclass was iterated")

        def __len__(self):
            nonlocal dispatched
            dispatched = True
            raise BaseException("record coordinate subclass length was read")

    def malformed_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        holes = [dict(record) for record in facts["holes"]]
        hole_results = []
        for result_record in facts["hole_probe_results"]:
            copied = dict(result_record)
            if type(copied["actual"]) is dict:
                copied["actual"] = json.loads(json.dumps(copied["actual"]))
            hole_results.append(copied)
        wall_records = [dict(record) for record in facts["wall_thickness_probes"]]
        measured_wall = next(
            record for record in wall_records if record["status"] == "measured"
        )
        unevaluable_wall = next(
            record
            for record in wall_records
            if record["status"] == "not_evaluable"
        )

        if active_mutation == "hole_extra":
            holes[0]["unexpected"] = None
        elif active_mutation == "hole_missing":
            holes[0].pop("length_mm")
        elif active_mutation == "hole_feature_kind":
            holes[0]["feature_kind"] = "cylindrical_boss"
        elif active_mutation == "hole_axis":
            holes[0]["axis"] = [0.0, 0.0, 0.0]
        elif active_mutation == "hole_diameter":
            holes[0]["diameter_mm"] = 2_000_001.0
        elif active_mutation == "hole_number_subclass":
            holes[0]["diameter_mm"] = HostileFloat(2.0)
        elif active_mutation == "probe_extra":
            hole_results[0]["unexpected"] = None
        elif active_mutation == "probe_id":
            hole_results[0]["id"] = ""
        elif active_mutation == "probe_center_error":
            hole_results[0]["center_error_mm"] += 1.0
        elif active_mutation == "probe_null_pair":
            hole_results[0]["actual"] = None
        elif active_mutation == "probe_unlinked_actual":
            hole_results[0]["actual"]["face_index"] += 1
            hole_results[0]["actual"]["face_indices"] = [
                hole_results[0]["actual"]["face_index"]
            ]
            hole_results[0]["actual"]["topology_refs"][0]["index"] = (
                hole_results[0]["actual"]["face_index"]
            )
        elif active_mutation == "probe_duplicate_id":
            hole_results.append(dict(hole_results[0]))
        elif active_mutation == "probe_axial_overrun":
            hole_results[0]["expected_center_mm"] = [0.0, 0.0, 2.0]
        elif active_mutation == "probe_matched_external":
            holes[0]["is_internal"] = False
            hole_results[0]["actual"]["is_internal"] = False
        elif active_mutation == "wall_status":
            measured_wall["status"] = "complete"
        elif active_mutation == "wall_discriminant":
            measured_wall["status"] = "not_evaluable"
        elif active_mutation == "wall_source":
            measured_wall["source"] = "measurement_worker"
        elif active_mutation == "wall_normal":
            measured_wall["normal"] = [0.0, 0.0, -2.0]
        elif active_mutation == "wall_endpoint":
            measured_wall["end_mm"][0] += 1.0
        elif active_mutation == "wall_thickness":
            measured_wall["thickness_mm"] = -1.0
        elif active_mutation == "wall_error":
            unevaluable_wall["error"] = ""
        elif active_mutation == "wall_run_config_null_pair":
            unevaluable_wall["point_mm"] = None
            unevaluable_wall["normal"] = None
        elif active_mutation == "wall_incoherent_null_pair":
            unevaluable_wall["point_mm"] = None
        elif active_mutation == "wall_duplicate_id":
            unevaluable_wall["id"] = measured_wall["id"]
        elif active_mutation == "wall_scope_source":
            measured_wall["source"] = "automatic_face_normal"
        elif active_mutation == "wall_incomplete_minimum":
            facts["minimum_wall_thickness_mm"] = measured_wall["thickness_mm"]
            facts["minimum_wall_thickness_coordinate_mm"] = measured_wall[
                "point_mm"
            ]
        elif active_mutation == "wall_inconsistent_minimum":
            wall_records[:] = [measured_wall]
            facts["wall_thickness_evidence_complete"] = True
            facts["minimum_wall_thickness_mm"] = (
                measured_wall["thickness_mm"] + 0.5
            )
            facts["minimum_wall_thickness_coordinate_mm"] = measured_wall[
                "point_mm"
            ]
        elif active_mutation == "wall_string_subclass":
            measured_wall["status"] = HostileString("measured")
        else:
            measured_wall["point_mm"] = HostileList(measured_wall["point_mm"])
        facts["holes"] = holes
        facts["hole_probe_results"] = hole_results
        facts["wall_thickness_probes"] = wall_records
        return {"status": "ok", "facts": facts}

    def checks_must_not_run(*_args, **_kwargs):
        raise AssertionError("checks ran for an invalid measurement record")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        malformed_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        checks_must_not_run,
    )
    cases = [
        ("hole_extra", "hole 0 has missing or unexpected fields"),
        ("hole_missing", "hole 0 has missing or unexpected fields"),
        ("hole_feature_kind", "invalid feature kind"),
        ("hole_axis", "axis must be a unit vector"),
        ("hole_diameter", "diameter must be a bounded positive number"),
        ("hole_number_subclass", "custom container or unsupported value"),
        ("probe_extra", "probe result 0 has missing or unexpected fields"),
        ("probe_id", "id must be non-empty built-in text"),
        ("probe_center_error", "center error is geometrically inconsistent"),
        ("probe_null_pair", "null actual requires null error"),
        ("probe_unlinked_actual", "actual must reference a measured hole"),
        ("probe_duplicate_id", "probe result IDs must be unique"),
        ("probe_axial_overrun", "exceeds its axial tolerance"),
        ("probe_matched_external", "must describe an internal hole"),
        ("wall_status", "has an invalid status"),
        ("wall_discriminant", "has missing or unexpected fields"),
        ("wall_source", "has an invalid source"),
        ("wall_normal", "normal must be a unit vector"),
        ("wall_endpoint", "endpoint is geometrically inconsistent"),
        ("wall_thickness", "thickness must be a bounded positive number"),
        ("wall_error", "error must be non-empty built-in text"),
        ("wall_run_config_null_pair", "must be a coherent pair"),
        ("wall_incoherent_null_pair", "must be a coherent pair"),
        ("wall_duplicate_id", "probe IDs must be unique"),
        (
            "wall_scope_source",
            "configured metadata requires run-config provenance",
        ),
        ("wall_incomplete_minimum", "cannot claim a minimum"),
        ("wall_inconsistent_minimum", "minimum is inconsistent"),
        ("wall_string_subclass", "custom container or unsupported value"),
        ("wall_coordinate_subclass", "custom container or unsupported value"),
    ]

    for index, (active_mutation, error_fragment) in enumerate(cases):
        dispatched = False
        output_dir = tmp_path / f"verification-{index}"
        output_dir.mkdir()

        result = verify_run(
            artifact_dir,
            config,
            output_directory=output_dir,
        )

        assert result.status == "verification_error", active_mutation
        assert result.error_type == "VerifierValidatorError"
        assert error_fragment in result.error
        assert dispatched is False
        assert not (output_dir / "validation_report.json").exists()
        assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize(
    "worker_name",
    ["measure_loaded_shape", "evaluate_physical_postconditions"],
)
def test_worker_exception_is_bounded_and_writes_no_outputs(
    tmp_path, monkeypatch, worker_name
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    class WorkerFailure(RuntimeError):
        pass

    def fail_worker(*_args, **_kwargs):
        raise WorkerFailure("⚠" * 1_000_000)

    monkeypatch.setattr(verifier_module, worker_name, fail_worker)

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.approved is False
    assert result.error_type == "WorkerFailure"
    assert isinstance(result.error, str)
    assert len(result.error.encode("utf-8")) <= 2_048
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_unprintable_worker_exception_returns_safe_error(tmp_path, monkeypatch):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    stringified = False

    class UnprintableWorkerFailure(RuntimeError):
        def __str__(self):
            nonlocal stringified
            stringified = True
            raise RuntimeError("formatting failed")

    def fail_measurement(*_args, **_kwargs):
        raise UnprintableWorkerFailure

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        fail_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "UnprintableWorkerFailure"
    assert result.error == "exception details were not printable"
    assert stringified is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_worker_exception_uses_only_bounded_builtin_arguments(
    tmp_path, monkeypatch
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    stringified = False

    class HostileArgument:
        def __str__(self):
            nonlocal stringified
            stringified = True
            raise AssertionError("hostile exception argument was stringified")

    class WorkerFailure(RuntimeError):
        pass

    def fail_measurement(*_args, **_kwargs):
        raise WorkerFailure(HostileArgument())

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        fail_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "WorkerFailure"
    assert result.error == "exception details were not printable"
    assert stringified is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_worker_exception_type_bypasses_custom_metaclass_and_is_bounded(
    tmp_path, monkeypatch
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    class_name_read = False

    class HostileExceptionMeta(type):
        def __getattribute__(cls, name):
            nonlocal class_name_read
            if name == "__name__":
                class_name_read = True
                raise AssertionError("exception class name callback ran")
            return super().__getattribute__(name)

    WorkerFailure = HostileExceptionMeta(
        "WorkerFailure" * 32,
        (RuntimeError,),
        {},
    )

    def fail_measurement(*_args, **_kwargs):
        raise WorkerFailure(b"worker rejected geometry")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        fail_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == ("WorkerFailure" * 32)[:128]
    assert len(result.error_type.encode("utf-8")) == 128
    assert result.error == "worker rejected geometry"
    assert class_name_read is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize("error_kind", ["huge_text", "bytes", "hostile"])
def test_measurement_status_error_is_bounded_without_coercion(
    tmp_path, monkeypatch, error_kind
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    stringified = False

    class HostileStatusError:
        def __str__(self):
            nonlocal stringified
            stringified = True
            raise AssertionError("measurement status error was stringified")

    errors = {
        "huge_text": "⚠" * 1_000_000,
        "bytes": b"measurement worker rejected the solid",
        "hostile": HostileStatusError(),
    }

    def failed_measurement(*_args, **_kwargs):
        return {"status": "error", "error": errors[error_kind]}

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        failed_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert isinstance(result.error, str)
    assert len(result.error.encode("utf-8")) <= 2_048
    if error_kind == "bytes":
        assert result.error == "measurement worker rejected the solid"
    elif error_kind == "hostile":
        assert result.error == "measurement engine rejected the verified geometry"
    assert stringified is False
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_run_config_is_deeply_snapshotted_for_independent_workers(
    tmp_path, monkeypatch
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    base = _passing_config()
    config = {
        "constraints": dict(base["constraints"]),
        "hole_probes": (),
        "wall_probes": (),
    }
    config["constraints"]["volume_mm3"] = dict(
        config["constraints"]["volume_mm3"]
    )
    config["constraints"]["boundary"] = dict(
        config["constraints"]["boundary"]
    )
    config["constraints"]["boundary"]["min_mm"] = tuple(
        config["constraints"]["boundary"]["min_mm"]
    )
    real_measure = verifier_module.measure_loaded_shape
    real_evaluate = verifier_module.evaluate_physical_postconditions
    observed: dict[str, object] = {}

    def mutating_measurement(loaded, *, hole_probes, wall_probes):
        observed["measurement_types"] = (
            type(hole_probes),
            type(wall_probes),
        )
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        wall_probes.append({"worker": "mutation"})
        config["constraints"]["volume_mm3"]["min"] = 999.0
        return result

    def observing_check(loaded, measurements, constraints, *, wall_probes):
        observed["check_types"] = (
            type(constraints),
            type(constraints["volume_mm3"]),
            type(constraints["boundary"]),
            type(constraints["boundary"]["min_mm"]),
            type(wall_probes),
        )
        observed["minimum_volume"] = constraints["volume_mm3"]["min"]
        observed["wall_probes"] = list(wall_probes)
        return real_evaluate(
            loaded,
            measurements,
            constraints,
            wall_probes=wall_probes,
        )

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        mutating_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        observing_check,
    )

    result = verify_run(
        artifact_dir,
        config,
        output_directory=output_dir,
    )

    assert result.status == "approved", result
    assert observed["measurement_types"] == (list, list)
    assert observed["check_types"] == (dict, dict, dict, list, list)
    assert observed["minimum_volume"] == 159.99
    assert observed["wall_probes"] == []


def test_run_config_has_an_aggregate_byte_budget(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    constraints = {f"field-{index}": "x" * 4_096 for index in range(65)}

    result = verify_run(
        artifact_dir,
        {"constraints": constraints},
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "aggregate byte limit" in result.error
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_oversized_measurement_evidence_is_rejected_before_publication(
    tmp_path, monkeypatch
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape

    def oversized_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        facts["holes"] = [
            {
                "payload": "x"
                * (verifier_module._MAX_EVIDENCE_STRING_BYTES + 1)
            }
        ]
        return {"status": "ok", "facts": facts}

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        oversized_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "string exceeds its byte limit" in result.error
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize("surrogate_location", ["key", "value"])
def test_lone_surrogate_measurement_evidence_is_a_bounded_protocol_error(
    tmp_path,
    monkeypatch,
    surrogate_location,
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape

    def malformed_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        if surrogate_location == "key":
            facts["holes"] = [{"\ud800": "untrusted"}]
        else:
            facts["holes"] = [{"payload": "\udfff"}]
        return {"status": "ok", "facts": facts}

    def checks_must_not_run(*_args, **_kwargs):
        raise AssertionError("checks ran before malformed evidence was rejected")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        malformed_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        checks_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert "not valid UTF-8" in result.error
    assert result.error.encode("utf-8")
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize(
    ("evidence_kind", "error_fragment"),
    [("deep", "nesting limit"), ("cyclic", "container cycle")],
)
def test_deep_or_cyclic_measurement_evidence_is_rejected_before_checks(
    tmp_path, monkeypatch, evidence_kind, error_fragment
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape

    def invalid_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        payload = []
        if evidence_kind == "deep":
            current = payload
            for _ in range(verifier_module._MAX_EVIDENCE_DEPTH + 2):
                child = []
                current.append(child)
                current = child
        else:
            payload.append(payload)
        facts["holes"] = [{"payload": payload}]
        return {"status": "ok", "facts": facts}

    def checks_must_not_run(*_args, **_kwargs):
        raise AssertionError("checks ran before measurement evidence admission")

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        invalid_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "evaluate_physical_postconditions",
        checks_must_not_run,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert error_fragment in result.error
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize("container_kind", ["mapping", "list"])
def test_custom_measurement_containers_are_rejected_without_iteration(
    tmp_path, monkeypatch, container_kind
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape

    class HostileMapping(dict):
        def __iter__(self):
            raise AssertionError("custom mapping was iterated")

        def items(self):
            raise AssertionError("custom mapping items were requested")

    class HostileList(list):
        def __iter__(self):
            raise AssertionError("custom list was iterated")

    def custom_container_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        if container_kind == "mapping":
            facts = HostileMapping(facts)
        else:
            facts["holes"] = HostileList([1.0])
        return {"status": "ok", "facts": facts}

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        custom_container_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.error_type == "VerifierValidatorError"
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_result_evidence_comes_from_canonical_report_snapshot(
    tmp_path, monkeypatch
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    real_measure = verifier_module.measure_loaded_shape

    def tuple_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        facts = dict(result["facts"])
        facts["center_of_mass_mm"] = tuple(facts["center_of_mass_mm"])
        return {"status": "ok", "facts": facts}

    def canonical_writer(
        _verified,
        *,
        checks,
        approved,
        report_path,
        ledger_path,
        measurements,
        run_config_snapshot,
        expected_output_directory_identity,
        artifact_directory_descriptor,
    ):
        assert approved is True
        assert report_path.name == "validation_report.json"
        assert ledger_path.name == "validation_ledger.jsonl"
        assert isinstance(run_config_snapshot, bytes)
        assert (
            type(expected_output_directory_identity) is tuple
            and len(expected_output_directory_identity) == 2
        )
        assert type(artifact_directory_descriptor) is int
        assert artifact_directory_descriptor >= 0
        return _canonical_fake_report(
            _verified,
            approved=approved,
            measurements=measurements,
            checks=checks,
            run_config_snapshot=run_config_snapshot,
        )

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        tuple_measurement,
    )
    monkeypatch.setattr(
        verifier_module,
        "write_validation_outcome",
        canonical_writer,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "approved", result
    assert result.measurements == result.report["measurements"]
    assert list(result.checks) == result.report["checks"]
    expected_center = list(result.measurements["center_of_mass_mm"])
    assert type(result.measurements["center_of_mass_mm"]) is list
    result.report["measurements"]["center_of_mass_mm"][0] = "mutated"
    result.report["checks"][0]["measured"]["writer_marker"] = ["mutated"]
    assert result.measurements["center_of_mass_mm"] == expected_center
    assert "writer_marker" not in result.checks[0]["measured"]


@pytest.mark.parametrize(
    "writer_mutation",
    [
        "approved",
        "decision",
        "report_schema_version",
        "signature_geometry",
        "signature_metadata",
        "signature_run_config",
        "visualization_bounding_box",
        "visualization_check_summary",
        "visualization_failure_markers",
        "check_outcome",
        "hard_evidence",
        "measurement_evidence",
        "check_evidence",
        "missing_approved",
        "missing_checks",
        "missing_decision",
        "missing_measurements",
        "missing_report_schema_version",
        "missing_signature_links",
        "missing_visualization",
        "extra_top_level_field",
    ],
)
def test_writer_cannot_return_evidence_inconsistent_with_approval(
    tmp_path, monkeypatch, writer_mutation
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()

    def inconsistent_writer(
        _verified,
        *,
        checks,
        approved,
        report_path,
        ledger_path,
        measurements,
        run_config_snapshot,
        expected_output_directory_identity,
        artifact_directory_descriptor,
    ):
        assert approved is True
        assert report_path.name == "validation_report.json"
        assert ledger_path.name == "validation_ledger.jsonl"
        assert isinstance(run_config_snapshot, bytes)
        assert (
            type(expected_output_directory_identity) is tuple
            and len(expected_output_directory_identity) == 2
        )
        assert type(artifact_directory_descriptor) is int
        assert artifact_directory_descriptor >= 0
        report = _canonical_fake_report(
            _verified,
            approved=approved,
            measurements=measurements,
            checks=checks,
            run_config_snapshot=run_config_snapshot,
        )
        canonical_measurements = report["measurements"]
        canonical_checks = report["checks"]
        if writer_mutation == "approved":
            report["approved"] = False
        elif writer_mutation == "decision":
            report["decision"] = "rejected"
        elif writer_mutation == "report_schema_version":
            report["report_schema_version"] = 2
        elif writer_mutation == "signature_geometry":
            report["signature_links"]["raw_geometry"]["sha256"] = "0" * 64
        elif writer_mutation == "signature_metadata":
            report["signature_links"]["compilation_metadata"]["sha256"] = (
                "0" * 64
            )
        elif writer_mutation == "signature_run_config":
            report["signature_links"]["run_config"]["sha256"] = "0" * 64
        elif writer_mutation == "visualization_bounding_box":
            report["visualization"]["bounding_box_mm"]["x_size"] += 1.0
        elif writer_mutation == "visualization_check_summary":
            report["visualization"]["check_summary"]["total"] += 1
        elif writer_mutation == "visualization_failure_markers":
            report["visualization"]["failure_markers"] = [
                {"check_id": "forged", "coordinate_mm": [0.0, 0.0, 0.0]}
            ]
        elif writer_mutation == "check_outcome":
            canonical_checks[0]["status"] = "fail"
        elif writer_mutation == "hard_evidence":
            for check in canonical_checks:
                check["severity"] = "soft"
        elif writer_mutation == "measurement_evidence":
            canonical_measurements["volume_mm3"] += 1.0
        elif writer_mutation == "check_evidence":
            canonical_checks[0]["measured"]["writer_marker"] = ["forged"]
        elif writer_mutation.startswith("missing_"):
            report.pop(writer_mutation.removeprefix("missing_"))
        else:
            assert writer_mutation == "extra_top_level_field"
            report["unexpected"] = "forged"
        return report

    monkeypatch.setattr(
        verifier_module,
        "write_validation_outcome",
        inconsistent_writer,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.approved is False
    assert result.error_type == "VerifierValidatorError"
    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_output_directory_replacement_during_measurement_cannot_redirect_approval(
    tmp_path, monkeypatch
):
    shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    artifact_dir, _, _ = _freeze_shape(tmp_path, shape)
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    admitted_dir = tmp_path / "admitted-verification"
    real_measure = verifier_module.measure_loaded_shape

    def swapping_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        output_dir.rename(admitted_dir)
        output_dir.mkdir()
        return result

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        swapping_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "verification_error"
    assert result.approved is False
    assert result.error_type == "ValidationReportError"
    assert "changed since admission" in result.error
    assert list(output_dir.iterdir()) == []
    assert list(admitted_dir.iterdir()) == []


def test_artifact_directory_swap_during_measurement_uses_admitted_inode(
    tmp_path, monkeypatch
):
    original_shape = cq.Workplane("XY").box(10.0, 8.0, 2.0)
    attacker_shape = cq.Workplane("XY").box(12.0, 8.0, 2.0)
    artifact_dir, original_step, _ = _freeze_shape(tmp_path, original_shape)
    attacker_dir, attacker_step, _ = _freeze_shape(
        tmp_path,
        attacker_shape,
        name="attacker-artifacts",
    )
    original_sha256 = hashlib.sha256(original_step.read_bytes()).hexdigest()
    attacker_sha256 = hashlib.sha256(attacker_step.read_bytes()).hexdigest()
    assert attacker_sha256 != original_sha256
    output_dir = tmp_path / "verification"
    output_dir.mkdir()
    admitted_dir = tmp_path / "admitted-original-artifacts"
    real_measure = verifier_module.measure_loaded_shape

    def swapping_measurement(loaded, *, hole_probes, wall_probes):
        result = real_measure(
            loaded,
            hole_probes=hole_probes,
            wall_probes=wall_probes,
        )
        artifact_dir.rename(admitted_dir)
        attacker_dir.rename(artifact_dir)
        return result

    monkeypatch.setattr(
        verifier_module,
        "measure_loaded_shape",
        swapping_measurement,
    )

    result = verify_run(
        artifact_dir,
        _passing_config(),
        output_directory=output_dir,
    )

    assert result.status == "approved", result
    assert result.approved is True
    assert result.report["signature_links"]["raw_geometry"]["sha256"] == (
        original_sha256
    )
    assert hashlib.sha256(
        (admitted_dir / "raw_geometry.step").read_bytes()
    ).hexdigest() == original_sha256
    assert hashlib.sha256(
        (artifact_dir / "raw_geometry.step").read_bytes()
    ).hexdigest() == attacker_sha256
    assert (output_dir / "validation_report.json").is_file()
    assert (output_dir / "validation_ledger.jsonl").is_file()


def test_semantically_equal_config_normalizes_to_one_binding():
    first = {
        "constraints": {
            "boundary": {"max_mm": [1, 2, 3], "min_mm": (-1, -2, -3)},
            "volume_mm3": {"max": 10.0, "min": 1.0},
        }
    }
    reordered = {
        "wall_probes": (),
        "hole_probes": (),
        "constraints": {
            "volume_mm3": {"min": 1.0, "max": 10.0},
            "boundary": {"min_mm": [-1, -2, -3], "max_mm": (1, 2, 3)},
        },
    }
    changed = {
        **first,
        "constraints": {
            **first["constraints"],
            "volume_mm3": {"max": 10.0, "min": 1.001},
        },
    }

    first_snapshot = verifier_module._validated_run_config(first)
    reordered_snapshot = verifier_module._validated_run_config(reordered)
    changed_snapshot = verifier_module._validated_run_config(changed)

    assert first_snapshot == reordered_snapshot
    assert hashlib.sha256(first_snapshot).digest() != hashlib.sha256(
        changed_snapshot
    ).digest()
