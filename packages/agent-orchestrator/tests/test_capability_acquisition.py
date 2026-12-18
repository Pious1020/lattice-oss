from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from agent_orchestrator.capability_acquisition import (
    CapabilityAcceptanceCase,
    CapabilityAcquisitionError,
    CapabilityAcquisitionLoop,
    CapabilityCandidate,
    CapabilityOracleAttestation,
    CapabilityPackageStore,
    CapabilityRequest,
    CapabilitySpecification,
    CapabilityValidationCheck,
    ProjectCapabilityOverlay,
    ReusableCapabilityCatalog,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry
from generation_loop import (
    CancellationToken,
    EngineeringExecutionGraph,
    EngineeringNodeResult,
    EngineeringNodeSpec,
)


FORCE = {"length": 1, "mass": 1, "time": -2}
AREA = {"length": 2}
PRESSURE = {"length": -1, "mass": 1, "time": -2}
ORACLE_TRUST_KEY = hashlib.sha256(
    b"deterministic-provider-free-host-oracle-root"
).digest()


def _oracle_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _request() -> CapabilityRequest:
    return CapabilityRequest(
        request_id="capability-request.axial-stress",
        project_id="project-acquisition-test",
        blocked_task_id="task-strength-check",
        required_competency_ids=["competency.mechanics-materials"],
        gap_kind="missing_calculation",
        summary="A unit-aware axial stress calculation is required.",
        required_inputs={"force": FORCE, "area": AREA},
        required_outputs={"stress": PRESSURE},
        acceptance_criteria=[
            "match an independently authored analytical benchmark",
            "reject zero area",
            "preserve dimensional equivalence",
        ],
        expected_reuse=[
            "solid-section stress check",
            "hollow-section stress check",
        ],
        risks=["division by zero", "unit mismatch", "invalid section area"],
        allowed_remedies=["reusable_declarative"],
        resume_checkpoint_id="checkpoint-before-strength",
    )


def _spec(*, formula: str, version: str, suffix: str) -> CapabilitySpecification:
    return CapabilitySpecification(
        specification_id=f"capability-specification.axial-stress.{suffix}",
        request_id="capability-request.axial-stress",
        capability_id="mechanics.axial-stress",
        version=version,
        remedy_kind="reusable_declarative",
        description="Uniaxial average normal stress from force and net section area.",
        formula=formula,
        input_dimensions={"force": FORCE, "area": AREA},
        output_id="stress",
        output_dimensions=PRESSURE,
        output_units="Pa",
        failure_modes=[
            "zero or negative area",
            "incompatible quantity dimensions",
            "non-finite result",
        ],
        applicability=[
            "uniaxial resultant through a declared net section",
            "average normal stress only",
        ],
        limitations=[
            "Does not include stress concentration, bending, buckling, plasticity, or fatigue.",
        ],
        resource_bounds={
            "max_formula_chars": 128,
            "max_inputs": 8,
            "max_cases": 16,
        },
        security_policy={
            "network": False,
            "formula_evaluator": "bounded_ast",
            "filesystem": "none",
        },
        test_requirements=[
            "independent analytical oracle",
            "adversarial zero-area rejection",
            "unit-equivalence reuse",
        ],
        provenance={
            "formula_source": "mechanics definition sigma=F/A",
            "authoring": "project capability acquisition",
        },
        license_id="LicenseRef-Proprietary",
    )


def _cases() -> tuple[CapabilityAcceptanceCase, ...]:
    return (
        CapabilityAcceptanceCase(
            case_id="case-acceptance-metric",
            suite="acceptance",
            inputs={
                "force": {
                    "input_id": "force",
                    "value": 1000,
                    "units": "N",
                    "source_id": "oracle-load",
                },
                "area": {
                    "input_id": "area",
                    "value": 100,
                    "units": "mm^2",
                    "source_id": "oracle-section",
                },
            },
            expected_value=10,
            expected_units="MPa",
            oracle_kind="analytical_oracle",
            oracle_id="oracle-roark-definition",
            oracle_hash=_oracle_hash("sigma=F/A;1000N/100mm2=10MPa"),
            independently_authored=True,
        ),
        CapabilityAcceptanceCase(
            case_id="case-metamorphic-unit-equivalence",
            suite="metamorphic",
            inputs={
                "force": {
                    "input_id": "force",
                    "value": 224.8089431,
                    "units": "lbf",
                    "source_id": "oracle-load-imperial",
                },
                "area": {
                    "input_id": "area",
                    "value": 0.15500031,
                    "units": "in^2",
                    "source_id": "oracle-section-imperial",
                },
            },
            expected_value=10,
            expected_units="MPa",
            oracle_kind="differential_implementation",
            oracle_id="oracle-unit-conversion",
            oracle_hash=_oracle_hash("NIST conversions then independent division"),
            independently_authored=True,
        ),
        CapabilityAcceptanceCase(
            case_id="case-adversarial-zero-area",
            suite="adversarial",
            inputs={
                "force": {
                    "input_id": "force",
                    "value": 100,
                    "units": "N",
                    "source_id": "adversarial-load",
                },
                "area": {
                    "input_id": "area",
                    "value": 0,
                    "units": "mm^2",
                    "source_id": "adversarial-section",
                },
            },
            expected_error="FormulaError",
            oracle_kind="analytical_oracle",
            oracle_id="oracle-zero-denominator",
            oracle_hash=_oracle_hash("division by zero is undefined"),
            independently_authored=True,
        ),
    )


def _attestations(
    *,
    signing_key: bytes = ORACLE_TRUST_KEY,
    cases: tuple[CapabilityAcceptanceCase, ...] | None = None,
) -> tuple[CapabilityOracleAttestation, ...]:
    records = _cases() if cases is None else cases
    return tuple(
        CapabilityOracleAttestation.signed_by_host(
            signing_key=signing_key,
            acceptance_case=case,
            authority="frozen-provider-free-oracle-fixture",
            source_reference=f"test-oracles/{case.case_id}.json",
            independent_of_candidate=True,
            frozen_before_candidate=True,
        )
        for case in records
    )


def _trusted_store(
    root: Path,
    *,
    project_id: str = "project-acquisition-test",
) -> CapabilityPackageStore:
    return CapabilityPackageStore(
        root,
        project_id=project_id,
        oracle_trust_key=ORACLE_TRUST_KEY,
    )


def _initialize_store_worker(
    root: str,
    project_id: str,
    start: multiprocessing.synchronize.Barrier,
    result: multiprocessing.queues.Queue,
) -> None:
    try:
        start.wait(timeout=10)
        CapabilityPackageStore(
            root,
            project_id=project_id,
            oracle_trust_key=ORACLE_TRUST_KEY,
        )
        result.put(("ok", project_id, ""))
    except BaseException as exc:
        result.put(("error", project_id, f"{type(exc).__name__}: {exc}"))


def _revoke_store_worker(
    root: str,
    capability_id: str,
    reason: str,
    start: multiprocessing.synchronize.Barrier,
    reads_aligned: multiprocessing.synchronize.Barrier,
    result: multiprocessing.queues.Queue,
) -> None:
    try:
        store = CapabilityPackageStore(
            root,
            project_id="project-acquisition-test",
        )
        original_read_index = store._read_index
        first_read = True

        def coordinated_read_index() -> dict[str, Any]:
            nonlocal first_read
            value = original_read_index()
            if first_read:
                first_read = False
                try:
                    reads_aligned.wait(timeout=1)
                except threading.BrokenBarrierError:
                    pass
            return value

        store._read_index = coordinated_read_index  # type: ignore[method-assign]
        start.wait(timeout=10)
        store.revoke(capability_id, reason=reason)
        result.put(("ok", capability_id, ""))
    except BaseException as exc:
        result.put(("error", capability_id, f"{type(exc).__name__}: {exc}"))


def _revoke_catalog_worker(
    root: str,
    capability_id: str,
    reason: str,
    start: multiprocessing.synchronize.Barrier,
    reads_aligned: multiprocessing.synchronize.Barrier,
    result: multiprocessing.queues.Queue,
) -> None:
    try:
        catalog = ReusableCapabilityCatalog(root)
        original_read_catalog = catalog._read_catalog
        first_read = True

        def coordinated_read_catalog() -> dict[str, Any]:
            nonlocal first_read
            value = original_read_catalog()
            if first_read:
                first_read = False
                try:
                    reads_aligned.wait(timeout=1)
                except threading.BrokenBarrierError:
                    pass
            return value

        catalog._read_catalog = coordinated_read_catalog  # type: ignore[method-assign]
        start.wait(timeout=10)
        catalog.revoke(capability_id, reason=reason)
        result.put(("ok", capability_id, ""))
    except BaseException as exc:
        result.put(("error", capability_id, f"{type(exc).__name__}: {exc}"))


def _transaction_contender_worker(
    root: str,
    ready: multiprocessing.synchronize.Event,
    start: multiprocessing.synchronize.Event,
    entered: multiprocessing.synchronize.Event,
    release: multiprocessing.synchronize.Event,
    result: multiprocessing.queues.Queue,
) -> None:
    try:
        store = CapabilityPackageStore(
            root,
            project_id="project-acquisition-test",
        )
        ready.set()
        if not start.wait(timeout=10):
            raise TimeoutError("transaction contender was not started")
        with store._filesystem.transaction(label="capability store"):
            entered.set()
            if not release.wait(timeout=10):
                raise TimeoutError("transaction contender was not released")
        result.put(None)
    except BaseException as exc:
        result.put(f"{type(exc).__name__}: {exc}")


def _terminate_processes(processes: tuple[multiprocessing.Process, ...]) -> None:
    for process in processes:
        if process.is_alive():
            process.terminate()
    for process in processes:
        process.join(timeout=2)


def test_missing_capability_fails_then_installs_reloads_and_reuses(tmp_path: Path) -> None:
    root = tmp_path / "capabilities"
    store = _trusted_store(root)
    loop = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(),
    )
    request = _request()

    failed = loop.acquire(
        request,
        _spec(formula="force * area", version="1.0.0", suffix="bad"),
        _cases(),
    )
    assert failed.disposition == "failed"
    assert failed.request.state == "failed"
    assert failed.candidate.state == "failed"
    assert failed.candidate.diagnostics
    assert store.installed() == ()

    accepted = loop.acquire(
        request,
        _spec(formula="force / area", version="1.0.1", suffix="repaired"),
        _cases(),
    )
    assert accepted.disposition == "installed"
    assert accepted.request.state == "reload_required"
    assert accepted.installed is not None
    package_hash = accepted.installed.installed_package_hash
    assert len(list((root / "candidates").glob("*.json"))) == 2

    # Destroy the live loop/store objects, then prove exact persisted reload.
    reopened_store = CapabilityPackageStore(
        root,
        project_id="project-acquisition-test",
    )
    reopened_loop = CapabilityAcquisitionLoop(reopened_store)
    resuming, capability = reopened_loop.reload_and_resume(
        accepted.request,
        capability_id="mechanics.axial-stress",
        expected_package_hash=package_hash,
    )
    assert resuming.state == "resuming"
    assert resuming.transition("completed").state == "completed"

    # Structurally different held-out net section and unit system.
    result = capability.execute(
        {
            "force": {
                "value": 500,
                "units": "lbf",
                "source_id": "held-out-load",
            },
            "area": {
                "value": 0.25,
                "units": "in^2",
                "source_id": "held-out-annular-net-area",
            },
        }
    )
    assert result.value == pytest.approx(13_789_514.586336, rel=1e-9)
    assert result.dimensions == PRESSURE

    overlay = ProjectCapabilityOverlay(reopened_store)
    descriptors = overlay.provider_descriptors()
    assert len(descriptors) == 1
    assert descriptors[0].tool_id == "calculation.mechanics.axial-stress"
    assert descriptors[0].required_evidence == (
        "acceptance_tests",
        "independent_oracle",
    )
    runtime_registry = CapabilityRegistry(descriptors)
    assert runtime_registry.get(
        "calculation.mechanics.axial-stress"
    ).version == "1.0.1"
    durable = overlay.durable_records(captured_at="2026-07-26T12:00:00Z")
    assert len(durable) == 1
    assert durable[0].capability_key == "mechanics.axial-stress"
    assert durable[0].provenance.content_hash == package_hash
    assert len(durable[0].tests) == len(_cases())
    assert all(record.result == "pass" for record in durable[0].tests)
    assert durable[0].security.network_access == "forbidden"
    snapshot = reopened_store.status_snapshot()
    assert snapshot["project_id"] == "project-acquisition-test"
    assert sorted(item["state"] for item in snapshot["candidates"]) == [
        "accepted",
        "failed",
    ]
    assert snapshot["capabilities"][0]["package_hash"] == package_hash
    assert str(root) not in json.dumps(snapshot)


