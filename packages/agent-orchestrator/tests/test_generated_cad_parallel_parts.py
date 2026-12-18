from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agent_orchestrator.generated_cad as generated_cad
from agent_orchestrator.cad_verification import (
    ACKNOWLEDGED_GAP_CHECK_ID,
    DECLARED_MANUFACTURING_EVIDENCE_KEY,
    _evaluate_check,
    derive_acknowledged_gap_requirements,
)
from agent_orchestrator.generated_cad import (
    GENERATED_CAD_MAX_PARALLEL_PARTS,
    GeneratedCadExecutionError,
    GeneratedCadExecutor,
    GeneratedCadPartJob,
    GeneratedCadRequest,
    GeneratedCadRequestError,
)
from test_generated_cad import _strong_generated_capabilities
from test_generated_cad_replay_cache import _GovernedRouter, _execute, _executor


class _ParallelExecutor:
    def __init__(self, expected_workers: int) -> None:
        self._barrier = threading.Barrier(expected_workers)
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.calls: list[tuple[str, str, str]] = []

    @staticmethod
    def _workspace_key(request: GeneratedCadRequest, *, generation: str) -> str:
        return GeneratedCadExecutor._workspace_key(request, generation=generation)

    def execute(
        self,
        payload: dict[str, Any],
        *,
        generation: str,
        execution_id: str,
        prior_failure: str,
        cancelled: Any,
        deadline: float | None,
        max_tokens: int,
    ) -> dict[str, Any]:
        del prior_failure, cancelled, deadline, max_tokens
        request = GeneratedCadRequest.from_payload(payload)
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append((request.brief, generation, execution_id))
        try:
            self._barrier.wait(timeout=5.0)
            return {"part": request.brief, "generation": generation}
        finally:
            with self._lock:
                self.active -= 1


def _job(index: int) -> GeneratedCadPartJob:
    request = GeneratedCadRequest.from_text(f"Create independently verified part {index}.")
    return GeneratedCadPartJob(
        part_id=f"part-{index}",
        payload=request.to_payload(),
        generation=f"stable-part-generation-{index}",
        execution_id=f"part-execution-{index}",
    )


def test_parallel_part_execution_is_bounded_and_returns_input_order() -> None:
    jobs = tuple(_job(index) for index in range(GENERATED_CAD_MAX_PARALLEL_PARTS))
    executor = _ParallelExecutor(expected_workers=GENERATED_CAD_MAX_PARALLEL_PARTS)

    results = GeneratedCadExecutor.execute_parts(executor, jobs)

    assert executor.max_active == GENERATED_CAD_MAX_PARALLEL_PARTS
    assert [result["part"] for result in results] == [
        GeneratedCadRequest.from_payload(job.payload).brief for job in jobs
    ]
    assert {generation for _brief, generation, _execution_id in executor.calls} == {
        job.generation for job in jobs
    }
    assert {execution_id for _brief, _generation, execution_id in executor.calls} == {
        job.execution_id for job in jobs
    }


def test_parallel_batch_rejects_workspace_aliases_before_starting_workers() -> None:
    request = GeneratedCadRequest.from_text("Create one reusable shaft.")
    jobs = (
        GeneratedCadPartJob(
            part_id="shaft-a",
            payload=request.to_payload(),
            generation="stable-shaft",
            execution_id="shaft-a-execution",
        ),
        GeneratedCadPartJob(
            part_id="shaft-b",
            payload=request.to_payload(),
            generation="stable-shaft",
            execution_id="shaft-b-execution",
        ),
    )
    executor = _ParallelExecutor(expected_workers=2)

    with pytest.raises(GeneratedCadRequestError, match="distinct per-part workspaces"):
        GeneratedCadExecutor.execute_parts(executor, jobs)

    assert executor.calls == []


