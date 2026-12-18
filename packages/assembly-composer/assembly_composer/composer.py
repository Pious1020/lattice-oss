"""DesignPlan -> generated, posed, checked, packageable assembly run."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import re
import shutil
import stat
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from assembly_graph import (
    ENGINE_ASSEMBLABILITY_CHECK_ID,
    ENGINE_FULL_CYCLE_MOTION_CHECK_ID,
    ENGINE_MATING_CHECK_ID,
    ENGINE_MOBILITY_CHECK_ID,
    ENGINE_VALVE_OVERLAP_CHECK_ID,
    AssemblyReleaseLedger,
    Pose,
    VerdictStatus,
)
from bom import HEADS, STANDARD_LENGTHS, THREADS, build_bom_from_state, to_csv, to_markdown
from cad_runner import CadResult, run_interference
from common import RunDir
from design_intent import evaluate_rules
from design_planner import DesignPlan, RefusalReport
from design_state import (
    Artifact,
    ArtifactEvidenceRef,
    Assumption,
    Attempt,
    Component,
    DesignBrief,
    DesignRun,
    FastenerSpec,
    GeometryRef,
    Project,
    StateStore,
    ValidationResult,
)
from generation_loop import GenerationLoop, PartBrief, PartResult, Verdict
from package_builder import build_run_package
from recipe_library import RecipeRecord, SQLiteRecipeRepository, adapt_recipe
from virtual_cad import build_scene

from .engine_verification import (
    EnginePartArtifact,
    EngineVerificationOutcome,
    EngineVerificationRequest,
    EngineVerificationRunner,
    unavailable_engine_verification,
)
from .generated_cad import generate_part_with_generated_cad
from .models import CompositionResult, PartCompositionStatus, ValidationTier
from .tiered_controller import MOCKUP_DISCLOSURE, validation_tier_from_evidence


_PROCESS_TAGS = {"FDM": "additive", "machined": "subtractive"}
_FAMILY_ALIASES = {"adapter_plate": "plate", "electronics_enclosure": "enclosure"}
_FEATURE_TERMS = {
    "rectangular prism": "rectangular_prism",
    "rectangular_prism": "rectangular_prism",
    "vented": "vented",
    "ventilation": "vented",
    "hinge": "hinged",
    "rail": "rail",
    "slot": "slotted",
}
_PARTIAL_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_MAX_RETAINED_EVIDENCE_BYTES = 64 * 1024 * 1024
_ASSEMBLY_RELEASE_CHECK_ID = "chk-assembly-release-verification"
_RELEASE_NOT_EVALUATED_MESSAGE = (
    "Assembly release verification did not run; no passing release can be claimed."
)

RecipeSelector = Callable[[PartBrief], tuple[RecipeRecord, dict[str, Any]] | None]
PartGenerator = Callable[[PartBrief], PartResult]
AdaptedGenerator = Callable[[PartBrief, str, str], PartResult]
InterferenceRunner = Callable[..., CadResult]


@dataclass(slots=True)
class _SuccessfulPart:
    component: Component
    brief: PartBrief
    result: PartResult
    status: PartCompositionStatus
    attempt: Attempt
    facts: dict[str, Any]
    artifacts: tuple[Artifact, ...]


class _StaticRecipeModel:
    def __init__(self, source: str, recipe_id: str) -> None:
        self.source = source
        self.model_id = f"recipe:{recipe_id}"

    def complete(self, _prompt: str, max_tokens: int = 4096) -> tuple[str, int, int]:
        del max_tokens
        return self.source, 0, max(1, len(self.source) // 4)


class _RunWriter:
    def __init__(self, run_id: str, run_dir: Path, run: DesignRun, store: StateStore) -> None:
        self.run_id = run_id
        self.run_dir = run_dir
        self.run = run
        self.store = store
        self._artifact_index = 0

    def register(self, kind: str, path: Path, producer: str) -> Artifact:
        resolved_root = self.run_dir.resolve()
        resolved = path.resolve(strict=True)
        relative = resolved.relative_to(resolved_root).as_posix()
        self._artifact_index += 1
        token = self.run_id.removeprefix("run-")
        artifact = Artifact(
            id=f"art-{token}-{self._artifact_index:04d}",
            run=self.run_id,
            kind=kind,
            path=relative,
            sha256=hashlib.sha256(resolved.read_bytes()).hexdigest(),
            producer=producer,
        )
        self.store.save(artifact)
        self.run.artifacts.append(artifact.id)
        return artifact


class AssemblyComposer:
    """Generate each planned component and publish one API-native run directory."""

    def __init__(
        self,
        *,
        recipe_selector: RecipeSelector | None = None,
        part_generator: PartGenerator | None = None,
        adapted_generator: AdaptedGenerator | None = None,
        interference_runner: InterferenceRunner | None = None,
        engine_verification_runner: EngineVerificationRunner | None = None,
    ) -> None:
        self._recipe_selector = recipe_selector or _select_admitted_recipe
        self._part_generator = part_generator or generate_part_with_generated_cad
        self._adapted_generator = adapted_generator or _generate_adapted_recipe
        self._interference_runner = interference_runner or run_interference
        self._engine_verification_runner = (
            engine_verification_runner or unavailable_engine_verification
        )

    def compose(
        self,
        plan: DesignPlan,
        *,
        run_id: str,
        out_dir: str | Path,
        tier: ValidationTier | Literal["evidence"] = "evidence",
    ) -> CompositionResult:
        if not isinstance(plan, DesignPlan):
            raise TypeError("plan must be a DesignPlan")

        requested_tier = tier
        tier = "mockup"
        canonical_run_id = _canonical_run_id(run_id)
        root = Path(out_dir).resolve()
        rundir = RunDir(root)
        store = StateStore(rundir.state)
        assumptions = _assumptions(plan, tier)
        entities, components = _canonical_plan_entities(plan)
        fastener_components = _hardware_components(plan)
        if fastener_components:
            entities.extend(fastener_components)

        run = DesignRun(
            id=canonical_run_id,
            project=plan.project.id,
            trigger={
                "kind": "assembly_composer",
                "text": plan.brief.text,
                "validation_tier": tier,
                "validation_assumptions": json.dumps(assumptions, separators=(",", ":")),
            },
        )
        store.save_many([*entities, run])
        writer = _RunWriter(canonical_run_id, root, run, store)
        poses = _assembly_poses(plan)
        executable = {
            brief.brief_id: brief
            for brief in plan.executable_part_briefs(
                output_root=root / "generation",
                recipe_db_path=root / "recipes.db",
            )
        }

        statuses: list[PartCompositionStatus] = []
        successful: list[_SuccessfulPart] = []
        attempts_by_component: dict[str, Attempt] = {}
        # Generation runs per DEFINITION, staging runs per OCCURRENCE. Several
        # components may name one brief when the same part appears more than once,
        # and generation is the non-deterministic step: running it twice for one
        # brief can return two different solids for what the plan says is one part.
        generation_by_brief: dict[str, tuple[object, object, object, object]] = {}
        for planned in plan.components:
            component = components[planned.id]
            if component.kind != "generated":
                continue
            brief_id = planned.generation_brief_id
            brief = executable.get(brief_id or "")
            if brief is None:
                status = PartCompositionStatus(
                    component_id=component.id,
                    brief_id=brief_id,
                    status="failed",
                    verdict="FAIL",
                    failure_reasons=["planned generated component has no executable PartBrief"],
                )
                statuses.append(status)
                continue
            cached = generation_by_brief.get(brief.brief_id)
            if cached is None:
                cached = self._generate_one(brief)
                generation_by_brief[brief.brief_id] = cached
            generated, method, method_class, selection_error = cached
            failure_reasons = list(generated.failure_reasons)
            if selection_error:
                failure_reasons.insert(0, selection_error)
            usable = (
                generated.verdict is not Verdict.FAIL
                and generated.step_path is not None
                and generated.step_path.is_file()
                and generated.stl_path is not None
                and generated.stl_path.is_file()
            )
            if not usable:
                status = PartCompositionStatus(
                    component_id=component.id,
                    brief_id=brief.brief_id,
                    status="failed",
                    verdict=generated.verdict.value,
                    method_class=method_class,
                    recipe_id=generated.recipe_id,
                    failure_reasons=failure_reasons
                    or ["generation returned no usable STEP/STL pair"],
                )
                statuses.append(status)
                attempt = Attempt(
                    id=_attempt_id(canonical_run_id, component.id),
                    run=canonical_run_id,
                    part_spec=f"spec-{brief.brief_id}",
                    component=component.id,
                    index=1,
                    cad_status="failed",
                    hard_failures=["chk-part-generation"],
                    validation_status="validated_fail",
                )
                store.save(attempt)
                attempts_by_component[component.id] = attempt
                continue

            try:
                staged = _stage_part(
                    root=root,
                    writer=writer,
                    store=store,
                    run_id=canonical_run_id,
                    component=component,
                    brief=brief,
                    result=generated,
                )
            except Exception as exc:
                reason = (
                    "generated part evidence could not be retained: "
                    f"{type(exc).__name__}: {str(exc)[:1_000]}"
                )
                status = PartCompositionStatus(
                    component_id=component.id,
                    brief_id=brief.brief_id,
                    status="failed",
                    verdict="FAIL",
                    method_class=method_class,
                    recipe_id=generated.recipe_id,
                    failure_reasons=[*failure_reasons, reason],
                )
                statuses.append(status)
                attempt = Attempt(
                    id=_attempt_id(canonical_run_id, component.id),
                    run=canonical_run_id,
                    part_spec=f"spec-{brief.brief_id}",
                    component=component.id,
                    index=1,
                    cad_status="failed",
                    hard_failures=["chk-part-evidence-retention"],
                    validation_status="validated_fail",
                )
                store.save(attempt)
                attempts_by_component[component.id] = attempt
                continue
            components[component.id] = staged.component
            entities = [
                staged.component if entity.id == staged.component.id else entity
                for entity in entities
            ]
            status_name = method
            if generated.verdict is Verdict.REPAIRABLE:
                status_name = "generated_with_warnings"
            status = PartCompositionStatus(
                component_id=component.id,
                brief_id=brief.brief_id,
                status=status_name,
                verdict=generated.verdict.value,
                method_class=method_class,
                recipe_id=(
                    generated.recipe_id
                    or (generated.evidence.get("source_recipe_id") if generated.evidence else None)
                ),
                step=f"{component.id}.step",
                stl=f"{component.id}.stl",
                failure_reasons=failure_reasons,
            )
            staged.status = status
            statuses.append(status)
            successful.append(staged)
            attempts_by_component[component.id] = staged.attempt

        failed_count = sum(status.status == "failed" for status in statuses)
        partial = failed_count > 0
        refusal = _part_failure_refusal(plan, statuses) if partial else None
        evidence_generation = store.next_version_id()
        validation_results = _validation_results(
            canonical_run_id,
            evidence_generation,
            successful,
            statuses,
            poses,
            self._interference_runner,
        )
        engine_release: AssemblyReleaseLedger | None = None
        if _requires_engine_release(plan):
            request = _engine_verification_request(
                canonical_run_id,
                plan,
                successful,
                poses,
            )
            required_roles = {
                "piston",
                "connecting_rod",
                "crankshaft_throw",
                "cylinder_liner",
                "wrist_pin",
            }
            available_roles = {item.role for item in request.parts}
            if partial or not required_roles.issubset(available_roles):
                outcome = unavailable_engine_verification(request)
            else:
                try:
                    outcome = self._engine_verification_runner(request)
                except Exception as exc:
                    reason = (
                        "production engine verification failed closed: "
                        f"{type(exc).__name__}: {str(exc)[:1_000]}"
                    )
                    outcome = EngineVerificationOutcome(
                        mating_status=VerdictStatus.NOT_VERIFIABLE,
                        mating_reason=reason,
                        mobility_status=VerdictStatus.NOT_VERIFIABLE,
                        mobility_reason=reason,
                        motion_status=VerdictStatus.NOT_VERIFIABLE,
                        motion_reason=reason,
                        valve_overlap_status=(
                            VerdictStatus.NOT_VERIFIABLE
                            if request.valve_train_present
                            else None
                        ),
                        valve_overlap_reason=(reason if request.valve_train_present else None),
                    )
            engine_release = outcome.release_ledger(request)
            manifest_artifacts: tuple[Artifact, ...] = ()
            if outcome.mating_set is not None:
                manifest_payload = (
                    outcome.mating_set.to_dict()
                    if hasattr(outcome.mating_set, "to_dict")
                    else dict(outcome.mating_set)
                )
                manifest_path = rundir.artifacts / "verified-mating-set.json"
                _write_json(manifest_path, manifest_payload)
                manifest_artifacts = (
                    writer.register(
                        "other",
                        manifest_path,
                        "assembly-composer.engine-verification",
                    ),
                )
            validation_results.extend(
                _engine_release_validation_results(
                    canonical_run_id,
                    evidence_generation,
                    engine_release,
                    request,
                    successful,
                    manifest_artifacts,
                    outcome,
                    start_index=len(validation_results),
                )
            )
        release_checked = engine_release is not None
        if not release_checked:
            token = canonical_run_id.removeprefix("run-")
            validation_results.append(
                ValidationResult(
                    id=f"vr-{token}-{len(validation_results) + 1:04d}",
                    check=_ASSEMBLY_RELEASE_CHECK_ID,
                    severity="hard",
                    status="not_evaluated",
                    target={"assembly": canonical_run_id},
                    measured={"executed": False},
                    expected={"executed": True, "status": "pass"},
                    message=_RELEASE_NOT_EVALUATED_MESSAGE,
                    suggested_fix=(
                        "derive and execute an assembly release verification before "
                        "claiming pass"
                    ),
                    run=canonical_run_id,
                    state_version=evidence_generation,
                    producer="assembly-composer",
                    requires_geometry_evidence=False,
                )
            )
            partial = True
        release_passed = release_checked and not partial and engine_release.passed
        earned_tier = validation_tier_from_evidence(
            entities,
            validation_results,
            run_passed=release_passed,
        )
        if requested_tier == "proven" and earned_tier != "proven":
            raise ValueError(
                "assembly-composer cannot claim proven status: required checks "
                "were not all derived, measured, and passing"
            )
        tier = earned_tier if requested_tier in {"evidence", "proven"} else "mockup"
        assumptions = _assumptions(plan, tier)
        if not release_checked:
            assumptions = tuple(
                dict.fromkeys((*assumptions, _RELEASE_NOT_EVALUATED_MESSAGE))
            )
        run.trigger.update(
            {
                "validation_tier": tier,
                "validation_assumptions": json.dumps(
                    assumptions,
                    separators=(",", ":"),
                ),
            }
        )
        results_by_component: dict[str, list[str]] = {}
        for result in validation_results:
            component_id = result.target.get("component")
            if component_id:
                results_by_component.setdefault(component_id, []).append(result.id)
        for component_id, attempt in attempts_by_component.items():
            result_ids = results_by_component.get(component_id, [])
            updated = attempt.model_copy(
                update={
                    "validation_results": result_ids,
                    "validation_status": (
                        "validated_fail"
                        if next(
                            (status for status in statuses if status.component_id == component_id),
                        ).status
                        == "failed"
                        else "validated_pass"
                    ),
                }
            )
            store.save(updated)

        bom_items = build_bom_from_state(entities)
        quantities = {component.id: component.quantity for component in plan.components}
        bom_items = [
            item.model_copy(update={"qty": float(quantities.get(item.component, item.qty))})
            for item in bom_items
        ]
        store.save_many(bom_items)

        run.result = "success" if release_passed else "failed"
        run.validation_results = [result.id for result in validation_results]
        run.final_version = evidence_generation
        store.save_many([*entities, *validation_results, run])

        bom_path = rundir.artifacts / "bom.csv"
        bom_path.write_text(to_csv(bom_items), encoding="utf-8")
        writer.register("bom_csv", bom_path, "assembly-composer")
        report_path = rundir.artifacts / "report.md"
        report_path.write_text(
            _report(
                canonical_run_id,
                tier,
                assumptions,
                statuses,
                validation_results,
                bom_items,
                refusal,
                engine_release,
            ),
            encoding="utf-8",
        )
        writer.register("report_md", report_path, "assembly-composer")
        scene = build_scene(
            canonical_run_id,
            entities,
            poses,
            store,
            rundir,
            validation_results,
        )
        scene.update(
            {
                "assumptions": list(assumptions),
                "partial": partial,
                "passed": release_passed,
                "production_release": (
                    engine_release.to_dict() if engine_release is not None else None
                ),
                "part_status": [status.model_dump(mode="json") for status in statuses],
                "refusal": refusal.model_dump(mode="json") if refusal is not None else None,
                "tier": tier,
            }
        )
        scene_path = rundir.artifacts / "scene.json"
        _write_json(scene_path, scene)
        writer.register("scene_json", scene_path, "assembly-composer")
        store.save(run)

        committed = store.commit(
            "assembly composer evidence",
            [run.id, *run.validation_results, *run.artifacts],
            author={"kind": "assembly_composer", "run": run.id},
        )
        if committed.id != evidence_generation:
            raise RuntimeError("assembly-composer evidence generation changed during commit")

        package_path = rundir.artifacts / "package.zip"
        if successful:
            package_path = build_run_package(
                rundir,
                run,
                store,
                evidence_generation=evidence_generation,
            )
        else:
            _build_partial_package(package_path, root, run, refusal)
        writer.register("package_zip", package_path, "assembly-composer")
        final_generation = store.next_version_id()
        run.final_version = final_generation
        store.save(run)
        final_commit = store.commit(
            "assembly composer complete",
            [run.id, *run.artifacts],
            author={"kind": "assembly_composer", "run": run.id},
        )
        if final_commit.id != final_generation:
            raise RuntimeError("assembly-composer final generation changed during commit")

        return CompositionResult(
            run_id=canonical_run_id,
            run_dir=root,
            generation=final_generation,
            tier=tier,
            assumptions=assumptions,
            parts=tuple(statuses),
            partial=partial,
            passed=release_passed,
            state=(
                "PARTIAL"
                if partial
                else "PACKAGED"
                if release_passed
                else "FAILED"
            ),
            refusal=refusal,
            package_path=package_path,
        )

    def _generate_one(
        self,
        brief: PartBrief,
    ) -> tuple[PartResult, str, Literal["generated_cad_authoring", "recipe_adaptation"], str | None]:
        selection_error = None
        try:
            selected = self._recipe_selector(brief)
        except Exception as exc:
            selected = None
            selection_error = f"recipe retrieval failed; used generation fallback: {exc}"
        if selected is not None:
            record, parameters = selected
            try:
                source = adapt_recipe(
                    record.source.text,
                    parameters=parameters,
                    filename=f"{record.recipe_id}.py",
                )
                result = self._adapted_generator(brief, source, record.recipe_id)
                result.evidence["source_recipe_id"] = record.recipe_id
                result.evidence["generation_method"] = "recipe_adaptation"
                result.evidence["method_class"] = "recipe_adaptation"
                return result, "reused", "recipe_adaptation", selection_error
            except Exception as exc:
                selection_error = (
                    f"recipe {record.recipe_id} could not be adapted; used generation fallback: "
                    f"{type(exc).__name__}: {exc}"
                )
        try:
            result = self._part_generator(brief)
        except Exception as exc:
            failure = (
                "generated-CAD authoring failed closed: "
                f"{type(exc).__name__}: {str(exc)[:1_000]}"
            )
            result = PartResult(
                brief_id=brief.brief_id,
                brief_hash=brief.brief_hash,
                model_id="generated-cad",
                source=None,
                stl_path=None,
                step_path=None,
                measured_facts={},
                verdict=Verdict.FAIL,
                evidence={
                    "generation_method": "generated_cad_authoring",
                    "method_class": "generated_cad_authoring",
                },
                attempt_count=0,
                failure_reasons=(failure,),
                run_dir=brief.output_root / "generated-cad" / brief.brief_id,
            )
        result.evidence.setdefault("generation_method", "generated_cad_authoring")
        result.evidence.setdefault("method_class", "generated_cad_authoring")
        return (
            result,
            "generated",
            "generated_cad_authoring",
            selection_error,
        )


def compose_design(
    plan: DesignPlan,
    *,
    run_id: str,
    out_dir: str | Path,
    tier: ValidationTier = "mockup",
) -> CompositionResult:
    """One-shot assembly composer used by the API."""

    return AssemblyComposer().compose(plan, run_id=run_id, out_dir=out_dir, tier=tier)


def compose_refusal(
    refusal: RefusalReport,
    *,
    run_id: str,
    out_dir: str | Path,
) -> CompositionResult:
    """Publish a planner refusal as an honest, downloadable partial run."""

    canonical_run_id = _canonical_run_id(run_id)
    root = Path(out_dir).resolve()
    rundir = RunDir(root)
    store = StateStore(rundir.state)
    token = canonical_run_id.removeprefix("run-")
    project = Project(
        id=f"prj-{token}",
        title="Partial planned design",
        created_at="1970-01-01T00:00:00Z",
        job_class="bracket",
    )
    brief = DesignBrief(
        id=f"brf-{token}",
        project=project.id,
        text=refusal.brief,
        product_family="adapter_plate",
    )
    assumptions = tuple(dict.fromkeys([*refusal.ambiguous, MOCKUP_DISCLOSURE]))
    assumption_entities = [
        Assumption(
            id=f"asu-{token}-{index:02d}",
            text=text,
            reason="Planner refusal ambiguity",
            confidence="low",
        )
        for index, text in enumerate(assumptions, start=1)
    ]
    run = DesignRun(
        id=canonical_run_id,
        project=project.id,
        trigger={
            "kind": "assembly_composer_refusal",
            "text": refusal.brief,
            "validation_tier": "mockup",
            "validation_assumptions": json.dumps(assumptions, separators=(",", ":")),
        },
        result="failed",
    )
    store.save_many([project, brief, *assumption_entities, run])
    writer = _RunWriter(canonical_run_id, root, run, store)
    generation = store.next_version_id()
    validation = ValidationResult(
        id=f"vr-{token}-0001",
        check="chk-planning-refusal",
        severity="soft",
        status="fail",
        run=canonical_run_id,
        state_version=generation,
        producer="design-planner",
        measured={"refusal": refusal.model_dump(mode="json")},
        message="The planner did not establish a buildable plan.",
        requires_geometry_evidence=False,
    )
    run.validation_results = [validation.id]
    run.final_version = generation
    store.save_many([validation, run])

    bom_path = rundir.artifacts / "bom.csv"
    bom_path.write_text(to_csv([]), encoding="utf-8")
    writer.register("bom_csv", bom_path, "assembly-composer")
    report_path = rundir.artifacts / "report.md"
    report_path.write_text(
        _refusal_report(canonical_run_id, assumptions, refusal), encoding="utf-8"
    )
    writer.register("report_md", report_path, "assembly-composer")
    scene_path = rundir.artifacts / "scene.json"
    _write_json(
        scene_path,
        {
            "assumptions": list(assumptions),
            "failures": [],
            "markers": [],
            "nodes": [],
            "partial": True,
            "part_status": [],
            "refusal": refusal.model_dump(mode="json"),
            "run": canonical_run_id,
            "scene_version": 2,
            "tier": "mockup",
            "units": "mm",
            "up": "z",
            "validation": [validation.model_dump(mode="json")],
        },
    )
    writer.register("scene_json", scene_path, "assembly-composer")
    refusal_path = rundir.artifacts / "refusal.json"
    _write_json(refusal_path, refusal.model_dump(mode="json"))
    writer.register("other", refusal_path, "design-planner")
    store.save(run)
    commit = store.commit(
        "assembly composer planner refusal",
        [run.id, validation.id, *run.artifacts],
        author={"kind": "assembly_composer", "run": run.id},
    )
    if commit.id != generation:
        raise RuntimeError("planner-refusal generation changed during commit")

    package_path = rundir.artifacts / "package.zip"
    _build_partial_package(package_path, root, run, refusal)
    writer.register("package_zip", package_path, "assembly-composer")
    final_generation = store.next_version_id()
    run.final_version = final_generation
    store.save(run)
    store.commit(
        "assembly composer refusal complete",
        [run.id, *run.artifacts],
        author={"kind": "assembly_composer", "run": run.id},
    )
    return CompositionResult(
        run_id=canonical_run_id,
        run_dir=root,
        generation=final_generation,
        tier="mockup",
        assumptions=assumptions,
        parts=(),
        partial=True,
        passed=False,
        state="PARTIAL",
        refusal=refusal,
        package_path=package_path,
    )


def _canonical_run_id(run_id: str) -> str:
    return run_id if run_id.startswith("run-") else f"run-{run_id}"


def _canonical_plan_entities(
    plan: DesignPlan,
) -> tuple[list[Any], dict[str, Component]]:
    components = {
        planned.id: Component.model_validate(planned.model_dump(mode="json"))
        for planned in plan.components
    }
    entities: list[Any] = [
        plan.project,
        plan.brief,
        *plan.frames,
        *components.values(),
        *plan.part_specs(),
    ]
    for relationship in plan.interfaces:
        entities.extend((relationship.a, relationship.b, relationship.mate))
    entities.extend(pose.transform for pose in plan.assembly_pose_plan)
    entities.extend(plan.assumptions)
    return entities, components


def _hardware_components(plan: DesignPlan) -> list[Component]:
    components: list[Component] = []
    for relationship in plan.interfaces:
        planned = relationship.fastener
        if planned is None:
            continue
        standard = "ISO 7380" if planned.head == "button" else "ISO 4762"
        if planned.thread not in THREADS:
            continue
        head_diameter, head_height = HEADS[(standard, planned.thread)]
        source = {
            "head_table": "bom.fasteners.HEADS",
            "length_table": "bom.fasteners.STANDARD_LENGTHS",
            "thread_table": "bom.fasteners.THREADS",
        }
        if planned.length_mm not in STANDARD_LENGTHS:
            source["length_note"] = "planner length is not a listed preferred length"
        fastener = planned.model_copy(
            update={
                "standard": standard,
                "head_dia_mm": planned.head_dia_mm or head_diameter,
                "head_h_mm": planned.head_h_mm or head_height,
            }
        )
        suffix = relationship.mate.id.removeprefix("mate-")
        components.append(
            Component(
                # Keep this ID from extending either joined component ID. The
                # immutable generation store sorts filenames and IDs through
                # separate paths, so prefix-related IDs are not canonical-safe.
                id=f"cmp-fastener-{suffix}",
                name=f"{planned.thread} assembly fastener",
                kind="fastener",
                source=source,
                fastener=FastenerSpec.model_validate(fastener.model_dump(mode="json")),
            )
        )
    return components


def _assumptions(plan: DesignPlan, tier: ValidationTier) -> tuple[str, ...]:
    values = [assumption.text for assumption in plan.assumptions]
    if tier == "mockup":
        values.append(MOCKUP_DISCLOSURE)
    return tuple(dict.fromkeys(values))


def _assembly_poses(plan: DesignPlan) -> dict[str, Pose]:
    mates = {relationship.mate.id: relationship.mate for relationship in plan.interfaces}
    children = {mate.b.component for mate in mates.values()}
    poses = {component.id: Pose() for component in plan.components if component.id not in children}
    pending = list(plan.assembly_pose_plan)
    progress = True
    while pending and progress:
        progress = False
        for planned_pose in pending[:]:
            mate = mates.get(planned_pose.mate_id)
            if mate is None or mate.a.component not in poses:
                continue
            transform = planned_pose.transform
            relative = Pose(
                t=tuple(transform.translation_mm),
                q=tuple(transform.rotation_quat),
            )
            poses[mate.b.component] = poses[mate.a.component].compose(relative)
            pending.remove(planned_pose)
            progress = True
    for component in plan.components:
        poses.setdefault(component.id, Pose())
    return poses


def _attempt_id(run_id: str, component_id: str) -> str:
    return f"att-{run_id.removeprefix('run-')}-{component_id.removeprefix('cmp-')}-1"


def _stage_part(
    *,
    root: Path,
    writer: _RunWriter,
    store: StateStore,
    run_id: str,
    component: Component,
    brief: PartBrief,
    result: PartResult,
) -> _SuccessfulPart:
    attempt_dir = RunDir(root).attempt(component.id, 1)
    step_path = attempt_dir / f"{component.id}.step"
    stl_path = attempt_dir / f"{component.id}.stl"
    shutil.copy2(result.step_path, step_path)
    shutil.copy2(result.stl_path, stl_path)
    facts = dict(result.measured_facts)
    facts["exports"] = {"step": str(step_path), "stl": str(stl_path)}
    facts["generation_method"] = result.evidence.get("generation_method")
    facts["method_class"] = result.evidence.get("method_class")
    facts["verification_method_classes"] = result.evidence.get(
        "verification_method_classes",
        [],
    )
    facts_path = attempt_dir / f"{component.id}-facts.json"
    _write_json(facts_path, facts)
    evidence_path = attempt_dir / f"{component.id}-generation-evidence.json"
    portable_evidence = _portable_generation_evidence(result.evidence)
    source_text = result.source or ""
    portable_evidence["retained_source"] = {
        "sha256": hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
        "text": source_text,
    }
    _write_json(evidence_path, portable_evidence)

    attempt = Attempt(
        id=_attempt_id(run_id, component.id),
        run=run_id,
        part_spec=f"spec-{brief.brief_id}",
        component=component.id,
        index=1,
        cad_status="ok",
        validation_status="pending",
    )
    store.save(attempt)
    facts_artifact = writer.register("facts", facts_path, attempt.id)
    step_artifact = writer.register("step", step_path, attempt.id)
    stl_artifact = writer.register("stl", stl_path, attempt.id)
    evidence_artifact = writer.register("other", evidence_path, attempt.id)
    retained_artifacts = _stage_generated_cad_evidence(
        attempt_dir=attempt_dir,
        writer=writer,
        producer=attempt.id,
        evidence=result.evidence,
        source_root=result.run_dir,
    )
    attempt = attempt.model_copy(
        update={
            "facts_artifact": facts_artifact.id,
            "geometry_artifacts": [step_artifact.id, stl_artifact.id],
        }
    )
    store.save(attempt)

    bbox = _bbox_dimensions(facts) or _brief_dimensions(brief)
    generated_evidence = result.evidence.get("generated_cad")
    generated_summary: dict[str, Any] = {}
    if isinstance(generated_evidence, Mapping):
        output = generated_evidence.get("output")
        refs = generated_evidence.get("artifact_refs")
        if isinstance(output, Mapping):
            provenance = output.get("execution_provenance")
            if isinstance(provenance, Mapping):
                generated_summary["execution_provenance"] = dict(provenance)
        if isinstance(refs, list):
            generated_summary["artifact_refs"] = [
                dict(item) for item in refs if isinstance(item, Mapping)
            ]
    updated_component = component.model_copy(
        update={
            "geometry": GeometryRef(
                kind="generated",
                path=step_artifact.path,
                bbox_mm=bbox,
            ),
            "source": {
                **component.source,
                "generation_brief": brief.brief_id,
                "generation_method": result.evidence.get("generation_method"),
                "method_class": result.evidence.get("method_class"),
                "recipe_id": result.recipe_id,
                "verification_method_classes": result.evidence.get(
                    "verification_method_classes",
                    [],
                ),
                **generated_summary,
            },
        }
    )
    store.save(updated_component)
    placeholder = PartCompositionStatus(
        component_id=component.id,
        brief_id=brief.brief_id,
        status="generated",
        verdict=result.verdict.value,
    )
    return _SuccessfulPart(
        component=updated_component,
        brief=brief,
        result=result,
        status=placeholder,
        attempt=attempt,
        facts=facts,
        artifacts=(
            facts_artifact,
            step_artifact,
            stl_artifact,
            evidence_artifact,
            *retained_artifacts,
        ),
    )


def _portable_generation_evidence(evidence: Mapping[str, Any]) -> dict[str, Any]:
    portable = json.loads(json.dumps(evidence, allow_nan=False))
    generated = portable.get("generated_cad")
    if isinstance(generated, dict):
        retained = generated.get("retained_artifacts")
        if isinstance(retained, dict):
            for binding in retained.values():
                if isinstance(binding, dict):
                    binding.pop("path", None)
    return portable


def _read_bound_evidence(
    binding: Mapping[str, Any],
    *,
    source_root: Path,
) -> bytes:
    path_value = binding.get("path")
    expected_sha256 = binding.get("sha256")
    expected_size = binding.get("size_bytes")
    if (
        not isinstance(path_value, str)
        or not Path(path_value).is_absolute()
        or not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or isinstance(expected_size, bool)
        or not isinstance(expected_size, int)
        or not 0 <= expected_size <= _MAX_RETAINED_EVIDENCE_BYTES
    ):
        raise ValueError("generated-CAD retained artifact binding is invalid")
    try:
        Path(path_value).resolve(strict=True).relative_to(
            source_root.resolve(strict=True)
        )
    except (OSError, ValueError) as exc:
        raise ValueError(
            "generated-CAD retained artifact escapes its generation root"
        ) from exc
    descriptor = os.open(
        path_value,
        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size != expected_size:
            raise ValueError("generated-CAD retained artifact is not a bounded regular file")
        chunks: list[bytes] = []
        remaining = expected_size
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b"".join(chunks)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if (
        len(content) != expected_size
        or before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
        or hashlib.sha256(content).hexdigest() != expected_sha256
    ):
        raise ValueError("generated-CAD retained artifact changed or failed its hash binding")
    return content


def _stage_generated_cad_evidence(
    *,
    attempt_dir: Path,
    writer: _RunWriter,
    producer: str,
    evidence: Mapping[str, Any],
    source_root: Path,
) -> tuple[Artifact, ...]:
    generated = evidence.get("generated_cad")
    if generated is None:
        return ()
    if not isinstance(generated, Mapping):
        raise ValueError("generated-CAD evidence envelope is invalid")
    retained = generated.get("retained_artifacts")
    if not isinstance(retained, Mapping):
        raise ValueError("generated-CAD evidence has no retained artifact bindings")
    required = {"construction_record", "part_ir"}
    if not required.issubset(retained):
        raise ValueError("generated-CAD evidence omitted its record or part manifest")
    artifact_kinds = {
        "construction_record": "other",
        "construction_witness": "other",
        "part_ir": "part_ir",
    }
    staged: list[Artifact] = []
    for kind in ("part_ir", "construction_record", "construction_witness"):
        binding = retained.get(kind)
        if binding is None:
            continue
        if not isinstance(binding, Mapping):
            raise ValueError(f"generated-CAD {kind} binding is invalid")
        content = _read_bound_evidence(binding, source_root=source_root)
        suffix = ".json"
        target = attempt_dir / (
            f"{producer}-{kind.replace('_', '-')}{suffix}"
        )
        target.write_bytes(content)
        staged.append(writer.register(artifact_kinds[kind], target, producer))
    return tuple(staged)


def _bbox_dimensions(facts: Mapping[str, Any]) -> tuple[float, float, float] | None:
    bbox = facts.get("bbox_mm")
    if isinstance(bbox, Mapping):
        minimum = bbox.get("min")
        maximum = bbox.get("max")
        if (
            isinstance(minimum, (list, tuple))
            and isinstance(maximum, (list, tuple))
            and len(minimum) == len(maximum) == 3
        ):
            values = tuple(float(maximum[index]) - float(minimum[index]) for index in range(3))
            if all(math.isfinite(value) and value > 0 for value in values):
                return values
    scalar = tuple(facts.get(f"bbox_size_{axis}_mm") for axis in "xyz")
    if all(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) > 0
        for value in scalar
    ):
        return tuple(float(value) for value in scalar)
    return None


def _brief_dimensions(brief: PartBrief) -> tuple[float, float, float] | None:
    values: list[float] = []
    for axis in "xyz":
        assertion = next(
            (
                item
                for item in brief.assertions
                if item.fact == f"bbox_size_{axis}_mm" and item.operator == "within"
            ),
            None,
        )
        if assertion is None:
            return None
        values.append(float(assertion.expected))
    return tuple(values)


_ENGINE_ROLE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("wrist_pin", (r"\bwrist[-_ ]?pin\b", r"\bgudgeon[-_ ]?pin\b")),
    ("connecting_rod", (r"\bconnecting[-_ ]?rod\b",)),
    ("crankshaft_throw", (r"\bcrankshaft[-_ ]?throw\b", r"\bcrank[-_ ]?throw\b")),
    ("cylinder_liner", (r"\bcylinder[-_ ]?liner\b",)),
    ("crankcase", (r"\bcrankcase\b",)),
    ("piston", (r"\bpiston\b",)),
)


def _requires_engine_release(plan: DesignPlan) -> bool:
    text = " ".join(
        [
            plan.brief.text,
            *(component.role for component in plan.components),
            *(brief.title for brief in plan.part_briefs),
            *(brief.category for brief in plan.part_briefs),
        ]
    ).casefold()
    return "engine" in text and "piston" in text and (
        "connecting rod" in text or "connecting_rod" in text or "connecting-rod" in text
    )


def _engine_role(part: _SuccessfulPart) -> str | None:
    text = " ".join(
        (
            part.component.id,
            part.brief.category,
            part.brief.title,
            part.brief.description,
        )
    ).casefold()
    for role, patterns in _ENGINE_ROLE_PATTERNS:
        if any(re.search(pattern, text) for pattern in patterns):
            return role
    return None


def _engine_verification_request(
    run_id: str,
    plan: DesignPlan,
    successful: list[_SuccessfulPart],
    resolved_component_poses: Mapping[str, Pose],
) -> EngineVerificationRequest:
    artifacts: list[EnginePartArtifact] = []
    for part in successful:
        role = _engine_role(part)
        if role is None:
            continue
        step_artifact = next(
            artifact for artifact in part.artifacts if artifact.kind == "step"
        )
        candidate = EnginePartArtifact(
            role=role,
            component_id=part.component.id,
            step_path=Path(part.facts["exports"]["step"]).resolve(),
            artifact_sha256=step_artifact.sha256,
        )
        artifacts.append(candidate)
    artifacts = sorted(artifacts, key=lambda item: item.component_id)
    normalized_text = " ".join(
        [
            plan.brief.text,
            *(component.role for component in plan.components),
            *(brief.title for brief in plan.part_briefs),
        ]
    ).casefold()
    deck_values = {
        float(value)
        for brief in plan.part_briefs
        for key, value in brief.parameters.items()
        if key == "minimum_deck_clearance_mm"
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) >= 0.0
    }
    return EngineVerificationRequest(
        assembly_id=run_id,
        parts=tuple(artifacts),
        valve_train_present="valve" in normalized_text or "camshaft" in normalized_text,
        crankcase_present="crankcase" in normalized_text,
        assembly_pose_plan=tuple(plan.assembly_pose_plan),
        resolved_component_poses=resolved_component_poses,
        minimum_deck_clearance_mm=(next(iter(deck_values)) if len(deck_values) == 1 else None),
    )


def _engine_release_validation_results(
    run_id: str,
    generation: str,
    release: AssemblyReleaseLedger,
    request: EngineVerificationRequest,
    successful: list[_SuccessfulPart],
    manifest_artifacts: tuple[Artifact, ...],
    outcome: EngineVerificationOutcome,
    *,
    start_index: int,
) -> list[ValidationResult]:
    token = run_id.removeprefix("run-")
    step_artifacts = tuple(
        artifact
        for part in successful
        for artifact in part.artifacts
        if artifact.kind == "step"
    )
    evidence_artifacts = (*step_artifacts, *manifest_artifacts)
    refs = [
        ArtifactEvidenceRef(
            artifact=artifact.id,
            artifact_kind=(artifact.kind if artifact.kind in {"step", "stl", "facts"} else "other"),
            sha256=artifact.sha256,
            run=run_id,
            producer=artifact.producer,
            generation=generation,
        )
        for artifact in evidence_artifacts
        if artifact.sha256
    ]
    status_map = {
        VerdictStatus.VERIFIED_CORRECT: "pass",
        VerdictStatus.VERIFIED_WRONG: "fail",
        VerdictStatus.NOT_ATTEMPTED: "not_evaluated",
        VerdictStatus.NOT_VERIFIABLE: "unavailable",
    }
    expected_by_check: dict[str, dict[str, Any]] = {
        ENGINE_MATING_CHECK_ID: {
            "required_fit_count": 4,
            "required_status": VerdictStatus.VERIFIED_CORRECT.value,
        },
        ENGINE_ASSEMBLABILITY_CHECK_ID: {
            "required_status": VerdictStatus.VERIFIED_CORRECT.value,
            "required_declarations": [
                "body-level install member identities",
                "final body poses",
                "prerequisites and order",
                "linear or rotational path candidates",
                "allowed final contacts and capture relations",
            ],
        },
        ENGINE_MOBILITY_CHECK_ID: {
            "functional_dof": 1,
            "required_status": VerdictStatus.VERIFIED_CORRECT.value,
        },
        ENGINE_FULL_CYCLE_MOTION_CHECK_ID: {
            "cycle_degrees": 720,
            "required_status": VerdictStatus.VERIFIED_CORRECT.value,
        },
        ENGINE_VALVE_OVERLAP_CHECK_ID: {
            "required_status": VerdictStatus.VERIFIED_CORRECT.value,
        },
    }
    return [
        ValidationResult(
            id=f"vr-{token}-{start_index + index:04d}",
            check=check.check_id,
            severity="hard",
            status=status_map[check.status],
            target={"assembly": run_id},
            measured={
                "verdict_status": check.status.value,
                "release_aggregate_status": release.status.value,
                "mating_set_sha256": outcome.mating_set_sha256,
                "functional_dof": outcome.functional_dof,
                "motion_obstruction_roles": list(outcome.motion_obstruction_roles),
                "assembly_pose_plan": [
                    pose.model_dump(mode="json") for pose in request.assembly_pose_plan
                ],
                "resolved_component_poses": {
                    component_id: {
                        "translation_mm": list(pose.t),
                        "rotation_quat": list(pose.q),
                    }
                    for component_id, pose in request.resolved_component_poses.items()
                },
                "assemblability_evidence": dict(outcome.assemblability_evidence),
                **dict(outcome.details.get(check.check_id, {})),
            },
            expected=expected_by_check[check.check_id],
            message=check.reason,
            suggested_fix=(
                None
                if check.status is VerdictStatus.VERIFIED_CORRECT
                else "complete this required measured assembly verification and retry release"
            ),
            run=run_id,
            state_version=generation,
            producer="assembly-composer.engine-verification",
            evidence=list(refs),
            requires_geometry_evidence=True,
        )
        for index, check in enumerate(release.required_checks, start=1)
    ]


def _validation_results(
    run_id: str,
    generation: str,
    successful: list[_SuccessfulPart],
    statuses: list[PartCompositionStatus],
    poses: dict[str, Pose],
    interference_runner: InterferenceRunner,
) -> list[ValidationResult]:
    results: list[ValidationResult] = []
    token = run_id.removeprefix("run-")

    def add(
        *,
        check: str,
        status: str,
        message: str,
        target: dict[str, str] | None = None,
        measured: dict[str, Any] | None = None,
        expected: dict[str, Any] | None = None,
        producer: str,
        artifacts: tuple[Artifact, ...] = (),
        suggested_fix: str | None = None,
    ) -> None:
        refs = [
            ArtifactEvidenceRef(
                artifact=artifact.id,
                artifact_kind=(
                    artifact.kind if artifact.kind in {"facts", "step", "stl"} else "other"
                ),
                sha256=artifact.sha256,
                run=run_id,
                producer=artifact.producer,
                generation=generation,
            )
            for artifact in artifacts
            if artifact.sha256
        ]
        results.append(
            ValidationResult(
                id=f"vr-{token}-{len(results) + 1:04d}",
                check=check,
                severity="soft",
                status=status,
                target=target or {},
                measured=measured or {},
                expected=expected or {},
                message=message,
                suggested_fix=suggested_fix,
                run=run_id,
                state_version=generation,
                producer=producer,
                evidence=refs,
                requires_geometry_evidence=bool(refs),
            )
        )

    successful_by_id = {item.component.id: item for item in successful}
    for status in statuses:
        part = successful_by_id.get(status.component_id)
        if part is None:
            add(
                check="chk-part-generation",
                status="fail",
                message="; ".join(status.failure_reasons),
                target={"component": status.component_id},
                measured={
                    "method_class": status.method_class,
                    "verdict": status.verdict,
                },
                producer="assembly-composer.generation",
                suggested_fix="retry generation or narrow the part brief",
            )
            continue
        geometry_artifacts = tuple(
            artifact
            for artifact in part.artifacts
            if artifact.kind in {"facts", "other", "step", "stl"}
        )
        is_valid = part.facts.get("is_valid") is True
        solid_count = part.facts.get("solid_count")
        mesh = part.facts.get("stl_mesh")
        watertight = is_valid and solid_count == 1 and isinstance(mesh, Mapping)
        add(
            check="chk-mockup-watertight-solid",
            status="pass" if watertight else "warn",
            message=(
                "one valid solid with retained STL mesh evidence"
                if watertight
                else "watertight single-solid evidence is incomplete"
            ),
            target={"component": part.component.id},
            measured={
                "is_valid": is_valid,
                "method_class": part.status.method_class,
                "solid_count": solid_count,
                "stl_mesh": mesh,
                "verification_method_classes": part.result.evidence.get(
                    "verification_method_classes",
                    [],
                ),
            },
            expected={"is_valid": True, "solid_count": 1, "watertight_stl": True},
            producer=part.attempt.id,
            artifacts=geometry_artifacts,
        )
        volume = part.facts.get("volume_mm3")
        positive_volume = (
            isinstance(volume, (int, float))
            and not isinstance(volume, bool)
            and math.isfinite(float(volume))
            and float(volume) > 0
        )
        add(
            check="chk-mockup-positive-volume",
            status="pass" if positive_volume else "warn",
            message=("volume is positive" if positive_volume else "positive volume was not proven"),
            target={"component": part.component.id},
            measured={
                "method_class": part.status.method_class,
                "volume_mm3": volume,
            },
            expected={"minimum_volume_mm3": 0.0, "operator": "greater_than"},
            producer=part.attempt.id,
            artifacts=geometry_artifacts,
        )
        for finding in evaluate_rules(part.facts):
            finding_status = "warn" if finding.status == "fail" else finding.status
            add(
                check=finding.check,
                status=finding_status,
                message=finding.message,
                target={"component": part.component.id},
                measured={
                    **finding.measured,
                    "method_class": part.status.method_class,
                },
                expected=finding.expected,
                producer="assembly-composer.design-intent",
                artifacts=geometry_artifacts,
                suggested_fix=finding.suggested_fix,
            )

    _append_interference_results(
        add,
        successful,
        poses,
        interference_runner,
    )
    return results


def _append_interference_results(
    add: Callable[..., None],
    successful: list[_SuccessfulPart],
    poses: dict[str, Pose],
    interference_runner: InterferenceRunner,
) -> None:
    pairs = []
    for left, right in itertools.combinations(successful, 2):
        left_step = next(artifact for artifact in left.artifacts if artifact.kind == "step")
        right_step = next(artifact for artifact in right.artifacts if artifact.kind == "step")
        left_pose = poses[left.component.id]
        right_pose = poses[right.component.id]
        pairs.append(
            {
                "id_a": left.component.id,
                "body_id_a": f"body:{left.component.id}:solid:0",
                "step_a": left.facts["exports"]["step"],
                "source_frame_id_a": left.component.frame or f"frm-{left.component.id}-local",
                "target_frame_id_a": "frm-assembly-root",
                "pose_a": {
                    "translation_mm": list(left_pose.t),
                    "rotation_quat_wxyz": list(left_pose.q),
                },
                "id_b": right.component.id,
                "body_id_b": f"body:{right.component.id}:solid:0",
                "step_b": right.facts["exports"]["step"],
                "source_frame_id_b": right.component.frame or f"frm-{right.component.id}-local",
                "target_frame_id_b": "frm-assembly-root",
                "pose_b": {
                    "translation_mm": list(right_pose.t),
                    "rotation_quat_wxyz": list(right_pose.q),
                },
                "_artifacts": (left_step, right_step),
            }
        )
    if not pairs:
        add(
            check="chk-mockup-interference",
            status="skip",
            message="fewer than two generated solids were available for interference",
            producer="assembly-composer.interference",
        )
        return
    runner_pairs = [
        {key: value for key, value in pair.items() if key != "_artifacts"} for pair in pairs
    ]
    result = interference_runner(
        runner_pairs,
        length_unit="mm",
        coordinate_convention="right-handed-z-up",
    )
    if not result.ok:
        add(
            check="chk-mockup-interference",
            status="warn",
            message=f"interference check could not complete: {result.status}: {result.error}",
            producer="assembly-composer.interference",
            artifacts=tuple(artifact for pair in pairs for artifact in pair["_artifacts"]),
        )
        return
    records = result.facts.get("interference", [])
    for pair, record in zip(pairs, records, strict=True):
        common_volume = record.get("common_volume_mm3")
        clear = (
            isinstance(common_volume, (int, float))
            and not isinstance(common_volume, bool)
            and float(common_volume) <= 1e-6
        )
        add(
            check="chk-mockup-interference",
            status="pass" if clear else "warn",
            message=(
                "posed exact solids have no volumetric interference"
                if clear
                else f"posed exact solids overlap by {common_volume} mm^3"
            ),
            target={"component": pair["id_a"], "other_component": pair["id_b"]},
            measured=dict(record),
            expected={"maximum_common_volume_mm3": 1e-6},
            producer="assembly-composer.interference",
            artifacts=pair["_artifacts"],
        )


def _part_failure_refusal(plan: DesignPlan, statuses: list[PartCompositionStatus]) -> RefusalReport:
    failures = [status for status in statuses if status.status == "failed"]
    return RefusalReport(
        brief=plan.brief.text,
        reasons=[
            f"{len(failures)} of {len(statuses)} planned generated parts did not produce "
            "usable STEP/STL artifacts."
        ],
        ambiguous=[
            "The successful subset is packaged as a partial mockup and is not a complete assembly."
        ],
        questions=["Should the failed part briefs be narrowed and retried?"],
        validation_errors=[
            f"{status.component_id}: {'; '.join(status.failure_reasons)}" for status in failures
        ],
        suggested_scope="Retry only the failed components while retaining the successful subset.",
    )


def _report(
    run_id: str,
    tier: ValidationTier,
    assumptions: tuple[str, ...],
    statuses: list[PartCompositionStatus],
    results: list[ValidationResult],
    bom_items: list[Any],
    refusal: RefusalReport | None,
    engine_release: AssemblyReleaseLedger | None,
) -> str:
    lines = [
        f"# Design Run Report — {run_id}",
        "",
        f"Validation tier: **{tier.upper()}**",
        "",
        "This output is an advisory mockup, not a proven engineering design.",
        "",
        "## Assumptions",
        "",
        *[f"- {assumption}" for assumption in assumptions],
        "",
        "## Part status",
        "",
        "| component | status | verdict | source |",
        "|---|---|---|---|",
    ]
    for status in statuses:
        source = status.recipe_id or status.method_class
        lines.append(f"| `{status.component_id}` | {status.status} | {status.verdict} | {source} |")
    lines.extend(["", "## Advisory checks", ""])
    for result in results:
        lines.append(f"- **{result.status.upper()}** `{result.check}` — {result.message}")
    if engine_release is not None:
        lines.extend(
            [
                "",
                "## Production release",
                "",
                f"Aggregate: **{engine_release.status.value}**",
                *[
                    f"- `{item.check_id}`: **{item.status.value}** — {item.reason}"
                    for item in engine_release.required_checks
                ],
            ]
        )
    if refusal is not None:
        lines.extend(
            [
                "",
                "## Partial-result refusal",
                "",
                *[f"- {reason}" for reason in refusal.reasons],
                *[f"- {error}" for error in refusal.validation_errors],
            ]
        )
    lines.extend(
        [
            "",
            "## BOM",
            "",
            to_markdown(bom_items).rstrip(),
            "",
            "_Verify dimensions, loads, materials, and attachment details before fabrication._",
            "",
        ]
    )
    return "\n".join(lines)


def _refusal_report(run_id: str, assumptions: tuple[str, ...], refusal: RefusalReport) -> str:
    return "\n".join(
        [
            f"# Design Run Report — {run_id}",
            "",
            "Validation tier: **MOCKUP**",
            "",
            "Result: **PARTIAL — PLANNING REFUSAL**",
            "",
            "## Assumptions and ambiguities",
            "",
            *[f"- {assumption}" for assumption in assumptions],
            "",
            "## Refusal reasons",
            "",
            *[f"- {reason}" for reason in refusal.reasons],
            "",
            "## Questions",
            "",
            *[f"- {question}" for question in refusal.questions],
            "",
        ]
    )


def _write_json(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _build_partial_package(
    package_path: Path,
    root: Path,
    run: DesignRun,
    refusal: RefusalReport | None,
) -> None:
    available = [
        root / "artifacts" / name
        for name in ("bom.csv", "report.md", "scene.json", "refusal.json")
        if (root / "artifacts" / name).is_file()
    ]
    manifest = {
        "partial": True,
        "refusal": refusal.model_dump(mode="json") if refusal is not None else None,
        "run": run.id,
        "tier": "mockup",
        "files": [
            {
                "file": path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path in available
        ],
    }
    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in available:
            _write_zip_member(archive, path.name, path.read_bytes())
        _write_zip_member(
            archive,
            "partial-manifest.json",
            (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(),
        )


def _write_zip_member(archive: zipfile.ZipFile, name: str, content: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=_PARTIAL_ZIP_TIMESTAMP)
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, content)


def _generate_adapted_recipe(brief: PartBrief, source: str, recipe_id: str) -> PartResult:
    return GenerationLoop(model=_StaticRecipeModel(source, recipe_id)).generate_part(brief)


def _select_admitted_recipe(
    brief: PartBrief,
) -> tuple[RecipeRecord, dict[str, Any]] | None:
    database = _recipe_database_path(brief)
    if database is None or not database.is_file():
        return None
    family = _FAMILY_ALIASES.get(brief.category, brief.category)
    process = _PROCESS_TAGS.get(brief.process)
    features = _capability_features(brief)
    matches: list[tuple[tuple[int, int, str], RecipeRecord, dict[str, Any]]] = []
    with SQLiteRecipeRepository(database) as repository:
        for record in repository.list():
            if record.admission_status != "admitted":
                continue
            signature = record.compatibility
            if signature.part_family != family:
                continue
            if process is not None and process not in signature.processes:
                continue
            if not features.issubset(set(signature.features)):
                continue
            parameters = _recipe_parameters(record, brief)
            if parameters is None:
                continue
            exact_features = int(set(signature.features) == features)
            matches.append(
                (
                    (-exact_features, -len(record.validation_history), record.recipe_id),
                    record,
                    parameters,
                )
            )
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    _rank, record, parameters = matches[0]
    return record, parameters


def _recipe_database_path(brief: PartBrief) -> Path | None:
    """Resolve the shared admitted-recipe store before the per-run fallback."""

    configured = os.environ.get("LATTICE_RECIPES_DB_PATH", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return brief.recipe_db_path


def _capability_features(brief: PartBrief) -> set[str]:
    normalized = f"{brief.category} {brief.title} {brief.description}".casefold()
    return {tag for term, tag in _FEATURE_TERMS.items() if term in normalized}


def _recipe_parameters(record: RecipeRecord, brief: PartBrief) -> dict[str, Any] | None:
    values: dict[str, Any] = {}
    for spec in record.parameters:
        value = _parameter_value(spec.key, brief.parameters)
        if value is None:
            if spec.required:
                return None
            continue
        values[spec.key] = value
    try:
        return record.validate_parameters(values)
    except ValueError:
        return None


def _parameter_value(key: str, parameters: Mapping[str, Any]) -> Any | None:
    if key in parameters:
        return parameters[key]
    aliases = {
        "length_mm": ("width_mm", "depth_mm"),
        "width_mm": ("depth_mm", "length_mm"),
        "thickness_mm": ("height_mm", "wall_thickness_mm"),
        "height_mm": ("thickness_mm",),
    }
    return next((parameters[name] for name in aliases.get(key, ()) if name in parameters), None)