def test_validated_capability_is_reused_by_a_later_project(tmp_path: Path) -> None:
    source_store = _trusted_store(
        tmp_path / "source-project",
    )
    acquired = CapabilityAcquisitionLoop(
        source_store,
        oracle_attestations=_attestations(),
    ).acquire(
        _request(),
        _spec(formula="force / area", version="2.0.0", suffix="catalog"),
        _cases(),
    )
    assert acquired.installed is not None
    catalog = ReusableCapabilityCatalog(tmp_path / "reusable-catalog")
    published = catalog.publish(
        candidate=acquired.candidate,
        installed=acquired.installed,
        source_store=source_store,
    )
    catalog_snapshot = catalog.status_snapshot()
    assert catalog_snapshot["capabilities"][0]["catalog_package_hash"] == (
        published.catalog_package_hash
    )
    assert str(tmp_path) not in json.dumps(catalog_snapshot)

    later_store = _trusted_store(
        tmp_path / "later-project",
        project_id="project-held-out-machine",
    )
    imported = catalog.install_into(
        later_store,
        capability_id="mechanics.axial-stress",
        expected_hash=published.catalog_package_hash,
    )
    assert imported.project_id == "project-held-out-machine"
    assert imported.installed_package_hash != acquired.installed.installed_package_hash

    # Reopen the later project and apply the retained method to a different
    # hollow-section load case.
    reopened = CapabilityPackageStore(
        tmp_path / "later-project",
        project_id="project-held-out-machine",
    )
    capability = ProjectCapabilityOverlay(reopened).resolve(
        "mechanics.axial-stress",
        expected_hash=imported.installed_package_hash,
    )
    result = capability.execute(
        {
            "force": {
                "value": 18,
                "units": "kN",
                "source_id": "later-project-load",
            },
            "area": {
                "value": 240,
                "units": "mm^2",
                "source_id": "later-project-hollow-section",
            },
        }
    )
    assert result.value == pytest.approx(75_000_000.0)
    assert result.dimensions == PRESSURE


