"""Pinned universal-project persistence and lifecycle command API."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from agent_orchestrator import LifecycleCriterionEvaluation  # noqa: E402
from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_planner import UniversalPlanner  # noqa: E402
from design_state import LifecycleStage, StateStore  # noqa: E402


CREATED = "2026-07-26T12:00:00Z"
EVALUATOR_TRUST_ROOT_ID = "fixture.lifecycle-evaluator-root"
EVALUATOR_ISSUER_ID = "fixture.lifecycle-evaluator"
EVALUATOR_TRUST_KEY = hashlib.sha256(
    b"lattice-api-provider-free-lifecycle-evaluator-v1"
).digest()


def _canonical_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _new_store(tmp_path: Path, monkeypatch) -> JobStore:
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    return store


def _seed_universal_run(
    tmp_path: Path,
    monkeypatch,
) -> tuple[JobStore, str, Path, dict]:
    store = _new_store(tmp_path, monkeypatch)
    run_id = "universal-api-fixture"
    run_root = store.path.parent / f"api-{run_id}"
    universal_state = UniversalPlanner().plan(
        "Create a serviceable mechanical system for a 2 kN weather-exposed duty.",
        use_model=False,
        created_at=CREATED,
    )
    fields = main._persist_universal_design(run_root, universal_state)
    store.put(
        run_id,
        {
            "id": run_id,
            "example": "provider_free_universal_fixture",
            "status": "finished",
            "intake_kind": "brief",
            "run_dir": str(run_root),
            **fields,
        },
    )
    return store, run_id, run_root, fields


def _command(
    document: dict,
    generation: str,
    *,
    command_id: str,
    requested_at: str,
    trust_key: bytes = EVALUATOR_TRUST_KEY,
) -> dict:
    program = document["engineering_program"]
    active = next(
        checkpoint
        for checkpoint in program["lifecycle_checkpoints"]
        if checkpoint["status"] not in {"completed", "not_applicable"}
    )
    output_record_by_stage = {
        "need": program["need"],
        "stakeholder_requirements": program["stakeholders"][0],
    }
    output_record = output_record_by_stage[active["stage"]]
    output_hashes = {output_record["id"]: _canonical_hash(output_record)}
    evaluations = [
        LifecycleCriterionEvaluation.signed(
            trust_key=trust_key,
            evaluation_id=f"evaluation-{command_id}-{index}",
            checkpoint_id=active["id"],
            stage=LifecycleStage(active["stage"]),
            criterion=criterion,
            trust_root_id=EVALUATOR_TRUST_ROOT_ID,
            issuer_id=EVALUATOR_ISSUER_ID,
            evaluator_id="fixture.structural-stage-review",
            evaluator_version="1.0.0",
            status="satisfied",
            parent_revision_id=document["spec"]["revision_id"],
            parent_state_hash=document["state_hash"],
            output_record_hashes=output_hashes,
            evaluation_method=(
                "Provider-free fixture review of the exact current stage record."
            ),
            summary="The fixture evaluator accepted the bound structural record.",
        ).model_dump(mode="json")
        for index, criterion in enumerate(active["exit_criteria"], start=1)
    ]
    return {
        "expected_generation": generation,
        "command_id": command_id,
        "expected_revision_id": document["spec"]["revision_id"],
        "expected_state_hash": document["state_hash"],
        "stage": active["stage"],
        "actor": "provider-free-api-test",
        "requested_at": requested_at,
        "concise_rationale": (
            f"Checkpointed {active['stage']} against canonical project records."
        ),
        "output_record_ids": [output_record["id"]],
        "criterion_evaluations": evaluations,
    }


def test_universal_get_uses_verified_pinned_generation_not_mutable_head(
    tmp_path,
    monkeypatch,
) -> None:
    store, run_id, run_root, fields = _seed_universal_run(tmp_path, monkeypatch)
    project_id = fields["universal_project_id"]
    mutable = run_root / "state" / "entities" / f"{project_id}.json"
    mutable.write_text("{}", encoding="utf-8")

    with TestClient(main.app) as client:
        response = client.get(f"/runs/{run_id}/universal")
        assert response.status_code == 200, response.text
        assert response.json()["state_hash"] == fields["universal_state_hash"]

        public = client.get(f"/runs/{run_id}").json()
        status = client.get(f"/runs/{run_id}/status").json()
        for projection in (public, status):
            assert projection["universal_generation"] == fields["universal_generation"]
            assert projection["universal_revision_id"] == fields["universal_revision_id"]
            assert projection["universal_active_stage"] == "need"
            assert projection["universal_total_stage_count"] == 15
            assert projection["universal_release_authority"] == "ApprovalGateService"
            assert (
                "immutable configuration-bound human ReleaseAuthorization is absent"
                not in projection["universal_technical_blockers"]
            )
        assert "universal_last_transition" not in public

        generation_entity = (
            run_root
            / "state"
            / "generations"
            / fields["universal_generation"]
            / "entities"
            / f"{project_id}.json"
        )
        original = generation_entity.read_bytes()
        generation_entity.write_text("{}", encoding="utf-8")
        tampered = client.get(f"/runs/{run_id}/universal")
        assert tampered.status_code == 409
        assert "pinned universal project generation" in tampered.json()["detail"]
        generation_entity.write_bytes(original)

    assert store.get(run_id)["universal_generation"] == fields["universal_generation"]


def test_lifecycle_evaluator_key_store_rejects_symlink(tmp_path) -> None:
    state_root = tmp_path / "state"
    state_root.mkdir()
    target = tmp_path / "attacker-controlled.json"
    target.write_text('{"keys":[],"version":"1.0.0"}', encoding="utf-8")
    (state_root / main._LIFECYCLE_EVALUATOR_KEY_STORE_NAME).symlink_to(target)

    with pytest.raises(ValueError, match="must not be a symlink"):
        main._load_or_pin_lifecycle_evaluator_keys(
            state_root,
            injected_keys={},
            expected_store_binding=None,
        )


def test_lifecycle_evaluator_key_store_rejects_symlinked_ancestor(tmp_path) -> None:
    actual_root = tmp_path / "actual-run"
    state_root = actual_root / "state"
    state_root.mkdir(parents=True)
    alias = tmp_path / "run-alias"
    alias.symlink_to(actual_root, target_is_directory=True)

    with pytest.raises(ValueError, match="must not traverse symlinks"):
        main._load_or_pin_lifecycle_evaluator_keys(
            alias / "state",
            injected_keys={
                (
                    EVALUATOR_TRUST_ROOT_ID,
                    EVALUATOR_ISSUER_ID,
                ): EVALUATOR_TRUST_KEY
            },
            expected_store_binding=None,
        )
    assert not (
        state_root / main._LIFECYCLE_EVALUATOR_KEY_STORE_NAME
    ).exists()


def test_lifecycle_evaluator_key_store_is_first_writer_immutable(tmp_path) -> None:
    state_root = tmp_path / "state"
    state_root.mkdir()
    path = state_root / main._LIFECYCLE_EVALUATOR_KEY_STORE_NAME
    first = {
        (
            EVALUATOR_TRUST_ROOT_ID,
            EVALUATOR_ISSUER_ID,
        ): EVALUATOR_TRUST_KEY
    }
    second = {
        (
            EVALUATOR_TRUST_ROOT_ID,
            EVALUATOR_ISSUER_ID,
        ): hashlib.sha256(b"different-host-key").digest()
    }

    assert main._write_lifecycle_evaluator_key_store(path, first)
    assert not main._write_lifecycle_evaluator_key_store(path, second)
    with pytest.raises(ValueError, match="requires privileged re-anchoring"):
        main._load_or_pin_lifecycle_evaluator_keys(
            state_root,
            injected_keys={},
            expected_store_binding=None,
        )
    loaded, first_binding = main._read_lifecycle_evaluator_key_store(path)
    assert loaded == first

    second_link = state_root / "second-link.json"
    os.link(path, second_link)
    with pytest.raises(ValueError, match="must have one filesystem link"):
        main._read_lifecycle_evaluator_key_store(path)
    second_link.unlink()

    forged = state_root / "forged.json"
    assert main._write_lifecycle_evaluator_key_store(forged, second)
    os.replace(forged, path)
    with pytest.raises(ValueError, match="does not match its durable binding"):
        main._load_or_pin_lifecycle_evaluator_keys(
            state_root,
            injected_keys={},
            expected_store_binding=first_binding,
        )


def test_lifecycle_evaluator_key_store_recovers_interrupted_publish(
    tmp_path,
    monkeypatch,
) -> None:
    state_root = tmp_path / "state"
    state_root.mkdir()
    path = state_root / main._LIFECYCLE_EVALUATOR_KEY_STORE_NAME
    keys = {
        (
            EVALUATOR_TRUST_ROOT_ID,
            EVALUATOR_ISSUER_ID,
        ): EVALUATOR_TRUST_KEY
    }
    real_unlink = Path.unlink

    def interrupt_private_link_cleanup(
        candidate: Path,
        *args,
        **kwargs,
    ) -> None:
        if (
            candidate.parent == state_root
            and candidate.name.startswith(f".{path.name}.")
            and candidate.name.endswith(".tmp")
        ):
            raise RuntimeError("simulated crash after hard-link publish")
        real_unlink(candidate, *args, **kwargs)

    with monkeypatch.context() as crash:
        crash.setattr(Path, "unlink", interrupt_private_link_cleanup)
        with pytest.raises(RuntimeError, match="simulated crash"):
            main._write_lifecycle_evaluator_key_store(path, keys)

    interrupted = list(state_root.glob(f".{path.name}.*.tmp"))
    assert len(interrupted) == 1
    assert path.stat().st_nlink == 2

    loaded, binding = main._read_lifecycle_evaluator_key_store(path)

    assert loaded == keys
    assert len(binding) == 64
    assert path.stat().st_nlink == 1
    assert not interrupted[0].exists()


def test_lifecycle_command_commits_restarts_replays_and_rejects_stale_parent(
    tmp_path,
    monkeypatch,
) -> None:
    store, run_id, run_root, initial = _seed_universal_run(tmp_path, monkeypatch)
    monkeypatch.setattr(main, "_UNIVERSAL_LIFECYCLE_EVALUATOR_KEYS", {})
    monkeypatch.setenv(
        main._LIFECYCLE_EVALUATOR_KEYS_ENV,
        json.dumps(
            {
                "version": main._LIFECYCLE_EVALUATOR_KEY_STORE_VERSION,
                "keys": [
                    {
                        "trust_root_id": EVALUATOR_TRUST_ROOT_ID,
                        "issuer_id": EVALUATOR_ISSUER_ID,
                        "key_hex": EVALUATOR_TRUST_KEY.hex(),
                    }
                ],
            },
            sort_keys=True,
            separators=(",", ":"),
        ),
    )
    with TestClient(main.app) as client:
        oversized_body = client.post(
            f"/runs/{run_id}/universal/lifecycle",
            content=b"x" * (main._MAX_UNIVERSAL_LIFECYCLE_REQUEST_BYTES + 1),
            headers={"content-type": "application/json"},
        )
        assert oversized_body.status_code == 413

        document = client.get(f"/runs/{run_id}/universal").json()
        first_command = _command(
            document,
            initial["universal_generation"],
            command_id="lifecycle-command-need",
            requested_at="2026-07-26T12:01:00Z",
        )
        oversized = {
            **first_command,
            "assumptions": ["x" * 8_193],
        }
        rejected_oversized = client.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=oversized,
        )
        assert rejected_oversized.status_code == 422
        assert store.get(run_id)["universal_generation"] == (
            initial["universal_generation"]
        )

        caller_signed = _command(
            document,
            initial["universal_generation"],
            command_id="lifecycle-command-caller-signed",
            requested_at="2026-07-26T12:00:30Z",
            trust_key=hashlib.sha256(b"caller-controlled-key").digest(),
        )
        rejected_caller = client.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=caller_signed,
        )
        assert rejected_caller.status_code == 400
        assert store.get(run_id)["universal_generation"] == (
            initial["universal_generation"]
        )

        first = client.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=first_command,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["idempotent_replay"] is False
        assert first_body["parent_generation"] == initial["universal_generation"]
        assert first_body["generation"] != initial["universal_generation"]
        assert first_body["receipt"]["disposition"] == (
            "completed_with_requirement_bound_evidence"
        )
        assert first_body["status"]["active_stage"] == "stakeholder_requirements"
        assert first_body["status"]["release_authority"] == "ApprovalGateService"
        assert (
            "immutable configuration-bound human ReleaseAuthorization is absent"
            not in first_body["status"]["technical_blockers"]
        )

        state_store = StateStore(run_root / "state")
        first_manifest = state_store.generation_manifest(first_body["generation"])
        assert first_manifest is not None
        assert first_manifest["parent"] == initial["universal_generation"]
        immutable_initial = state_store.verify_generation(
            initial["universal_generation"]
        )
        assert any(
            getattr(entity, "state_hash", None) == initial["universal_state_hash"]
            for entity in immutable_initial
        )

        current_project = store.get(run_id)["universal_project_id"]
        mutable = run_root / "state" / "entities" / f"{current_project}.json"
        mutable.write_text("{}", encoding="utf-8")

    evaluator_store = run_root / "state" / main._LIFECYCLE_EVALUATOR_KEY_STORE_NAME
    assert evaluator_store.is_file()
    assert stat.S_IMODE(evaluator_store.stat().st_mode) == 0o600
    evaluator_store_binding = store.get(run_id)[
        main._LIFECYCLE_EVALUATOR_STORE_BINDING_FIELD
    ]
    assert (
        isinstance(evaluator_store_binding, str)
        and len(evaluator_store_binding) == 64
    )
    with pytest.raises(ValueError, match="does not match the pinned store"):
        main._load_or_pin_lifecycle_evaluator_keys(
            run_root / "state",
            injected_keys={
                (
                    EVALUATOR_TRUST_ROOT_ID,
                    EVALUATOR_ISSUER_ID,
                ): hashlib.sha256(b"different-host-key").digest()
            },
            expected_store_binding=evaluator_store_binding,
        )

    child = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import hashlib,json,sys;"
                "from pathlib import Path;"
                "from api import main;"
                "keys,binding=main._load_or_pin_lifecycle_evaluator_keys("
                "Path(sys.argv[1]),injected_keys={},expected_store_binding=sys.argv[2]);"
                "print(json.dumps({'binding':binding,'keys':"
                "sorted((root,issuer,hashlib.sha256(key).hexdigest())"
                " for (root,issuer),key in keys.items())}))"
            ),
            str(run_root / "state"),
            evaluator_store_binding,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(child.stdout) == {
        "binding": evaluator_store_binding,
        "keys": [
            [
                EVALUATOR_TRUST_ROOT_ID,
                EVALUATOR_ISSUER_ID,
                hashlib.sha256(EVALUATOR_TRUST_KEY).hexdigest(),
            ]
        ],
    }

    monkeypatch.delenv(main._LIFECYCLE_EVALUATOR_KEYS_ENV)
    monkeypatch.setattr(main, "_UNIVERSAL_LIFECYCLE_EVALUATOR_KEYS", {})
    restarted_store = JobStore(store.path)
    monkeypatch.setattr(main, "STORE", restarted_store)
    with TestClient(main.app) as restarted:
        pinned = restarted.get(f"/runs/{run_id}/universal")
        assert pinned.status_code == 200, pinned.text
        assert pinned.json()["state_hash"] == first_body["state_hash"]

        replay = restarted.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=first_command,
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotent_replay"] is True
        assert replay.json()["generation"] == first_body["generation"]

        conflicting = dict(first_command)
        conflicting["concise_rationale"] = "Reused ID with different content."
        conflict_response = restarted.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=conflicting,
        )
        assert conflict_response.status_code == 409

        second_command = _command(
            pinned.json(),
            first_body["generation"],
            command_id="lifecycle-command-stakeholders",
            requested_at="2026-07-26T12:02:00Z",
        )
        caller_authority = {
            **second_command,
            "external_release_authorized": True,
        }
        rejected_authority = restarted.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=caller_authority,
        )
        assert rejected_authority.status_code == 422

        second = restarted.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=second_command,
        )
        assert second.status_code == 200, second.text
        assert second.json()["parent_generation"] == first_body["generation"]
        assert second.json()["status"]["active_stage"] == "concept_of_operations"

        older_replay = restarted.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=first_command,
        )
        assert older_replay.status_code == 200, older_replay.text
        assert older_replay.json()["idempotent_replay"] is True
        assert older_replay.json()["generation"] == first_body["generation"]

        stale_command = dict(first_command)
        stale_command["command_id"] = "lifecycle-command-stale-parent"
        stale = restarted.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=stale_command,
        )
        assert stale.status_code == 409
        assert "parent generation is stale" in stale.json()["detail"]

        stale_binding = dict(first_command)
        stale_binding.update(
            {
                "expected_generation": second.json()["generation"],
                "command_id": "lifecycle-command-stale-binding",
            }
        )
        stale_revision = restarted.post(
            f"/runs/{run_id}/universal/lifecycle",
            json=stale_binding,
        )
        assert stale_revision.status_code == 409
        assert "parent revision or state hash is stale" in (
            stale_revision.json()["detail"]
        )


@pytest.mark.parametrize(
    "run_request",
    [
        {"example": "adapter_plate"},
        {
            "brief": {
                "product_family": "adapter_plate",
                "text": "Governed adapter plate between two mounting patterns.",
                "params": {},
            }
        },
        {
            "brief": {
                "text": "Design a perpetual motion machine as a general assembly.",
                "params": {},
            }
        },
    ],
    ids=("example", "canonical-brief", "generic"),
)
def test_every_primary_intake_persists_a_universal_program(
    run_request,
    tmp_path,
    monkeypatch,
) -> None:
    _store = _new_store(tmp_path, monkeypatch)
    with TestClient(main.app) as client:
        created = client.post("/runs", json=run_request)
        assert created.status_code == 202, created.text
        run_id = created.json()["run_id"]
        run = client.get(f"/runs/{run_id}")
        assert run.status_code == 200, run.text
        projection = run.json()
        assert projection["status"] == "finished", projection
        assert projection["universal_generation"].startswith("ver-")
        assert len(projection["universal_state_hash"]) == 64

        universal = client.get(f"/runs/{run_id}/universal")
        assert universal.status_code == 200, universal.text
        document = universal.json()
        assert document["engineering_program"]["project_id"] == (
            document["spec"]["project_id"]
        )
        assert len(
            document["engineering_program"]["lifecycle_checkpoints"]
        ) == 15