def test_parallelism_cannot_exceed_measured_provider_bound() -> None:
    executor = _ParallelExecutor(expected_workers=1)

    with pytest.raises(GeneratedCadRequestError, match="parallelism must be between"):
        GeneratedCadExecutor.execute_parts(
            executor,
            (_job(0),),
            max_workers=GENERATED_CAD_MAX_PARALLEL_PARTS + 1,
        )


def test_same_generation_retry_reuses_verified_result_and_original_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(generated_cad, "detect_capabilities", _strong_generated_capabilities)
    router = _GovernedRouter(tmp_path / "calls.jsonl")
    executor, factory, verification = _executor(tmp_path, router)

    first = _execute(executor, generation="stable-part", execution_id="execution-one")
    second = _execute(executor, generation="stable-part", execution_id="execution-two")

    assert second == first
    assert len(router.calls) == 1
    assert len(factory.instances) == 1
    assert verification["verification_inspector"].calls == 1
    assert second["output"]["verification_report"] == first["output"]["verification_report"]


def test_cache_rejects_result_without_original_verification_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(generated_cad, "detect_capabilities", _strong_generated_capabilities)
    router = _GovernedRouter(tmp_path / "calls.jsonl")
    executor, _factory, _verification = _executor(tmp_path, router)
    result = _execute(executor, generation="stable-part", execution_id="execution-one")
    # Use the executed result's own request identity; changing only retained
    # evidence must turn reuse into a miss rather than a synthetic fresh pass.
    request_sha256 = result["output"]["execution_provenance"]["request_sha256"]
    without_evidence = copy.deepcopy(result)
    del without_evidence["output"]["verification_report"]

    assert not executor._cached_result_has_original_evidence(
        without_evidence,
        expected_request_sha256=request_sha256,
    )


def test_requirement_set_hash_is_stable_and_explicitly_changes_cache_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(generated_cad, "detect_capabilities", _strong_generated_capabilities)
    router = _GovernedRouter(tmp_path / "calls.jsonl")
    executor, _factory, _verification = _executor(tmp_path, router)
    request = GeneratedCadRequest.from_text("Create a 20 x 30 x 40 mm rectangular solid.")

    requirement_hashes = {
        executor._requirement_set_sha256(request) for _ in range(3)
    }
    original_key = executor._replay_transaction_cache_key(
        request,
        prompt_kind=generated_cad.PromptKind.INITIAL_IMPLEMENTATION,
    )
    monkeypatch.setattr(
        executor,
        "_requirement_set_sha256",
        lambda _request: "f" * 64,
    )
    changed_key = executor._replay_transaction_cache_key(
        request,
        prompt_kind=generated_cad.PromptKind.INITIAL_IMPLEMENTATION,
    )

    assert len(requirement_hashes) == 1
    assert changed_key != original_key


