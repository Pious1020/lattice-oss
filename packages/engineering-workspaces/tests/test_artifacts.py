from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

import engineering_workspaces.artifacts as artifact_module
from engineering_workspaces.artifacts import (
    ArtifactBatchItem,
    ArtifactError,
    ContentAddressedArtifactStore,
)


def _generated_cad_batch(
    *,
    generation: str = "ver-batch",
) -> tuple[ArtifactBatchItem, ...]:
    return (
        ArtifactBatchItem(
            kind="part_ir",
            media_type="application/json",
            content=b'{"verdict":"pass"}\n',
            generation=generation,
            suffix=".json",
        ),
        ArtifactBatchItem(
            kind="script",
            media_type="text/x-python",
            content=b"result = make_part()\n",
            generation=generation,
            suffix=".py",
        ),
        ArtifactBatchItem(
            kind="step",
            media_type="model/step",
            content=b"ISO-10303-21;batch fixture",
            generation=generation,
            suffix=".step",
        ),
        ArtifactBatchItem(
            kind="stl",
            media_type="model/stl",
            content=b"solid batch\nendsolid batch\n",
            generation=generation,
            suffix=".stl",
        ),
    )


def _batch_journals(root: Path) -> list[Path]:
    return sorted((root / artifact_module._TRANSACTION_DIRECTORY).glob("batch-*.json"))


def _batch_temporaries(root: Path) -> list[Path]:
    return sorted((root / artifact_module._TRANSACTION_DIRECTORY).glob(".batch-*.tmp"))


def test_batch_publication_is_atomic_content_addressed_restart_safe_and_idempotent(
    tmp_path,
) -> None:
    root = tmp_path / "artifacts"
    items = _generated_cad_batch()
    consumer = ContentAddressedArtifactStore(root)
    producer = ContentAddressedArtifactStore(root)

    refs = producer.publish_batch(items)

    assert len(refs) == len(items)
    assert len({ref.id for ref in refs}) == len(items)
    assert [ref.sha256 for ref in refs] == [
        hashlib.sha256(item.content).hexdigest() for item in items
    ]
    assert _batch_temporaries(root) == []
    journals = _batch_journals(root)
    assert len(journals) == 1
    assert list((root / artifact_module._METADATA_DIRECTORY).glob("*.json")) == []
    for item, ref in zip(items, refs, strict=True):
        resolved = consumer.resolve(
            ref.id,
            expected_sha256=ref.sha256,
            generation=ref.generation,
        )
        assert resolved.ref == ref
        assert consumer.read_bytes(ref) == item.content

    journal_stat = journals[0].stat()
    assert producer.publish_batch(items) == refs
    restarted = ContentAddressedArtifactStore(root)
    assert restarted.publish_batch(items) == refs
    assert _batch_journals(root) == journals
    assert journals[0].stat().st_ino == journal_stat.st_ino
    assert journals[0].stat().st_mtime_ns == journal_stat.st_mtime_ns


def test_batch_validates_exact_shape_capacity_and_bounds_before_mutation(
    tmp_path,
) -> None:
    root = tmp_path / "bounded"
    store = ContentAddressedArtifactStore(
        root,
        max_references=3,
        max_batch_items=4,
        max_batch_bytes=128,
    )
    items = _generated_cad_batch()
    before = sorted(path.relative_to(root) for path in root.rglob("*") if path.is_file())

    with pytest.raises(ArtifactError, match="reference index is exhausted"):
        store.publish_batch(items)
    with pytest.raises(ArtifactError, match="exact tuple"):
        store.publish_batch(list(items))  # type: ignore[arg-type]

    oversized = (
        ArtifactBatchItem(
            kind="one",
            media_type="application/octet-stream",
            content=b"1" * 65,
            generation="ver-bound",
            suffix=".bin",
        ),
        ArtifactBatchItem(
            kind="two",
            media_type="application/octet-stream",
            content=b"2" * 64,
            generation="ver-bound",
            suffix=".bin",
        ),
    )
    with pytest.raises(ArtifactError, match="batch content exceeded"):
        store.publish_batch(oversized)
    assert sorted(path.relative_to(root) for path in root.rglob("*") if path.is_file()) == before


