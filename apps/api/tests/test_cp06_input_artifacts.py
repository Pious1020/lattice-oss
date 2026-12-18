"""CP-06 canonical input-artifact ingestion and provenance evidence."""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import InputArtifact, StateStore  # noqa: E402


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        yield client, store


def test_brief_input_artifact_is_hashed_persisted_and_retrievable(api):
    client, jobs = api
    content = b"board outline,source=customer\n60,40\n"
    response = client.post(
        "/runs",
        json={
            "brief": {
                "text": "Enclosure with customer board outline",
                "params": {},
                "input_artifacts": [
                    {
                        "filename": "board-outline.csv",
                        "kind": " Board_Outline ",
                        "content_base64": base64.b64encode(content).decode("ascii"),
                        "provenance": {"source": "customer", "revision": "A"},
                    }
                ],
            }
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished", run
    assert run["input_artifacts"] == [f"inp-{run_id}-00"]
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(run)

    expected_sha = hashlib.sha256(content).hexdigest()
    listing = client.get(f"/runs/{run_id}/inputs")
    assert listing.status_code == 200
    assert listing.json()["inputs"] == [
        {
            "id": f"inp-{run_id}-00",
            "kind": "board_outline",
            "filename": "board-outline.csv",
            "sha256": expected_sha,
            "provenance": {
                "source": "customer",
                "revision": "A",
                "transport": "api_inline_base64",
                "original_filename": "board-outline.csv",
            },
        }
    ]
    download = client.get(f"/runs/{run_id}/inputs/board-outline.csv")
    assert download.status_code == 200
    assert download.content == content

    restarted_jobs = JobStore(jobs.path)
    restarted_run = restarted_jobs.get(run_id)
    state = StateStore(Path(restarted_run["run_dir"]) / "state")
    persisted = [
        entity
        for entity in state.restore_generation(restarted_run["generation"])
        if isinstance(entity, InputArtifact)
    ]
    # Canonical enclosure runs now retain a separately hash-bound, server-owned
    # PCB STEP fixture for measured hole evidence. It is intentionally absent
    # from the public input listing; the submitted artifact remains independently
    # addressable and must not be conflated with that internal catalog evidence.
    assert len(persisted) == 2
    persisted_by_id = {entity.id: entity for entity in persisted}
    submitted = persisted_by_id[f"inp-{run_id}-00"]
    catalog = persisted_by_id[f"inp-{run_id}-catalog-pcb"]
    assert submitted.sha256 == expected_sha
    assert main._is_public_input_artifact(submitted) is True
    assert main._is_public_input_artifact(catalog) is False
    catalog_path = Path(restarted_run["run_dir"]) / catalog.path
    assert hashlib.sha256(catalog_path.read_bytes()).hexdigest() == catalog.sha256

    persisted_path = Path(restarted_run["run_dir"]) / submitted.path
    assert persisted_path.read_bytes() == content

    persisted_path.write_bytes(b"tampered after persistence")
    assert client.get(f"/runs/{run_id}/inputs").status_code == 409
    assert client.get(f"/runs/{run_id}/inputs/board-outline.csv").status_code == 409


def test_catalog_visibility_filter_requires_server_owned_identity():
    spoofed = InputArtifact(
        id="inp-user-upload",
        kind="board_outline",
        path="inputs/board.csv",
        sha256="0" * 64,
        provenance={"source": main._INTERNAL_CATALOG_INPUT_SOURCE},
    )

    assert main._is_public_input_artifact(spoofed) is True


@pytest.mark.parametrize(
    "artifact",
    [
        {"filename": "../escape.step", "kind": "cad", "content_base64": "YQ=="},
        {"filename": "board.step", "kind": "cad", "content_base64": "not-base64"},
    ],
)
def test_invalid_input_artifact_is_rejected_before_job_creation(api, artifact):
    client, jobs = api
    response = client.post(
        "/runs",
        json={"brief": {"text": "invalid upload", "params": {}, "input_artifacts": [artifact]}},
    )
    assert response.status_code == 400
    assert jobs.list() == []


def _inline(filename, kind, content, *, provenance=None):
    return {
        "filename": filename,
        "kind": kind,
        "content_base64": base64.b64encode(content).decode("ascii"),
        "provenance": provenance if provenance is not None else {"source": "test"},
    }


def _rejects_before_job(client, jobs, *, text="invalid upload", params=None, inputs=None):
    response = client.post(
        "/runs",
        json={
            "brief": {
                "text": text,
                "params": params if params is not None else {},
                "input_artifacts": inputs if inputs is not None else [],
            }
        },
    )
    assert response.status_code == 400, response.text
    assert jobs.list() == []
    return response


@pytest.mark.parametrize(
    "artifact",
    [
        _inline("empty.csv", "board_outline", b""),
        _inline("foreign.txt", "board_outline", b"outline"),
        _inline("mismatch.step", "board_outline", b"outline"),
        _inline("blank.csv", "board_outline", b" \n\t"),
        _inline("nul.csv", "board_outline", b"x\x00y"),
        _inline("binary.csv", "board_outline", b"\xff"),
        _inline("source.csv", "board_outline", b"outline", provenance={"source": " "}),
        _inline(
            "reserved-source.csv",
            "board_outline",
            b"outline",
            provenance={"source": main._INTERNAL_CATALOG_INPUT_SOURCE},
        ),
    ],
)
def test_canonical_upload_contract_rejects_invalid_artifacts_before_job(api, artifact):
    client, jobs = api
    _rejects_before_job(client, jobs, inputs=[artifact])


def test_upload_count_duplicate_name_and_duplicate_hash_are_explicit(api):
    client, jobs = api
    ninth = [
        _inline(f"board-{index}.csv", "board_outline", f"outline-{index}".encode())
        for index in range(main.MAX_INPUT_ARTIFACTS + 1)
    ]
    assert "at most 8" in _rejects_before_job(client, jobs, inputs=ninth).text

    aliasing = [
        _inline("Board.csv", "board_outline", b"first"),
        _inline("board.csv", "board_outline", b"second"),
    ]
    assert "duplicate normalized" in _rejects_before_job(
        client, jobs, inputs=aliasing
    ).text

    duplicate_hash = [
        _inline("one.csv", "board_outline", b"same bytes"),
        _inline("two.csv", "board_outline", b"same bytes"),
    ]
    assert "duplicate input artifact content hash" in _rejects_before_job(
        client, jobs, inputs=duplicate_hash
    ).text


def test_malformed_base64_and_metadata_bounds_are_pre_job_400s(api):
    client, jobs = api
    malformed = _inline("board.csv", "board_outline", b"outline")
    malformed["content_base64"] = "not-base64"
    _rejects_before_job(client, jobs, inputs=[malformed])

    too_deep = {}
    cursor = too_deep
    for _index in range(main.MAX_PARAMS_DEPTH):
        cursor["nested"] = {}
        cursor = cursor["nested"]
    _rejects_before_job(client, jobs, params=too_deep)

    oversized_params = {"value": "x" * (main.MAX_PARAMS_STRING_BYTES + 1)}
    _rejects_before_job(client, jobs, params=oversized_params)

    oversized_integer = int("9" * (main.MAX_PARAMS_STRING_BYTES + 1))
    _rejects_before_job(client, jobs, params={"value": oversized_integer})

    oversized_provenance = _inline(
        "board.csv",
        "board_outline",
        b"outline",
        provenance={
            "source": "test",
            "detail": "x" * (main.MAX_PROVENANCE_STRING_BYTES + 1),
        },
    )
    _rejects_before_job(client, jobs, inputs=[oversized_provenance])

    _rejects_before_job(client, jobs, text="x" * (main.MAX_BRIEF_BYTES + 1))
    _rejects_before_job(client, jobs, text="   ")


def _request(filename, content, *, provenance=None):
    return main.InputArtifactRequest(
        **_inline(
            filename,
            "board_outline",
            content,
            provenance=provenance,
        )
    )


def test_exact_intake_limits_pass_and_aggregate_overflow_fails():
    exact_files = [
        _request(
            f"max-{index}.csv",
            bytes([65 + index]) + b"x" * (main.MAX_INPUT_BYTES - 1),
        )
        for index in range(4)
    ]
    decoded = main._decode_inputs(exact_files)
    assert sum(len(item["content"]) for item in decoded) == main.MAX_INPUT_AGGREGATE_BYTES

    overflow = [*exact_files, _request("overflow.csv", b"overflow")]
    with pytest.raises(ValueError, match="aggregate limit"):
        main._decode_inputs(overflow)

    eight = [
        _request(f"count-{index}.csv", f"row-{index}".encode())
        for index in range(main.MAX_INPUT_ARTIFACTS)
    ]
    assert len(main._decode_inputs(eight)) == main.MAX_INPUT_ARTIFACTS

    exact_params = {
        f"k{index}": index for index in range(main.MAX_PARAMS_NODES - 1)
    }
    exact_brief = main.BriefRequest(
        text="x" * main.MAX_BRIEF_BYTES,
        params=exact_params,
    )
    main._validate_brief_request(exact_brief)

    exact_provenance = {"source": "test"}
    exact_provenance.update(
        {
            f"k{index}": index
            for index in range(main.MAX_PROVENANCE_NODES - 2)
        }
    )
    main._decode_inputs(
        [_request("provenance.csv", b"outline", provenance=exact_provenance)]
    )


def test_duplicate_reference_semantic_binding_rejected_without_job(api):
    client, jobs = api
    step = _inline("board.step", "reference_step", b"not parsed because duplicate fails first")
    binding = {
        "approval": "user_approved",
        "target_component": "cmp-pcb",
        "source_datum": {"id": "dat-step-origin", "kind": "step_origin"},
        "target_frame": "frm-assembly",
        "target_interface": "ifc-pcb-holes",
        "translation_mm": [0, 0, 0],
        "rotation_quat_wxyz": [1, 0, 0, 0],
        "units": "mm",
        "coordinate_convention": "right-handed-z-up",
        "filename": "board.step",
    }
    response = client.post(
        "/runs",
        json={
            "brief": {
                "text": "duplicate bindings",
                "params": {},
                "input_artifacts": [step],
                "reference_geometry": [binding, dict(binding)],
            }
        },
    )
    assert response.status_code == 400
    assert "duplicate semantic reference" in response.text
    assert jobs.list() == []
