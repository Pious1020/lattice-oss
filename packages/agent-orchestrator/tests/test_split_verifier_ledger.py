from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from cad_runner import validation_audit as audit
from cad_runner.validation_audit import (
    GeometryLoadError,
    MetadataValidationError,
    SignatureVerificationError,
    ValidationAuditError,
    ValidationLedgerError,
    ValidationReportError,
    load_verified_geometry,
    verify_frozen_geometry,
    write_validation_outcome,
)


@pytest.fixture(autouse=True)
def _thaw_frozen_test_directories(tmp_path):
    yield
    for path in sorted(
        (
            item
            for item in tmp_path.rglob("*")
            if item.is_dir() and not item.is_symlink()
        ),
        key=lambda item: len(item.parts),
        reverse=True,
    ):
        path.chmod(0o755)


class _VirtualMapping(Mapping[str, bool]):
    def __init__(self, *, declared_size: int, produced_items: int):
        self.declared_size = declared_size
        self.produced_items = produced_items
        self.iterated = False
        self.items_called = False

    def __getitem__(self, _key: str) -> bool:
        return True

    def __iter__(self) -> Iterator[str]:
        self.iterated = True
        return (f"key-{index}" for index in range(self.produced_items))

    def __len__(self) -> int:
        return self.declared_size

    def items(self):
        self.items_called = True
        raise AssertionError("bounded validation must not call Mapping.items()")


def _make_special_path(path: Path, kind: str, tmp_path: Path):
    if kind == "symlink":
        victim = tmp_path / f"{path.name}.victim"
        victim.write_bytes(b"preserve victim")
        path.symlink_to(victim)
        return None, victim
    if kind == "fifo":
        os.mkfifo(path)
        return None, None
    if kind == "directory":
        path.mkdir()
        return None, None
    if kind == "unix-socket":
        if not hasattr(socket, "AF_UNIX"):
            pytest.skip("Unix-domain sockets are unavailable")
        special_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            # Darwin's AF_UNIX path limit is shorter than pytest's tmp_path.
            # A short-lived directory symlink creates the socket at the real
            # output inode while keeping the address itself short.
            with tempfile.TemporaryDirectory(
                prefix="lvv-socket-", dir="/tmp"
            ) as short_root:
                output_alias = Path(short_root) / "o"
                output_alias.symlink_to(path.parent, target_is_directory=True)
                special_socket.bind(str(output_alias / path.name))
        except OSError as exc:
            special_socket.close()
            pytest.skip(f"cannot create Unix-domain socket fixture: {exc}")
        return special_socket, None
    raise AssertionError(f"unknown special-file kind {kind}")


def _canonical(value) -> bytes:
    return (
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    ).encode()


