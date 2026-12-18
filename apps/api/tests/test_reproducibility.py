from __future__ import annotations

import hashlib
import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api import main
from api.admission import Submission
from api.reproducibility import (
    build_identity,
    build_seal,
    sha256_json,
    step_reproducibility_sha256,
    validate_seal,
)

os.environ["LATTICE_API_SYNC"] = "1"


def _identity(**changes):
    source_manifest = [{"path": "planner.py", "sha256": "1" * 64}]
    values = {
        "prompt": "Create  a\n deterministic enclosure",
        "structured_inputs": {
            "params": {"pcb_x_mm": 61.0, "pcb_y_mm": 43.0},
            "product_family": "electronics_enclosure",
        },
        "model": {
            "provider": "keyless_deterministic",
            "model_id": "lattice.electronics_enclosure.intake",
            "model_version": "planner-v1",
        },
        "system_prompt_sha256": hashlib.sha256(b"no-system-prompt").hexdigest(),
        "tool_schema_sha256": hashlib.sha256(b"schema-v1").hexdigest(),
        "sampling_parameters": {"seed": 0, "temperature": 0, "top_p": 1},
        "code_revision": {
            "declared_revision": "revision-a",
            "source_manifest": source_manifest,
            "source_manifest_sha256": sha256_json(source_manifest),
        },
        "cad_kernel": {"cadquery": "2.8.0", "cadquery-ocp": "7.9.3.1.1"},
    }
    values.update(changes)
    return build_identity(**values)


def _step(*, timestamp: str, x: str = "0.") -> bytes:
    return (
        "ISO-10303-21;\n"
        "HEADER;\n"
        f"FILE_NAME('part.step','{timestamp}',('Author'),('Org'),'OCCT','OCCT','');\n"
        "ENDSEC;\n"
        "DATA;\n"
        f"#1=CARTESIAN_POINT('',({x},0.,0.));\n"
        "ENDSEC;\n"
        "END-ISO-10303-21;\n"
    ).encode("ascii")


def test_identity_normalizes_prompt_but_changes_for_execution_contract() -> None:
    reference = _identity()
    normalized = _identity(prompt="Create a deterministic enclosure")
    assert normalized["identity_sha256"] == reference["identity_sha256"]

    mutations = (
        {"model": {**reference["contract"]["model"], "model_version": "planner-v2"}},
        {"sampling_parameters": {"seed": 1, "temperature": 0, "top_p": 1}},
        {"code_revision": {**reference["contract"]["code_revision"], "declared_revision": "revision-b"}},
        {"cad_kernel": {"cadquery": "2.8.0", "cadquery-ocp": "7.10.0"}},
        {"structured_inputs": {"params": {"pcb_x_mm": 62.0}, "product_family": "electronics_enclosure"}},
    )
    for mutation in mutations:
        assert _identity(**mutation)["identity_sha256"] != reference["identity_sha256"]


def test_step_reproducibility_digest_excludes_only_timestamp() -> None:
    first = _step(timestamp="2026-07-28T23:00:00")
    second = _step(timestamp="2026-07-28T23:00:01")
    changed = _step(timestamp="2026-07-28T23:00:01", x="1.")
    first_raw = hashlib.sha256(first).hexdigest()
    second_raw = hashlib.sha256(second).hexdigest()
    changed_raw = hashlib.sha256(changed).hexdigest()

    assert first_raw != second_raw
    assert step_reproducibility_sha256(
        first, raw_sha256=first_raw
    ) == step_reproducibility_sha256(second, raw_sha256=second_raw)
    assert step_reproducibility_sha256(
        changed, raw_sha256=changed_raw
    ) != step_reproducibility_sha256(first, raw_sha256=first_raw)
    assert hashlib.sha256(first).hexdigest() == first_raw


def test_terminal_output_digest_ignores_step_timestamp_but_seal_keeps_raw_bytes(
    tmp_path: Path,
) -> None:
    identity = _identity()
    seals = []
    raw_hashes = []
    for index, timestamp in enumerate(
        ("2026-07-28T23:00:00", "2026-07-28T23:00:01")
    ):
        root = tmp_path / str(index)
        root.mkdir()
        step = _step(timestamp=timestamp)
        stl = b"identical canonical STL geometry"
        (root / "part.step").write_bytes(step)
        (root / "part.stl").write_bytes(stl)
        step_hash = hashlib.sha256(step).hexdigest()
        raw_hashes.append(step_hash)
        entities = [
            SimpleNamespace(
                type="component",
                model_dump=lambda *, mode: {
                    "id": "cmp-enclosure",
                    "type": "component",
                    "kind": "generated",
                },
            ),
            SimpleNamespace(
                id="art-step",
                type="artifact",
                stale=False,
                kind="step",
                path="part.step",
                sha256=step_hash,
            ),
            SimpleNamespace(
                id="art-stl",
                type="artifact",
                stale=False,
                kind="stl",
                path="part.stl",
                sha256=hashlib.sha256(stl).hexdigest(),
            ),
        ]
        seals.append(
            main._terminal_reproducibility_seal(
                run_dir=root,
                generation="ver-0007",
                entities=entities,
                identity=identity,
            )
        )

    assert raw_hashes[0] != raw_hashes[1]
    assert seals[0]["seal_sha256"] != seals[1]["seal_sha256"]
    assert (
        seals[0]["reproducibility_output_sha256"]
        == seals[1]["reproducibility_output_sha256"]
    )