def test_store_and_catalog_reject_symlinked_ancestor_directories(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(outside, target_is_directory=True)

    with pytest.raises(CapabilityAcquisitionError, match="symbolic links"):
        _trusted_store(linked_parent / "capabilities")
    with pytest.raises(CapabilityAcquisitionError, match="symbolic links"):
        ReusableCapabilityCatalog(linked_parent / "catalog")

    assert list(outside.iterdir()) == []


def test_descriptor_persistence_reports_explicit_posix_requirement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "unsupported-descriptor-store"
    monkeypatch.setattr(os, "supports_dir_fd", set())

    with pytest.raises(CapabilityAcquisitionError, match="POSIX"):
        _trusted_store(root)

    assert not root.exists()


@pytest.mark.skipif(
    sys.platform != "darwin",
    reason="macOS alone exposes the root-owned /var system alias",
)
def test_darwin_standard_temporary_alias_is_canonicalized(tmp_path: Path) -> None:
    real_parent = tmp_path / "darwin-alias"
    try:
        relative = real_parent.relative_to("/private/var")
    except ValueError:
        pytest.skip("pytest temporary directory is not below /private/var")
    alias_parent = Path("/var") / relative

    store = _trusted_store(alias_parent / "store")
    catalog = ReusableCapabilityCatalog(alias_parent / "catalog")

    assert store.root == real_parent / "store"
    assert catalog.root == real_parent / "catalog"


def test_new_directories_are_fsynced_with_their_parents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, tuple[int, int]]] = []
    real_mkdir = os.mkdir
    real_fsync = os.fsync

    def recording_mkdir(
        path: str | bytes,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> None:
        if dir_fd is None:
            real_mkdir(path, mode)
            return
        parent = os.fstat(dir_fd)
        real_mkdir(path, mode, dir_fd=dir_fd)
        events.append(("mkdir", (parent.st_dev, parent.st_ino)))

    def recording_fsync(descriptor: int) -> None:
        info = os.fstat(descriptor)
        events.append(("fsync", (info.st_dev, info.st_ino)))
        real_fsync(descriptor)

    monkeypatch.setattr(os, "mkdir", recording_mkdir)
    monkeypatch.setattr(os, "fsync", recording_fsync)
    descriptor_functions = set(os.supports_dir_fd)
    descriptor_functions.discard(real_mkdir)
    descriptor_functions.add(recording_mkdir)
    monkeypatch.setattr(os, "supports_dir_fd", descriptor_functions)

    _trusted_store(tmp_path / "durable-parent" / "nested" / "store")

    mkdir_indexes = [
        index for index, event in enumerate(events) if event[0] == "mkdir"
    ]
    assert len(mkdir_indexes) >= 5
    for offset, event_index in enumerate(mkdir_indexes):
        next_mkdir = (
            mkdir_indexes[offset + 1]
            if offset + 1 < len(mkdir_indexes)
            else len(events)
        )
        parent_identity = events[event_index][1]
        assert ("fsync", parent_identity) in events[event_index + 1 : next_mkdir]


def test_directory_binding_is_verified_while_original_descriptor_is_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _trusted_store(tmp_path / "capabilities")
    filesystem = store._filesystem
    original_verify = filesystem._verify_directory_binding
    held_descriptor = -1
    verified_while_held = False

    def verify_while_held(
        components: tuple[str, ...],
        *,
        expected_identity: tuple[int, int],
        label: str,
    ) -> None:
        nonlocal verified_while_held
        held = os.fstat(held_descriptor)
        assert (held.st_dev, held.st_ino) == expected_identity
        verified_while_held = True
        original_verify(
            components,
            expected_identity=expected_identity,
            label=label,
        )

    monkeypatch.setattr(
        filesystem,
        "_verify_directory_binding",
        verify_while_held,
    )

    with filesystem.directory(
        ("candidates",),
        create=False,
        label="capability candidate directory",
    ) as descriptor:
        held_descriptor = descriptor

    assert verified_while_held is True
    with pytest.raises(OSError):
        os.fstat(held_descriptor)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO support is unavailable")
def test_store_read_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    store = _trusted_store(tmp_path / "capabilities")
    index_path = store.root / "index.json"
    index_path.unlink()
    os.mkfifo(index_path, mode=0o600)

    with pytest.raises(CapabilityAcquisitionError, match="unsafe"):
        store.status_snapshot()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO support is unavailable")
def test_atomic_write_rejects_fifo_substitution_after_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _trusted_store(tmp_path / "capabilities")
    real_rename = os.rename
    substituted = False

    def substitute_fifo_after_rename(
        source: str | bytes,
        destination: str | bytes,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        nonlocal substituted
        real_rename(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )
        if (
            destination == "index.json"
            and dst_dir_fd is not None
            and not substituted
        ):
            real_rename(
                "index.json",
                "detached-index.json",
                src_dir_fd=dst_dir_fd,
                dst_dir_fd=dst_dir_fd,
            )
            os.mkfifo("index.json", mode=0o600, dir_fd=dst_dir_fd)
            substituted = True

    monkeypatch.setattr(os, "rename", substitute_fifo_after_rename)

    with pytest.raises(
        CapabilityAcquisitionError,
        match="changed while it was persisted",
    ):
        store._write_atomic(
            ("index.json",),
            {
                "project_id": "project-acquisition-test",
                "capabilities": {},
            },
        )

    assert substituted is True


def test_concurrent_store_initialization_preserves_one_project_identity(
    tmp_path: Path,
) -> None:
    context = multiprocessing.get_context("spawn")
    start = context.Barrier(3)
    result = context.Queue()
    root = tmp_path / "concurrent-store"
    project_ids = ("project-concurrent-alpha", "project-concurrent-beta")
    processes = tuple(
        context.Process(
            target=_initialize_store_worker,
            args=(str(root), project_id, start, result),
        )
        for project_id in project_ids
    )

    try:
        for process in processes:
            process.start()
        start.wait(timeout=10)
        for process in processes:
            process.join(timeout=15)
        assert all(not process.is_alive() for process in processes)
        assert all(process.exitcode == 0 for process in processes)
        outcomes = [result.get(timeout=2) for _process in processes]
    finally:
        _terminate_processes(processes)

    successes = [outcome for outcome in outcomes if outcome[0] == "ok"]
    failures = [outcome for outcome in outcomes if outcome[0] == "error"]
    assert len(successes) == 1, outcomes
    assert len(failures) == 1, outcomes
    winner = successes[0][1]
    loser = failures[0][1]
    store_record = json.loads((root / "store.json").read_text(encoding="utf-8"))
    index_record = json.loads((root / "index.json").read_text(encoding="utf-8"))
    assert store_record["project_id"] == winner
    assert index_record["project_id"] == winner
    CapabilityPackageStore(root, project_id=winner)
    with pytest.raises(CapabilityAcquisitionError, match="another project"):
        CapabilityPackageStore(root, project_id=loser)


def test_transaction_lock_cannot_be_bypassed_by_replacing_lock_name(
    tmp_path: Path,
) -> None:
    root = tmp_path / "anchored-transaction-store"
    store = _trusted_store(root)
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    start = context.Event()
    entered = context.Event()
    release = context.Event()
    result = context.Queue()
    process = context.Process(
        target=_transaction_contender_worker,
        args=(
            str(root),
            ready,
            start,
            entered,
            release,
            result,
        ),
    )
    process.start()

    try:
        assert ready.wait(timeout=10)
        lock_name = root / ".transaction.lock"
        detached_lock = root / ".detached-transaction.lock"
        lock_name.write_bytes(b"")
        lock_name.chmod(0o600)
        with store._filesystem.transaction(label="capability store"):
            lock_name.rename(detached_lock)
            lock_name.write_bytes(b"")
            lock_name.chmod(0o600)
            start.set()
            assert not entered.wait(timeout=0.5)

        assert entered.wait(timeout=10)
        release.set()
        process.join(timeout=10)
        assert not process.is_alive()
        assert process.exitcode == 0
        assert result.get(timeout=2) is None
    finally:
        start.set()
        release.set()
        _terminate_processes((process,))


def test_concurrent_store_revocations_do_not_lose_updates(tmp_path: Path) -> None:
    root = tmp_path / "concurrent-revocation-store"
    store = _trusted_store(root)
    capabilities = {
        "mechanics.axial-stress": {
            "package_hash": "a" * 64,
            "version": "1.0.0",
            "state": "installed",
            "reason": "",
        },
        "mechanics.torsion": {
            "package_hash": "b" * 64,
            "version": "1.0.0",
            "state": "installed",
            "reason": "",
        },
    }
    with store._filesystem.transaction(label="capability store"):
        store._write_atomic(
            ("index.json",),
            {
                "project_id": "project-acquisition-test",
                "capabilities": capabilities,
            },
        )

    context = multiprocessing.get_context("spawn")
    start = context.Barrier(3)
    reads_aligned = context.Barrier(2)
    result = context.Queue()
    operations = (
        ("mechanics.axial-stress", "stress scope withdrawn"),
        ("mechanics.torsion", "torsion scope withdrawn"),
    )
    processes = tuple(
        context.Process(
            target=_revoke_store_worker,
            args=(
                str(root),
                capability_id,
                reason,
                start,
                reads_aligned,
                result,
            ),
        )
        for capability_id, reason in operations
    )

    try:
        for process in processes:
            process.start()
        start.wait(timeout=10)
        for process in processes:
            process.join(timeout=15)
        assert all(not process.is_alive() for process in processes)
        assert all(process.exitcode == 0 for process in processes)
        outcomes = [result.get(timeout=2) for _process in processes]
    finally:
        _terminate_processes(processes)

    assert all(outcome[0] == "ok" for outcome in outcomes), outcomes
    persisted = json.loads((root / "index.json").read_text(encoding="utf-8"))
    for capability_id, reason in operations:
        assert persisted["capabilities"][capability_id]["state"] == "revoked"
        assert persisted["capabilities"][capability_id]["reason"] == reason


def test_concurrent_catalog_revocations_do_not_lose_updates(tmp_path: Path) -> None:
    root = tmp_path / "concurrent-revocation-catalog"
    catalog = ReusableCapabilityCatalog(root)
    catalog_record = json.loads(
        (root / "catalog.json").read_text(encoding="utf-8")
    )
    catalog_record["capabilities"] = {
        "mechanics.axial-stress": {
            "catalog_package_hash": "a" * 64,
            "version": "1.0.0",
            "state": "available",
            "reason": "",
        },
        "mechanics.torsion": {
            "catalog_package_hash": "b" * 64,
            "version": "1.0.0",
            "state": "available",
            "reason": "",
        },
    }
    with catalog._filesystem.transaction(label="reusable capability catalog"):
        catalog._write_atomic(("catalog.json",), catalog_record)

    context = multiprocessing.get_context("spawn")
    start = context.Barrier(3)
    reads_aligned = context.Barrier(2)
    result = context.Queue()
    operations = (
        ("mechanics.axial-stress", "stress catalog scope withdrawn"),
        ("mechanics.torsion", "torsion catalog scope withdrawn"),
    )
    processes = tuple(
        context.Process(
            target=_revoke_catalog_worker,
            args=(
                str(root),
                capability_id,
                reason,
                start,
                reads_aligned,
                result,
            ),
        )
        for capability_id, reason in operations
    )

    try:
        for process in processes:
            process.start()
        start.wait(timeout=10)
        for process in processes:
            process.join(timeout=15)
        assert all(not process.is_alive() for process in processes)
        assert all(process.exitcode == 0 for process in processes)
        outcomes = [result.get(timeout=2) for _process in processes]
    finally:
        _terminate_processes(processes)

    assert all(outcome[0] == "ok" for outcome in outcomes), outcomes
    persisted = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    for capability_id, reason in operations:
        assert persisted["capabilities"][capability_id]["state"] == "revoked"
        assert persisted["capabilities"][capability_id]["reason"] == reason


def test_record_candidate_path_is_documented_as_non_authoritative() -> None:
    documentation = CapabilityPackageStore.record_candidate.__doc__ or ""
    assert "non-authoritative" in documentation


def test_store_read_fails_closed_when_root_ancestor_is_replaced_mid_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trusted_parent = tmp_path / "trusted-parent"
    store = _trusted_store(trusted_parent / "capabilities")
    original_root_identity = (store.root.stat().st_dev, store.root.stat().st_ino)

    outside_parent = tmp_path / "outside-parent"
    outside_store = _trusted_store(outside_parent / "capabilities")
    outside_index = outside_store.root / "index.json"
    outside_before = outside_index.read_bytes()
    detached_parent = tmp_path / "detached-trusted-parent"
    real_open = os.open
    real_rename = os.rename
    swapped = False
    opened_parent_identity: tuple[int, int] | None = None

    def swap_ancestor_before_leaf_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal opened_parent_identity, swapped
        if path == "index.json" and dir_fd is not None and not swapped:
            real_rename(trusted_parent, detached_parent)
            trusted_parent.symlink_to(outside_parent, target_is_directory=True)
            info = os.fstat(dir_fd)
            opened_parent_identity = (info.st_dev, info.st_ino)
            swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swap_ancestor_before_leaf_open)

    with pytest.raises(
        CapabilityAcquisitionError,
        match="root cannot be reopened|root changed",
    ):
        store.status_snapshot()

    assert swapped is True
    assert opened_parent_identity == original_root_identity
    assert outside_index.read_bytes() == outside_before


def test_store_package_read_anchors_internal_ancestor_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "capabilities"
    store = _trusted_store(root)
    acquired = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(),
    ).acquire(
        _request(),
        _spec(formula="force / area", version="1.0.0", suffix="ancestor-race"),
        _cases(),
    )
    assert acquired.installed is not None
    package_hash = acquired.installed.installed_package_hash
    package_dir = root / "packages" / "mechanics.axial-stress"
    package_identity = (package_dir.stat().st_dev, package_dir.stat().st_ino)
    detached_package_dir = root / "packages" / "detached-axial-stress"
    outside_package_dir = tmp_path / "outside-packages"
    outside_package_dir.mkdir(mode=0o700)
    outside_package = outside_package_dir / f"{package_hash}.json"
    outside_package.write_text('{"outside":true}', encoding="utf-8")
    outside_before = outside_package.read_bytes()
    real_open = os.open
    real_rename = os.rename
    swapped = False
    opened_parent_identity: tuple[int, int] | None = None

    def swap_package_directory_before_leaf_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal opened_parent_identity, swapped
        if path == f"{package_hash}.json" and dir_fd is not None and not swapped:
            real_rename(package_dir, detached_package_dir)
            package_dir.symlink_to(outside_package_dir, target_is_directory=True)
            info = os.fstat(dir_fd)
            opened_parent_identity = (info.st_dev, info.st_ino)
            swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swap_package_directory_before_leaf_open)

    with pytest.raises(CapabilityAcquisitionError, match="changed during access"):
        store.resolve(
            "mechanics.axial-stress",
            expected_hash=package_hash,
        )

    assert swapped is True
    assert opened_parent_identity == package_identity
    assert outside_package.read_bytes() == outside_before