def _artifact_pair(tmp_path: Path):
    artifact_dir = tmp_path / "compiler-artifacts"
    artifact_dir.mkdir()
    step = artifact_dir / "raw_geometry.step"
    stl = artifact_dir / "raw_geometry.stl"
    metadata_path = artifact_dir / "compilation_metadata.json"
    step.write_bytes(b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n")
    stl.write_bytes(b"solid raw\nendsolid raw\n")
    metadata = {
        "artifacts": {
            "raw_geometry.step": {
                "sha256": hashlib.sha256(step.read_bytes()).hexdigest(),
                "size_bytes": step.stat().st_size,
            },
            "raw_geometry.stl": {
                "sha256": hashlib.sha256(stl.read_bytes()).hexdigest(),
                "size_bytes": stl.stat().st_size,
            },
        },
        "bounding_box_mm": None,
        "measurements_performed": False,
        "schema_version": 1,
        "timing": {
            "duration_ns": 5,
            "finished_at_unix_ns": 15,
            "started_at_unix_ns": 10,
        },
    }
    metadata_path.write_bytes(_canonical(metadata))
    step.chmod(0o444)
    metadata_path.chmod(0o444)
    artifact_dir.chmod(0o555)
    output_dir = tmp_path / "verification-output"
    output_dir.mkdir()
    return step, metadata_path, output_dir, metadata


def _mutate_artifact_pair(step: Path, metadata_path: Path, metadata: dict) -> None:
    replacement = b"ISO-10303-21;\nMUTATED;\nEND-ISO-10303-21;\n"
    step.chmod(0o644)
    step.write_bytes(replacement)
    step.chmod(0o444)
    metadata["artifacts"]["raw_geometry.step"] = {
        "sha256": hashlib.sha256(replacement).hexdigest(),
        "size_bytes": len(replacement),
    }
    metadata_path.chmod(0o644)
    metadata_path.write_bytes(_canonical(metadata))
    metadata_path.chmod(0o444)


def _checks(*, status="pass", severity="hard"):
    return [
        {
            "fail_coordinate_mm": None if status == "pass" else [1.0, 2.0, 3.0],
            "id": "physical-1",
            "kind": "boundary",
            "measured": {"inside": status == "pass"},
            "requirement": {"inside": True},
            "severity": severity,
            "status": status,
            "target": {"geometry": "raw_geometry.step"},
        }
    ]


def _measurements():
    return {
        "bounding_box_mm": {
            "x_min": 0.0,
            "x_max": 1.0,
            "x_size": 1.0,
            "y_min": 0.0,
            "y_max": 1.0,
            "y_size": 1.0,
            "z_min": 0.0,
            "z_max": 1.0,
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


def _ledger_payload(verified, *, report_sha256="a" * 64):
    return {
        "decision": "approved",
        "geometry_sha256": verified.geometry_sha256,
        "metadata_sha256": verified.metadata_sha256,
        "report_sha256": report_sha256,
        "schema_version": 1,
    }


def test_exact_track4_metadata_verifies_and_loader_gets_private_copy(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    loaded_paths = []
    sentinel = object()

    def loader(path):
        loaded_paths.append(path)
        assert path != step
        assert path.name == "raw_geometry.step"
        assert path.read_bytes() == step.read_bytes()
        assert stat.S_IMODE(path.stat().st_mode) == 0o400
        return sentinel

    verified, loaded = load_verified_geometry(step, metadata_path, loader)

    assert loaded is sentinel
    assert verified.geometry_sha256 == hashlib.sha256(step.read_bytes()).hexdigest()
    assert loaded_paths and not loaded_paths[0].exists()


@pytest.mark.parametrize("source_name", ["geometry", "metadata"])
def test_writable_source_artifacts_are_not_admitted_as_frozen(
    tmp_path,
    source_name,
):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    source = step if source_name == "geometry" else metadata_path
    source.chmod(0o644)

    with pytest.raises(
        ValidationAuditError,
        match="frozen single-link regular file",
    ):
        verify_frozen_geometry(step, metadata_path)


@pytest.mark.parametrize("source_name", ["geometry", "metadata"])
def test_hardlinked_source_artifacts_are_not_admitted_as_frozen(
    tmp_path,
    source_name,
):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    source = step if source_name == "geometry" else metadata_path
    os.link(source, tmp_path / f"{source.name}.alias")

    with pytest.raises(
        ValidationAuditError,
        match="frozen single-link regular file",
    ):
        verify_frozen_geometry(step, metadata_path)


def test_writable_artifact_directory_is_not_admitted_as_frozen(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    step.parent.chmod(0o755)

    with pytest.raises(
        MetadataValidationError,
        match="directory must be frozen read-only",
    ):
        verify_frozen_geometry(step, metadata_path)


@pytest.mark.parametrize(
    ("source_name", "size"),
    [
        ("geometry", 0),
        ("geometry", audit.MAX_GEOMETRY_BYTES + 1),
        ("metadata", 0),
        ("metadata", audit.MAX_METADATA_BYTES + 1),
    ],
    ids=[
        "empty-geometry",
        "oversized-geometry",
        "empty-metadata",
        "oversized-metadata",
    ],
)
def test_source_size_bounds_precede_geometry_import(tmp_path, source_name, size):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    source = step if source_name == "geometry" else metadata_path
    source.chmod(0o644)
    with source.open("r+b") as stream:
        stream.truncate(size)
    source.chmod(0o444)
    loader_calls = []

    with pytest.raises(ValidationAuditError, match="must be 1"):
        load_verified_geometry(
            step,
            metadata_path,
            lambda _path: loader_calls.append(True),
        )

    assert loader_calls == []


@pytest.mark.parametrize("renamed_source", ["geometry", "metadata"])
def test_source_artifact_names_are_exact_before_import(tmp_path, renamed_source):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    raw_path = step.with_name("renamed.step") if renamed_source == "geometry" else step
    meta_path = (
        metadata_path.with_name("renamed-metadata.json")
        if renamed_source == "metadata"
        else metadata_path
    )
    loader_calls = []

    with pytest.raises(MetadataValidationError, match="must be named"):
        load_verified_geometry(
            raw_path,
            meta_path,
            lambda _path: loader_calls.append(True),
        )

    assert loader_calls == []


def test_source_artifacts_must_share_one_frozen_directory_inode(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    other_dir = tmp_path / "other-artifacts"
    other_dir.mkdir()
    other_metadata = other_dir / "compilation_metadata.json"
    other_metadata.write_bytes(metadata_path.read_bytes())
    other_metadata.chmod(0o444)
    other_dir.chmod(0o555)
    loader_calls = []

    with pytest.raises(MetadataValidationError, match="sibling artifacts"):
        load_verified_geometry(
            step,
            other_metadata,
            lambda _path: loader_calls.append(True),
        )

    assert loader_calls == []


def test_symlinked_artifact_directory_is_rejected_before_import(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    artifact_dir = step.parent
    real_dir = tmp_path / "real-artifacts"
    artifact_dir.rename(real_dir)
    artifact_dir.symlink_to(real_dir, target_is_directory=True)
    loader_calls = []

    with pytest.raises(MetadataValidationError, match="directory is unavailable"):
        load_verified_geometry(
            step,
            metadata_path,
            lambda _path: loader_calls.append(True),
        )

    assert loader_calls == []


@pytest.mark.parametrize("symlinked_source", ["geometry", "metadata"])
def test_symlinked_source_file_is_rejected_before_import(
    tmp_path,
    symlinked_source,
):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    source = step if symlinked_source == "geometry" else metadata_path
    target = tmp_path / f"real-{source.name}"
    source.parent.chmod(0o755)
    source.rename(target)
    source.symlink_to(target)
    source.parent.chmod(0o555)
    loader_calls = []

    with pytest.raises(ValidationAuditError, match="securely open"):
        load_verified_geometry(
            step,
            metadata_path,
            lambda _path: loader_calls.append(True),
        )

    assert loader_calls == []


def test_validation_writer_rejects_verified_geometry_subclasses(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    signature_calls = []

    class ForgedVerifiedGeometry(audit.VerifiedGeometry):
        def signature_links(self):
            signature_calls.append(True)
            return super().signature_links()

    forged = ForgedVerifiedGeometry(
        raw_geometry_path=verified.raw_geometry_path,
        metadata_path=verified.metadata_path,
        artifact_directory_identity=verified.artifact_directory_identity,
        geometry_sha256=verified.geometry_sha256,
        geometry_size_bytes=verified.geometry_size_bytes,
        metadata_sha256=verified.metadata_sha256,
        metadata_size_bytes=verified.metadata_size_bytes,
        metadata_schema_version=verified.metadata_schema_version,
    )

    with pytest.raises(TypeError, match="verified geometry evidence"):
        write_validation_outcome(
            forged,
            checks=_checks(),
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert signature_calls == []
    assert list(output_dir.iterdir()) == []


def test_validation_writer_rejects_custom_verified_fields_without_comparison(
    tmp_path,
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    comparison_calls = []

    class ForgedDigest(str):
        def __eq__(self, _other):
            comparison_calls.append("eq")
            return True

        def __ne__(self, _other):
            comparison_calls.append("ne")
            return False

    forged = audit.VerifiedGeometry(
        raw_geometry_path=verified.raw_geometry_path,
        metadata_path=verified.metadata_path,
        artifact_directory_identity=verified.artifact_directory_identity,
        geometry_sha256=ForgedDigest("0" * 64),
        geometry_size_bytes=verified.geometry_size_bytes,
        metadata_sha256=verified.metadata_sha256,
        metadata_size_bytes=verified.metadata_size_bytes,
        metadata_schema_version=verified.metadata_schema_version,
    )

    with pytest.raises(TypeError, match="verified geometry evidence is malformed"):
        write_validation_outcome(
            forged,
            checks=_checks(),
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert comparison_calls == []
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize("api", ["verify", "load"])
def test_source_apis_reject_custom_pathlike_without_dispatch(tmp_path, api):
    _, metadata_path, _, _ = _artifact_pair(tmp_path)
    coercion_calls = []
    loader_calls = []

    class HostilePathLike:
        def __fspath__(self):
            coercion_calls.append(True)
            raise BaseException("custom path coercion escaped")

    with pytest.raises(
        MetadataValidationError,
        match="built-in string or concrete Path",
    ):
        if api == "verify":
            verify_frozen_geometry(HostilePathLike(), metadata_path)
        else:
            load_verified_geometry(
                HostilePathLike(),
                metadata_path,
                lambda _path: loader_calls.append(True),
            )

    assert coercion_calls == []
    assert loader_calls == []


@pytest.mark.parametrize(
    "invalid_path",
    ["malformed-\ud800-path", "malformed\x00path"],
    ids=["surrogate", "nul"],
)
def test_source_apis_normalize_malformed_builtin_paths(tmp_path, invalid_path):
    _, metadata_path, _, _ = _artifact_pair(tmp_path)

    with pytest.raises(MetadataValidationError) as failure:
        verify_frozen_geometry(invalid_path, metadata_path)

    assert str(failure.value).encode("utf-8")


@pytest.mark.parametrize(
    ("hostile_argument", "expected_error"),
    [
        ("report", ValidationReportError),
        ("ledger", ValidationLedgerError),
    ],
)
def test_writer_rejects_custom_output_paths_without_dispatch(
    tmp_path,
    hostile_argument,
    expected_error,
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    coercion_calls = []

    class HostilePathLike:
        def __fspath__(self):
            coercion_calls.append(True)
            raise BaseException("custom output path coercion escaped")

    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    if hostile_argument == "report":
        report_path = HostilePathLike()
    else:
        ledger_path = HostilePathLike()

    with pytest.raises(
        expected_error,
        match="built-in string or concrete Path",
    ):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=ledger_path,
            measurements=_measurements(),
        )

    assert coercion_calls == []
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize("hostile_location", ["key", "id", "status", "severity", "kind"])
def test_writer_rejects_hostile_check_strings_without_dispatch(
    tmp_path,
    hostile_location,
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    dispatch_calls = []
    armed = False

    class HostileString(str):
        def __hash__(self):
            if armed:
                dispatch_calls.append("hash")
                raise BaseException("hostile check string hashing escaped")
            return str.__hash__(self)

        def __eq__(self, other):
            if armed:
                dispatch_calls.append("equality")
                raise BaseException("hostile check string equality escaped")
            return str.__eq__(self, other)

        def encode(self, *_args, **_kwargs):
            if armed:
                dispatch_calls.append("encode")
                raise BaseException("hostile check string encoding escaped")
            return str.encode(self, *_args, **_kwargs)

    check = _checks()[0]
    if hostile_location == "key":
        identifier = check.pop("id")
        check[HostileString("id")] = identifier
    else:
        check[hostile_location] = HostileString(check[hostile_location])
    armed = True

    with pytest.raises(ValidationReportError):
        write_validation_outcome(
            verified,
            checks=[check],
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert dispatch_calls == []
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize("hostile_location", ["volume", "coordinate", "nested-string"])
def test_writer_rejects_hostile_evidence_scalars_without_dispatch(
    tmp_path,
    hostile_location,
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    dispatch_calls = []

    class HostileFloat(float):
        def __float__(self):
            dispatch_calls.append("float")
            return float.__float__(self)

        def __abs__(self):
            dispatch_calls.append("abs")
            return float.__abs__(self)

        def __le__(self, _other):
            dispatch_calls.append("le")
            return False

    class HostileString(str):
        def encode(self, *_args, **_kwargs):
            dispatch_calls.append("encode")
            return str.encode(self, *_args, **_kwargs)

        def __hash__(self):
            dispatch_calls.append("hash")
            return str.__hash__(self)

    checks = _checks()
    measurements = _measurements()
    if hostile_location == "volume":
        measurements["volume_mm3"] = HostileFloat(1.0)
    elif hostile_location == "coordinate":
        checks = _checks(status="fail")
        checks[0]["fail_coordinate_mm"][0] = HostileFloat(1.0)
    else:
        checks[0]["measured"]["nested"] = HostileString("evidence")

    with pytest.raises(ValidationReportError):
        write_validation_outcome(
            verified,
            checks=checks,
            approved=hostile_location != "coordinate",
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=measurements,
        )

    assert dispatch_calls == []
    assert list(output_dir.iterdir()) == []


def test_validation_apis_do_not_close_a_borrowed_artifact_dirfd(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(step.parent, flags)
    try:
        verified = verify_frozen_geometry(
            step,
            metadata_path,
            artifact_directory_descriptor=descriptor,
        )
        admitted = os.fstat(descriptor)
        assert verified.artifact_directory_identity == (
            admitted.st_dev,
            admitted.st_ino,
        )

        def failing_loader(_path):
            raise RuntimeError("simulated importer failure")

        with pytest.raises(GeometryLoadError):
            load_verified_geometry(
                step,
                metadata_path,
                failing_loader,
                artifact_directory_descriptor=descriptor,
            )
        os.fstat(descriptor)

        write_validation_outcome(
            verified,
            checks=_checks(status="fail"),
            approved=False,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
            artifact_directory_descriptor=descriptor,
        )
        os.fstat(descriptor)
    finally:
        os.close(descriptor)


def test_renamed_artifact_inode_cannot_be_used_as_output_directory(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    artifact_dir = step.parent
    renamed_artifact_dir = tmp_path / "renamed-compiler-artifacts"
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(artifact_dir, flags)
    try:
        verified = verify_frozen_geometry(
            step,
            metadata_path,
            artifact_directory_descriptor=descriptor,
        )
        artifact_dir.rename(renamed_artifact_dir)

        with pytest.raises(
            ValidationReportError,
            match="outside the frozen artifact directory",
        ):
            write_validation_outcome(
                verified,
                checks=_checks(status="fail"),
                approved=False,
                report_path=renamed_artifact_dir / "validation_report.json",
                ledger_path=renamed_artifact_dir / "validation_ledger.jsonl",
                measurements=_measurements(),
                artifact_directory_descriptor=descriptor,
            )
        os.fstat(descriptor)
    finally:
        os.close(descriptor)

    assert not (renamed_artifact_dir / "validation_report.json").exists()
    assert not (renamed_artifact_dir / "validation_ledger.jsonl").exists()


def test_private_loader_copy_mutation_is_detected(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)

    def loader(path):
        path.chmod(0o600)
        with path.open("ab") as stream:
            stream.write(b"tampered")
        return object()

    with pytest.raises(SignatureVerificationError, match="private verifier STEP changed"):
        load_verified_geometry(step, metadata_path, loader)


@pytest.mark.parametrize("mutation", ["writable", "hardlink"])
def test_private_loader_copy_must_remain_frozen(tmp_path, mutation):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)

    def loader(path):
        if mutation == "writable":
            path.chmod(0o600)
        else:
            os.link(path, tmp_path / "private-copy-alias.step")
        return object()

    with pytest.raises(
        SignatureVerificationError,
        match="private verifier STEP changed",
    ):
        load_verified_geometry(step, metadata_path, loader)


def test_source_pair_replacement_during_private_import_is_detected(tmp_path):
    step, metadata_path, _, metadata = _artifact_pair(tmp_path)

    def loader(_private_path):
        _mutate_artifact_pair(step, metadata_path, metadata)
        return object()

    with pytest.raises(SignatureVerificationError, match="inputs changed"):
        load_verified_geometry(step, metadata_path, loader)


def test_private_import_stays_on_admitted_directory_when_path_is_replaced(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    artifact_dir = step.parent
    admitted_dir = tmp_path / "admitted-compiler-artifacts"
    original_step = step.read_bytes()
    sentinel = object()

    def loader(_private_path):
        artifact_dir.rename(admitted_dir)
        artifact_dir.mkdir()
        (artifact_dir / "raw_geometry.step").write_bytes(b"attacker geometry")
        (artifact_dir / "compilation_metadata.json").write_bytes(b"{}")
        return sentinel

    verified, loaded = load_verified_geometry(step, metadata_path, loader)

    admitted = admitted_dir.stat()
    assert loaded is sentinel
    assert verified.artifact_directory_identity == (admitted.st_dev, admitted.st_ino)
    assert (admitted_dir / "raw_geometry.step").read_bytes() == original_step
    assert (artifact_dir / "raw_geometry.step").read_bytes() == b"attacker geometry"


@pytest.mark.parametrize("mutation", ["size", "same-size"])
def test_signature_failure_precedes_loader(tmp_path, mutation):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    original = step.read_bytes()
    step.chmod(0o644)
    step.write_bytes(original + b"x" if mutation == "size" else b"x" + original[1:])
    step.chmod(0o444)
    called = False

    def loader(_path):
        nonlocal called
        called = True
        return object()

    with pytest.raises(SignatureVerificationError):
        load_verified_geometry(step, metadata_path, loader)

    assert called is False


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(
            b'{"schema_version":1,"schema_version":1}\n',
            id="duplicate-key",
        ),
        pytest.param(b'{"schema_version":NaN}\n', id="nonstandard-number"),
        pytest.param(b"not-json\n", id="non-json"),
        pytest.param(b"\xff\n", id="invalid-utf8"),
        pytest.param(b"[" * 2_000 + b"]" * 2_000, id="excessive-depth"),
    ],
)
def test_duplicate_and_nonstandard_metadata_fail_closed(tmp_path, raw):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    metadata_path.chmod(0o644)
    metadata_path.write_bytes(raw)
    metadata_path.chmod(0o444)

    with pytest.raises(MetadataValidationError):
        verify_frozen_geometry(step, metadata_path)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("schema_version", True, "unsupported"),
        ("schema_version", 1.0, "unsupported"),
        ("duration_ns", True, "uint64"),
        ("duration_ns", 1.0, "uint64"),
        ("duration_ns", 1 << 64, "uint64"),
    ],
)
def test_metadata_schema_and_timing_require_exact_bounded_integers(
    tmp_path, field, value, message
):
    step, metadata_path, _, metadata = _artifact_pair(tmp_path)
    if field == "schema_version":
        metadata[field] = value
    else:
        metadata["timing"][field] = value
    metadata_path.chmod(0o644)
    metadata_path.write_bytes(_canonical(metadata))
    metadata_path.chmod(0o444)

    with pytest.raises(MetadataValidationError, match=message):
        verify_frozen_geometry(step, metadata_path)


@pytest.mark.parametrize("fifo_source", ["geometry", "metadata"])
def test_fifo_source_is_rejected_without_waiting_for_a_writer(
    tmp_path,
    fifo_source,
):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    source = step if fifo_source == "geometry" else metadata_path
    step.parent.chmod(0o755)
    source.unlink()
    os.mkfifo(source)
    step.parent.chmod(0o555)

    with pytest.raises(ValidationAuditError, match="regular file"):
        verify_frozen_geometry(step, metadata_path)


@pytest.mark.parametrize("mutation", ["same-size", "size-changing"])
def test_metadata_mutation_during_descriptor_read_is_detected(
    tmp_path,
    monkeypatch,
    mutation,
):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    original = metadata_path.read_bytes()
    replacement = (
        b"x" + original[1:]
        if mutation == "same-size"
        else original + b"x"
    )
    real_read = audit.os.read
    mutated = False

    def read_then_mutate(descriptor, size):
        nonlocal mutated
        chunk = real_read(descriptor, size)
        if chunk and not mutated:
            mutated = True
            metadata_path.chmod(0o644)
            metadata_path.write_bytes(replacement)
            metadata_path.chmod(0o444)
        return chunk

    monkeypatch.setattr(audit.os, "read", read_then_mutate)

    with pytest.raises(ValidationAuditError, match="changed while it was being read"):
        verify_frozen_geometry(step, metadata_path)

    assert mutated is True


def test_source_read_failure_is_a_fail_closed_audit_error(tmp_path, monkeypatch):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)

    def failed_read(_descriptor, _size):
        raise OSError("simulated descriptor read failure")

    monkeypatch.setattr(audit.os, "read", failed_read)

    with pytest.raises(
        ValidationAuditError,
        match="cannot securely read compilation_metadata.json",
    ):
        verify_frozen_geometry(step, metadata_path)


def test_artifact_directory_mode_change_during_read_is_detected(
    tmp_path,
    monkeypatch,
):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    real_read_regular_file = audit._read_regular_file
    reads = 0

    def read_then_unlock(*args, **kwargs):
        nonlocal reads
        result = real_read_regular_file(*args, **kwargs)
        reads += 1
        if reads == 1:
            step.parent.chmod(0o755)
        return result

    monkeypatch.setattr(audit, "_read_regular_file", read_then_unlock)

    with pytest.raises(
        MetadataValidationError,
        match="directory changed while artifacts were read",
    ):
        verify_frozen_geometry(step, metadata_path)

    assert reads == 2


def test_rejected_report_is_canonical_and_never_appends_ledger(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"

    report = write_validation_outcome(
        verified,
        checks=_checks(status="fail"),
        approved=False,
        report_path=report_path,
        ledger_path=ledger_path,
        measurements=_measurements(),
    )

    assert report["decision"] == "rejected"
    assert report_path.read_bytes() == _canonical(report)
    assert stat.S_IMODE(report_path.stat().st_mode) == 0o444
    assert not ledger_path.exists()


def test_approved_report_appends_signed_genesis_ledger_record(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"

    report = write_validation_outcome(
        verified,
        checks=_checks(),
        approved=True,
        report_path=report_path,
        ledger_path=ledger_path,
        measurements=_measurements(),
    )

    report_bytes = report_path.read_bytes()
    record = json.loads(ledger_path.read_text())
    claimed_record_sha256 = record.pop("record_sha256")
    assert report_bytes == _canonical(report)
    assert record["previous_record_sha256"] == "0" * 64
    assert record["geometry_sha256"] == verified.geometry_sha256
    assert record["metadata_sha256"] == verified.metadata_sha256
    assert record["report_sha256"] == hashlib.sha256(report_bytes).hexdigest()
    assert claimed_record_sha256 == hashlib.sha256(_canonical(record)).hexdigest()


def test_tampered_ledger_is_rejected_without_appending(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    write_validation_outcome(
        verified,
        checks=_checks(),
        approved=True,
        report_path=report_path,
        ledger_path=ledger_path,
        measurements=_measurements(),
    )
    record = json.loads(ledger_path.read_text())
    record["report_sha256"] = "f" * 64
    tampered = _canonical(record)
    ledger_path.write_bytes(tampered)

    with pytest.raises(ValidationLedgerError, match="invalid signature"):
        audit._append_ledger(
            ledger_path,
            {
                "decision": "approved",
                "geometry_sha256": verified.geometry_sha256,
                "metadata_sha256": verified.metadata_sha256,
                "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
                "schema_version": 1,
            },
        )

    assert ledger_path.read_bytes() == tampered


def test_noncanonical_existing_ledger_is_rejected_without_appending(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    noncanonical = b'{ "schema_version": 1 }\n'
    ledger_path.write_bytes(noncanonical)

    with pytest.raises(ValidationLedgerError):
        audit._append_ledger(
            ledger_path,
            {
                "decision": "approved",
                "geometry_sha256": verified.geometry_sha256,
                "metadata_sha256": verified.metadata_sha256,
                "report_sha256": "a" * 64,
                "schema_version": 1,
            },
        )

    assert ledger_path.read_bytes() == noncanonical


def test_any_failed_check_blocks_approval_including_soft_check(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    checks = [*_checks(), *_checks(status="fail", severity="soft")]
    checks[1] = {**checks[1], "id": "soft-failure"}

    with pytest.raises(ValidationReportError, match="conflicts"):
        write_validation_outcome(
            verified,
            checks=checks,
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


@pytest.mark.parametrize(
    "mutation",
    [
        {"kind": "invented_always_passes"},
        {"measured": {}},
        {"requirement": {}},
        {"target": {}},
        {"kind": "validation_error"},
    ],
)
def test_invented_or_empty_check_evidence_cannot_approve(tmp_path, mutation):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    check = {**_checks()[0], **mutation}

    with pytest.raises(ValidationReportError):
        write_validation_outcome(
            verified,
            checks=[check],
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert not (output_dir / "validation_report.json").exists()
    assert not (output_dir / "validation_ledger.jsonl").exists()


def test_deeply_nested_evidence_is_rejected_before_publication(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    nested = {"leaf": True}
    for _ in range(audit.MAX_EVIDENCE_DEPTH + 2):
        nested = {"next": nested}
    check = {**_checks()[0], "measured": nested}

    with pytest.raises(ValidationReportError, match="nesting depth"):
        write_validation_outcome(
            verified,
            checks=[check],
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert not (output_dir / "validation_report.json").exists()


def test_unreasonable_integer_evidence_is_rejected_before_publication(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    check = {
        **_checks()[0],
        "measured": {"inside": True, "probe_count": 1 << 256},
    }

    with pytest.raises(ValidationReportError, match="unreasonable integer"):
        write_validation_outcome(
            verified,
            checks=[check],
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert not (output_dir / "validation_report.json").exists()


def test_approval_requires_valid_measured_solid_and_external_output(tmp_path):
    step, metadata_path, _, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)

    with pytest.raises(ValidationReportError, match="valid positive-volume"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=tmp_path / "validation_report.json",
            ledger_path=tmp_path / "validation_ledger.jsonl",
            measurements={**_measurements(), "is_valid": False},
        )

    with pytest.raises(ValidationReportError, match="frozen artifact directory"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=step.parent / "validation_report.json",
            ledger_path=step.parent / "validation_ledger.jsonl",
            measurements=_measurements(),
        )


@pytest.mark.parametrize(
    "measurements",
    [
        {**_measurements(), "center_of_mass_mm": [1.1, 0.5, 0.5]},
        {**_measurements(), "volume_mm3": 1.1},
        {**_measurements(), "solid_count": True},
        {**_measurements(), "solid_count": 1.0},
    ],
)
def test_approval_measurements_must_be_physically_bounded_and_exactly_typed(
    tmp_path, measurements
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)

    with pytest.raises(ValidationReportError, match="valid positive-volume"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=measurements,
        )

    assert not (output_dir / "validation_report.json").exists()


def test_returned_report_is_the_exact_canonical_json_shape(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    checks = _checks()
    checks[0]["target"] = {
        "geometry": "raw_geometry.step",
        "reference_path": ("assembly", "part"),
    }
    measurements = {
        **_measurements(),
        "center_of_mass_mm": (0.5, 0.5, 0.5),
    }

    report = write_validation_outcome(
        verified,
        checks=checks,
        approved=True,
        report_path=output_dir / "validation_report.json",
        ledger_path=output_dir / "validation_ledger.jsonl",
        measurements=measurements,
    )

    on_disk = json.loads((output_dir / "validation_report.json").read_bytes())
    assert report == on_disk
    assert report["measurements"]["center_of_mass_mm"] == [0.5, 0.5, 0.5]
    assert report["checks"][0]["target"]["reference_path"] == ["assembly", "part"]


def test_report_never_overwrites_existing_file_or_splits_output_parents(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    report_path.write_bytes(b"preserve me")

    with pytest.raises(ValidationReportError, match="must not pre-exist"):
        write_validation_outcome(
            verified,
            checks=_checks(status="fail"),
            approved=False,
            report_path=report_path,
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )
    assert report_path.read_bytes() == b"preserve me"

    report_path.unlink()
    second_output = tmp_path / "other-output"
    second_output.mkdir()
    with pytest.raises(ValidationLedgerError, match="share one writable"):
        write_validation_outcome(
            verified,
            checks=_checks(status="fail"),
            approved=False,
            report_path=report_path,
            ledger_path=second_output / "validation_ledger.jsonl",
            measurements=_measurements(),
        )
    assert not report_path.exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("decision", "rejected"),
        ("schema_version", True),
        ("schema_version", 1.0),
        ("geometry_sha256", "not-a-sha"),
        ("metadata_sha256", "F" * 64),
        ("report_sha256", "a" * 63),
    ],
)
def test_new_ledger_payload_is_validated_before_file_creation(tmp_path, field, value):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"

    with pytest.raises(ValidationLedgerError, match="invalid values"):
        audit._append_ledger(
            ledger_path,
            {**_ledger_payload(verified), field: value},
        )

    assert not ledger_path.exists()


def test_append_rejects_hardlinked_ledger_without_mutation(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    alias_path = output_dir / "ledger-alias"
    ledger_path.write_bytes(b"")
    ledger_path.chmod(0o600)
    os.link(ledger_path, alias_path)

    with pytest.raises(ValidationLedgerError, match="private bounded regular"):
        audit._append_ledger(ledger_path, _ledger_payload(verified))

    assert ledger_path.read_bytes() == b""
    assert alias_path.read_bytes() == b""


def test_append_rejects_nonprivate_ledger_permissions_without_mutation(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    ledger_path.write_bytes(b"preserve")
    ledger_path.chmod(0o666)

    with pytest.raises(ValidationLedgerError, match="private bounded regular"):
        audit._append_ledger(ledger_path, _ledger_payload(verified))

    assert ledger_path.read_bytes() == b"preserve"


def test_append_detects_path_replacement_before_write(tmp_path, monkeypatch):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    moved_path = output_dir / "moved-ledger"
    ledger_path.write_bytes(b"")
    ledger_path.chmod(0o600)
    original_previous_hash = audit._ledger_previous_hash

    def replace_path(raw):
        ledger_path.rename(moved_path)
        ledger_path.write_bytes(b"attacker replacement")
        ledger_path.chmod(0o600)
        return original_previous_hash(raw)

    monkeypatch.setattr(audit, "_ledger_previous_hash", replace_path)

    with pytest.raises(ValidationLedgerError, match="changed before approval"):
        audit._append_ledger(ledger_path, _ledger_payload(verified))

    assert moved_path.read_bytes() == b""
    assert ledger_path.read_bytes() == b"attacker replacement"


def test_append_rolls_back_short_write(tmp_path, monkeypatch):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    ledger_path.write_bytes(b"")
    ledger_path.chmod(0o600)
    real_write = audit.os.write
    shortened = False

    def short_write(descriptor, content):
        nonlocal shortened
        if not shortened and bytes(content).startswith(b'{"decision"'):
            shortened = True
            return real_write(descriptor, bytes(content[:5]))
        return real_write(descriptor, content)

    monkeypatch.setattr(audit.os, "write", short_write)

    with pytest.raises(ValidationLedgerError, match="cannot append"):
        audit._append_ledger(ledger_path, _ledger_payload(verified))

    assert ledger_path.read_bytes() == b""


def test_failed_ledger_fsync_rolls_back_record_and_report(tmp_path, monkeypatch):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    ledger_path.write_bytes(b"")
    ledger_path.chmod(0o600)
    real_fsync = audit.os.fsync
    failed = False

    def fail_ledger_fsync_once(descriptor):
        nonlocal failed
        file_stat = os.fstat(descriptor)
        if (
            not failed
            and stat.S_ISREG(file_stat.st_mode)
            and stat.S_IMODE(file_stat.st_mode) == 0o600
            and file_stat.st_size > 0
        ):
            failed = True
            raise OSError("simulated ledger fsync failure")
        return real_fsync(descriptor)

    monkeypatch.setattr(audit.os, "fsync", fail_ledger_fsync_once)

    with pytest.raises(ValidationLedgerError, match="cannot append"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=ledger_path,
            measurements=_measurements(),
        )

    assert failed is True
    assert ledger_path.read_bytes() == b""
    assert not report_path.exists()


def test_uncertain_ledger_rollback_preserves_linked_report(tmp_path, monkeypatch):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    ledger_path.write_bytes(b"")
    ledger_path.chmod(0o600)
    real_write = audit.os.write
    shortened = False

    def short_write(descriptor, content):
        nonlocal shortened
        if not shortened and bytes(content).startswith(b'{"decision"'):
            shortened = True
            return real_write(descriptor, bytes(content[:5]))
        return real_write(descriptor, content)

    def refuse_rollback(_descriptor, _length):
        raise OSError("simulated rollback failure")

    monkeypatch.setattr(audit.os, "write", short_write)
    monkeypatch.setattr(audit.os, "ftruncate", refuse_rollback)

    with pytest.raises(ValidationLedgerError, match="indeterminate"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=ledger_path,
            measurements=_measurements(),
        )

    assert ledger_path.read_bytes()
    assert report_path.exists()
    assert json.loads(report_path.read_bytes())["decision"] == "approved"


def test_atomic_install_rolls_back_target_on_directory_fsync_failure(
    tmp_path, monkeypatch
):
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    report_path = output_dir / "validation_report.json"
    real_fsync = audit.os.fsync
    failed = False

    def fail_directory_fsync_once(descriptor):
        nonlocal failed
        if not failed and stat.S_ISDIR(os.fstat(descriptor).st_mode):
            failed = True
            raise OSError("simulated directory fsync failure")
        return real_fsync(descriptor)

    monkeypatch.setattr(audit.os, "fsync", fail_directory_fsync_once)

    with pytest.raises(ValidationReportError):
        audit._atomic_install(report_path, b"{}\n", mode=0o444)

    assert failed is True
    assert not report_path.exists()
    assert list(output_dir.iterdir()) == []


def test_atomic_install_rolls_back_target_on_temporary_unlink_failure(
    tmp_path, monkeypatch
):
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    report_path = output_dir / "validation_report.json"
    real_unlink = audit.os.unlink
    failed = False

    def fail_temporary_unlink_once(path, *args, **kwargs):
        nonlocal failed
        if not failed and str(path).startswith(".validation_report.json."):
            failed = True
            raise OSError("simulated temporary unlink failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(audit.os, "unlink", fail_temporary_unlink_once)

    with pytest.raises(ValidationReportError):
        audit._atomic_install(report_path, b"{}\n", mode=0o444)

    assert failed is True
    assert not report_path.exists()
    assert list(output_dir.iterdir()) == []


def test_invalid_existing_ledger_removes_new_report_without_mutation(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    original = b"partial-ledger-record"
    ledger_path.write_bytes(original)
    ledger_path.chmod(0o600)

    with pytest.raises(ValidationLedgerError, match="partial final record"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=ledger_path,
            measurements=_measurements(),
        )

    assert ledger_path.read_bytes() == original
    assert not report_path.exists()


def test_report_cleanup_never_unlinks_a_substituted_path(tmp_path, monkeypatch):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    moved_report = output_dir / "moved-report"
    attacker_bytes = b"attacker replacement"

    def substitute_report_then_fail(_path, _payload, **_kwargs):
        report_path.rename(moved_report)
        report_path.write_bytes(attacker_bytes)
        raise ValidationLedgerError("simulated ledger rejection")

    monkeypatch.setattr(audit, "_append_ledger", substitute_report_then_fail)

    with pytest.raises(ValidationReportError, match="changed before transaction"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert report_path.read_bytes() == attacker_bytes
    assert moved_report.exists()


def test_successful_append_syncs_file_and_directory_and_is_private(
    tmp_path, monkeypatch
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    synced_kinds = []
    real_fsync = audit.os.fsync

    def observe_fsync(descriptor):
        synced_kinds.append(stat.S_IFMT(os.fstat(descriptor).st_mode))
        return real_fsync(descriptor)

    monkeypatch.setattr(audit.os, "fsync", observe_fsync)

    audit._append_ledger(ledger_path, _ledger_payload(verified))

    assert stat.S_IFDIR in synced_kinds
    assert stat.S_IFREG in synced_kinds
    ledger_stat = ledger_path.stat()
    assert stat.S_IMODE(ledger_stat.st_mode) == 0o600
    assert ledger_stat.st_nlink == 1


def test_rejection_validates_ledger_basename_before_report_install(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"

    with pytest.raises(ValidationLedgerError, match="must be named"):
        write_validation_outcome(
            verified,
            checks=_checks(status="fail"),
            approved=False,
            report_path=report_path,
            ledger_path=output_dir / "wrong-ledger-name.jsonl",
            measurements=_measurements(),
        )

    assert not report_path.exists()


def test_rejected_source_mutation_after_report_install_rolls_back_report(
    tmp_path, monkeypatch
):
    step, metadata_path, output_dir, metadata = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    real_install = audit._atomic_install
    mutation_count = 0

    def install_then_mutate(path, content, **kwargs):
        nonlocal mutation_count
        identity = real_install(path, content, **kwargs)
        mutation_count += 1
        _mutate_artifact_pair(step, metadata_path, metadata)
        return identity

    monkeypatch.setattr(audit, "_atomic_install", install_then_mutate)

    with pytest.raises(
        SignatureVerificationError,
        match="inputs changed during decision publication",
    ):
        write_validation_outcome(
            verified,
            checks=_checks(status="fail"),
            approved=False,
            report_path=report_path,
            ledger_path=ledger_path,
            measurements=_measurements(),
        )

    assert mutation_count == 1
    assert not report_path.exists()
    assert not ledger_path.exists()


def test_approved_source_mutation_before_ledger_rolls_back_new_report(
    tmp_path, monkeypatch
):
    step, metadata_path, output_dir, metadata = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    real_install = audit._atomic_install

    def install_then_mutate(path, content, **kwargs):
        identity = real_install(path, content, **kwargs)
        _mutate_artifact_pair(step, metadata_path, metadata)
        return identity

    monkeypatch.setattr(audit, "_atomic_install", install_then_mutate)

    with pytest.raises(
        SignatureVerificationError,
        match="inputs changed before approval publication",
    ):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=ledger_path,
            measurements=_measurements(),
        )

    assert not report_path.exists()
    assert not ledger_path.exists()


@pytest.mark.parametrize(
    "preexisting_evidence",
    [False, True],
    ids=["fresh-append", "idempotent-existing-record"],
)
def test_approved_source_mutation_after_ledger_is_indeterminate_and_retained(
    tmp_path, monkeypatch, preexisting_evidence
):
    step, metadata_path, output_dir, metadata = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    arguments = {
        "checks": _checks(),
        "approved": True,
        "report_path": report_path,
        "ledger_path": ledger_path,
        "measurements": _measurements(),
    }
    if preexisting_evidence:
        write_validation_outcome(verified, **arguments)
    real_append = audit._append_ledger
    mutation_count = 0

    def append_then_mutate(path, payload, **kwargs):
        nonlocal mutation_count
        record = real_append(path, payload, **kwargs)
        mutation_count += 1
        _mutate_artifact_pair(step, metadata_path, metadata)
        return record

    monkeypatch.setattr(audit, "_append_ledger", append_then_mutate)

    with pytest.raises(ValidationLedgerError, match="indeterminate"):
        write_validation_outcome(verified, **arguments)

    assert mutation_count == 1
    report_bytes = report_path.read_bytes()
    records = [json.loads(line) for line in ledger_path.read_text().splitlines()]
    assert len(records) == 1
    assert records[0]["report_sha256"] == hashlib.sha256(report_bytes).hexdigest()


def test_publication_uses_one_directory_inode_across_report_and_ledger(
    tmp_path, monkeypatch
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    moved_dir = tmp_path / "moved-verification-output"
    real_append = audit._append_ledger

    def rename_parent_then_append(path, payload, **kwargs):
        output_dir.rename(moved_dir)
        output_dir.mkdir()
        return real_append(path, payload, **kwargs)

    monkeypatch.setattr(audit, "_append_ledger", rename_parent_then_append)

    with pytest.raises(ValidationLedgerError, match="indeterminate"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert (moved_dir / "validation_report.json").is_file()
    assert (moved_dir / "validation_ledger.jsonl").is_file()
    assert list(output_dir.iterdir()) == []


def test_report_disappearance_before_append_never_returns_success(
    tmp_path, monkeypatch
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    moved_report = output_dir / "moved-report"
    real_append = audit._append_ledger

    def move_report_then_append(path, payload, **kwargs):
        report_path.rename(moved_report)
        return real_append(path, payload, **kwargs)

    monkeypatch.setattr(audit, "_append_ledger", move_report_then_append)

    with pytest.raises(ValidationLedgerError, match="indeterminate"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
        )

    assert moved_report.is_file()
    assert not report_path.exists()
    assert (output_dir / "validation_ledger.jsonl").is_file()


def test_ledger_path_replacement_during_fsync_is_indeterminate(
    tmp_path, monkeypatch
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    moved_ledger = output_dir / "moved-ledger"
    real_fsync = audit.os.fsync
    replaced = False

    def replace_ledger_during_fsync(descriptor):
        nonlocal replaced
        file_stat = os.fstat(descriptor)
        if (
            not replaced
            and stat.S_ISREG(file_stat.st_mode)
            and stat.S_IMODE(file_stat.st_mode) == 0o600
            and file_stat.st_size > 0
        ):
            replaced = True
            ledger_path.rename(moved_ledger)
            ledger_path.write_bytes(b"")
            ledger_path.chmod(0o600)
        return real_fsync(descriptor)

    monkeypatch.setattr(audit.os, "fsync", replace_ledger_during_fsync)

    with pytest.raises(ValidationLedgerError, match="indeterminate"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=report_path,
            ledger_path=ledger_path,
            measurements=_measurements(),
        )

    assert replaced is True
    assert report_path.is_file()
    assert moved_ledger.read_bytes()
    assert ledger_path.read_bytes() == b""


def test_report_temporary_inode_substitution_is_detected(tmp_path, monkeypatch):
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    report_path = output_dir / "validation_report.json"
    intended = b'{"intended":true}\n'
    attacker = b'{"attacker":true}\n'
    real_link = audit.os.link
    real_unlink = audit.os.unlink
    real_open = audit.os.open
    real_write = audit.os.write
    real_close = audit.os.close
    substituted = False

    def substitute_before_link(source, destination, **kwargs):
        nonlocal substituted
        if destination == "validation_report.json":
            substituted = True
            directory_descriptor = kwargs["src_dir_fd"]
            real_unlink(source, dir_fd=directory_descriptor)
            descriptor = real_open(
                source,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o444,
                dir_fd=directory_descriptor,
            )
            try:
                real_write(descriptor, attacker)
            finally:
                real_close(descriptor)
        return real_link(source, destination, **kwargs)

    monkeypatch.setattr(audit.os, "link", substitute_before_link)

    with pytest.raises(ValidationReportError):
        audit._atomic_install(report_path, intended, mode=0o444)

    assert substituted is True
    assert report_path.read_bytes() == attacker


def test_second_valid_ledger_record_links_to_first_record(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"

    first = audit._append_ledger(ledger_path, _ledger_payload(verified))
    second = audit._append_ledger(
        ledger_path,
        _ledger_payload(verified, report_sha256="b" * 64),
    )
    records = [json.loads(line) for line in ledger_path.read_text().splitlines()]

    assert len(records) == 2
    assert second["previous_record_sha256"] == first["record_sha256"]
    assert records[1] == second


def test_duplicate_approval_records_are_rejected_without_mutation(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    payload = _ledger_payload(verified)
    first = audit._ledger_record(payload, "0" * 64)
    duplicate = audit._ledger_record(payload, first["record_sha256"])
    original = _canonical(first) + _canonical(duplicate)
    ledger_path.write_bytes(original)
    ledger_path.chmod(0o600)

    with pytest.raises(ValidationLedgerError, match="duplicates an approval"):
        audit._append_ledger(ledger_path, payload)

    assert ledger_path.read_bytes() == original


def test_identical_approved_publication_is_idempotent(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    arguments = {
        "checks": _checks(),
        "approved": True,
        "report_path": report_path,
        "ledger_path": ledger_path,
        "measurements": _measurements(),
    }

    first = write_validation_outcome(verified, **arguments)
    report_bytes = report_path.read_bytes()
    ledger_bytes = ledger_path.read_bytes()
    second = write_validation_outcome(verified, **arguments)

    assert second == first
    assert report_path.read_bytes() == report_bytes
    assert ledger_path.read_bytes() == ledger_bytes
    assert len(ledger_path.read_text().splitlines()) == 1


def test_exact_preexisting_report_recovers_missing_ledger(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    arguments = {
        "checks": _checks(),
        "approved": True,
        "report_path": report_path,
        "ledger_path": ledger_path,
        "measurements": _measurements(),
    }
    expected_report = write_validation_outcome(verified, **arguments)
    ledger_path.unlink()

    recovered_report = write_validation_outcome(verified, **arguments)

    assert recovered_report == expected_report
    assert json.loads(ledger_path.read_text())["report_sha256"] == hashlib.sha256(
        report_path.read_bytes()
    ).hexdigest()


def test_expected_partial_ledger_record_is_recovered_on_retry(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    arguments = {
        "checks": _checks(),
        "approved": True,
        "report_path": report_path,
        "ledger_path": ledger_path,
        "measurements": _measurements(),
    }
    write_validation_outcome(verified, **arguments)
    expected_ledger = ledger_path.read_bytes()
    ledger_path.write_bytes(expected_ledger[:37])

    write_validation_outcome(verified, **arguments)

    assert ledger_path.read_bytes() == expected_ledger


def test_unrelated_partial_ledger_is_preserved_and_report_is_not_deleted(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    arguments = {
        "checks": _checks(),
        "approved": True,
        "report_path": report_path,
        "ledger_path": ledger_path,
        "measurements": _measurements(),
    }
    write_validation_outcome(verified, **arguments)
    report_bytes = report_path.read_bytes()
    unrelated = b'{"unrelated":'
    ledger_path.write_bytes(unrelated)

    with pytest.raises(ValidationLedgerError, match="partial final record"):
        write_validation_outcome(verified, **arguments)

    assert report_path.read_bytes() == report_bytes
    assert ledger_path.read_bytes() == unrelated


def test_report_check_summary_is_derived_from_normalized_checks(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    failed = {
        **_checks(status="fail", severity="soft")[0],
        "id": "volume-soft",
        "kind": "volume",
    }

    report = write_validation_outcome(
        verified,
        checks=[*_checks(), failed],
        approved=False,
        report_path=output_dir / "validation_report.json",
        ledger_path=output_dir / "validation_ledger.jsonl",
        measurements=_measurements(),
    )

    assert report["visualization"]["check_summary"] == {
        "by_kind": {
            "boundary": {"failed": 0, "passed": 1},
            "volume": {"failed": 1, "passed": 0},
        },
        "failed": 1,
        "hard_failed": 0,
        "passed": 1,
        "soft_failed": 1,
        "total": 2,
    }
    assert report["signature_links"]["run_config"] == {
        "canonicalization": "lattice-run-config-json-v1",
        "sha256": hashlib.sha256(
            b'{"constraints":{},"hole_probes":[],"wall_probes":[]}'
        ).hexdigest(),
        "size_bytes": 52,
    }


@pytest.mark.parametrize(
    "snapshot",
    [
        b"",
        b'{ "constraints": {}, "hole_probes": [], "wall_probes": [] }',
        b'{"constraints":{},"constraints":{},"hole_probes":[],"wall_probes":[]}',
        b'{"constraints":[],"hole_probes":[],"wall_probes":[]}',
        b'{"constraints":{},"hole_probes":[]}',
        bytearray(b'{"constraints":{},"hole_probes":[],"wall_probes":[]}'),
    ],
)
def test_noncanonical_run_config_snapshot_is_rejected_before_outputs(
    tmp_path, snapshot
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)

    with pytest.raises(ValidationReportError, match="run config snapshot"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=_measurements(),
            run_config_snapshot=snapshot,
        )

    assert list(output_dir.iterdir()) == []


def test_evidence_container_limit_is_inclusive_and_precedes_stack_growth():
    at_limit = [None] * audit.MAX_EVIDENCE_CONTAINER_ITEMS
    audit._bounded_json_evidence(at_limit)

    with pytest.raises(ValidationReportError, match="per-container item limit"):
        audit._bounded_json_evidence([*at_limit, None])


def test_virtual_mapping_is_bounded_without_calling_items_or_trusting_length():
    declared_oversize = _VirtualMapping(
        declared_size=audit.MAX_EVIDENCE_CONTAINER_ITEMS + 1,
        produced_items=0,
    )
    with pytest.raises(ValidationReportError, match="per-container item limit"):
        audit._bounded_json_evidence(declared_oversize)
    assert declared_oversize.iterated is False
    assert declared_oversize.items_called is False

    lying_mapping = _VirtualMapping(
        declared_size=audit.MAX_EVIDENCE_CONTAINER_ITEMS,
        produced_items=audit.MAX_EVIDENCE_CONTAINER_ITEMS + 1,
    )
    with pytest.raises(ValidationReportError, match="per-container item limit"):
        audit._bounded_json_evidence(lying_mapping)
    assert lying_mapping.iterated is True
    assert lying_mapping.items_called is False


def test_oversized_custom_measurements_fail_before_any_output(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    measurements = _VirtualMapping(
        declared_size=audit.MAX_EVIDENCE_CONTAINER_ITEMS + 1,
        produced_items=0,
    )

    with pytest.raises(ValidationReportError, match="per-container item limit"):
        write_validation_outcome(
            verified,
            checks=_checks(),
            approved=True,
            report_path=output_dir / "validation_report.json",
            ledger_path=output_dir / "validation_ledger.jsonl",
            measurements=measurements,
        )

    assert measurements.iterated is False
    assert measurements.items_called is False
    assert list(output_dir.iterdir()) == []


def test_oversized_ledger_record_is_rejected_without_full_json_parse(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    ledger_path = output_dir / "validation_ledger.jsonl"
    oversized = b'"' + (b"x" * audit.MAX_LEDGER_RECORD_BYTES) + b'"\n'
    ledger_path.write_bytes(oversized)
    ledger_path.chmod(0o600)

    with pytest.raises(ValidationLedgerError, match="record 1 exceeds"):
        audit._append_ledger(ledger_path, _ledger_payload(verified))

    assert ledger_path.read_bytes() == oversized


def test_run_config_accepts_exact_byte_limit_and_rejects_one_byte_more():
    prefix = b'{"constraints":{"padding":"'
    suffix = b'"},"hole_probes":[],"wall_probes":[]}'
    padding_size = audit.MAX_RUN_CONFIG_BYTES - len(prefix) - len(suffix)
    at_limit = prefix + (b"x" * padding_size) + suffix
    over_limit = prefix + (b"x" * (padding_size + 1)) + suffix

    assert len(at_limit) == audit.MAX_RUN_CONFIG_BYTES
    assert audit._run_config_binding(at_limit) == {
        "canonicalization": "lattice-run-config-json-v1",
        "sha256": hashlib.sha256(at_limit).hexdigest(),
        "size_bytes": audit.MAX_RUN_CONFIG_BYTES,
    }
    with pytest.raises(ValidationReportError, match="bounded canonical JSON"):
        audit._run_config_binding(over_limit)


def test_run_config_enforces_exact_per_object_item_bound():
    def snapshot(item_count):
        return json.dumps(
            {
                "constraints": {
                    f"constraint-{index}": index for index in range(item_count)
                },
                "hole_probes": [],
                "wall_probes": [],
            },
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")

    at_limit = snapshot(audit.MAX_EVIDENCE_CONTAINER_ITEMS)
    over_limit = snapshot(audit.MAX_EVIDENCE_CONTAINER_ITEMS + 1)
    assert len(over_limit) < audit.MAX_RUN_CONFIG_BYTES
    assert audit._run_config_binding(at_limit)["size_bytes"] == len(at_limit)
    with pytest.raises(ValidationReportError, match="run config snapshot"):
        audit._run_config_binding(over_limit)


def test_escaped_invalid_unicode_is_rejected_as_bounded_config_evidence():
    snapshot = (
        b'{"constraints":{"label":"\\ud800"},'
        b'"hole_probes":[],"wall_probes":[]}'
    )

    with pytest.raises(ValidationReportError, match="invalid Unicode"):
        audit._run_config_binding(snapshot)


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory", "unix-socket"])
def test_special_report_target_is_rejected_without_replacement(tmp_path, kind):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    special_socket, victim = _make_special_path(report_path, kind, tmp_path)
    try:
        with pytest.raises(ValidationReportError):
            write_validation_outcome(
                verified,
                checks=_checks(status="fail"),
                approved=False,
                report_path=report_path,
                ledger_path=output_dir / "validation_ledger.jsonl",
                measurements=_measurements(),
            )
    finally:
        if special_socket is not None:
            special_socket.close()

    assert os.path.lexists(report_path)
    if victim is not None:
        assert report_path.is_symlink()
        assert victim.read_bytes() == b"preserve victim"


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory", "unix-socket"])
def test_special_ledger_target_rejects_approval_and_rolls_back_report(
    tmp_path, kind
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    special_socket, victim = _make_special_path(ledger_path, kind, tmp_path)
    try:
        with pytest.raises(ValidationLedgerError):
            write_validation_outcome(
                verified,
                checks=_checks(),
                approved=True,
                report_path=report_path,
                ledger_path=ledger_path,
                measurements=_measurements(),
            )
    finally:
        if special_socket is not None:
            special_socket.close()

    assert not report_path.exists()
    assert os.path.lexists(ledger_path)
    if victim is not None:
        assert ledger_path.is_symlink()
        assert victim.read_bytes() == b"preserve victim"


def test_nonprivate_report_mode_is_not_accepted_as_recovery(tmp_path):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    arguments = {
        "checks": _checks(status="fail"),
        "approved": False,
        "report_path": output_dir / "validation_report.json",
        "ledger_path": output_dir / "validation_ledger.jsonl",
        "measurements": _measurements(),
    }
    write_validation_outcome(verified, **arguments)
    report_path = output_dir / "validation_report.json"
    original = report_path.read_bytes()
    report_path.chmod(0o644)

    with pytest.raises(ValidationReportError, match="must not pre-exist"):
        write_validation_outcome(verified, **arguments)

    assert report_path.read_bytes() == original
    assert stat.S_IMODE(report_path.stat().st_mode) == 0o644


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership required")
def test_nonowner_report_and_ledger_are_rejected_without_mutation(
    tmp_path, monkeypatch
):
    step, metadata_path, output_dir, _ = _artifact_pair(tmp_path)
    verified = verify_frozen_geometry(step, metadata_path)
    report_path = output_dir / "validation_report.json"
    ledger_path = output_dir / "validation_ledger.jsonl"
    arguments = {
        "checks": _checks(),
        "approved": True,
        "report_path": report_path,
        "ledger_path": ledger_path,
        "measurements": _measurements(),
    }
    write_validation_outcome(verified, **arguments)
    report_bytes = report_path.read_bytes()
    ledger_bytes = ledger_path.read_bytes()
    actual_euid = os.geteuid()
    monkeypatch.setattr(audit.os, "geteuid", lambda: actual_euid + 1)

    with pytest.raises(ValidationReportError, match="must not pre-exist"):
        write_validation_outcome(verified, **arguments)
    with pytest.raises(ValidationLedgerError, match="private bounded regular"):
        audit._append_ledger(
            ledger_path,
            _ledger_payload(verified, report_sha256="b" * 64),
        )

    assert report_path.read_bytes() == report_bytes
    assert ledger_path.read_bytes() == ledger_bytes