def test_batch_stage_failure_and_cancellation_leave_no_active_references(
    tmp_path, monkeypatch
) -> None:
    for mode in ("failure", "cancellation"):
        root = tmp_path / mode
        store = ContentAddressedArtifactStore(root)
        items = _generated_cad_batch(generation=f"ver-{mode}")
        expected = tuple(item.ref for item in store._prepare_batch(items))

        if mode == "failure":
            original_stage = store._stage_batch_payload
            stage_calls = 0

            def fail_during_stage(item):
                nonlocal stage_calls
                stage_calls += 1
                if stage_calls == 3:
                    raise RuntimeError("injected staging failure")
                return original_stage(item)

            monkeypatch.setattr(store, "_stage_batch_payload", fail_during_stage)
            with pytest.raises(RuntimeError, match="injected staging failure"):
                store.publish_batch(items)
        else:
            cancellation_checks = 0

            def cancelled() -> bool:
                nonlocal cancellation_checks
                cancellation_checks += 1
                return cancellation_checks == 2

            with pytest.raises(ArtifactError, match="was cancelled"):
                store.publish_batch(items, cancelled=cancelled)

        assert _batch_journals(root) == []
        assert _batch_temporaries(root) == []
        assert list(root.glob("artifact-*")) == []
        restarted = ContentAddressedArtifactStore(root)
        for ref in expected:
            with pytest.raises(ArtifactError, match="unknown"):
                restarted.resolve(
                    ref.id,
                    expected_sha256=ref.sha256,
                    generation=ref.generation,
                )


def test_batch_commit_fsync_failure_rolls_back_all_references(tmp_path, monkeypatch) -> None:
    root = tmp_path / "artifacts"
    store = ContentAddressedArtifactStore(root)
    items = _generated_cad_batch()
    expected = tuple(item.ref for item in store._prepare_batch(items))
    original_fsync_directory = store._fsync_directory

    def fail_commit_fsync(path: Path, *, error: str) -> None:
        if error == "artifact transaction commit could not be made durable":
            raise ArtifactError("injected commit fsync failure")
        original_fsync_directory(path, error=error)

    monkeypatch.setattr(store, "_fsync_directory", fail_commit_fsync)
    with pytest.raises(ArtifactError, match="injected commit fsync failure"):
        store.publish_batch(items)

    assert _batch_journals(root) == []
    assert _batch_temporaries(root) == []
    assert list(root.glob("artifact-*")) == []
    restarted = ContentAddressedArtifactStore(root)
    for ref in expected:
        with pytest.raises(ArtifactError, match="unknown"):
            restarted.resolve(
                ref.id,
                expected_sha256=ref.sha256,
                generation=ref.generation,
            )


def test_restart_finishes_a_durable_linked_batch_commit(tmp_path, monkeypatch) -> None:
    root = tmp_path / "artifacts"
    store = ContentAddressedArtifactStore(root)
    items = _generated_cad_batch()

    def interrupt_committed_temp(*_args, **_kwargs) -> None:
        raise OSError("injected post-commit interruption")

    monkeypatch.setattr(
        store,
        "_cleanup_transaction_temp",
        interrupt_committed_temp,
    )
    refs = store.publish_batch(items)
    assert len(_batch_journals(root)) == 1
    assert len(_batch_temporaries(root)) == 1
    assert _batch_journals(root)[0].stat().st_nlink == 2

    restarted = ContentAddressedArtifactStore(root)

    assert _batch_temporaries(root) == []
    assert _batch_journals(root)[0].stat().st_nlink == 1
    for item, ref in zip(items, refs, strict=True):
        assert restarted.read_bytes(ref) == item.content