def test_catalog_write_fails_closed_when_root_ancestor_is_replaced_mid_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_store = _trusted_store(tmp_path / "source-project")
    acquired = CapabilityAcquisitionLoop(
        source_store,
        oracle_attestations=_attestations(),
    ).acquire(
        _request(),
        _spec(formula="force / area", version="2.0.0", suffix="catalog-race"),
        _cases(),
    )
    assert acquired.installed is not None

    trusted_parent = tmp_path / "trusted-catalog-parent"
    catalog = ReusableCapabilityCatalog(trusted_parent / "catalog")
    catalog.publish(
        candidate=acquired.candidate,
        installed=acquired.installed,
        source_store=source_store,
    )
    original_root_identity = (catalog.root.stat().st_dev, catalog.root.stat().st_ino)

    outside_parent = tmp_path / "outside-catalog-parent"
    outside_catalog = ReusableCapabilityCatalog(outside_parent / "catalog")
    outside_record = outside_catalog.root / "catalog.json"
    outside_before = outside_record.read_bytes()
    detached_parent = tmp_path / "detached-catalog-parent"
    real_rename = os.rename
    swapped = False
    opened_parent_identity: tuple[int, int] | None = None

    def swap_ancestor_before_atomic_rename(
        source: str | bytes,
        destination: str | bytes,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        nonlocal opened_parent_identity, swapped
        if destination == "catalog.json" and dst_dir_fd is not None and not swapped:
            real_rename(trusted_parent, detached_parent)
            trusted_parent.symlink_to(outside_parent, target_is_directory=True)
            info = os.fstat(dst_dir_fd)
            opened_parent_identity = (info.st_dev, info.st_ino)
            swapped = True
        real_rename(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    monkeypatch.setattr(os, "rename", swap_ancestor_before_atomic_rename)

    with pytest.raises(
        CapabilityAcquisitionError,
        match="root cannot be reopened|root changed",
    ):
        catalog.revoke(
            "mechanics.axial-stress",
            reason="adversarial ancestor replacement",
        )

    assert swapped is True
    assert opened_parent_identity == original_root_identity
    assert outside_record.read_bytes() == outside_before


def test_acquisition_requires_independent_and_adversarial_evidence(tmp_path: Path) -> None:
    store = _trusted_store(
        tmp_path / "capabilities",
    )
    loop = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(),
    )
    acceptance_only = (_cases()[0], _cases()[1])
    with pytest.raises(CapabilityAcquisitionError, match="adversarial"):
        loop.acquire(
            _request(),
            _spec(formula="force / area", version="1.0.0", suffix="missing-suite"),
            acceptance_only,
        )

    non_independent = tuple(
        case.model_copy(update={"independently_authored": False})
        for case in _cases()
    )
    non_independent_loop = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(cases=non_independent),
    )
    with pytest.raises(CapabilityAcquisitionError, match="independent oracle"):
        non_independent_loop.acquire(
            _request(),
            _spec(formula="force / area", version="1.0.0", suffix="self-graded"),
            non_independent,
        )
    with pytest.raises(CapabilityAcquisitionError, match="host-signed"):
        CapabilityAcquisitionLoop(store).acquire(
            _request(),
            _spec(formula="force / area", version="1.0.0", suffix="unattested"),
            _cases(),
        )


