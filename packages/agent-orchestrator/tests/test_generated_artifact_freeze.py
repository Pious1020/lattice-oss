from __future__ import annotations

import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from generation_loop import ExecutionCancelled

from agent_orchestrator.generated_artifact_freeze import (
    GeneratedArtifactFreezeError,
    GeneratedArtifactFreezeGraph,
    GeneratedArtifactFreezeIdentity,
    OwnerPrivateArtifactStore,
)


def _hash(value: bytes | str) -> str:
    data = value.encode() if isinstance(value, str) else value
    return hashlib.sha256(data).hexdigest()


def _identity() -> GeneratedArtifactFreezeIdentity:
    return GeneratedArtifactFreezeIdentity(
        tool_hash=_hash("generated-cad-tool-v1"),
        policy_hash=_hash("untrusted-recipe-policy-v1"),
        prompt_hash=_hash("prompt-registry-v1"),
        plugin_hash=_hash("no-project-plugin"),
    )


def _inputs(tmp_path: Path) -> dict[str, object]:
    source = b"import cadquery as cq\ndef build(params):\n return cq.Workplane()\n"
    step = b"ISO-10303-21;fixture-step;END-ISO-10303-21;"
    stl = b"solid fixture\nendsolid fixture\n"
    run = tmp_path / "run"
    run.mkdir()
    step_path = run / "part.step"
    stl_path = run / "part.stl"
    step_path.write_bytes(step)
    stl_path.write_bytes(stl)
    return {
        "request_sha256": _hash("request"),
        "logical_source_path": "source/parts/generated_part.py",
        "source": source,
        "step_path": step_path,
        "step_sha256": _hash(step),
        "step_size": len(step),
        "stl_path": stl_path,
        "stl_sha256": _hash(stl),
        "stl_size": len(stl),
        "canonical_facts_sha256": _hash("canonical-facts"),
    }


def test_freeze_graph_revalidates_cas_and_reuses_exact_receipts(
    tmp_path: Path,
) -> None:
    store = OwnerPrivateArtifactStore(tmp_path / "cas")
    graph = GeneratedArtifactFreezeGraph(
        tmp_path / "graph",
        store,
        _identity(),
    )
    inputs = _inputs(tmp_path)

    first = graph.freeze(**inputs)
    second = graph.freeze(**inputs)

    assert first.executed_nodes == (
        "freeze.bundle",
        "freeze.source",
        "freeze.step",
        "freeze.stl",
    )
    assert second.executed_nodes == ()
    assert second.reused_nodes == first.executed_nodes
    assert second.bundle_sha256 == first.bundle_sha256
    assert second.graph_hash == first.graph_hash
    assert second.root_hash == first.root_hash
    assert store.read_bytes(second.source) == inputs["source"]
    assert store.read_bytes(second.step) == Path(inputs["step_path"]).read_bytes()
    assert store.read_bytes(second.stl) == Path(inputs["stl_path"]).read_bytes()

    checkpoint = (
        tmp_path / "graph" / "checkpoints" / "artifact-freeze.json"
    ).read_text(encoding="utf-8")
    assert str(inputs["step_path"]) not in checkpoint
    assert str(inputs["stl_path"]) not in checkpoint
    assert (inputs["source"]).decode() not in checkpoint


def test_missing_cas_object_invalidates_only_its_leaf_and_refreezes(
    tmp_path: Path,
) -> None:
    store = OwnerPrivateArtifactStore(tmp_path / "cas")
    graph = GeneratedArtifactFreezeGraph(
        tmp_path / "graph",
        store,
        _identity(),
    )
    inputs = _inputs(tmp_path)
    first = graph.freeze(**inputs)
    graph.freeze(**inputs)
    step_path = store.path_for(first.step)
    step_directory = step_path.parent
    os.chmod(step_directory, 0o700)
    step_path.unlink()
    step_directory.rmdir()

    repaired = graph.freeze(**inputs)

    assert repaired.executed_nodes == ("freeze.step",)
    assert repaired.reused_nodes == (
        "freeze.bundle",
        "freeze.source",
        "freeze.stl",
    )
    assert store.read_bytes(repaired.step) == Path(inputs["step_path"]).read_bytes()


def test_freeze_graph_cancellation_returns_no_artifact_result(
    tmp_path: Path,
) -> None:
    store = OwnerPrivateArtifactStore(tmp_path / "cas")
    graph = GeneratedArtifactFreezeGraph(
        tmp_path / "graph",
        store,
        _identity(),
    )
    inputs = _inputs(tmp_path)

    with pytest.raises(ExecutionCancelled):
        graph.freeze(**inputs, external_cancel=lambda: True)

    assert list((tmp_path / "cas" / "objects").iterdir()) == []


def test_cached_freeze_still_observes_external_cancel_and_deadline(
    tmp_path: Path,
) -> None:
    store = OwnerPrivateArtifactStore(tmp_path / "cas")
    graph = GeneratedArtifactFreezeGraph(
        tmp_path / "graph",
        store,
        _identity(),
    )
    inputs = _inputs(tmp_path)
    graph.freeze(**inputs)

    with pytest.raises(ExecutionCancelled):
        graph.freeze(**inputs, external_cancel=lambda: True)
    with pytest.raises(GeneratedArtifactFreezeError, match="deadline"):
        graph.freeze(**inputs, deadline=time.monotonic() - 1)


def test_store_rejects_symlinked_roots_and_artifact_inputs(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    linked_root = tmp_path / "linked-root"
    linked_root.symlink_to(target, target_is_directory=True)
    with pytest.raises(GeneratedArtifactFreezeError, match="symbolic link"):
        OwnerPrivateArtifactStore(linked_root)

    store = OwnerPrivateArtifactStore(tmp_path / "cas")
    payload = b"bounded-step"
    actual = tmp_path / "actual.step"
    actual.write_bytes(payload)
    linked = tmp_path / "linked.step"
    linked.symlink_to(actual)
    with pytest.raises(OSError):
        store.freeze_file(
            linked,
            expected_sha256=_hash(payload),
            expected_size=len(payload),
        )


def test_checkpoint_receipts_are_strict_json_without_raw_artifacts(
    tmp_path: Path,
) -> None:
    store = OwnerPrivateArtifactStore(tmp_path / "cas")
    graph = GeneratedArtifactFreezeGraph(
        tmp_path / "graph",
        store,
        _identity(),
    )
    inputs = _inputs(tmp_path)
    graph.freeze(**inputs)

    checkpoint = json.loads(
        (tmp_path / "graph" / "checkpoints" / "artifact-freeze.json").read_text(
            encoding="utf-8"
        )
    )
    serialized = json.dumps(checkpoint, sort_keys=True)
    assert "output_base64" in serialized
    assert "ISO-10303-21" not in serialized
    assert "cadquery" not in serialized


def test_store_concurrently_converges_on_one_immutable_object(
    tmp_path: Path,
) -> None:
    store = OwnerPrivateArtifactStore(tmp_path / "cas")
    payload = b"shared-generated-module-artifact"

    with ThreadPoolExecutor(max_workers=8) as pool:
        refs = tuple(
            pool.map(
                lambda _index: store.freeze_bytes(payload),
                range(32),
            )
        )

    assert len(set(refs)) == 1
    assert store.read_bytes(refs[0]) == payload
    assert [path.name for path in store.objects.iterdir()] == [_hash(payload)]