def test_restart_discards_uncommitted_payloads_and_allows_clean_retry(
    tmp_path,
) -> None:
    root = tmp_path / "artifacts"
    store = ContentAddressedArtifactStore(root)
    items = _generated_cad_batch()
    prepared = store._prepare_batch(items)
    assert store._stage_batch_payload(prepared[0]) is not None
    prepared[1].path.write_bytes(b"interrupted partial payload")
    prepared[1].path.chmod(0o600)
    assert list(root.glob("artifact-*"))

    restarted = ContentAddressedArtifactStore(root)

    assert list(root.glob("artifact-*")) == []
    refs = restarted.publish_batch(items)
    assert len(refs) == len(items)
    for item, ref in zip(items, refs, strict=True):
        assert restarted.read_bytes(ref) == item.content


def test_batch_cleanup_failure_does_not_mask_primary_error(tmp_path, monkeypatch) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    items = _generated_cad_batch()
    original_stage = store._stage_batch_payload
    stage_calls = 0

    def fail_during_stage(item):
        nonlocal stage_calls
        stage_calls += 1
        if stage_calls == 2:
            raise RuntimeError("primary staging failure")
        return original_stage(item)

    def fail_cleanup(_created) -> None:
        raise ArtifactError("injected cleanup failure")

    monkeypatch.setattr(store, "_stage_batch_payload", fail_during_stage)
    monkeypatch.setattr(store, "_unlink_created_file", fail_cleanup)

    with pytest.raises(RuntimeError, match="primary staging failure") as caught:
        store.publish_batch(items)

    assert any(
        "injected cleanup failure" in note for note in getattr(caught.value, "__notes__", ())
    )


def test_batch_recovery_rejects_journal_payload_and_link_tampering(
    tmp_path,
) -> None:
    journal_root = tmp_path / "journal"
    store = ContentAddressedArtifactStore(journal_root)
    store.publish_batch(_generated_cad_batch())
    journal = _batch_journals(journal_root)[0]
    record = json.loads(journal.read_text())
    record["record_sha256"] = "0" * 64
    journal.write_text(json.dumps(record))
    with pytest.raises(ArtifactError, match="transaction digest"):
        ContentAddressedArtifactStore(journal_root)

    payload_root = tmp_path / "payload"
    store = ContentAddressedArtifactStore(payload_root)
    refs = store.publish_batch(_generated_cad_batch(generation="ver-payload"))
    resolved = store.resolve(
        refs[2].id,
        expected_sha256=refs[2].sha256,
        generation=refs[2].generation,
    )
    resolved.path.write_bytes(b"tampered")
    with pytest.raises(ArtifactError, match="identity verification"):
        ContentAddressedArtifactStore(payload_root)

    hardlink_root = tmp_path / "hardlink"
    store = ContentAddressedArtifactStore(hardlink_root)
    store.publish_batch(_generated_cad_batch(generation="ver-hardlink"))
    (tmp_path / "journal-hardlink.json").hardlink_to(_batch_journals(hardlink_root)[0])
    with pytest.raises(ArtifactError, match="transaction identity is unsafe"):
        ContentAddressedArtifactStore(hardlink_root)

    symlink_root = tmp_path / "symlink"
    store = ContentAddressedArtifactStore(symlink_root)
    store.publish_batch(_generated_cad_batch(generation="ver-symlink"))
    journal = _batch_journals(symlink_root)[0]
    transaction_id = journal.stem
    (
        symlink_root / artifact_module._TRANSACTION_DIRECTORY / f".{transaction_id}.{'a' * 32}.tmp"
    ).symlink_to(journal)
    with pytest.raises(
        ArtifactError,
        match="interrupted artifact transaction is unsafe",
    ):
        ContentAddressedArtifactStore(symlink_root)