def test_caller_cannot_mint_oracle_authority_for_the_public_loop(
    tmp_path: Path,
) -> None:
    store = _trusted_store(tmp_path / "capabilities")
    caller_key = hashlib.sha256(b"caller-controlled-oracle-authority").digest()
    caller_attestations = _attestations(signing_key=caller_key)

    with pytest.raises(
        CapabilityAcquisitionError,
        match="does not match the store",
    ):
        CapabilityPackageStore(
            store.root,
            project_id="project-acquisition-test",
            oracle_trust_key=caller_key,
        )
    with pytest.raises(
        CapabilityAcquisitionError,
        match="not signed by the store trust root",
    ):
        CapabilityAcquisitionLoop(
            store,
            oracle_attestations=caller_attestations,
        )

    host_loop = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(),
    )
    altered_cases = (
        _cases()[0].model_copy(update={"expected_value": 11}),
        *_cases()[1:],
    )
    with pytest.raises(CapabilityAcquisitionError, match="host-signed"):
        host_loop.acquire(
            _request(),
            _spec(
                formula="force / area",
                version="1.0.0",
                suffix="altered-case",
            ),
            altered_cases,
        )

    admitted = host_loop.acquire(
        _request(),
        _spec(formula="force / area", version="1.0.0", suffix="host-signed"),
        _cases(),
    )
    assert admitted.disposition == "installed"
    assert admitted.installed is not None