def test_replay_revalidates_sealed_state_and_artifact_bytes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from api.jobs import JobStore
    from design_state import Artifact, Project, StateStore

    run_dir = tmp_path / "api-sealed-run"
    run_dir.mkdir()
    step = _step(timestamp="2026-07-28T23:00:00")
    stl = b"sealed STL geometry"
    (run_dir / "part.step").write_bytes(step)
    (run_dir / "part.stl").write_bytes(stl)
    entities = [
        Project(
            id="prj-sealed",
            title="Sealed enclosure",
            created_at="2026-07-28T23:00:00Z",
            job_class="electronics_enclosure",
        ),
        Artifact(
            id="art-step",
            run="run-sealed",
            kind="step",
            path="part.step",
            sha256=hashlib.sha256(step).hexdigest(),
        ),
        Artifact(
            id="art-stl",
            run="run-sealed",
            kind="stl",
            path="part.stl",
            sha256=hashlib.sha256(stl).hexdigest(),
        ),
    ]
    state = StateStore(run_dir / "state")
    version = state.commit(
        "sealed deterministic enclosure",
        changed=[entity.id for entity in entities],
        expected_parent=None,
        staged_entities=entities,
    )
    identity = _identity()
    committed_entities = state.verify_generation(version.id)
    seal = main._terminal_reproducibility_seal(
        run_dir=run_dir,
        generation=version.id,
        entities=committed_entities,
        identity=identity,
    )
    store = JobStore(tmp_path / "index.json")
    store.put(
        "sealed-run",
        {
            "id": "sealed-run",
            "status": "finished",
            "passed": True,
            "run_dir": str(run_dir),
            "generation": version.id,
            "reproducibility_identity": identity,
            "reproducibility_identity_sha256": identity["identity_sha256"],
            "reproducibility_replay_count": 0,
            "reproducibility_seal": seal,
            "reproducibility_seal_sha256": seal["seal_sha256"],
            "reproducibility_output_sha256": seal[
                "reproducibility_output_sha256"
            ],
            "reproducibility_limits": identity["contract"]["limits"],
        },
    )
    monkeypatch.setattr(main, "STORE", store)
    record = store.get("sealed-run")
    assert record is not None
    restored_seal = main._terminal_reproducibility_seal(
        run_dir=run_dir,
        generation=version.id,
        entities=committed_entities,
        identity=identity,
    )
    assert restored_seal == seal
    assert main._validated_reproducible_run(
        record,
        expected_identity_sha256=identity["identity_sha256"],
    )

    (run_dir / "part.stl").write_bytes(b"changed STL geometry")
    assert not main._validated_reproducible_run(
        record,
        expected_identity_sha256=identity["identity_sha256"],
    )


def test_seal_rejects_changed_plan_source_or_artifact() -> None:
    identity = _identity()
    seal = build_seal(
        identity=identity,
        generation="ver-0007",
        plan_records=({"id": "part-1", "sha256": "a" * 64},),
        source_bindings=({"path": "source.py", "sha256": "b" * 64},),
        artifacts=({"kind": "stl", "raw_sha256": "c" * 64},),
    )
    assert validate_seal(
        seal, identity_sha256=identity["identity_sha256"]
    )["seal_sha256"] == seal["seal_sha256"]

    for field in ("plan_records", "source_bindings", "artifacts"):
        changed = deepcopy(seal)
        changed[field][0]["sha256"] = "d" * 64
        with pytest.raises(ValueError, match="seal binding"):
            validate_seal(changed, identity_sha256=identity["identity_sha256"])


def test_transport_idempotency_cannot_replay_a_changed_product_identity() -> None:
    transport = "a" * 64
    first = main._bind_reproducibility_fingerprint(transport, "b" * 64)
    repeated = main._bind_reproducibility_fingerprint(transport, "b" * 64)
    changed = main._bind_reproducibility_fingerprint(transport, "c" * 64)

    assert first == repeated
    assert changed != first
    assert main._bind_reproducibility_fingerprint(None, "b" * 64) is None