def test_content_addressed_store_publishes_and_resolves_without_public_paths(tmp_path) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    ref = store.publish_json(
        kind="stress_result",
        value={"converged": True, "max_stress_mpa": 60.0},
        generation="ver-0001",
    )

    assert set(ref.to_mapping()) == {
        "id",
        "kind",
        "media_type",
        "sha256",
        "size_bytes",
        "generation",
    }
    assert all("path" not in key for key in ref.to_mapping())
    resolved = store.resolve(
        ref.id,
        expected_sha256=ref.sha256,
        generation="ver-0001",
    )
    assert resolved.path.is_file()
    assert hashlib.sha256(store.read_bytes(ref)).hexdigest() == ref.sha256


def test_store_recovers_exact_reference_after_restart_and_publish_is_idempotent(tmp_path) -> None:
    root = tmp_path / "artifacts"
    first = ContentAddressedArtifactStore(root)
    ref = first.publish_bytes(
        kind="step",
        media_type="model/step",
        content=b"ISO-10303-21;durable fixture",
        generation="ver-restart",
        suffix=".step",
    )

    restarted = ContentAddressedArtifactStore(root)
    resolved = restarted.resolve(
        ref.id,
        expected_sha256=ref.sha256,
        generation=ref.generation,
    )
    assert resolved.ref == ref
    assert restarted.read_bytes(ref) == b"ISO-10303-21;durable fixture"
    assert (
        restarted.publish_bytes(
            kind="step",
            media_type="model/step",
            content=b"ISO-10303-21;durable fixture",
            generation="ver-restart",
            suffix=".step",
        )
        == ref
    )
    metadata = root / artifact_module._METADATA_DIRECTORY
    assert [path.name for path in metadata.glob("*.json")] == [f"{ref.id}.json"]


def test_open_consumer_recovers_reference_published_by_a_second_store(tmp_path) -> None:
    root = tmp_path / "artifacts"
    consumer = ContentAddressedArtifactStore(root)
    producer = ContentAddressedArtifactStore(root)
    content = b"ISO-10303-21;late durable fixture"
    ref = producer.publish_bytes(
        kind="step",
        media_type="model/step",
        content=content,
        generation="ver-shared",
        suffix=".step",
    )

    resolved = consumer.resolve(
        ref.id,
        expected_sha256=ref.sha256,
        generation=ref.generation,
    )

    assert resolved.ref == ref
    assert consumer.read_bytes(ref) == content


def _metadata_path(root: Path, artifact_id: str) -> Path:
    return root / artifact_module._METADATA_DIRECTORY / f"{artifact_id}.json"


def _rewrite_metadata(path: Path, mutator) -> None:
    record = json.loads(path.read_text())
    mutator(record)
    body = {key: record[key] for key in ("ref", "schema", "suffix")}
    record["record_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    path.write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")


class _ChangedStat:
    def __init__(self, value: os.stat_result, changes: dict[str, int | float]) -> None:
        self._value = value
        self._changes = changes

    def __getattr__(self, name: str):
        value = getattr(self._value, name)
        if name in self._changes:
            return value + self._changes[name]
        return value


def _fstat_with_paired_change(original_fstat, **changes: int | float):
    calls = 0

    def changed_fstat(descriptor: int):
        nonlocal calls
        value = original_fstat(descriptor)
        changed = _ChangedStat(value, changes) if calls % 2 else value
        calls += 1
        return changed

    return changed_fstat


def test_metadata_read_allows_atime_drift_but_rejects_metadata_mutation(
    tmp_path, monkeypatch
) -> None:
    root = tmp_path / "metadata-stat"
    store = ContentAddressedArtifactStore(root)
    ref = store.publish_bytes(
        kind="report",
        media_type="application/json",
        content=b"{}\n",
        generation="ver-stat",
        suffix=".json",
    )
    metadata = _metadata_path(root, ref.id)
    original_fstat = os.fstat

    monkeypatch.setattr(
        artifact_module.os,
        "fstat",
        _fstat_with_paired_change(
            original_fstat,
            st_atime=1.0,
            st_atime_ns=1_000_000_000,
        ),
    )
    recovered_ref, recovered_path = store._read_metadata(metadata, expected_id=ref.id)
    assert recovered_ref == ref
    assert (
        recovered_path
        == store.resolve(ref.id, expected_sha256=ref.sha256, generation=ref.generation).path
    )

    monkeypatch.setattr(artifact_module.os, "fstat", original_fstat)
    monkeypatch.setattr(
        artifact_module.os,
        "fstat",
        _fstat_with_paired_change(original_fstat, st_mtime_ns=1),
    )
    with pytest.raises(ArtifactError, match="metadata changed while being read"):
        store._read_metadata(metadata, expected_id=ref.id)