def test_parallel_batch_failure_is_fail_closed_after_siblings_finish() -> None:
    class _FailingExecutor(_ParallelExecutor):
        def execute(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            result = super().execute(payload, **kwargs)
            if result["part"].endswith("1."):
                raise GeneratedCadExecutionError("fixture part failed verification")
            return result

    jobs = (_job(0), _job(1))
    executor = _FailingExecutor(expected_workers=2)

    with pytest.raises(GeneratedCadExecutionError, match="part-1"):
        GeneratedCadExecutor.execute_parts(executor, jobs, max_workers=2)

    assert len(executor.calls) == 2


class _SelectionRouter:
    governed_recipe_selection_version = 1

    def __init__(self, output: dict[str, Any]) -> None:
        self.output = output
        self.prompts: list[str] = []

    def call_with_usage_bounded(self, task: str, prompt: str, **kwargs: Any):
        del kwargs
        assert task == "cad_authoring"
        self.prompts.append(prompt)
        return json.dumps(self.output), 321, 123


def test_recipe_selection_routes_bound_source_before_raw_authoring() -> None:
    brief = (
        "a piston for an internal combustion engine: 86 mm bore, 3 ring grooves, "
        "a 22 mm wrist pin bore through the skirt, domed crown, overall "
        "86 x 86 x 70 mm"
    )
    proposal = {
        "schema_version": "lattice.recipe-selection-proposal.v1",
        "action": "select_recipe",
        "recipe_id": "rcp-lattice-piston-trunk-v1",
        "family_evidence": "piston",
        "parameters": [
            {"key": "outer_diameter_mm", "value": 86.0, "evidence": "86 mm bore"},
            {
                "key": "overall_height_mm",
                "value": 70.0,
                "evidence": "overall 86 x 86 x 70 mm",
            },
            {"key": "ring_groove_count", "value": 3, "evidence": "3 ring grooves"},
            {
                "key": "wrist_pin_bore_diameter_mm",
                "value": 22.0,
                "evidence": "22 mm wrist pin bore",
            },
        ],
        "requested_features": [
            {"feature": "domed_crown", "evidence": "domed crown"},
            {"feature": "ring_grooves", "evidence": "ring grooves"},
            {"feature": "wrist_pin_bore", "evidence": "wrist pin bore"},
        ],
    }
    executor = object.__new__(GeneratedCadExecutor)
    executor.router = _SelectionRouter(proposal)
    request = GeneratedCadRequest.from_text(brief)

    selection, usage = executor._route_recipe_selection(
        request,
        cancelled=None,
        deadline=time.monotonic() + 30.0,
        max_tokens=8_192,
    )

    assert selection is not None
    assert usage is not None
    assert usage.purpose == "generated_cad_recipe_selection"
    source = executor._selected_recipe_source(selection)
    assert generated_cad.hashlib.sha256(source.encode()).hexdigest() == (
        selection.bundle.recipe_source_sha256
    )
    assert selection.bundle.runner_parameters()["ring_groove_count"] == 3
    prompt = json.loads(executor.router.prompts[0])
    assert prompt["selection_task"]["brief"] == brief
    assert "output_schema" in prompt


def test_recipe_selection_not_attempted_never_falls_through_to_authoring() -> None:
    executor = object.__new__(GeneratedCadExecutor)
    executor.router = _SelectionRouter(
        {
            "schema_version": "lattice.recipe-selection-proposal.v1",
            "action": "not_attempted",
            "reason_code": "missing_parameter",
        }
    )

    with pytest.raises(GeneratedCadExecutionError, match="not_attempted") as failure:
        executor._route_recipe_selection(
            GeneratedCadRequest.from_text("Create a piston."),
            cancelled=None,
            deadline=time.monotonic() + 30.0,
            max_tokens=8_192,
        )

    assert failure.value.repairable is False


def test_fresh_production_report_retains_copied_inputs_before_success_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = object.__new__(GeneratedCadExecutor)
    executor.root = tmp_path / "generated"
    executor.root.mkdir(mode=0o700)
    monkeypatch.setattr(executor, "_uses_production_measurement_pipeline", lambda: True)
    run = tmp_path / "candidate"
    run.mkdir()
    payloads = {
        "step": b"ISO-10303-21;\nEND-ISO-10303-21;\n",
        "stl": b"solid x\nendsolid x\n",
        "construction_record": b'{"fixture":true}\n',
    }
    paths: dict[str, Path] = {}
    hashes: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for key, payload in payloads.items():
        path = run / key
        path.write_bytes(payload)
        paths[key] = path
        hashes[key] = generated_cad.hashlib.sha256(payload).hexdigest()
        sizes[key] = len(payload)
    candidate = SimpleNamespace(paths=paths, hashes=hashes, sizes=sizes)
    request = GeneratedCadRequest.from_text("Create one rectangular solid.")
    requirements = generated_cad._generated_verification_requirements(request.brief)
    report = {"success": False, "measured_checks": [{"status": "verified_wrong"}]}

    executor._retain_production_verification_evidence(
        request=request,
        candidate=candidate,
        requirements=(*requirements[0], *requirements[1]),
        execution_id="production-execution",
        verification_report=report,
    )

    manifests = list(
        (executor.root / "production-evidence").glob(
            "*/*.production-artifact.json"
        )
    )
    assert len(manifests) == 1
    manifest = json.loads(manifests[0].read_text())
    assert manifest["verification_report"] == report
    assert manifest["verification_report_sha256"] == generated_cad.hashlib.sha256(
        generated_cad._canonical(report)
    ).hexdigest()
    model = manifest["artifact_model"]
    assert Path(model["step_path"]).read_bytes() == payloads["step"]
    assert Path(model["stl_path"]).read_bytes() == payloads["stl"]
    assert Path(model["construction_record_path"]).read_bytes() == payloads[
        "construction_record"
    ]
    assert Path(model["step_path"]).parent == manifests[0].parent


def test_allocated_feature_measurement_identity_reaches_canonical_requirement() -> None:
    request = GeneratedCadRequest.from_text(
        "rectangular solid, 40 mm by 30 mm by 20 mm; material: steel; machined; "
        "overall 40 x 30 x 20 mm."
    )
    allocation = {
        "material": "steel",
        "manufacturing_process": "machined",
        "features": [
            {
                "name": "face count",
                "measurement": "face_count",
                "value": 6.0,
                "comparison": "equals",
            }
        ],
    }
    state = GeneratedCadExecutor._canonical_state_for_request(request, (allocation,))
    feature = next(
        item for item in state.spec.requirements if item.original_wording == "face count"
    )
    assert feature.acceptance_threshold == {
        "kind": "feature_count",
        "measurement": "face_count",
        "path": "scalar_measurements.face_count",
        "unit": "count",
        "value": 6.0,
        "comparison": "equals",
    }


def test_allocated_feature_measurement_is_used_by_publication_consumer() -> None:
    request = GeneratedCadRequest.from_text(
        "rectangular solid, 40 mm by 30 mm by 20 mm; material: steel; machined; "
        "overall 40 x 30 x 20 mm."
    )
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    {
                        "name": "face count",
                        "measurement": "face_count",
                        "value": 6.0,
                        "comparison": "equals",
                    }
                ]
            },
        ),
    )
    proven, failures, _inapplicable = GeneratedCadExecutor._nominated_measurement_verdicts(
        state,
        measured_facts={"scalar_measurements": {"face_count": 6}},
        verification_report=None,
    )
    allocated = next(
        item for item in state.spec.requirements if item.original_wording == "face count"
    )
    assert failures == ()
    assert set(proven) == {allocated.id}
    assert proven[allocated.id]["measurement"] == "face_count"