def test_keyless_enclosure_identity_replays_only_an_exact_sealed_match(
    monkeypatch,
) -> None:
    brief = main.BriefRequest(
        product_family="electronics_enclosure",
        text="Reproducibility fixture enclosure 91f0c5",
        params={
            "pcb_x_mm": 61.0,
            "pcb_y_mm": 43.0,
            "wall_thickness_mm": 2.4,
        },
    )
    identity = main._brief_reproducibility_identity(
        brief,
        family="electronics_enclosure",
        inputs=[],
        reference_bindings=[],
    )
    equivalent = brief.model_copy(
        update={"text": " Reproducibility   fixture\n enclosure 91f0c5 "}
    )
    equivalent_identity = main._brief_reproducibility_identity(
        equivalent,
        family="electronics_enclosure",
        inputs=[],
        reference_bindings=[],
    )
    changed = brief.model_copy(
        update={"params": {**brief.params, "wall_thickness_mm": 2.5}}
    )
    changed_identity = main._brief_reproducibility_identity(
        changed,
        family="electronics_enclosure",
        inputs=[],
        reference_bindings=[],
    )

    assert identity["identity_sha256"] == equivalent_identity["identity_sha256"]
    assert identity["contract"]["model"]["provider"] == "keyless_deterministic"
    assert identity["identity_sha256"] != changed_identity["identity_sha256"]

    built: list[str] = []

    def prior(_request, candidate):
        if candidate["identity_sha256"] == identity["identity_sha256"]:
            return Submission("sealed-enclosure", repeated=True), "sealed"
        return None

    def submit(
        _request,
        *,
        run_id,
        record,
        target,
        args,
        reproducibility_identity_sha256,
    ):
        assert reproducibility_identity_sha256 == changed_identity[
            "identity_sha256"
        ]
        assert record["reproducibility_identity_sha256"] == changed_identity[
            "identity_sha256"
        ]
        assert callable(target)
        assert args == ()
        return Submission(run_id)

    def builder(run_id):
        built.append(run_id)
        return ({"example": "electronics_enclosure"}, lambda: None, ())

    monkeypatch.setattr(main, "_prior_reproducible_submission", prior)
    monkeypatch.setattr(main, "_submit_job", submit)

    replay = main._admit_reproducible_run(object(), identity, builder)
    assert replay == {
        "run_id": "sealed-enclosure",
        "reproducibility_identity_sha256": identity["identity_sha256"],
        "replayed": True,
        "replay_kind": "sealed",
    }
    assert built == []

    fresh = main._admit_reproducible_run(object(), changed_identity, builder)
    assert fresh["replayed"] is False
    assert fresh["replay_kind"] == "new"
    assert len(built) == 1


def test_completed_keyless_enclosure_replays_sealed_plan_and_source(
    monkeypatch,
) -> None:
    request = {
        "brief": {
            "product_family": "electronics_enclosure",
            "text": "Sealed reproducibility enclosure 6cc170",
            "params": {
                "pcb_x_mm": 63.0,
                "pcb_y_mm": 41.0,
                "wall_thickness_mm": 2.5,
            },
        }
    }
    with TestClient(main.app) as client:
        first = client.post("/runs", json=request)
        assert first.status_code == 202, first.text
        first_body = first.json()
        assert first_body["replayed"] is False
        run_id = first_body["run_id"]
        projection = client.get(f"/runs/{run_id}").json()
        assert projection["status"] == "finished", projection
        assert projection["passed"] is True, projection.get("failures")
        assert len(projection["reproducibility_seal_sha256"]) == 64
        assert len(projection["reproducibility_output_sha256"]) == 64

        internal = main.STORE.get(run_id)
        assert internal is not None
        seal = internal["reproducibility_seal"]
        assert seal["plan_records"]
        assert seal["source_bindings"]
        step_artifacts = [
            item for item in seal["artifacts"] if item["kind"] == "step"
        ]
        assert step_artifacts
        assert any(
            item["raw_sha256"] != item["reproducibility_sha256"]
            for item in step_artifacts
        )

        original_execute = main._execute_brief

        def reject_reexecution(*_args, **_kwargs):
            raise AssertionError("sealed replay re-entered the execution pipeline")

        monkeypatch.setattr(main, "_execute_brief", reject_reexecution)
        equivalent = deepcopy(request)
        equivalent["brief"]["text"] = " Sealed  reproducibility\n enclosure 6cc170 "
        replay = client.post("/runs", json=equivalent)
        assert replay.status_code == 202, replay.text
        replay_body = replay.json()
        assert replay_body["run_id"] == run_id
        assert replay_body["replayed"] is True
        assert replay_body["replay_kind"] == "sealed"
        assert main.STORE.get(run_id)["reproducibility_replay_count"] == 1

        monkeypatch.setattr(main, "_execute_brief", original_execute)
        changed = deepcopy(request)
        changed["brief"]["params"]["wall_thickness_mm"] = 2.6
        fresh = client.post("/runs", json=changed)
        assert fresh.status_code == 202, fresh.text
        fresh_body = fresh.json()
        assert fresh_body["replayed"] is False
        assert fresh_body["run_id"] != run_id
        assert (
            fresh_body["reproducibility_identity_sha256"]
            != first_body["reproducibility_identity_sha256"]
        )


def test_identity_envelope_is_content_addressed() -> None:
    identity = _identity()
    assert identity["identity_sha256"] == sha256_json(identity["contract"])