def test_import_allows_atime_drift_but_rejects_source_mutation(tmp_path, monkeypatch) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    source = tmp_path / "source.step"
    content = b"ISO-10303-21;stable source"
    source.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    original_fstat = os.fstat

    monkeypatch.setattr(
        artifact_module.os,
        "fstat",
        _fstat_with_paired_change(
            original_fstat,
            st_atime=1.0,
            st_atime_ns=1_000_000_000,
        ),
    )
    ref = store.import_file(
        source,
        kind="step",
        media_type="model/step",
        generation="ver-stat",
        expected_sha256=digest,
        suffix=".step",
    )
    assert ref.sha256 == digest

    monkeypatch.setattr(artifact_module.os, "fstat", original_fstat)
    monkeypatch.setattr(
        artifact_module.os,
        "fstat",
        _fstat_with_paired_change(original_fstat, st_mtime_ns=1),
    )
    with pytest.raises(ArtifactError, match="source changed while being imported"):
        store.import_file(
            source,
            kind="step",
            media_type="model/step",
            generation="ver-stat",
            expected_sha256=digest,
            suffix=".step",
        )


def test_verified_read_allows_atime_drift_but_rejects_payload_mutation(
    tmp_path, monkeypatch
) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    content = b"stable artifact payload"
    ref = store.publish_bytes(
        kind="result",
        media_type="application/octet-stream",
        content=content,
        generation="ver-stat",
        suffix=".bin",
    )
    original_fstat = os.fstat

    monkeypatch.setattr(
        artifact_module.os,
        "fstat",
        _fstat_with_paired_change(
            original_fstat,
            st_atime=1.0,
            st_atime_ns=1_000_000_000,
        ),
    )
    assert store.read_bytes(ref) == content

    monkeypatch.setattr(artifact_module.os, "fstat", original_fstat)
    monkeypatch.setattr(
        artifact_module.os,
        "fstat",
        _fstat_with_paired_change(original_fstat, st_mtime_ns=1),
    )
    with pytest.raises(ArtifactError, match="identity verification"):
        store.read_bytes(ref)


def test_recovery_rejects_payload_and_metadata_tampering(tmp_path) -> None:
    payload_root = tmp_path / "payload-tamper"
    store = ContentAddressedArtifactStore(payload_root)
    ref = store.publish_bytes(
        kind="mesh",
        media_type="model/stl",
        content=b"solid fixture\nendsolid fixture\n",
        generation="ver-0001",
        suffix=".stl",
    )
    resolved = store.resolve(ref.id, expected_sha256=ref.sha256, generation=ref.generation)
    resolved.path.write_bytes(b"tampered")
    with pytest.raises(ArtifactError, match="identity verification"):
        ContentAddressedArtifactStore(payload_root)

    metadata_root = tmp_path / "metadata-tamper"
    store = ContentAddressedArtifactStore(metadata_root)
    ref = store.publish_bytes(
        kind="mesh",
        media_type="model/stl",
        content=b"solid intact\nendsolid intact\n",
        generation="ver-0001",
        suffix=".stl",
    )
    metadata = _metadata_path(metadata_root, ref.id)
    record = json.loads(metadata.read_text())
    record["record_sha256"] = "0" * 64
    metadata.write_text(json.dumps(record))
    with pytest.raises(ArtifactError, match="digest"):
        ContentAddressedArtifactStore(metadata_root)


