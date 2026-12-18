"""Authoritative in-process release evaluation runner.

Every enabled benchmark executes in a fresh run directory.  The request is
persisted as a canonical ``DesignBrief`` and in the ``DesignRun`` trigger, and
the result JSON records the exact run, immutable generation, artifacts, and
validation evidence.  Disabled targets remain visible with a concrete reason.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import shutil
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

from .benchmarks import (
    BENCHMARKS,
    Benchmark,
    ReferenceEvidenceContract,
    enabled_benchmarks,
)
from .kpi import (
    KpiRecord,
    compute_requirement_trace_kpi,
    count_attempts,
    count_repairs,
    format_failure_diagnostics,
    save_result,
)

EVALS_PKG = Path(__file__).resolve().parents[1]
EVAL_RUNS_DIR = EVALS_PKG / "runs"
REGRESSION_POLICY = "explicit_contracts_no_self_generated_baseline"

_REFERENCE_PCB_X_MM = 60.0
_REFERENCE_PCB_Y_MM = 40.0
_REFERENCE_PCB_THICKNESS_MM = 1.6
_REFERENCE_PCB_HOLE_DIAMETER_MM = 3.4
_REFERENCE_PCB_HOLE_CENTERS_MM = (
    (-26.0, -16.0),
    (-26.0, 16.0),
    (26.0, -16.0),
    (26.0, 16.0),
)
_RELEASE_CAD_TIMEOUT_S = 180
_FAILURE_RUNS_ENV = "LATTICE_EVAL_FAILURE_DIR"
_FAILURE_STATUSES = frozenset({"fail", "execution_error", "unsupported", "unavailable"})


def _print_list() -> None:
    header = ("id", "job_class", "status", "runner", "break", "reason")
    rows = [
        (
            benchmark.id,
            benchmark.job_class,
            (
                "enabled-pass"
                if benchmark.runnable and benchmark.expected_pass
                else "enabled-gap"
                if benchmark.runnable
                else "disabled"
            ),
            benchmark.runner,
            "yes" if benchmark.expected_break else "no",
            benchmark.disabled_reason or benchmark.expected_gap_reason or "-",
        )
        for benchmark in BENCHMARKS
    ]
    widths = [max(len(str(row[index])) for row in [header, *rows]) for index in range(len(header))]

    def fmt(row: tuple) -> str:
        return "  ".join(str(cell).ljust(width) for cell, width in zip(row, widths))

    print(fmt(header))
    print(fmt(tuple("-" * width for width in widths)))
    for row in rows:
        print(fmt(row))


def _import_state_builder(target_run_py: Path):
    """Import ``state_builder.py`` from a canonical example target."""
    sb_path = target_run_py.parent / "state_builder.py"
    if not sb_path.is_file():
        raise FileNotFoundError(f"state_builder.py not found: {sb_path}")
    module_name = f"_eval_sb_{target_run_py.parent.name}_{uuid.uuid4().hex[:8]}"
    spec = importlib.util.spec_from_file_location(module_name, sb_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load canonical state builder: {sb_path}")
    module = importlib.util.module_from_spec(spec)
    example_dir = str(target_run_py.parent)
    added = example_dir not in sys.path
    if added:
        sys.path.insert(0, example_dir)
    try:
        spec.loader.exec_module(module)
    finally:
        if added and example_dir in sys.path:
            sys.path.remove(example_dir)
    return module


def _request_sha256(benchmark: Benchmark) -> str:
    return hashlib.sha256(benchmark.request_text.encode("utf-8")).hexdigest()


def _project_id(entities: list[Any]) -> str:
    from design_state import Project

    projects = [entity for entity in entities if isinstance(entity, Project)]
    if len(projects) != 1:
        raise ValueError(f"benchmark state must contain exactly one Project, got {len(projects)}")
    return projects[0].id


def _write_reference_pcb_step(step_path: Path) -> str:
    """Write the measured PCB fixture that the enclosure state declares."""
    import cadquery as cq

    board = (
        cq.Workplane("XY")
        .box(
            _REFERENCE_PCB_X_MM,
            _REFERENCE_PCB_Y_MM,
            _REFERENCE_PCB_THICKNESS_MM,
            centered=(True, True, False),
        )
        .faces(">Z")
        .workplane()
        .pushPoints(list(_REFERENCE_PCB_HOLE_CENTERS_MM))
        .hole(_REFERENCE_PCB_HOLE_DIAMETER_MM)
        .translate((0.0, 0.0, -_REFERENCE_PCB_THICKNESS_MM))
    )
    cq.exporters.export(board, str(step_path))
    return hashlib.sha256(step_path.read_bytes()).hexdigest()


def _bind_reference_step(entities: list[Any], out_dir: Path) -> list[Any]:
    """Create and bind a real, hash-pinned PCB STEP fixture for the enclosure eval."""
    from design_state import Component, GeometryRef, InputArtifact, ReferenceDatum

    inputs_dir = out_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    step_path = inputs_dir / "canonical-pcb-60x40.step"
    step_sha256 = _write_reference_pcb_step(step_path)
    input_artifact = InputArtifact(
        id="inp-eval-pcb-reference",
        kind="reference_step",
        path="inputs/canonical-pcb-60x40.step",
        sha256=step_sha256,
        provenance={
            "source": "evals.canonical_reference_fixture",
            "generator": "cadquery.box_with_through_holes",
            "dimensions_mm": [
                _REFERENCE_PCB_X_MM,
                _REFERENCE_PCB_Y_MM,
                _REFERENCE_PCB_THICKNESS_MM,
            ],
            "mounting_holes": {
                "diameter_mm": _REFERENCE_PCB_HOLE_DIAMETER_MM,
                "centers_mm": [list(center) for center in _REFERENCE_PCB_HOLE_CENTERS_MM],
            },
        },
    )

    matches = [
        (index, entity)
        for index, entity in enumerate(entities)
        if isinstance(entity, Component) and entity.id == "cmp-pcb"
    ]
    if len(matches) != 1:
        raise ValueError(f"enclosure reference contract needs one cmp-pcb, got {len(matches)}")
    index, component = matches[0]
    entities[index] = component.model_copy(
        update={
            "geometry": GeometryRef(
                kind="step_ref",
                input_artifact=input_artifact.id,
                sha256=step_sha256,
                source_datum=ReferenceDatum(),
                target_frame=component.frame,
                target_interface="ifc-pcb-holes",
                translation_mm=(0.0, 0.0, 0.0),
                rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
                units="mm",
                coordinate_convention="right-handed-z-up",
                approval="user_approved",
            )
        }
    )
    return [*entities, input_artifact]


def _build_state(
    benchmark: Benchmark,
    out_dir: Path,
) -> tuple[list[Any], dict[str, Any], Any, str]:
    from design_state import DesignBrief

    if not benchmark.runnable or benchmark.target is None:
        reason = benchmark.disabled_reason or "no runnable target"
        raise ValueError(f"benchmark {benchmark.id!r} is disabled: {reason}")
    if not benchmark.target.is_file():
        raise FileNotFoundError(
            f"enabled benchmark {benchmark.id!r} target is missing: {benchmark.target}"
        )

    if benchmark.runner == "canonical_example":
        state_builder = _import_state_builder(benchmark.target)
        entities, stacks = state_builder.build_state()
        project_id = _project_id(entities)
        brief = DesignBrief(
            id=f"brf-eval-{benchmark.id}",
            project=project_id,
            text=benchmark.request_text,
            params=dict(benchmark.request_params),
        )
        entities = [*entities, brief]
        intake_mode = "canonical_fixture_with_persisted_brief"
    elif benchmark.runner == "enclosure_brief":
        from agent_orchestrator.enclosure_intake import plan_enclosure_state

        brief = DesignBrief(
            id=f"brf-eval-{benchmark.id}",
            project=f"prj-eval-{benchmark.id}",
            text=benchmark.request_text,
            params=dict(benchmark.request_params),
        )
        planner_brief = brief.model_copy(deep=True)
        entities, stacks = plan_enclosure_state(
            planner_brief,
            reference_components=set(benchmark.reference_components),
        )
        entities = _bind_reference_step([*entities, brief], out_dir)
        intake_mode = "canonical_design_brief_planner"
    else:  # pragma: no cover - RunnerKind and registry tests close this branch
        raise ValueError(f"unsupported eval runner {benchmark.runner!r}")

    _assert_state_contract(benchmark, entities, brief)
    return entities, stacks, brief, intake_mode


def _assert_state_contract(benchmark: Benchmark, entities: list[Any], brief: Any) -> None:
    from design_state import Component, DesignBrief, InputArtifact, Project

    by_id = {getattr(entity, "id", None): entity for entity in entities}
    missing = [entity_id for entity_id in benchmark.required_entity_ids if entity_id not in by_id]
    if missing:
        raise AssertionError(
            f"benchmark {benchmark.id!r} is missing contract entities: {', '.join(missing)}"
        )
    if not isinstance(brief, DesignBrief):
        raise AssertionError("benchmark request was not converted to a DesignBrief")
    if brief.text != benchmark.request_text or brief.params != benchmark.request_params:
        raise AssertionError("canonical DesignBrief does not preserve the benchmark request")
    projects = [entity for entity in entities if isinstance(entity, Project)]
    if len(projects) != 1 or projects[0].job_class != benchmark.job_class:
        raise AssertionError(
            f"benchmark {benchmark.id!r} state does not declare job_class {benchmark.job_class!r}"
        )

    if benchmark.runner == "enclosure_brief":
        component = by_id.get("cmp-pcb")
        if not isinstance(component, Component) or component.geometry is None:
            raise AssertionError("enclosure eval has no canonical PCB reference component")
        geometry = component.geometry
        inputs = [entity for entity in entities if isinstance(entity, InputArtifact)]
        if (
            geometry.kind != "step_ref"
            or geometry.target_frame != component.frame
            or geometry.target_interface != "ifc-pcb-holes"
            or geometry.units != "mm"
            or geometry.coordinate_convention != "right-handed-z-up"
            or geometry.approval != "user_approved"
            or len(inputs) != 1
            or inputs[0].id != geometry.input_artifact
            or inputs[0].sha256 != geometry.sha256
        ):
            raise AssertionError("enclosure eval reference STEP binding is incomplete")


def _artifact_records(
    entities: list[Any], persisted_run: Any, run_dir: Path
) -> list[dict[str, Any]]:
    from design_state import Artifact

    run_id = persisted_run.id
    registered_ids = list(persisted_run.artifacts)
    if len(set(registered_ids)) != len(registered_ids):
        raise AssertionError("final DesignRun artifact registry contains duplicate IDs")
    owned = [
        entity
        for entity in entities
        if isinstance(entity, Artifact) and entity.run == run_id
    ]
    owned_by_id = {artifact.id: artifact for artifact in owned}
    if len(owned_by_id) != len(owned) or set(owned_by_id) != set(registered_ids):
        raise AssertionError(
            "final DesignRun artifact registry does not exactly own its artifact rows"
        )

    records: list[dict[str, Any]] = []
    for artifact in sorted(
        (
            artifact for artifact in owned if not artifact.stale
        ),
        key=lambda entity: entity.id,
    ):
        if not artifact.sha256:
            raise AssertionError(f"artifact {artifact.id} has no SHA-256")
        path = (run_dir / artifact.path).resolve()
        try:
            path.relative_to(run_dir)
        except ValueError as exc:
            raise AssertionError(f"artifact {artifact.id} escapes the eval run") from exc
        if not path.is_file():
            raise AssertionError(f"artifact {artifact.id} is missing: {path}")
        actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_sha256 != artifact.sha256:
            raise AssertionError(f"artifact {artifact.id} bytes do not match registered SHA-256")
        records.append(
            {
                "id": artifact.id,
                "run": artifact.run,
                "kind": artifact.kind,
                "path": artifact.path,
                "sha256": artifact.sha256,
                "producer": artifact.producer,
            }
        )
    return records


def _evidence_records(
    results: list[Any], artifacts: list[dict[str, Any]], run_id: str
) -> list[dict[str, Any]]:
    artifacts_by_id = {artifact["id"]: artifact for artifact in artifacts}
    if len(artifacts_by_id) != len(artifacts):
        raise AssertionError("registered artifact IDs must be unique")
    results_by_id = {result.id: result for result in results}
    records: list[dict[str, Any]] = []
    for result in sorted(results, key=lambda item: item.id):
        if result.run != run_id or not result.state_version:
            raise AssertionError(
                f"validation result {result.id} is not owned by the final run generation"
            )
        refs: list[dict[str, Any]] = []
        artifact_ref_count = 0
        for raw_ref in result.evidence:
            ref = raw_ref.model_dump(mode="json") if hasattr(raw_ref, "model_dump") else dict(raw_ref)
            if ref.get("kind") == "artifact":
                artifact = artifacts_by_id.get(ref.get("artifact"))
                if artifact is None:
                    raise AssertionError(
                        f"validation result {result.id} cites unregistered artifact "
                        f"{ref.get('artifact')!r}"
                    )
                evidence_kind = (
                    artifact["kind"]
                    if artifact["kind"] in {"facts", "step", "stl"}
                    else "other"
                )
                if (
                    ref.get("run") != run_id
                    or artifact.get("run") != run_id
                    or ref.get("sha256") != artifact["sha256"]
                    or ref.get("artifact_kind") != evidence_kind
                    or ref.get("producer") != artifact["producer"]
                    or ref.get("generation") != result.state_version
                ):
                    raise AssertionError(
                        f"validation result {result.id} has invalid artifact ownership"
                    )
                artifact_ref_count += 1
            elif ref.get("kind") == "validation_result":
                cited = results_by_id.get(ref.get("result_id"))
                if cited is None or cited.check != ref.get("check"):
                    raise AssertionError(
                        f"validation result {result.id} cites invalid result evidence"
                    )
            else:
                raise AssertionError(
                    f"validation result {result.id} has unsupported evidence kind "
                    f"{ref.get('kind')!r}"
                )
            refs.append(ref)
        if (
            result.requires_geometry_evidence
            and result.status in {"pass", "fail"}
            and artifact_ref_count == 0
        ):
            raise AssertionError(f"geometry result {result.id} has no artifact evidence")
        records.append(
            {
                "id": result.id,
                "check": result.check,
                "severity": result.severity,
                "status": result.status,
                "target": result.target,
                "state_version": result.state_version,
                "producer": result.producer,
                "evidence": refs,
            }
        )
    return records


def _verify_passing_package_artifact(
    artifact: dict[str, Any], run_dir: Path
) -> None:
    """Independently verify package structure after byte/hash ownership checks."""

    from common.errors import PackagingError
    from package_builder import verify_package

    package_path = (run_dir / artifact["path"]).resolve()
    try:
        package_path.relative_to(run_dir)
    except ValueError as exc:  # pragma: no cover - _artifact_records closes this first
        raise AssertionError("package artifact escapes the eval run") from exc
    try:
        verify_package(package_path)
    except PackagingError as exc:
        raise AssertionError(
            f"passing eval package {artifact['id']} failed independent verification"
        ) from exc


def _fact_records(
    artifacts: list[dict[str, Any]], run_dir: Path
) -> list[dict[str, Any]]:
    """Embed exact registered facts in the KPI without inventing a baseline."""
    records: list[dict[str, Any]] = []
    for artifact in artifacts:
        if artifact["kind"] != "facts":
            continue
        path = run_dir / artifact["path"]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AssertionError(
                f"registered facts artifact {artifact['id']} is not valid JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise AssertionError(
                f"registered facts artifact {artifact['id']} must contain an object"
            )
        records.append(
            {
                "artifact": artifact["id"],
                "path": artifact["path"],
                "sha256": artifact["sha256"],
                "payload": payload,
            }
        )
    return records


def _persisted_validation_results(
    entities: list[Any],
    persisted_run: Any,
    live_results: list[Any],
) -> list[Any]:
    """Return only validation rows committed by the final DesignRun.

    The controller return object is a convenience view, not immutable evidence.
    Its IDs and complete payloads must agree with the validation rows referenced
    by the restored final-generation DesignRun before the evaluator uses them.
    """

    from design_state import ValidationResult

    expected_ids = list(persisted_run.validation_results)
    if not expected_ids or len(set(expected_ids)) != len(expected_ids):
        raise AssertionError(
            "final DesignRun must reference a non-empty unique validation result set"
        )
    persisted_by_id = {
        entity.id: entity
        for entity in entities
        if isinstance(entity, ValidationResult) and entity.run == persisted_run.id
    }
    if not set(expected_ids).issubset(persisted_by_id):
        raise AssertionError(
            "final generation is missing validation rows referenced by "
            "DesignRun.validation_results"
        )
    live_by_id = {result.id: result for result in live_results}
    if (
        len(live_by_id) != len(live_results)
        or [result.id for result in live_results] != expected_ids
        or set(live_by_id) != set(expected_ids)
    ):
        raise AssertionError(
            "live controller validation IDs do not match the final generation"
        )

    persisted_results = [persisted_by_id[result_id] for result_id in expected_ids]
    for persisted in persisted_results:
        live = live_by_id[persisted.id]
        if live.model_dump(mode="json") != persisted.model_dump(mode="json"):
            raise AssertionError(
                f"live controller validation {persisted.id} differs from "
                "the immutable final generation"
            )
    return persisted_results


def _reference_evidence_record(
    contract: ReferenceEvidenceContract,
    entities: list[Any],
    results: list[Any],
    artifacts: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    run_dir: Path,
) -> dict[str, Any]:
    """Verify one benchmark reference from source bytes through validation.

    A passing release benchmark may not rely on a declared component outline.
    This contract requires the exact source artifact, independently measured
    reference facts, matched interface probes, and the final hole-diameter
    validation to agree on their artifact hashes.
    """

    from design_state import Component, InputArtifact, Interface

    components = [
        entity
        for entity in entities
        if isinstance(entity, Component) and entity.id == contract.component_id
    ]
    interfaces = [
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == contract.interface_id
    ]
    inputs = [
        entity
        for entity in entities
        if isinstance(entity, InputArtifact)
        and entity.id == contract.input_artifact_id
    ]
    if len(components) != 1 or len(interfaces) != 1 or len(inputs) != 1:
        raise AssertionError(
            f"reference contract {contract.component_id}/{contract.interface_id} "
            "is missing its unique component, interface, or input artifact"
        )
    component, interface, input_artifact = components[0], interfaces[0], inputs[0]
    geometry = component.geometry
    if (
        interface.component != component.id
        or interface.id not in component.interfaces
        or geometry.kind != "step_ref"
        or geometry.input_artifact != input_artifact.id
        or geometry.sha256 != input_artifact.sha256
        or geometry.target_frame != component.frame
        or geometry.target_interface != interface.id
        or geometry.approval != "catalog_approved"
        or input_artifact.path != contract.input_path
        or input_artifact.provenance != contract.to_dict()["provenance"]
    ):
        raise AssertionError(
            f"reference contract {contract.component_id}/{contract.interface_id} "
            "does not match the authenticated catalog binding"
        )

    source_path = (run_dir / input_artifact.path).resolve()
    try:
        source_path.relative_to(run_dir)
    except ValueError as exc:
        raise AssertionError(
            f"reference input {input_artifact.id} escapes the eval run"
        ) from exc
    if (
        not source_path.is_file()
        or hashlib.sha256(source_path.read_bytes()).hexdigest()
        != input_artifact.sha256
    ):
        raise AssertionError(
            f"reference input {input_artifact.id} bytes do not match its SHA-256"
        )

    reference_facts = [
        item
        for item in facts
        if item["payload"].get("kind") == "reference_step_geometry"
        and item["payload"].get("artifact_id") == input_artifact.id
    ]
    if len(reference_facts) != 1:
        raise AssertionError(
            f"reference input {input_artifact.id} needs exactly one measured facts artifact"
        )
    fact_record = reference_facts[0]
    payload = fact_record["payload"]
    posed_export = payload.get("posed_export")
    measurement = payload.get("measured_geometry")
    measured_facts = (
        measurement.get("facts")
        if isinstance(measurement, dict) and measurement.get("status") == "ok"
        else None
    )
    posed_sha256 = (
        posed_export.get("sha256") if isinstance(posed_export, dict) else None
    )
    if (
        payload.get("source_sha256") != input_artifact.sha256
        or payload.get("target_frame_id") != component.frame
        or payload.get("reference_scope") != contract.provenance.get("scope")
        or payload.get("solid_count") != 1
        or payload.get("is_valid") is not True
        or not isinstance(posed_export, dict)
        or posed_export.get("source_sha256") != input_artifact.sha256
        or posed_export.get("target_frame_id") != component.frame
        or posed_export.get("reimport_verified") is not True
        or not isinstance(posed_sha256, str)
        or len(posed_sha256) != 64
        or not isinstance(measured_facts, dict)
        or measured_facts.get("kind") != "verified_step_measurements"
        or measured_facts.get("source_sha256") != posed_sha256
    ):
        raise AssertionError(
            f"reference facts for {input_artifact.id} are not hash-bound measured geometry"
        )

    probe_results = measured_facts.get("hole_probe_results")
    expected_probe_ids = set(contract.probe_ids)
    if (
        not isinstance(probe_results, list)
        or len(probe_results) != len(contract.probe_ids)
        or {
            probe.get("id")
            for probe in probe_results
            if isinstance(probe, dict)
        }
        != expected_probe_ids
    ):
        raise AssertionError(
            f"reference facts for {input_artifact.id} do not cover the exact probe set"
        )
    expected_diameter = interface.spec.get("hole_dia_mm")
    if isinstance(expected_diameter, bool) or not isinstance(
        expected_diameter, (int, float)
    ):
        raise AssertionError(
            f"reference interface {interface.id} has no numeric hole diameter"
        )
    for probe in probe_results:
        actual = probe.get("actual")
        openness = actual.get("openness") if isinstance(actual, dict) else None
        if (
            probe.get("matched") is not True
            or not isinstance(actual, dict)
            or actual.get("artifact_sha256") != posed_sha256
            or actual.get("through") is not True
            or not isinstance(openness, dict)
            or openness.get("negative_axis_end") != "open"
            or openness.get("positive_axis_end") != "open"
            or not math.isclose(
                float(probe.get("expected_diameter_mm", math.nan)),
                float(expected_diameter),
                rel_tol=1e-9,
                abs_tol=1e-7,
            )
            or not math.isclose(
                float(actual.get("diameter_mm", math.nan)),
                float(expected_diameter),
                rel_tol=1e-9,
                abs_tol=0.05,
            )
        ):
            raise AssertionError(
                f"reference probe {probe.get('id')!r} is not a matched measured through-hole"
            )

    reference_results = [
        result
        for result in results
        if result.check == "chk-reference-geometry"
        and result.target.get("component") == component.id
    ]
    hole_results = [
        result
        for result in results
        if result.check == "chk-hole-dia"
        and result.target.get("interface") == interface.id
    ]
    if len(reference_results) != 1 or len(hole_results) != 1:
        raise AssertionError(
            f"reference contract {component.id}/{interface.id} lacks unique validation rows"
        )
    reference_result, hole_result = reference_results[0], hole_results[0]
    measured_holes = hole_result.measured.get("measured_holes")
    non_evaluable_interference = [
        result
        for result in results
        if result.check == "chk-interference-not-evaluable"
        and result.target.get("component") == component.id
    ]
    camera_interference = [
        result
        for result in results
        if result.check == "chk-interference"
        and component.id
        in json.dumps(
            {
                "target": result.target,
                "measured": result.measured,
            },
            sort_keys=True,
        )
    ]
    if (
        reference_result.status != "pass"
        or reference_result.measured.get("input_sha256") != input_artifact.sha256
        or reference_result.measured.get("artifact_id") != input_artifact.id
        or reference_result.measured.get("source_sha256") != input_artifact.sha256
        or reference_result.measured.get("reference_scope")
        != contract.provenance.get("scope")
        or hole_result.status != "pass"
        or hole_result.measured.get("artifact_sha256") != posed_sha256
        or hole_result.measured.get("expected_count") != len(contract.probe_ids)
        or not isinstance(measured_holes, list)
        or len(measured_holes) != len(contract.probe_ids)
        or any(
            not isinstance(hole, dict)
            or hole.get("artifact_sha256") != posed_sha256
            or hole.get("through") is not True
            for hole in measured_holes
        )
        or len(non_evaluable_interference) != 1
        or non_evaluable_interference[0].severity != "soft"
        or non_evaluable_interference[0].status not in {"warn", "warning"}
        or non_evaluable_interference[0].measured.get("reference_scope")
        != contract.provenance.get("scope")
        or camera_interference
    ):
        raise AssertionError(
            f"reference contract {component.id}/{interface.id} did not preserve "
            "its measured-hole and mounting-only interference boundaries"
        )

    artifacts_by_id = {artifact["id"]: artifact for artifact in artifacts}
    reference_artifact_ids = {
        ref.artifact
        for ref in reference_result.evidence
        if getattr(ref, "kind", None) == "artifact"
    }
    hole_artifact_ids = {
        ref.artifact
        for ref in hole_result.evidence
        if getattr(ref, "kind", None) == "artifact"
    }
    posed_step_ids = {
        artifact["id"]
        for artifact in artifacts
        if artifact["kind"] == "step" and artifact["sha256"] == posed_sha256
    }
    if (
        fact_record["artifact"] not in reference_artifact_ids
        or not posed_step_ids
        or reference_artifact_ids.isdisjoint(posed_step_ids)
        or hole_artifact_ids.isdisjoint(posed_step_ids)
        or any(
            artifact_id not in artifacts_by_id
            for artifact_id in reference_artifact_ids | hole_artifact_ids
        )
    ):
        raise AssertionError(
            f"reference validation for {component.id}/{interface.id} is not bound "
            "to its measured facts and posed STEP artifacts"
        )

    return {
        "component_id": component.id,
        "interface_id": interface.id,
        "input_artifact_id": input_artifact.id,
        "source_sha256": input_artifact.sha256,
        "facts_artifact_id": fact_record["artifact"],
        "facts_sha256": fact_record["sha256"],
        "posed_step_sha256": posed_sha256,
        "matched_probe_ids": sorted(expected_probe_ids),
        "measurement_method_version": measured_facts.get(
            "measurement_method_version"
        ),
        "reference_scope": reference_result.measured.get("reference_scope"),
        "interference_status": "not_evaluated_mounting_interface_only",
        "reference_validation_result": reference_result.id,
        "hole_validation_result": hole_result.id,
    }


def _reference_evidence_records(
    benchmark: Benchmark,
    entities: list[Any],
    results: list[Any],
    artifacts: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    run_dir: Path,
) -> list[dict[str, Any]]:
    return [
        _reference_evidence_record(
            contract,
            entities,
            results,
            artifacts,
            facts,
            run_dir,
        )
        for contract in benchmark.required_reference_evidence
    ]


def _repair_validation_record(entities: list[Any], run_id: str) -> dict[str, Any]:
    from design_state import Attempt, RepairAction, ValidationResult

    results = {
        entity.id: entity
        for entity in entities
        if isinstance(entity, ValidationResult) and entity.run == run_id
    }
    failed_attempts = [
        entity
        for entity in entities
        if isinstance(entity, Attempt)
        and entity.run == run_id
        and entity.validation_status == "validated_fail"
    ]
    repairs = [
        entity
        for entity in entities
        if isinstance(entity, RepairAction) and entity.run == run_id
    ]
    triggered_checks: list[str] = []
    geometry_backed = 0
    for repair in repairs:
        if not repair.triggered_by:
            raise AssertionError(f"repair {repair.id} has no validator trigger")
        for result_id in repair.triggered_by:
            result = results.get(result_id)
            if result is None or result.status != "fail" or result.severity != "hard":
                raise AssertionError(
                    f"repair {repair.id} trigger {result_id!r} is not a hard product failure"
                )
            if not result.producer:
                raise AssertionError(f"repair trigger {result.id} has no product producer")
            triggered_checks.append(result.check)
            if result.requires_geometry_evidence and result.evidence:
                geometry_backed += 1
    return {
        "failed_attempt_ids": sorted(attempt.id for attempt in failed_attempts),
        "repair_ids": sorted(repair.id for repair in repairs),
        "triggered_checks": sorted(set(triggered_checks)),
        "geometry_backed_trigger_count": geometry_backed,
    }


def _execution_record(
    benchmark: Benchmark,
    result: Any,
    run_dir: Path,
    intake_mode: str,
    cad_timeout_s: int = _RELEASE_CAD_TIMEOUT_S,
) -> dict[str, Any]:
    from design_state import DesignBrief, DesignRun, StateStore

    generation = result.run.final_version
    if not generation:
        raise AssertionError("eval result has no immutable final generation")
    store = StateStore(run_dir / "state")
    entities = store.verify_generation(generation)
    manifest_path = run_dir / "state" / "generations" / generation / "MANIFEST.json"
    if not manifest_path.is_file():
        raise AssertionError(f"eval generation manifest is missing: {generation}")

    runs = [
        entity
        for entity in entities
        if isinstance(entity, DesignRun) and entity.id == result.run.id
    ]
    briefs = [
        entity
        for entity in entities
        if isinstance(entity, DesignBrief) and entity.id == f"brf-eval-{benchmark.id}"
    ]
    request_sha256 = _request_sha256(benchmark)
    if (
        len(runs) != 1
        or runs[0].trigger.get("text") != benchmark.request_text
        or runs[0].trigger.get("request_sha256") != request_sha256
        or len(briefs) != 1
        or briefs[0].text != benchmark.request_text
        or briefs[0].params != benchmark.request_params
    ):
        raise AssertionError("final generation does not own the exact benchmark request")
    persisted_run = runs[0]
    if result.run.model_dump(mode="json") != persisted_run.model_dump(mode="json"):
        raise AssertionError(
            "live controller DesignRun differs from the immutable final generation"
        )
    persisted_results = _persisted_validation_results(
        entities,
        persisted_run,
        result.results,
    )

    artifacts = _artifact_records(entities, persisted_run, run_dir)
    evidence = _evidence_records(persisted_results, artifacts, result.run.id)
    facts = _fact_records(artifacts, run_dir)
    reference_evidence = _reference_evidence_records(
        benchmark,
        entities,
        persisted_results,
        artifacts,
        facts,
        run_dir,
    )
    package_artifacts = [artifact for artifact in artifacts if artifact["kind"] == "package_zip"]
    if result.passed and len(package_artifacts) != 1:
        raise AssertionError(
            f"passing eval must own exactly one package artifact, got {len(package_artifacts)}"
        )
    if result.passed:
        _verify_passing_package_artifact(package_artifacts[0], run_dir)
    if result.passed and not facts:
        raise AssertionError("passing eval has no registered exact CAD facts")
    return {
        "schema_version": 1,
        "request": {
            "text": benchmark.request_text,
            "sha256": request_sha256,
            "params": benchmark.request_params,
            "consumed_as": intake_mode,
        },
        "execution_bounds": {"cad_timeout_s": cad_timeout_s},
        "baseline_contract": {
            "expected_pass": benchmark.expected_pass,
            "expected_gap_reason": benchmark.expected_gap_reason,
            "required_reference_evidence": [
                contract.to_dict()
                for contract in benchmark.required_reference_evidence
            ],
        },
        "run_id": result.run.id,
        "run_dir": str(run_dir),
        "generation": generation,
        "generation_manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "artifacts": artifacts,
        "facts": facts,
        "evidence": evidence,
        "reference_evidence": reference_evidence,
        "repair_validation": _repair_validation_record(entities, result.run.id),
    }


@contextmanager
def _capture_cad_execution_results() -> Iterator[list[dict[str, Any]]]:
    """Capture every generated-part CadResult without changing controller behavior."""

    import agent_orchestrator.controller as controller_module

    original = controller_module.run_part_script
    captured: list[dict[str, Any]] = []

    @wraps(original)
    def observed(*args: Any, **kwargs: Any) -> Any:
        part = kwargs.get("name")
        if part is None and len(args) > 3:
            part = args[3]
        out_dir = kwargs.get("out_dir")
        if out_dir is None and len(args) > 2:
            out_dir = args[2]
        started = time.monotonic()
        try:
            result = original(*args, **kwargs)
        except Exception as exc:
            captured.append(
                {
                    "part": str(part or "unknown"),
                    "attempt_dir": str(out_dir or ""),
                    "status": "raised_exception",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "wall_s": round(time.monotonic() - started, 3),
                }
            )
            raise
        captured.append(
            {
                "part": str(part or "unknown"),
                "attempt_dir": str(out_dir or ""),
                "status": result.status,
                "error_type": result.error_type,
                "error": result.error,
                "wall_s": round(time.monotonic() - started, 3),
            }
        )
        return result

    controller_module.run_part_script = observed
    try:
        yield captured
    finally:
        controller_module.run_part_script = original


def _validation_related_parts(result: Any, entities: list[Any]) -> tuple[str, ...]:
    by_id = {getattr(entity, "id", None): entity for entity in entities}
    related: set[str] = set()
    visited: set[str] = set()

    def visit(identifier: object) -> None:
        if not isinstance(identifier, str) or identifier in visited:
            return
        visited.add(identifier)
        entity = by_id.get(identifier)
        entity_type = getattr(entity, "type", None)
        if identifier.startswith("cmp-") or entity_type == "component":
            related.add(identifier)
            return
        component = getattr(entity, "component", None)
        if isinstance(component, str):
            related.add(component)
        for applied in getattr(entity, "applies_to", ()):
            visit(applied)

    for value in result.target.values():
        visit(value)
    return tuple(sorted(related))


def _failed_validation_diagnostics(
    results: list[Any],
    entities: list[Any],
) -> list[dict[str, Any]]:
    return [
        {
            "id": result.id,
            "check": result.check,
            "status": result.status,
            "severity": result.severity,
            "parts": list(_validation_related_parts(result, entities)),
            "target": dict(result.target),
            "measured": dict(result.measured),
            "message": result.message,
            "suggested_fix": result.suggested_fix,
        }
        for result in results
        if result.status in _FAILURE_STATUSES
    ]


def _retain_failed_eval_run(run_dir: Path) -> str | None:
    configured = os.environ.get(_FAILURE_RUNS_ENV)
    if configured is None:
        return None
    if not configured.strip() or "\x00" in configured:
        raise ValueError(f"{_FAILURE_RUNS_ENV} must be a valid non-empty path")
    root = Path(configured).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / run_dir.name
    shutil.copytree(run_dir, target)
    return str(target)


def _write_failure_diagnostics(
    run_dir: Path,
    diagnostics: dict[str, Any],
) -> Path:
    path = run_dir / "eval_failure_diagnostics.json"
    path.write_text(
        json.dumps(diagnostics, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def _run_one(
    benchmark: Benchmark,
    run_id: str | None = None,
    faults: dict | None = None,
    *,
    mode: str = "normal",
    output_root: Path | None = None,
) -> KpiRecord:
    """Execute one enabled benchmark in a fresh directory and persist its KPI."""
    from agent_orchestrator import DesignRunController

    if not benchmark.runnable:
        reason = benchmark.disabled_reason or "no runnable target"
        raise ValueError(f"benchmark {benchmark.id!r} is disabled: {reason}")

    run_identifier = run_id or f"run-eval-{benchmark.id}"
    root = (output_root or EVAL_RUNS_DIR).resolve()
    run_dir = root / benchmark.id / f"{run_identifier}-{uuid.uuid4().hex[:12]}"
    run_dir.mkdir(parents=True, exist_ok=False)
    entities, stacks, _brief, intake_mode = _build_state(benchmark, run_dir)
    controller = DesignRunController(
        run_id=run_identifier,
        project_id=_project_id(entities),
        entities=entities,
        out_dir=run_dir,
        joint_stacks=stacks,
        faults=faults or {},
        cad_timeout_s=_RELEASE_CAD_TIMEOUT_S,
    )
    controller.run.trigger = {
        "kind": "eval",
        "benchmark": benchmark.id,
        "text": benchmark.request_text,
        "request_sha256": _request_sha256(benchmark),
        "intake_mode": intake_mode,
    }

    started = time.monotonic()
    with _capture_cad_execution_results() as cad_executions:
        result = controller.execute()
    wall_s = time.monotonic() - started
    diagnostics: dict[str, Any] | None = None
    if not result.passed:
        retained_run_dir = _retain_failed_eval_run(run_dir)
        diagnostics = {
            "run_dir": str(run_dir),
            "retained_run_dir": retained_run_dir,
            "cad_executions": cad_executions,
            "failed_validation_results": _failed_validation_diagnostics(
                result.results,
                entities,
            ),
        }
        _write_failure_diagnostics(run_dir, diagnostics)
        if retained_run_dir is not None:
            _write_failure_diagnostics(Path(retained_run_dir), diagnostics)
    kpi = KpiRecord(
        benchmark=benchmark.id,
        passed=result.passed,
        state=str(result.state),
        checks=result.summary,
        attempts=count_attempts(run_dir),
        repairs=count_repairs(run_dir),
        wall_s=wall_s,
        mode=mode,
        execution=_execution_record(
            benchmark,
            result,
            run_dir,
            intake_mode,
            _RELEASE_CAD_TIMEOUT_S,
        ),
        requirement_trace=compute_requirement_trace_kpi(run_dir),
        diagnostics=diagnostics,
    )
    save_result(kpi)
    return kpi


def _run_break(benchmark: Benchmark, *, output_root: Path | None = None) -> KpiRecord:
    """Run a declared fault and prove repair was driven by real validation.

    Repairing the injected mutation must not hide unrelated baseline failures.
    The returned KPI therefore retains the benchmark's truthful baseline state
    instead of requiring every legacy fixture to become a passing package.
    """
    if benchmark.target is None or benchmark.runner != "canonical_example":
        raise ValueError(f"benchmark {benchmark.id!r} has no canonical break fixture")
    state_builder = _import_state_builder(benchmark.target)
    if not hasattr(state_builder, "BREAK_FAULTS"):
        raise AttributeError(f"state_builder for {benchmark.id!r} has no BREAK_FAULTS")
    kpi = _run_one(
        benchmark,
        run_id=f"run-eval-{benchmark.id}-break",
        faults=state_builder.BREAK_FAULTS,
        mode="break",
        output_root=output_root,
    )
    repair = kpi.execution["repair_validation"] if kpi.execution else {}
    assert kpi.attempts >= 2, (
        f"[break mode {benchmark.id}] expected >= 2 attempts, got {kpi.attempts}"
    )
    assert repair.get("failed_attempt_ids"), (
        f"[break mode {benchmark.id}] no validated failing attempt was recorded"
    )
    assert repair.get("repair_ids"), f"[break mode {benchmark.id}] no RepairAction was recorded"
    assert repair.get("triggered_checks"), (
        f"[break mode {benchmark.id}] repair was not linked to product validation"
    )
    assert repair.get("geometry_backed_trigger_count", 0) >= 1, (
        f"[break mode {benchmark.id}] repair had no geometry-backed validator trigger"
    )
    return kpi


def _run_suite(name: str, suite_mode: bool = True) -> int:
    runnable = enabled_benchmarks()
    disabled = [benchmark for benchmark in BENCHMARKS if not benchmark.runnable]
    print(
        f"suite {name}: {len(runnable)} enabled, {len(disabled)} explicitly disabled "
        f"({len(BENCHMARKS)} registry entries)\n"
    )
    print(
        f"regression policy: {REGRESSION_POLICY}; exact facts are recorded, "
        "and no baseline is generated under test\n"
    )
    if disabled:
        print("disabled targets:")
        for benchmark in disabled:
            print(f"  {benchmark.id}: {benchmark.disabled_reason}")
        print()

    normal_records: list[KpiRecord] = []
    break_records: list[KpiRecord] = []
    errors: list[str] = []

    for benchmark in runnable:
        print(f"  running {benchmark.id} ...", end=" ", flush=True)
        try:
            kpi = _run_one(benchmark)
            normal_records.append(kpi)
            print(f"{'PASS' if kpi.passed else 'FAIL'}  {kpi.wall_s:.1f}s")
            if not kpi.passed:
                print(format_failure_diagnostics(kpi), flush=True)
        except Exception as exc:
            errors.append(f"{benchmark.id}: {exc}")
            print(f"ERROR: {exc}")
            continue

    break_targets = [benchmark for benchmark in runnable if benchmark.expected_break]
    if break_targets:
        print(f"\nbreak-mode: {len(break_targets)} benchmark(s)")
    for benchmark in break_targets:
        print(f"  break {benchmark.id} ...", end=" ", flush=True)
        try:
            kpi = _run_break(benchmark)
            break_records.append(kpi)
            print(f"ok  attempts={kpi.attempts}  repairs={kpi.repairs}")
            if not kpi.passed:
                print(format_failure_diagnostics(kpi), flush=True)
        except Exception as exc:
            errors.append(f"{benchmark.id}[break]: {exc}")
            print(f"ERROR: {exc}")

    records = normal_records + break_records
    print(f"\n{'id':<42}{'passed':<8}{'attempts':<10}{'repairs':<10}{'wall_s':<10}state")
    print("-" * 90)
    for record in records:
        print(
            f"{record.result_id:<42}{'Y' if record.passed else 'N':<8}"
            f"{record.attempts:<10}{record.repairs:<10}{record.wall_s:<10.2f}{record.state}"
        )

    passed = sum(1 for record in normal_records if record.passed)
    mean_wall = (
        sum(record.wall_s for record in normal_records) / len(normal_records)
        if normal_records
        else 0.0
    )
    print(
        f"\nenabled={len(runnable)} pass={passed}/{len(normal_records)} "
        f"disabled={len(disabled)} mean_wall_s={mean_wall:.2f} cost_usd=0.00"
    )
    if errors:
        print(f"\nERRORS ({len(errors)}):")
        for error in errors:
            print(f"  {error}")
    has_failures = (
        bool(errors)
        or len(normal_records) != len(runnable)
        or any(not record.passed for record in normal_records)
    )
    return 1 if suite_mode and has_failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="evals.run")
    parser.add_argument("--list", action="store_true", help="print target status and reasons")
    parser.add_argument("--suite", default=None, help="execute the authoritative release suite")
    args = parser.parse_args()
    if args.list:
        _print_list()
        return
    if args.suite is not None:
        sys.exit(_run_suite(args.suite, suite_mode=True))
    parser.print_help()


if __name__ == "__main__":
    main()