def test_structured_features_change_requirement_replay_identity() -> None:
    request = GeneratedCadRequest.from_text(
        "rectangular solid, 40 mm by 30 mm by 20 mm; material: steel; machined; "
        "overall 40 x 30 x 20 mm."
    )
    plain = GeneratedCadExecutor._canonical_state_for_request(request)
    allocated = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    {
                        "name": "face count",
                        "measurement": "face_count",
                        "value": 6.0,
                        "comparison": "equals",
                    }
                ]
            },
        ),
    )
    assert GeneratedCadExecutor._requirement_set_sha256(request, plain) != (
        GeneratedCadExecutor._requirement_set_sha256(request, allocated)
    )


def test_no_allocated_features_leave_canonical_requirements_unchanged() -> None:
    request = GeneratedCadRequest.from_text(
        "rectangular solid, 40 mm by 30 mm by 20 mm; material: steel; machined; "
        "overall 40 x 30 x 20 mm."
    )
    plain = GeneratedCadExecutor._canonical_state_for_request(request)
    empty = GeneratedCadExecutor._canonical_state_for_request(request, ({"features": []},))
    assert [
        item.model_dump(exclude={"provenance"}) for item in empty.spec.requirements
    ] == [item.model_dump(exclude={"provenance"}) for item in plain.spec.requirements]