def test_reload_revalidates_persisted_oracle_signatures(tmp_path: Path) -> None:
    root = tmp_path / "capabilities"
    store = _trusted_store(root)
    acquired = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(),
    ).acquire(
        _request(),
        _spec(formula="force / area", version="1.0.0", suffix="reload-trust"),
        _cases(),
    )
    assert acquired.installed is not None

    # Simulate replacement of the persisted host root while leaving the
    # candidate, package, and store admission receipt otherwise intact.
    (root / ".oracle-trust-key").write_bytes(
        hashlib.sha256(b"replacement-oracle-root").digest()
    )
    reopened = CapabilityPackageStore(
        root,
        project_id="project-acquisition-test",
    )
    with pytest.raises(
        CapabilityAcquisitionError,
        match="not signed by the store trust root",
    ):
        reopened.resolve(
            "mechanics.axial-stress",
            expected_hash=acquired.installed.installed_package_hash,
        )


def test_specification_and_store_revalidate_admission_contracts(tmp_path: Path) -> None:
    invalid_units = _spec(
        formula="force / area",
        version="1.0.0",
        suffix="bad-output-units",
    ).model_dump(mode="json", exclude={"specification_hash"})
    invalid_units["output_units"] = "mm"
    with pytest.raises(ValueError, match="output units"):
        CapabilitySpecification.model_validate(invalid_units)
    scaled_units = {
        **invalid_units,
        "output_units": "MPa",
    }
    with pytest.raises(ValueError, match="canonical SI"):
        CapabilitySpecification.model_validate(scaled_units)

    source_store = _trusted_store(
        tmp_path / "source",
    )
    acquired = CapabilityAcquisitionLoop(
        source_store,
        oracle_attestations=_attestations(),
    ).acquire(
        _request(),
        _spec(formula="force / area", version="1.0.0", suffix="admitted"),
        _cases(),
    )
    assert acquired.installed is not None
    accepted = acquired.candidate.validation_checks[0]
    fabricated_check = CapabilityValidationCheck(
        case_id="case-fabricated-only",
        suite="acceptance",
        passed=True,
        observed_value_si=accepted.observed_value_si,
        expected_value_si=accepted.expected_value_si,
        oracle_id=accepted.oracle_id,
        oracle_hash=accepted.oracle_hash,
        acceptance_case_hash=accepted.acceptance_case_hash,
        oracle_attestation_hash=accepted.oracle_attestation_hash,
        oracle_kind=accepted.oracle_kind,
        independently_authored=True,
        independent_of_candidate=True,
        frozen_before_candidate=True,
    )
    fabricated = acquired.candidate.model_copy(
        update={
            "candidate_id": "candidate.fabricated-admission",
            "validation_checks": [fabricated_check],
            "candidate_hash": "f" * 64,
        }
    )
    target_store = _trusted_store(
        tmp_path / "target",
    )
    with pytest.raises(CapabilityAcquisitionError, match="host-issued"):
        target_store.install(fabricated)
    with pytest.raises(CapabilityAcquisitionError, match="invalid for this store"):
        target_store.install(
            acquired.candidate,
            admission_receipt=acquired.installed.admission_receipt,
        )

    # Even a model-copy bypass cannot separate stored validation hashes from
    # the candidate evidence during exact reload.
    candidate_payload = acquired.candidate.model_dump(mode="json")
    assert CapabilityCandidate.model_validate(candidate_payload) == acquired.candidate