def test_recovery_rejects_forged_traversal_and_identifier_metadata(tmp_path) -> None:
    root = tmp_path / "artifacts"
    store = ContentAddressedArtifactStore(root)
    ref = store.publish_bytes(
        kind="report",
        media_type="application/json",
        content=b"{}\n",
        generation="ver-0001",
        suffix=".json",
    )
    metadata = _metadata_path(root, ref.id)

    _rewrite_metadata(metadata, lambda record: record.__setitem__("suffix", "../../secret"))
    with pytest.raises(ArtifactError, match="suffix"):
        ContentAddressedArtifactStore(root)

    # Restore a valid record, then forge the public identifier while recomputing the
    # unkeyed record digest. Recovery still derives and checks the identifier itself.
    metadata.write_bytes(
        artifact_module.ContentAddressedArtifactStore._metadata_bytes(ref, ".json")
    )
    _rewrite_metadata(
        metadata, lambda record: record["ref"].__setitem__("id", "artifact-" + "0" * 24)
    )
    with pytest.raises(ArtifactError, match="identifier binding"):
        ContentAddressedArtifactStore(root)


def test_recovery_ignores_only_bounded_interrupted_metadata_and_keeps_valid_entries(
    tmp_path,
) -> None:
    root = tmp_path / "artifacts"
    store = ContentAddressedArtifactStore(root)
    ref = store.publish_bytes(
        kind="png",
        media_type="image/png",
        content=b"png-fixture",
        generation="ver-0001",
        suffix=".png",
    )
    metadata_root = root / artifact_module._METADATA_DIRECTORY
    interrupted = metadata_root / f".{ref.id}.{'a' * 32}.tmp"
    interrupted.write_bytes(b'{"partial":')
    interrupted.chmod(0o600)

    restarted = ContentAddressedArtifactStore(root)
    assert restarted.read_bytes(ref) == b"png-fixture"

    interrupted.unlink()
    outside = tmp_path / "outside-metadata"
    outside.write_bytes(b"not store metadata")
    interrupted.symlink_to(outside)
    with pytest.raises(ArtifactError, match="interrupted artifact metadata is unsafe"):
        ContentAddressedArtifactStore(root)

    interrupted.unlink()
    (metadata_root / "unexpected.tmp").write_bytes(b"ignored-by-nothing")
    with pytest.raises(ArtifactError, match="unexpected entry"):
        ContentAddressedArtifactStore(root)


def test_reference_index_bounds_and_metadata_identity_fail_closed(tmp_path) -> None:
    root = tmp_path / "bounded"
    store = ContentAddressedArtifactStore(root, max_references=1)
    ref = store.publish_bytes(
        kind="first",
        media_type="application/octet-stream",
        content=b"first",
        generation="ver-0001",
        suffix=".bin",
    )
    with pytest.raises(ArtifactError, match="exhausted"):
        store.publish_bytes(
            kind="second",
            media_type="application/octet-stream",
            content=b"second",
            generation="ver-0001",
            suffix=".bin",
        )
    assert (
        store.publish_bytes(
            kind="first",
            media_type="application/octet-stream",
            content=b"first",
            generation="ver-0001",
            suffix=".bin",
        )
        == ref
    )

    metadata = _metadata_path(root, ref.id)
    metadata.write_bytes(b"{" + b" " * artifact_module.MAX_REFERENCE_METADATA_BYTES + b"}")
    with pytest.raises(ArtifactError, match="byte bound"):
        ContentAddressedArtifactStore(root)

    exhausted_root = tmp_path / "recovery-exhausted"
    unbounded_store = ContentAddressedArtifactStore(exhausted_root)
    for kind in ("first", "second"):
        unbounded_store.publish_bytes(
            kind=kind,
            media_type="application/octet-stream",
            content=kind.encode(),
            generation="ver-0001",
            suffix=".bin",
        )
    with pytest.raises(ArtifactError, match="exhausted"):
        ContentAddressedArtifactStore(exhausted_root, max_references=1)

    hardlink_root = tmp_path / "hardlink-metadata"
    store = ContentAddressedArtifactStore(hardlink_root)
    ref = store.publish_bytes(
        kind="first",
        media_type="application/octet-stream",
        content=b"first",
        generation="ver-0001",
        suffix=".bin",
    )
    metadata = _metadata_path(hardlink_root, ref.id)
    (tmp_path / "metadata-hardlink.json").hardlink_to(metadata)
    with pytest.raises(ArtifactError, match="identity is unsafe"):
        ContentAddressedArtifactStore(hardlink_root)


