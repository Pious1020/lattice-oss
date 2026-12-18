"""Deterministic universal-program, calculation, and acquisition demonstration."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

from agent_orchestrator import (
    CapabilityAcceptanceCase,
    CapabilityAcquisitionLoop,
    CapabilityOracleAttestation,
    CapabilityPackageStore,
    CapabilityRequest,
    CapabilitySpecification,
    LifecycleCommand,
    ProjectCapabilityOverlay,
    UniversalLifecycleEngine,
    default_calculation_registry,
)
from design_planner import UniversalPlanner

CREATED_AT = "2026-07-26T12:00:00Z"
FORCE = {"length": 1, "mass": 1, "time": -2}
AREA = {"length": 2}
PRESSURE = {"length": -1, "mass": 1, "time": -2}
DEMO_ORACLE_TRUST_KEY = hashlib.sha256(
    b"lattice-provider-free-demo-oracle-trust-root-v1"
).digest()


def _oracle_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _capability_request(project_id: str, checkpoint_id: str) -> CapabilityRequest:
    return CapabilityRequest(
        request_id="capability-request.axial-stress",
        project_id=project_id,
        blocked_task_id="task-strength-check",
        required_competency_ids=("competency-stress-strength-stability",),
        gap_kind="missing_calculation",
        summary="Average axial stress is required for a declared net section.",
        required_inputs={"force": FORCE, "area": AREA},
        required_outputs={"stress": PRESSURE},
        acceptance_criteria=(
            "match an independently authored analytical benchmark",
            "reject a zero net section",
        ),
        expected_reuse=("solid section", "hollow net section"),
        risks=("division by zero", "unit mismatch", "stress concentration excluded"),
        allowed_remedies=("reusable_declarative",),
        resume_checkpoint_id=checkpoint_id,
    )


def _specification(formula: str, *, version: str, suffix: str) -> CapabilitySpecification:
    return CapabilitySpecification(
        specification_id=f"capability-specification.axial-stress.{suffix}",
        request_id="capability-request.axial-stress",
        capability_id="mechanics.axial-stress",
        version=version,
        remedy_kind="reusable_declarative",
        description="Average uniaxial normal stress from force and net area.",
        formula=formula,
        input_dimensions={"force": FORCE, "area": AREA},
        output_id="stress",
        output_dimensions=PRESSURE,
        output_units="Pa",
        failure_modes=(
            "zero or negative area",
            "incompatible dimensions",
            "non-finite output",
        ),
        applicability=(
            "uniaxial resultant through a declared net section",
            "average normal stress only",
        ),
        limitations=(
            "Stress concentration, bending, buckling, plasticity, and fatigue are excluded.",
        ),
        resource_bounds={
            "max_formula_chars": 128,
            "max_inputs": 8,
            "max_cases": 16,
        },
        security_policy={
            "network": False,
            "filesystem": "none",
            "formula_evaluator": "bounded_ast",
        },
        test_requirements=(
            "independent analytical oracle",
            "adversarial zero-area rejection",
        ),
        provenance={
            "formula_source": "mechanics definition sigma=F/A",
            "authoring": "provider-free capability demonstration",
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
                    "source_id": "independent-load-case",
                },
                "area": {
                    "input_id": "area",
                    "value": 100,
                    "units": "mm^2",
                    "source_id": "independent-section-case",
                },
            },
            expected_value=10,
            expected_units="MPa",
            oracle_kind="analytical_oracle",
            oracle_id="oracle-stress-definition",
            oracle_hash=_oracle_hash("sigma=F/A;1000N/100mm2=10MPa"),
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
    cases: tuple[CapabilityAcceptanceCase, ...],
) -> tuple[CapabilityOracleAttestation, ...]:
    return tuple(
        CapabilityOracleAttestation.signed_by_host(
            signing_key=DEMO_ORACLE_TRUST_KEY,
            acceptance_case=case,
            authority="frozen-provider-free-example-oracle",
            source_reference=f"provider_free_demo.py:{case.case_id}",
            independent_of_candidate=True,
            frozen_before_candidate=True,
        )
        for case in cases
    )


def build_demo() -> dict[str, object]:
    state = UniversalPlanner().plan(
        "Develop a weather-exposed load-bearing adjustment system for a 2 kN "
        "service load with replaceable interfaces and inspection access.",
        use_model=False,
        created_at=CREATED_AT,
    )
    program = state.engineering_program
    if program is None:  # pragma: no cover - contract regression guard
        raise RuntimeError("planner did not materialize an EngineeringProgram")
    lifecycle = UniversalLifecycleEngine()
    advanced, transition = lifecycle.transition(
        state,
        LifecycleCommand(
            command_id="command-provider-free-need",
            expected_revision_id=state.spec.revision_id,
            expected_state_hash=state.state_hash,
            stage=program.lifecycle_checkpoints[0].stage,
            actor="provider-free-demo",
            requested_at=CREATED_AT,
            concise_rationale=(
                "Preserved the source need and established the first resumable checkpoint."
            ),
            output_record_ids=(program.need.id,),
        ),
        new_revision_id="revision-provider-free-need",
        created_at="2026-07-26T12:01:00Z",
    )
    calculation = default_calculation_registry().run(
        "mechanics.cantilever_rectangular",
        {
            "force": {
                "value": 2,
                "units": "kN",
                "source_id": "user-service-load",
                "uncertainty": 0.02,
                "uncertainty_units": "kN",
            },
            "length": {
                "value": 180,
                "units": "mm",
                "source_id": "concept-envelope",
                "uncertainty": 0.5,
                "uncertainty_units": "mm",
            },
            "width": {
                "value": 45,
                "units": "mm",
                "source_id": "concept-section",
                "uncertainty": 0.1,
                "uncertainty_units": "mm",
            },
            "thickness": {
                "value": 12,
                "units": "mm",
                "source_id": "concept-section",
                "uncertainty": 0.05,
                "uncertainty_units": "mm",
            },
            "elastic_modulus": {
                "value": 69_000,
                "units": "MPa",
                "source_id": "illustrative-material-input",
            },
        },
        assumptions=(
            "small deflection",
            "linear elastic isotropic prismatic rectangular section",
            "end point load",
        ),
    )
    with tempfile.TemporaryDirectory(
        prefix="lattice-provider-free-demo-"
    ) as temporary:
        acceptance_cases = _cases()
        store = CapabilityPackageStore(
            Path(temporary) / "project-capabilities",
            project_id=state.spec.project_id,
            oracle_trust_key=DEMO_ORACLE_TRUST_KEY,
        )
        acquisition = CapabilityAcquisitionLoop(
            store,
            oracle_attestations=_attestations(acceptance_cases),
        )
        request = _capability_request(
            state.spec.project_id,
            program.lifecycle_checkpoints[8].id,
        )
        failed = acquisition.acquire(
            request,
            _specification("force * area", version="1.0.0", suffix="failed"),
            acceptance_cases,
        )
        accepted = acquisition.acquire(
            request,
            _specification("force / area", version="1.0.1", suffix="accepted"),
            acceptance_cases,
        )
        if accepted.installed is None:  # pragma: no cover - contract guard
            raise RuntimeError("accepted capability was not installed")
        reopened_store = CapabilityPackageStore(
            Path(temporary) / "project-capabilities",
            project_id=state.spec.project_id,
        )
        resuming, executable = CapabilityAcquisitionLoop(
            reopened_store
        ).reload_and_resume(
            accepted.request,
            capability_id="mechanics.axial-stress",
            expected_package_hash=accepted.installed.installed_package_hash,
        )
        held_out = executable.execute(
            {
                "force": {
                    "value": 500,
                    "units": "lbf",
                    "source_id": "held-out-load",
                },
                "area": {
                    "value": 0.25,
                    "units": "in^2",
                    "source_id": "held-out-net-section",
                },
            }
        )
        overlay = ProjectCapabilityOverlay(reopened_store)
        capability_summary = {
            "failed_candidate_hash": failed.candidate.candidate_hash,
            "failed_diagnostics": failed.candidate.diagnostics,
            "installed_package_hash": accepted.installed.installed_package_hash,
            "overlay_fingerprint": overlay.fingerprint,
            "resume_state": resuming.state,
            "held_out_stress_pa": held_out.value,
            "held_out_dimensions": held_out.dimensions,
            "retained_candidate_count": len(
                reopened_store.status_snapshot()["candidates"]
            ),
        }
    return {
        "demonstration_class": "provider_free_software_only",
        "project_id": advanced.spec.project_id,
        "prior_revision_id": state.spec.revision_id,
        "current_revision_id": advanced.spec.revision_id,
        "state_hash": advanced.state_hash,
        "engineering_program": {
            "program_id": advanced.engineering_program.program_id,
            "lifecycle_checkpoint_count": len(
                advanced.engineering_program.lifecycle_checkpoints
            ),
            "completed_stage_count": lifecycle.readiness(
                advanced
            ).completed_stage_count,
            "next_stage": transition.next_stage.value,
            "last_disposition": transition.disposition.value,
            "checkpoint_status": transition.checkpoint_status,
            "checkpoint_blockers": transition.blockers,
            "work_package_count": len(advanced.engineering_program.work_packages),
            "competency_gap_count": lifecycle.readiness(
                advanced
            ).competency_gap_count,
        },
        "calculation": {
            "service_id": calculation.service_id,
            "receipt_hash": calculation.receipt_hash,
            "result_state": calculation.result_state,
            "outputs": [
                output.model_dump(mode="json") for output in calculation.outputs
            ],
            "independent_checks": [
                check.model_dump(mode="json")
                for check in calculation.independent_checks
            ],
        },
        "capability_acquisition": capability_summary,
        "limitations": (
            "No live model/provider or external solver was used.",
            "No physical test, supplier acceptance, regulatory approval, or release occurred.",
            "The need checkpoint remains active because no host-authenticated "
            "criterion evaluator was supplied.",
            "The calculation and acquired formula apply only within their declared limits.",
        ),
    }


if __name__ == "__main__":
    print(json.dumps(build_demo(), sort_keys=True, indent=2))