def test_store_rejects_cross_project_tamper_hash_change_and_revocation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "capabilities"
    store = _trusted_store(root)
    acquired = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(),
    ).acquire(
        _request(),
        _spec(formula="force / area", version="1.0.0", suffix="secure"),
        _cases(),
    )
    assert acquired.installed is not None
    package_hash = acquired.installed.installed_package_hash

    with pytest.raises(CapabilityAcquisitionError, match="another project"):
        CapabilityPackageStore(root, project_id="project-other")
    with pytest.raises(CapabilityAcquisitionError, match="hash changed"):
        store.resolve("mechanics.axial-stress", expected_hash="f" * 64)

    package_path = (
        root
        / "packages"
        / "mechanics.axial-stress"
        / f"{package_hash}.json"
    )
    payload = json.loads(package_path.read_text(encoding="utf-8"))
    payload["specification"]["description"] = "tampered"
    package_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(Exception, match="hash|stale|binding"):
        store.resolve("mechanics.axial-stress", expected_hash=package_hash)

    # Restore exact bytes from the immutable in-memory record, then revoke.
    package_path.write_text(
        json.dumps(acquired.installed.model_dump(mode="json")),
        encoding="utf-8",
    )
    store.resolve("mechanics.axial-stress", expected_hash=package_hash)
    store.revoke("mechanics.axial-stress", reason="failed outside demonstrated scope")
    with pytest.raises(CapabilityAcquisitionError, match="not installed"):
        store.resolve("mechanics.axial-stress", expected_hash=package_hash)