def test_store_rejects_hash_generation_symlink_hardlink_and_mutation(tmp_path) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    source = tmp_path / "source.step"
    source.write_bytes(b"ISO-10303-21;fixture")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    with pytest.raises(ArtifactError, match="hash"):
        store.import_file(
            source,
            kind="step",
            media_type="model/step",
            generation="ver-0001",
            expected_sha256="0" * 64,
            suffix=".step",
        )

    symlink = tmp_path / "alias.step"
    symlink.symlink_to(source)
    with pytest.raises(ArtifactError, match="symlink"):
        store.import_file(
            symlink,
            kind="step",
            media_type="model/step",
            generation="ver-0001",
            expected_sha256=digest,
            suffix=".step",
        )

    hardlink = tmp_path / "hard.step"
    hardlink.hardlink_to(source)
    with pytest.raises(ArtifactError, match="unique"):
        store.import_file(
            source,
            kind="step",
            media_type="model/step",
            generation="ver-0001",
            expected_sha256=digest,
            suffix=".step",
        )


def test_store_rejects_unknown_or_stale_binding(tmp_path) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    ref = store.publish_bytes(
        kind="png",
        media_type="image/png",
        content=b"png-fixture",
        generation="ver-0001",
        suffix=".png",
    )
    with pytest.raises(ArtifactError, match="unknown"):
        store.resolve("artifact-unknown", expected_sha256=ref.sha256, generation="ver-0001")
    with pytest.raises(ArtifactError, match="generation"):
        store.resolve(ref.id, expected_sha256=ref.sha256, generation="ver-0002")


def test_store_rejects_existing_group_world_writable_or_foreign_owned_root(
    tmp_path, monkeypatch
) -> None:
    root = tmp_path / "unsafe-permissions"
    root.mkdir(mode=0o700)
    root.chmod(0o777)
    with pytest.raises(ArtifactError, match="group/world writable"):
        ContentAddressedArtifactStore(root)

    root.chmod(0o700)
    owner = os.lstat(root).st_uid
    monkeypatch.setattr(artifact_module.os, "geteuid", lambda: owner + 1)
    with pytest.raises(ArtifactError, match="owned"):
        ContentAddressedArtifactStore(root)


def test_read_bytes_rejects_identity_change_during_path_swap(tmp_path, monkeypatch) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    content = b"verified artifact bytes"
    ref = store.publish_bytes(
        kind="result",
        media_type="application/octet-stream",
        content=content,
        generation="ver-0001",
        suffix=".bin",
    )
    resolved = store.resolve(ref.id, expected_sha256=ref.sha256, generation=ref.generation)
    secret = tmp_path / "secret.bin"
    secret.write_bytes(b"secret host bytes")
    original_read = artifact_module.os.read
    swapped = False

    def swap_after_open(descriptor: int, count: int) -> bytes:
        nonlocal swapped
        chunk = original_read(descriptor, count)
        if not swapped:
            swapped = True
            moved = resolved.path.with_name("moved-artifact.bin")
            os.replace(resolved.path, moved)
            resolved.path.symlink_to(secret)
        return chunk

    monkeypatch.setattr(artifact_module.os, "read", swap_after_open)
    with pytest.raises(ArtifactError, match="identity verification"):
        store.read_bytes(ref)
    assert resolved.path.is_symlink()