def test_declared_manufacturing_requirement_uses_declaration_scope_only() -> None:
    request = GeneratedCadRequest.from_text(
        "Create a piston machined from forged aluminium 2618-T61."
    )
    state = GeneratedCadExecutor._canonical_state_for_request(request)
    record = next(
        item
        for item in state.spec.requirements
        if "forged aluminium" in item.original_wording
    )

    verification = generated_cad._generated_requirement_verification(
        record,
        declaration_context=request.brief,
    )
    report = generated_cad._declared_manufacturing_report(
        record,
        declaration_context=request.brief,
    )

    assert verification.supported is True
    assert verification.evidence_type == "declared_material_process"
    assert verification.verification_method == "declared_from_brief"
    assert report["counts_by_scope"]["declared_material_process"] == {
        "verified_wrong": 0,
        "not_attempted": 0,
        "not_verifiable": 0,
        "verified_correct": 3,
    }


def test_absent_manufacturing_declaration_remains_unsupported() -> None:
    request = GeneratedCadRequest.from_text(
        "Create a manufacturable piston with three ring grooves."
    )
    state = GeneratedCadExecutor._canonical_state_for_request(request)
    record = next(item for item in state.spec.requirements if item.mandatory)

    verification = generated_cad._generated_requirement_verification(record)

    assert verification.supported is False
    assert "not_verifiable" in (verification.limitation or "")


def test_split_manufacturing_declaration_binds_material_claim_to_full_brief() -> None:
    brief = (
        "rectangular block, 50 mm by 50 mm by 725 mm; 6 planar face count; "
        "minimum wall thickness at least 1 mm; material: 6061-T6 aluminium; "
        "milled; overall 50 x 50 x 725 mm."
    )
    record = SimpleNamespace(
        id="requirement:material",
        mandatory=True,
        original_wording="milling",
        acceptance_threshold=None,
        verification_method=None,
    )
    state = SimpleNamespace(spec=SimpleNamespace(requirements=(record,)))

    verification = generated_cad._generated_requirement_verification(
        record,
        declaration_context=brief,
    )
    document = GeneratedCadExecutor._declared_manufacturing_evidence_document(
        state,
        declaration_context=brief,
    )
    assert document is not None
    report = document["records"][0]
    evidence = document
    requirement = derive_acknowledged_gap_requirements(brief)[0]
    evaluated = _evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "tool_id": ACKNOWLEDGED_GAP_CHECK_ID,
            "actual": {DECLARED_MANUFACTURING_EVIDENCE_KEY: evidence},
            "method": "opencascade_acknowledged_feature_metrology",
        },
    )
    material_assertion_id = next(
        assertion_id
        for assertion_id in requirement.expected
        if assertion_id.startswith("material:")
    )

    assert verification.supported is True
    assert verification.evidence_type == "declared_material_process"
    assert report["assertions"][0]["status"] == "verified_correct"
    assert evaluated.actual["assertions"][material_assertion_id]["status"] == "verified_correct"
    assert evaluated.actual["assertions"][material_assertion_id]["provenance"][
        "source_sha256"
    ] == generated_cad.hashlib.sha256(brief.encode("utf-8")).hexdigest()


def test_declaration_context_does_not_make_a_geometry_clause_declare() -> None:
    record = SimpleNamespace(
        id="requirement:wall",
        original_wording="minimum wall thickness at least 1 mm",
    )

    # The part-level report may use a whole-brief context, but question (a) must
    # remain a property of this clause.
    assert not generated_cad._declares_material_or_process(record)

    # A genuinely material-free context must still fail closed at the report layer.
    report = generated_cad._declared_manufacturing_report(
        record,
        declaration_context="minimum wall thickness at least 1 mm",
    )
    assert report["assertions"][0]["status"] == "not_attempted"
    assert report["assertions"][0]["details"]["missing_quantity"] == "material"