class _OverlayExecutor:
    def __init__(
        self,
        overlay: ProjectCapabilityOverlay,
        package_hash: str,
    ) -> None:
        self.overlay = overlay
        self.package_hash = package_hash
        self.calls: list[str] = []

    def execute(
        self,
        node: EngineeringNodeSpec,
        *,
        dependency_results: Mapping[str, EngineeringNodeResult],
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> bytes:
        del scratch_dir
        cancellation.raise_if_requested()
        self.calls.append(node.node_id)
        if node.node_id == "unchanged-sibling":
            return b'{"mass_budget":"unchanged"}'
        assert set(dependency_results) == {"unchanged-sibling"}
        capability = self.overlay.resolve(
            "mechanics.axial-stress",
            expected_hash=self.package_hash,
        )
        result = capability.execute(node.inputs)
        return json.dumps(
            {"stress_pa": result.value},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")


def _graph_nodes(
    package_hash: str,
    *,
    force_n: float,
    area_mm2: float,
) -> tuple[EngineeringNodeSpec, ...]:
    common = {
        "tool_hash": "1" * 64,
        "policy_hash": "2" * 64,
        "prompt_hash": "3" * 64,
    }
    return (
        EngineeringNodeSpec(
            node_id="unchanged-sibling",
            plugin_hash="0" * 64,
            inputs={"budget": "retained"},
            **common,
        ),
        EngineeringNodeSpec(
            node_id="acquired-strength",
            plugin_hash=package_hash,
            dependencies=("unchanged-sibling",),
            inputs={
                "force": {
                    "value": force_n,
                    "units": "N",
                    "source_id": "held-out-force",
                },
                "area": {
                    "value": area_mm2,
                    "units": "mm^2",
                    "source_id": "held-out-net-section",
                },
            },
            **common,
        ),
    )


def test_restart_execution_reuses_unaffected_sibling_and_runs_acquired_node(
    tmp_path: Path,
) -> None:
    store_root = tmp_path / "capabilities"
    store = _trusted_store(
        store_root,
    )
    acquired = CapabilityAcquisitionLoop(
        store,
        oracle_attestations=_attestations(),
    ).acquire(
        _request(),
        _spec(formula="force / area", version="1.0.0", suffix="execution"),
        _cases(),
    )
    assert acquired.installed is not None
    package_hash = acquired.installed.installed_package_hash
    graph_root = tmp_path / "execution"

    first_executor = _OverlayExecutor(ProjectCapabilityOverlay(store), package_hash)
    first = EngineeringExecutionGraph(
        graph_root,
        first_executor,
        max_workers=2,
    ).run(_graph_nodes(package_hash, force_n=1000, area_mm2=100))
    assert first.executed_nodes == ("acquired-strength", "unchanged-sibling")

    # A fresh store, overlay, executor, and graph simulate process restart.
    reopened = CapabilityPackageStore(
        store_root,
        project_id="project-acquisition-test",
    )
    second_executor = _OverlayExecutor(
        ProjectCapabilityOverlay(reopened),
        package_hash,
    )
    second = EngineeringExecutionGraph(
        graph_root,
        second_executor,
        max_workers=2,
    ).run(_graph_nodes(package_hash, force_n=1000, area_mm2=100))
    assert second.reused_nodes == ("acquired-strength", "unchanged-sibling")
    assert second_executor.calls == []

    # A held-out input changes only the capability-dependent node.  The sibling
    # retains its exact cached evidence and the changed descendant reruns.
    third_executor = _OverlayExecutor(
        ProjectCapabilityOverlay(reopened),
        package_hash,
    )
    third = EngineeringExecutionGraph(
        graph_root,
        third_executor,
        max_workers=2,
    ).run(_graph_nodes(package_hash, force_n=1500, area_mm2=75))
    assert third.reused_nodes == ("unchanged-sibling",)
    assert third.executed_nodes == ("acquired-strength",)
    assert third_executor.calls == ["acquired-strength"]
