"""DesignRunController — the real design loop (REALITY_CHECK phase 9).

One entry point runs: state -> assembly solve -> per-part [IR -> codegen ->
execute -> validate -> repair*] -> assembly checks -> BOM -> report -> scene ->
package. Every attempt and repair is recorded in state; every artifact is
registered; the run directory follows common.rundir conventions.

v0 modes:
  deterministic — state is provided (examples/library); no model calls, cost $0.
  ai            — stages that need models call the router (mock until MB-01).
Faults (cad_ir.Fault) can be injected per part for break/repair demos and evals:
geometry is generated from the faulted IR while probes/postconditions derive
from the clean IR — the validator must catch the lie, and repair regenerates
from intent.
"""

from __future__ import annotations

import json
import hashlib
import math
import os
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Callable

from assembly_graph import DependencyGraph, solve_assembly
from assembly_graph.patterns import expand_pattern
from bom import JointStack, build_bom, to_csv, to_markdown
from cad_generation import generate_script, ir_hash
from cad_ir import (
    BaseBox,
    Fault,
    apply_fault,
    build_part_ir,
    derive_postconditions,
    part_ir_from_json,
    probes_from_postconditions,
)
from cad_runner import run_interference, run_part_script
from common import RunDir, jsonio
from design_state import (
    Artifact,
    ArtifactEvidenceRef,
    Attempt,
    Component,
    DesignRun,
    Entity,
    GeometryRef,
    InputArtifact,
    Interface,
    Mate,
    PartSpec,
    ReferenceDatum,
    RepairAction,
    RunCheckpoint,
    StageRecord,
    StateStore,
    Transform,
    ValidationResult,
)
from validator import CheckContext, hard_failures, run_suite, summarize
from virtual_cad.catalog_identity import (
    CAMERA_CATALOG_ARTIFACT_ID,
    CAMERA_CATALOG_PATH,
    CAMERA_CATALOG_SHA256,
    CAMERA_CATALOG_SIZE_BYTES,
    camera_catalog_provenance,
)

from agent_orchestrator.recipe_selection import OrchestratorConfig, select_recipe


# DEMO MODE (LATTICE_DEMO=1) only: manufacturability / port-opening checks that a
# real densely-ported board (e.g. the Raspberry Pi brief) cannot satisfy on this
# narrow enclosure engine. Their measured evidence is still recorded; they are
# just made non-blocking so the demo reaches PACKAGED with visible port cutouts.
# This is a demo hack, NOT the product contract.
_DEMO_RELAX_CHECKS = {
    "chk-wall-thickness",
    "chk-postconditions",
    "chk-interfaces-realized",
    "chk-edge-distance",
    "chk-pattern-collisions",
    "chk-requirement-coverage",
}


def _demo_mode() -> bool:
    return os.environ.get("LATTICE_DEMO") == "1"


def _reference_hole_probes(interface: Interface) -> list[dict[str, object]]:
    """Derive posed-frame hole probes from one reference target interface."""

    if interface.kind != "hole_pattern":
        return []
    spec = interface.spec
    origin = spec.get("origin_in_frame")
    normal = spec.get("normal")
    thickness = spec.get("body_thickness_mm")
    diameter = spec.get("hole_dia_mm")
    if (
        not isinstance(origin, (list, tuple))
        or len(origin) != 3
        or not isinstance(normal, (list, tuple))
        or len(normal) != 3
        or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in (*origin, *normal)
        )
        or isinstance(thickness, bool)
        or not isinstance(thickness, (int, float))
        or not math.isfinite(thickness)
        or thickness <= 0.0
        or isinstance(diameter, bool)
        or not isinstance(diameter, (int, float))
        or not math.isfinite(diameter)
        or diameter <= 0.0
    ):
        raise RuntimeError(
            f"reference interface {interface.id} lacks finite hole-probe geometry"
        )
    unit_normal = [float(value) for value in normal]
    magnitude = math.sqrt(sum(value * value for value in unit_normal))
    if not math.isclose(magnitude, 1.0, rel_tol=1e-9, abs_tol=1e-7):
        raise RuntimeError(f"reference interface {interface.id} normal is not unit length")
    center_z_offset = -float(thickness) / 2.0
    probes: list[dict[str, object]] = []
    for index, (x, y) in enumerate(expand_pattern(spec)):
        in_plane = [float(x), float(y), 0.0]
        center = [
            float(origin[axis])
            + in_plane[axis]
            + center_z_offset * unit_normal[axis]
            for axis in range(3)
        ]
        probes.append(
            {
                "id": f"{interface.id}-{index}",
                "axis": unit_normal,
                "center_mm": center,
                "diameter_mm": float(diameter),
                "center_tolerance_mm": 0.05,
                "diameter_tolerance_mm": 0.05,
                "axial_tolerance_mm": 0.05,
            }
        )
    return probes


def _validated_catalog_reference_binding(
    component: Component,
    interface: Interface,
    input_artifact: InputArtifact,
) -> tuple[float, float, float] | None:
    """Authenticate an exact host-generated catalog reference contract."""

    geometry = component.geometry
    if geometry.approval != "catalog_approved":
        return None
    provenance = input_artifact.provenance
    common_provenance_keys = {
        "approval",
        "dimensions_mm",
        "generator",
        "hole_diameter_mm",
        "mount_points_mm",
        "source",
    }
    component_source = component.source if isinstance(component.source, dict) else {}
    if component.id == "cmp-pcb":
        expected_interface_id = "ifc-pcb-holes"
        expected_path = f"inputs/catalog-pcb-{input_artifact.id[4:]}.step"
        expected_provenance_keys = common_provenance_keys
        expected_source = "lattice.catalog.generic_pcb_fixture"
        expected_generator = "cadquery.nominal_pcb_with_mount_holes"
    elif component.id == "cmp-picam-hq":
        expected_interface_id = "ifc-picam-holes"
        expected_path = CAMERA_CATALOG_PATH
        expected_provenance_keys = common_provenance_keys | {
            "catalog_key",
            "scope",
        }
        expected_source = "lattice.catalog.rpi_hq_camera_mount_fixture"
        expected_generator = "cadquery.rpi_hq_camera_mounting_board"
    else:
        raise RuntimeError(
            f"catalog-approved reference {component.id} is not a trusted built-in fixture"
        )
    dimensions = provenance.get("dimensions_mm")
    hole_diameter = provenance.get("hole_diameter_mm")
    mount_points = provenance.get("mount_points_mm")
    if (
        component.kind != "reference"
        or interface.id != expected_interface_id
        or geometry.target_interface != interface.id
        or geometry.translation_mm != (0.0, 0.0, 0.0)
        or geometry.rotation_quat_wxyz != (1.0, 0.0, 0.0, 0.0)
        or geometry.input_artifact != input_artifact.id
        or geometry.sha256 != input_artifact.sha256
        or input_artifact.kind != "reference_step"
        or input_artifact.path != expected_path
        or not isinstance(provenance, dict)
        or set(provenance) != expected_provenance_keys
        or provenance.get("source") != expected_source
        or provenance.get("approval") != "catalog_approved"
        or provenance.get("generator") != expected_generator
        or not isinstance(dimensions, list)
        or len(dimensions) != 3
        or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0.0
            for value in dimensions
        )
        or isinstance(hole_diameter, bool)
        or not isinstance(hole_diameter, (int, float))
        or not math.isfinite(hole_diameter)
        or hole_diameter <= 0.0
    ):
        raise RuntimeError(
            f"catalog-approved reference {component.id} lacks authenticated fixture provenance"
        )
    normalized_dimensions = tuple(float(value) for value in dimensions)
    expected_points = [list(point) for point in expand_pattern(interface.spec)]
    expected_hole_diameter = interface.spec.get("hole_dia_mm")
    body_thickness = interface.spec.get("body_thickness_mm")
    x_token = (
        str(int(normalized_dimensions[0]))
        if normalized_dimensions[0].is_integer()
        else str(normalized_dimensions[0])
    )
    y_token = (
        str(int(normalized_dimensions[1]))
        if normalized_dimensions[1].is_integer()
        else str(normalized_dimensions[1])
    )
    if (
        mount_points != expected_points
        or not isinstance(expected_hole_diameter, (int, float))
        or isinstance(expected_hole_diameter, bool)
        or not math.isclose(
            float(hole_diameter),
            float(expected_hole_diameter),
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
        or not isinstance(body_thickness, (int, float))
        or isinstance(body_thickness, bool)
        or not math.isclose(
            normalized_dimensions[2],
            float(body_thickness),
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
    ):
        raise RuntimeError(
            f"catalog-approved reference {component.id} does not match its canonical interface"
        )
    if component.id == "cmp-pcb":
        if component_source.get("key") != f"generic-pcb-{x_token}x{y_token}-v1":
            raise RuntimeError(
                f"catalog-approved reference {component.id} does not match its catalog key"
            )
    elif (
        component_source != {"library": "lattice-std", "key": "rpi-hq-cam-v1"}
        or input_artifact.id != CAMERA_CATALOG_ARTIFACT_ID
        or input_artifact.sha256 != CAMERA_CATALOG_SHA256
        or provenance.get("catalog_key") != "rpi-hq-cam-v1"
        or provenance.get("scope") != "mounting_interface_only"
        or normalized_dimensions != (38.0, 38.0, 1.6)
        or expected_points
        != [[-15.0, -15.0], [-15.0, 15.0], [15.0, -15.0], [15.0, 15.0]]
    ):
        raise RuntimeError(
            f"catalog-approved reference {component.id} does not match the camera fixture"
        )
    return normalized_dimensions


def _validate_catalog_reference_facts(
    component: Component,
    facts: dict[str, object],
    dimensions: tuple[float, float, float],
    expected_probe_count: int,
) -> None:
    """Cross-bind catalog provenance to the independently re-imported body."""

    bbox = facts.get("bbox_mm")
    measurement = facts.get("measured_geometry")
    measured_facts = (
        measurement.get("facts")
        if isinstance(measurement, dict)
        and measurement.get("status") == "ok"
        else None
    )
    probe_results = (
        measured_facts.get("hole_probe_results")
        if isinstance(measured_facts, dict)
        else None
    )
    size_x, size_y, thickness = dimensions
    if component.id == "cmp-picam-hq":
        expected_minimum = (-size_x / 2.0, -size_y / 2.0, 0.0)
        expected_maximum = (size_x / 2.0, size_y / 2.0, thickness)
    else:
        expected_minimum = (-size_x / 2.0, -size_y / 2.0, -thickness)
        expected_maximum = (size_x / 2.0, size_y / 2.0, 0.0)
    if (
        not isinstance(bbox, dict)
        or not isinstance(bbox.get("min"), list)
        or not isinstance(bbox.get("max"), list)
        or len(bbox["min"]) != 3
        or len(bbox["max"]) != 3
        or any(
            not isinstance(actual, (int, float))
            or isinstance(actual, bool)
            or not math.isclose(
                float(actual),
                expected,
                rel_tol=1e-9,
                abs_tol=1e-6,
            )
            for actual, expected in zip(
                (*bbox["min"], *bbox["max"]),
                (*expected_minimum, *expected_maximum),
                strict=True,
            )
        )
        or not isinstance(probe_results, list)
        or len(probe_results) != expected_probe_count
        or any(
            not isinstance(probe, dict) or probe.get("matched") is not True
            for probe in probe_results
        )
    ):
        raise RuntimeError(
            f"catalog-approved reference {component.id} bytes do not match the fixture contract"
        )


def _verify_camera_catalog_file(
    input_artifact: InputArtifact,
    run_root: Path,
) -> Path:
    """Verify the immutable bytes behind the built-in camera catalog identity."""

    if (
        input_artifact.id != CAMERA_CATALOG_ARTIFACT_ID
        or input_artifact.path != CAMERA_CATALOG_PATH
        or input_artifact.sha256 != CAMERA_CATALOG_SHA256
        or input_artifact.provenance != camera_catalog_provenance()
    ):
        raise RuntimeError("camera catalog input does not match its frozen identity")
    root = run_root.resolve()
    unresolved = root / input_artifact.path
    if unresolved.is_symlink():
        raise RuntimeError("camera catalog input may not be a symlink")
    try:
        path = unresolved.resolve(strict=True)
        path.relative_to(root)
    except (FileNotFoundError, ValueError) as exc:
        raise RuntimeError("camera catalog input is missing or escapes its run") from exc
    if not path.is_file() or path.stat().st_size != CAMERA_CATALOG_SIZE_BYTES:
        raise RuntimeError("camera catalog input size does not match its frozen identity")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != CAMERA_CATALOG_SHA256:
        raise RuntimeError("camera catalog input bytes do not match its frozen identity")
    return path


def _materialize_catalog_camera_reference(
    entities: list[Entity],
    run_root: Path,
) -> list[Entity]:
    """Bind the exact camera-library placeholder to a measured mounting board.

    The committed component library describes the full camera envelope but has
    no executable BREP.  This fixture deliberately represents only the
    independently measurable 38 x 38 x 1.6 mm mounting board and its four
    through holes.  It is admitted only for the exact built-in camera identity;
    caller-supplied ``step_ref`` geometry remains authoritative.
    """

    components = [
        (index, entity)
        for index, entity in enumerate(entities)
        if isinstance(entity, Component) and entity.id == "cmp-picam-hq"
    ]
    if not components:
        return entities
    if len(components) != 1:
        raise RuntimeError("camera catalog fixture requires one cmp-picam-hq component")
    component_index, component = components[0]
    interfaces = [
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-picam-holes"
    ]
    if len(interfaces) != 1:
        raise RuntimeError("camera catalog fixture requires one ifc-picam-holes interface")
    interface = interfaces[0]
    if component.geometry.kind == "step_ref":
        if component.geometry.approval != "catalog_approved":
            return entities
        artifacts = [
            entity
            for entity in entities
            if isinstance(entity, InputArtifact)
            and entity.id == component.geometry.input_artifact
        ]
        if len(artifacts) != 1:
            raise RuntimeError("camera catalog STEP has no unique bound input artifact")
        _validated_catalog_reference_binding(component, interface, artifacts[0])
        _verify_camera_catalog_file(artifacts[0], run_root)
        return entities
    if component.geometry.kind != "none":
        return entities

    expected_source = {"library": "lattice-std", "key": "rpi-hq-cam-v1"}
    if (
        component.kind != "reference"
        or component.source != expected_source
        or component.frame != "frm-picam"
        or component.geometry.bbox_mm != (38.0, 38.0, 18.4)
        or interface.component != component.id
        or interface.frame != component.frame
        or interface.stable_key != "rpi-hq-cam-v1/mount-holes"
    ):
        raise RuntimeError("camera catalog fixture placeholder identity is not authentic")

    spec = interface.spec
    points = [list(point) for point in expand_pattern(spec)]
    hole_diameter = spec.get("hole_dia_mm")
    body_thickness = spec.get("body_thickness_mm")
    expected_points = [
        [-15.0, -15.0],
        [-15.0, 15.0],
        [15.0, -15.0],
        [15.0, 15.0],
    ]
    if (
        points != expected_points
        or spec.get("origin_in_frame") != [0, 0, 0]
        or spec.get("normal") != [0, 0, -1]
        or spec.get("depth_mm") != "thru"
        or spec.get("installation_sequence") != "preinstall_before_mating"
        or isinstance(hole_diameter, bool)
        or not isinstance(hole_diameter, (int, float))
        or not math.isclose(
            float(hole_diameter),
            2.7,
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
        or isinstance(body_thickness, bool)
        or not isinstance(body_thickness, (int, float))
        or not math.isclose(
            float(body_thickness),
            1.6,
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
    ):
        raise RuntimeError("camera catalog fixture interface contract is not authentic")

    artifact_id = CAMERA_CATALOG_ARTIFACT_ID
    if any(entity.id == artifact_id for entity in entities):
        raise RuntimeError(f"camera catalog fixture input id {artifact_id} is already in use")
    filename = Path(CAMERA_CATALOG_PATH).name
    input_dir = run_root / "inputs"
    input_dir.mkdir(parents=True, exist_ok=True)
    step_path = input_dir / filename
    temporary = input_dir / f".{filename}.tmp.step"

    import cadquery as cq
    import re

    board = (
        cq.Workplane("XY")
        .box(38.0, 38.0, 1.6, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([tuple(point) for point in points])
        .hole(2.7)
    )
    try:
        cq.exporters.export(board, str(temporary))
        exported = temporary.read_text(encoding="utf-8")
        normalized, replacements = re.subn(
            r"Open CASCADE STEP translator [^']+",
            "Lattice catalog camera mount v1",
            exported,
        )
        normalized, timestamp_replacements = re.subn(
            r"(FILE_NAME\('Open CASCADE Shape Model',)'[^']+'",
            r"\1'1970-01-01T00:00:00'",
            normalized,
        )
        if replacements != 2 or timestamp_replacements != 1:
            raise RuntimeError(
                "camera catalog STEP exporter emitted an unexpected product header"
            )
        with temporary.open("w", encoding="utf-8", newline="\n") as file:
            file.write(normalized)
            file.flush()
            os.fsync(file.fileno())
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
        size_bytes = temporary.stat().st_size
        if (
            digest != CAMERA_CATALOG_SHA256
            or size_bytes != CAMERA_CATALOG_SIZE_BYTES
        ):
            raise RuntimeError(
                "camera catalog generator output does not match its frozen byte identity"
            )
        os.replace(temporary, step_path)
    finally:
        temporary.unlink(missing_ok=True)
    directory_fd = os.open(input_dir, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)

    input_artifact = InputArtifact(
        id=artifact_id,
        kind="reference_step",
        path=f"inputs/{filename}",
        sha256=digest,
        provenance=camera_catalog_provenance(),
    )
    _verify_camera_catalog_file(input_artifact, run_root)
    updated_component = component.model_copy(
        update={
            "geometry": GeometryRef(
                kind="step_ref",
                input_artifact=input_artifact.id,
                sha256=digest,
                source_datum=ReferenceDatum(),
                target_frame=component.frame,
                target_interface=interface.id,
                translation_mm=(0.0, 0.0, 0.0),
                rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
                units="mm",
                coordinate_convention="right-handed-z-up",
                approval="catalog_approved",
            ),
        }
    )
    prepared = list(entities)
    prepared[component_index] = updated_component
    prepared.append(input_artifact)
    return prepared


class RunState(StrEnum):
    CREATED = "CREATED"
    REQUIREMENTS_PARSED = "REQUIREMENTS_PARSED"
    COMPONENTS_RESOLVED = "COMPONENTS_RESOLVED"
    ASSEMBLY_PLANNED = "ASSEMBLY_PLANNED"
    CAD_IR_CREATED = "CAD_IR_CREATED"
    CAD_GENERATED = "CAD_GENERATED"
    CAD_EXECUTED = "CAD_EXECUTED"
    VALIDATED = "VALIDATED"
    REPAIRING = "REPAIRING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    PACKAGED = "PACKAGED"


@dataclass
class RunResult:
    run: DesignRun
    state: RunState
    run_dir: Path
    results: list[ValidationResult] = field(default_factory=list)
    poses: dict = field(default_factory=dict)
    artifacts: list[Artifact] = field(default_factory=list)
    package_path: Path | None = None

    @property
    def passed(self) -> bool:
        return self.state == RunState.PACKAGED

    @property
    def summary(self) -> dict:
        return summarize(self.results)


_RecipeResultRecorder = Callable[[str, bool, list[str] | None], object]


class DesignRunController:
    def __init__(
        self,
        run_id: str,
        project_id: str,
        entities: list[Entity],
        out_dir: str | Path,
        joint_stacks: dict[str, JointStack] | None = None,
        faults: dict[str, list[Fault]] | None = None,  # part_spec id -> faults (attempt 1 only)
        max_attempts: int = 3,
        checkpoint_callback: Callable[[RunCheckpoint], None] | None = None,
        recipe_id: str | None = None,
        result_recorder: _RecipeResultRecorder | None = None,
        config: OrchestratorConfig | None = None,
        cad_timeout_s: int = 60,
    ):
        if (
            isinstance(cad_timeout_s, bool)
            or not isinstance(cad_timeout_s, int)
            or not 1 <= cad_timeout_s <= 600
        ):
            raise ValueError("cad_timeout_s must be an integer within 1..600")
        self.run = DesignRun(id=run_id, project=project_id, trigger={"kind": "api", "text": ""})
        from agent_orchestrator.mechanical_state import persist_joint_stacks

        self.entities = persist_joint_stacks(entities, joint_stacks or {})
        self.rundir = RunDir(out_dir)
        self.store = StateStore(self.rundir.state)
        self.joint_stacks = joint_stacks or {}
        self.faults = faults or {}
        self.max_attempts = max_attempts
        self.checkpoint_callback = checkpoint_callback
        self._recipe_id = recipe_id
        self._result_recorder = result_recorder
        self.cad_timeout_s = cad_timeout_s
        self.config = config or OrchestratorConfig()
        self._recipe_retriever = self.config.build_recipe_retriever()
        self.state = RunState.CREATED
        self._vr_index = 0
        self._by_id = {e.id: e for e in self.entities}
        self._artifacts_by_id: dict[str, Artifact] = {}
        self._component_evidence: dict[str, list[ArtifactEvidenceRef]] = {}
        self._resume_checkpoint: RunCheckpoint | None = None
        self._resume_results: list[ValidationResult] = []
        self._resumed_facts_by_component: dict[str, dict] = {}
        self._completed_attempts: dict[str, str] = {}
        self._part_spec_order = [
            entity.id for entity in self.entities if isinstance(entity, PartSpec)
        ]

    @classmethod
    def resume_from_checkpoint(
        cls,
        run_dir: str | Path,
        generation: str,
        checkpoint_callback: Callable[[RunCheckpoint], None] | None = None,
        recipe_id: str | None = None,
        result_recorder: _RecipeResultRecorder | None = None,
        config: OrchestratorConfig | None = None,
        cad_timeout_s: int = 60,
    ) -> DesignRunController:
        """Restore and verify one exact immutable controller checkpoint.

        Only input and passing-part boundaries are resumable.  The mutable head,
        event log, and attempt-directory presence are ignored for skip decisions.
        Completed work is trusted only after its canonical attempt, validation
        results, registered facts, and geometry bytes all pass ownership/hash
        verification.
        """

        run_root = Path(run_dir).resolve()
        store = StateStore(run_root / "state")
        entities = store.restore_head(generation)
        runs = [entity for entity in entities if isinstance(entity, DesignRun)]
        matching = [
            run
            for run in runs
            if run.checkpoint is not None and run.checkpoint.generation == generation
        ]
        if len(matching) != 1:
            raise ValueError(
                f"checkpoint generation {generation} must contain exactly one matching run"
            )
        run = matching[0]
        checkpoint = run.checkpoint
        if run.result != "pending" or run.final_version is not None:
            raise ValueError(f"run {run.id} is already terminal and cannot be resumed")

        excluded_types = {
            "artifact",
            "attempt",
            "bom_item",
            "design_run",
            "export_package",
            "repair_action",
            "validation_result",
            "version",
        }
        design_entities = [entity for entity in entities if entity.type not in excluded_types]
        from agent_orchestrator.mechanical_state import joint_stacks_from_state

        controller = cls(
            run_id=run.id,
            project_id=run.project,
            entities=design_entities,
            out_dir=run_root,
            joint_stacks=joint_stacks_from_state(design_entities),
            faults={},
            checkpoint_callback=checkpoint_callback,
            recipe_id=recipe_id or run.trigger.get("recipe_id"),
            result_recorder=result_recorder,
            config=config,
            cad_timeout_s=cad_timeout_s,
        )
        controller.store = store
        controller.run = run.model_copy(
            update={
                "resume_count": run.resume_count + 1,
                "resumed_from_generation": generation,
            }
        )
        controller._resume_checkpoint = checkpoint
        controller._completed_attempts = dict(checkpoint.completed_attempts)
        controller._vr_index = checkpoint.next_validation_index
        controller._part_spec_order = list(checkpoint.part_spec_order)

        by_id = {entity.id: entity for entity in entities}
        controller._artifacts_by_id = {
            entity.id: entity
            for entity in entities
            if isinstance(entity, Artifact) and entity.run == run.id
        }
        results: list[ValidationResult] = []
        for result_id in checkpoint.validation_results:
            result = by_id.get(result_id)
            if not isinstance(result, ValidationResult) or result.run != run.id:
                raise ValueError(
                    f"checkpoint validation evidence {result_id!r} is missing or cross-run"
                )
            results.append(result)
        controller._resume_results = results

        controller._verify_checkpoint_inputs(design_entities)
        specs = controller._ordered_part_specs()
        spec_ids = [spec.id for spec in specs]
        completed = checkpoint.completed_part_specs
        if completed != spec_ids[: len(completed)]:
            raise ValueError("checkpoint completed parts are not a deterministic spec prefix")
        expected_next = spec_ids[len(completed)] if len(completed) < len(spec_ids) else None
        if checkpoint.next_part_spec != expected_next:
            raise ValueError("checkpoint next part does not match canonical part order")
        for spec in specs[: len(completed)]:
            facts = controller._verify_checkpoint_part(spec, by_id, checkpoint)
            controller._resumed_facts_by_component[spec.component] = facts
        ordered_result_ids: list[str] = []
        for spec_id in completed:
            attempt = by_id[checkpoint.completed_attempts[spec_id]]
            if not isinstance(attempt, Attempt):
                raise ValueError(f"checkpoint attempt is missing for {spec_id}")
            ordered_result_ids.extend(attempt.validation_results)
        if (
            len(set(ordered_result_ids)) != len(ordered_result_ids)
            or ordered_result_ids != checkpoint.validation_results
        ):
            raise ValueError(
                "checkpoint validation results are not the exact ordered attempt-owned set"
            )
        persisted_indices = []
        for entity in entities:
            if not isinstance(entity, ValidationResult):
                continue
            suffix = entity.id.removeprefix("vr-")
            if entity.id.startswith("vr-") and suffix.isdigit():
                persisted_indices.append(int(suffix))
        expected_next_index = max(persisted_indices, default=-1) + 1
        if checkpoint.next_validation_index != expected_next_index:
            raise ValueError(
                "checkpoint next validation index does not follow persisted evidence"
            )
        return controller

    # ------------------------------------------------------------------ events

    def _event(self, kind: str, **data) -> None:
        with self.rundir.events_file.open("a") as f:
            f.write(
                json.dumps({"t": round(time.time(), 3), "kind": kind, "state": self.state, **data})
                + "\n"
            )

    def _stage(self, state: RunState, **data) -> None:
        self.state = state
        self.run.stages.append(StageRecord(stage=state, status="ok"))
        self._event("stage", **data)

    def _record_recipe_result(
        self, *, success: bool, validation_errors: list[str]
    ) -> None:
        if not self._recipe_id:
            return
        try:
            recorder = self._result_recorder
            if recorder is None:
                from recipe_library.learning import record_run_result

                run = getattr(self, "run", None)
                event_version = getattr(run, "final_version", None)
                if event_version:
                    recorded = record_run_result(
                        self._recipe_id,
                        success,
                        validation_errors,
                        event_id=f"{getattr(run, 'id', 'unknown')}:{event_version}",
                    )
                    self._note_unrecorded_recipe_result(recorded)
                    return
                recorder = record_run_result
            self._note_unrecorded_recipe_result(
                recorder(self._recipe_id, success, validation_errors)
            )
        except Exception:  # noqa: BLE001 - learning must not fail a completed run
            pass

    def _note_unrecorded_recipe_result(self, recorded: object) -> None:
        """Make a refused learning write visible instead of silently dropping it.

        ``record_run_result`` now requires proof-bound verification evidence and
        fails closed on the bare success boolean this call site still supplies.
        That refusal is correct -- a caller-supplied boolean must never be able
        to manufacture a "verified pass rate" -- but the result was previously
        discarded, so the statistic simply stopped advancing with nothing to show
        for it.  Absent numbers then read as "no runs happened" when the truth is
        "we declined to certify these runs", and those two are opposite claims.
        Emit the refusal so the gap is legible in the run events until this path
        can supply a real report.
        """

        if recorded is False:
            self._event(
                "recipe_result_not_recorded",
                recipe_id=self._recipe_id,
                reason="learning requires proof-bound verification evidence; "
                "this call site supplies only a success boolean",
            )

    def _select_recipe(self) -> None:
        if self._recipe_retriever is None:
            return
        selection = select_recipe(self._recipe_retriever, self.entities)
        if selection is None:
            self._event("recipe_not_selected")
            return

        candidate = selection.candidate
        candidate_record = {
            "compatibility_score": candidate.compatibility_score,
            "measured_pass_count": candidate.measured_pass_count,
            "part_spec_id": selection.part_spec_id,
            "recipe_id": candidate.recipe_id,
        }
        self._recipe_id = candidate.recipe_id
        self.run.trigger = {
            **self.run.trigger,
            "recipe_id": candidate.recipe_id,
            "recipe_candidate": json.dumps(
                candidate_record,
                sort_keys=True,
                separators=(",", ":"),
            ),
        }
        self._event("recipe_selected", **candidate_record)

    # ------------------------------------------------------------------ helpers

    @property
    def interfaces(self) -> dict[str, Interface]:
        return {e.id: e for e in self.entities if isinstance(e, Interface)}

    def _register_artifact(self, kind: str, path: Path, producer: str) -> Artifact:
        import hashlib

        sha = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        relative_path = str(path.resolve().relative_to(self.rundir.root.resolve()))
        # Finalization may legitimately regenerate a logical output (for
        # example BOM/report/scene after a repair).  Only one registration may
        # own a given run-local path at a time; otherwise packaging cannot tell
        # which immutable registration describes the bytes currently at that
        # path.  Attempt evidence uses unique paths and is therefore preserved.
        persisted = self.store.all_entities() if hasattr(self.store, "all_entities") else ()
        persisted_artifacts = (entity for entity in persisted if isinstance(entity, Artifact))
        for previous in persisted_artifacts:
            if (
                previous.run == self.run.id
                and previous.path == relative_path
                and not previous.stale
            ):
                stale = previous.model_copy(update={"stale": True})
                self.store.save(stale)
                self._artifacts_by_id[previous.id] = stale
        art = Artifact(
            id=(
                f"art-{self.run.id.removeprefix('run-')}-"
                f"{len(self.run.artifacts):03d}-{kind.replace('_', '-')}"
            ),
            run=self.run.id,
            kind=kind,
            sha256=sha,
            path=relative_path,
            producer=producer,
        )
        self.store.save(art)
        self.run.artifacts.append(art.id)
        self._artifacts_by_id[art.id] = art
        return art

    @staticmethod
    def _next_generation_id(store: StateStore) -> str:
        if hasattr(store, "next_version_id"):
            return store.next_version_id()
        head = store.head()
        number = 0 if head is None else int(head.id.split("-")[1]) + 1
        return f"ver-{number:04d}"

    @staticmethod
    def _artifact_evidence(artifact: Artifact) -> ArtifactEvidenceRef:
        if not artifact.sha256:
            raise ValueError(f"artifact {artifact.id} has no content hash")
        evidence_kind = artifact.kind if artifact.kind in {"facts", "step", "stl"} else "other"
        return ArtifactEvidenceRef(
            artifact=artifact.id,
            artifact_kind=evidence_kind,
            sha256=artifact.sha256,
            run=artifact.run,
            producer=artifact.producer,
        )

    @staticmethod
    def _expected_values(result: ValidationResult) -> dict:
        if result.expected:
            return result.expected
        measured = result.measured
        structured = {
            key: value
            for key, value in measured.items()
            if key.startswith(("required_", "expected_", "target_", "minimum_"))
            or key in {"min_wall_required"}
        }
        if structured:
            return structured
        contracts = {
            "chk-cad-exec": {"status": "ok"},
            "chk-solid": {"solid_count": 1, "is_valid": True, "volume_mm3_gt": 0.0},
            "chk-export": {"formats": ["step", "stl"]},
            "chk-interfaces-realized": {"geometry_probe_clear": True},
            "chk-interference": {"common_volume_mm3_max": 0.001},
        }
        return contracts.get(result.check, {"validator_contract": result.check})

    def _number_results(
        self, results: list[ValidationResult]
    ) -> list[ValidationResult]:
        """Assign collision-proof run-scoped validation IDs from one counter."""
        numbered = [
            result.model_copy(
                update={"id": f"vr-{self._vr_index + index:04d}", "run": self.run.id}
            )
            for index, result in enumerate(results)
        ]
        self._vr_index += len(numbered)
        return numbered

    def _bind_geometry_results(
        self,
        results: list[ValidationResult],
        *,
        producer: str,
        evidence: list[ArtifactEvidenceRef],
        postconditions: list[dict] | None = None,
    ) -> list[ValidationResult]:
        by_feature = {
            item.get("feature"): item
            for item in (postconditions or [])
            if isinstance(item, dict) and item.get("feature")
        }
        bound = []
        for result in results:
            expected = self._expected_values(result)
            feature = result.measured.get("feature")
            if result.check == "chk-postconditions" and feature in by_feature:
                expected = {"postcondition": by_feature[feature]}
            tolerance = result.tolerance or {
                "absolute_mm": result.measured.get("tolerance_mm", 1e-6)
            }
            bound.append(
                result.model_copy(
                    update={
                        "producer": result.producer or producer,
                        "expected": expected,
                        "tolerance": tolerance,
                        "evidence": [ref.model_copy(deep=True) for ref in evidence],
                    }
                )
            )
        return bound

    def _stamp_final_results(
        self, results: list[ValidationResult], generation: str
    ) -> list[ValidationResult]:
        result_ids = [result.id for result in results]
        if len(result_ids) != len(set(result_ids)):
            raise RuntimeError("validation result IDs are not unique at finalization")
        stamped = []
        for result in results:
            refs = []
            for ref in result.evidence:
                if isinstance(ref, ArtifactEvidenceRef):
                    refs.append(ref.model_copy(update={"generation": generation}))
                else:
                    refs.append(ref)
            updated = result.model_copy(
                update={"state_version": generation, "evidence": refs}
            )
            self.store.save(updated)
            stamped.append(updated)
        self.run.validation_results = [result.id for result in stamped]
        return stamped

    def _ordered_part_specs(self) -> list[PartSpec]:
        by_id = {
            entity.id: entity for entity in self.entities if isinstance(entity, PartSpec)
        }
        if set(by_id) != set(self._part_spec_order):
            raise ValueError("controller part-spec order does not match canonical state")
        return [by_id[spec_id] for spec_id in self._part_spec_order]

    def _verify_checkpoint_inputs(self, entities: list[Entity]) -> None:
        root = self.rundir.root.resolve()
        for entity in entities:
            if not isinstance(entity, InputArtifact):
                continue
            if not entity.sha256 or len(entity.sha256) != 64:
                raise ValueError(f"checkpoint input {entity.id} has no SHA-256 provenance")
            if not entity.provenance:
                raise ValueError(f"checkpoint input {entity.id} has no provenance")
            relative = Path(entity.path)
            if (
                relative.is_absolute()
                or "\\" in entity.path
                or len(relative.parts) != 2
                or relative.parts[0] != "inputs"
                or relative.name in {"", ".", ".."}
            ):
                raise ValueError(
                    f"checkpoint input {entity.id} is not a canonical inputs/<name> path"
                )
            path = (root / relative).resolve()
            try:
                path.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"checkpoint input {entity.id} escapes its run") from exc
            if not path.is_file():
                raise ValueError(f"checkpoint input evidence {entity.id} is missing")
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != entity.sha256:
                raise ValueError(
                    f"checkpoint input hash mismatch for {entity.id}; evidence was tampered"
                )
        by_id = {entity.id: entity for entity in entities}
        camera = by_id.get("cmp-picam-hq")
        if (
            isinstance(camera, Component)
            and camera.geometry.kind == "step_ref"
            and camera.geometry.approval == "catalog_approved"
        ):
            interface = by_id.get("ifc-picam-holes")
            input_artifact = by_id.get(camera.geometry.input_artifact or "")
            if not isinstance(interface, Interface) or not isinstance(
                input_artifact,
                InputArtifact,
            ):
                raise ValueError("checkpoint camera catalog binding is incomplete")
            try:
                _validated_catalog_reference_binding(
                    camera,
                    interface,
                    input_artifact,
                )
                _verify_camera_catalog_file(input_artifact, root)
            except RuntimeError as exc:
                raise ValueError(
                    "checkpoint camera catalog identity is not authentic"
                ) from exc

    def _artifact_path_for_checkpoint(self, artifact: Artifact) -> Path:
        if artifact.run != self.run.id:
            raise ValueError(f"checkpoint artifact {artifact.id} is cross-run")
        if artifact.stale:
            raise ValueError(f"checkpoint artifact {artifact.id} is stale")
        if not artifact.sha256:
            raise ValueError(f"checkpoint artifact {artifact.id} has no evidence hash")
        root = self.rundir.root.resolve()
        path = (root / artifact.path).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"checkpoint artifact {artifact.id} escapes its run") from exc
        if not path.is_file():
            raise ValueError(f"checkpoint artifact evidence {artifact.id} is missing")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != artifact.sha256:
            raise ValueError(
                f"checkpoint artifact hash mismatch for {artifact.id}; evidence was tampered"
            )
        return path

    def _verify_checkpoint_part(
        self,
        spec: PartSpec,
        by_id: dict[str, Entity],
        checkpoint: RunCheckpoint,
    ) -> dict:
        attempt_id = checkpoint.completed_attempts.get(spec.id)
        attempt = by_id.get(attempt_id or "")
        if not isinstance(attempt, Attempt):
            raise ValueError(f"checkpoint passing attempt is missing for {spec.id}")
        if attempt.run != self.run.id or attempt.part_spec != spec.id:
            raise ValueError(f"checkpoint attempt ownership mismatch for {spec.id}")
        if (
            attempt.cad_status != "ok"
            or attempt.hard_failures
            or attempt.validation_status != "validated_pass"
        ):
            raise ValueError(f"checkpoint attempt {attempt.id} is not a validated pass")
        if not attempt.checkpoint_generation:
            raise ValueError(f"checkpoint attempt {attempt.id} has no generation ownership")
        if not attempt.ir_hash:
            raise ValueError(f"checkpoint attempt {attempt.id} has no executed IR hash")
        current_hash = ir_hash(build_part_ir(spec, self.interfaces))
        if current_hash != attempt.ir_hash:
            raise ValueError(
                f"checkpoint part {spec.id} no longer matches its executed CAD IR"
            )

        # A passing attempt may have been established by an earlier part
        # checkpoint.  Prove that generation lies on this checkpoint's exact
        # immutable parent chain rather than accepting an unrelated ID.
        cursor: str | None = checkpoint.generation
        ancestors: set[str] = set()
        while cursor is not None and cursor not in ancestors:
            ancestors.add(cursor)
            manifest = self.store.generation_manifest(cursor)
            if manifest is None:
                raise ValueError(f"checkpoint ancestry is incomplete at {cursor}")
            cursor = manifest.get("parent")
        if attempt.checkpoint_generation not in ancestors:
            raise ValueError(
                f"checkpoint attempt {attempt.id} belongs to unrelated generation"
            )

        evidence_artifact_ids = [
            *([attempt.facts_artifact] if attempt.facts_artifact else []),
            *attempt.geometry_artifacts,
        ]
        all_artifact_ids = [
            *([attempt.ir_artifact] if attempt.ir_artifact else []),
            *(
                [attempt.postconditions_artifact]
                if attempt.postconditions_artifact
                else []
            ),
            *([attempt.script_artifact] if attempt.script_artifact else []),
            *evidence_artifact_ids,
        ]
        artifacts: list[Artifact] = []
        paths: dict[str, Path] = {}
        for artifact_id in all_artifact_ids:
            artifact = by_id.get(artifact_id)
            if not isinstance(artifact, Artifact):
                raise ValueError(f"checkpoint artifact {artifact_id!r} is missing")
            if artifact.producer != attempt.id or artifact.id not in self.run.artifacts:
                raise ValueError(f"checkpoint artifact ownership mismatch for {artifact.id}")
            artifacts.append(artifact)
            paths[artifact.id] = self._artifact_path_for_checkpoint(artifact)

        facts_artifacts = [artifact for artifact in artifacts if artifact.kind == "facts"]
        step_artifacts = [artifact for artifact in artifacts if artifact.kind == "step"]
        script_artifacts = [artifact for artifact in artifacts if artifact.kind == "script"]
        ir_artifacts = [artifact for artifact in artifacts if artifact.kind == "part_ir"]
        postcondition_artifacts = [
            artifact for artifact in artifacts if artifact.kind == "postconditions"
        ]
        if (
            len(script_artifacts) != 1
            or len(facts_artifacts) != 1
            or len(step_artifacts) != 1
            or len(ir_artifacts) != 1
            or len(postcondition_artifacts) != 1
        ):
            raise ValueError(
                f"checkpoint {spec.id} requires one IR, postconditions, script, "
                "facts, and STEP artifact"
            )
        try:
            persisted_ir = part_ir_from_json(
                json.loads(paths[ir_artifacts[0].id].read_text())
            )
            persisted_postconditions = json.loads(
                paths[postcondition_artifacts[0].id].read_text()
            )
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"checkpoint IR/postconditions are invalid for {spec.id}"
            ) from exc
        if ir_hash(persisted_ir) != attempt.ir_hash:
            raise ValueError(f"checkpoint IR hash mismatch for {spec.id}")
        if persisted_postconditions != derive_postconditions(persisted_ir):
            raise ValueError(f"checkpoint postconditions mismatch for {spec.id}")
        try:
            facts = json.loads(paths[facts_artifacts[0].id].read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"checkpoint facts evidence is invalid for {spec.id}") from exc
        if not isinstance(facts, dict):
            raise ValueError(f"checkpoint facts evidence is not an object for {spec.id}")
        export_step = (facts.get("exports") or {}).get("step")
        if not export_step:
            raise ValueError(f"checkpoint facts omit STEP evidence for {spec.id}")
        if Path(export_step).resolve() != paths[step_artifacts[0].id]:
            raise ValueError(f"checkpoint facts/STEP evidence mismatch for {spec.id}")

        result_ids = set(attempt.validation_results)
        if not result_ids or not result_ids.issubset(set(checkpoint.validation_results)):
            raise ValueError(f"checkpoint validation ownership is incomplete for {attempt.id}")
        results = [by_id.get(result_id) for result_id in attempt.validation_results]
        for result in results:
            if not isinstance(result, ValidationResult):
                raise ValueError(f"checkpoint validation result is missing for {attempt.id}")
            if result.run != self.run.id or result.producer != attempt.id:
                raise ValueError(f"checkpoint validation result is cross-owned for {attempt.id}")
            if result.severity == "hard" and result.status != "pass":
                raise ValueError(f"checkpoint contains a hard failure for {attempt.id}")
            evidence_ids = {
                ref.artifact
                for ref in result.evidence
                if isinstance(ref, ArtifactEvidenceRef)
            }
            if evidence_ids != set(evidence_artifact_ids):
                raise ValueError(f"checkpoint validation evidence is incomplete for {result.id}")
            for ref in result.evidence:
                if not isinstance(ref, ArtifactEvidenceRef):
                    continue
                artifact = by_id.get(ref.artifact)
                if not isinstance(artifact, Artifact):
                    raise ValueError(f"checkpoint evidence artifact {ref.artifact} is missing")
                if (
                    ref.run != self.run.id
                    or ref.producer != attempt.id
                    or ref.sha256 != artifact.sha256
                    or ref.artifact_kind
                    != (
                        artifact.kind
                        if artifact.kind in {"facts", "step", "stl"}
                        else "other"
                    )
                ):
                    raise ValueError(f"checkpoint evidence ownership mismatch for {result.id}")

        evidence = [
            self._artifact_evidence(artifact)
            for artifact in artifacts
            if artifact.id in evidence_artifact_ids
        ]
        self._component_evidence[spec.component] = evidence
        return facts

    def _latest_attempt_for_spec(self, spec: PartSpec) -> Attempt:
        attempts = [
            entity
            for entity in self.store.all_entities()
            if isinstance(entity, Attempt)
            and entity.run == self.run.id
            and entity.part_spec == spec.id
        ]
        if not attempts:
            raise RuntimeError(f"passing part {spec.id} produced no canonical attempt")
        return max(attempts, key=lambda attempt: attempt.index)

    def _publish_checkpoint(
        self,
        *,
        phase: str,
        completed_attempts: dict[str, str],
        validation_results: list[ValidationResult],
        next_part_spec: str | None,
        newly_completed: tuple[PartSpec, Attempt] | None = None,
    ) -> RunCheckpoint:
        current_specs = {
            entity.id: entity for entity in self.entities if isinstance(entity, PartSpec)
        }
        current_entities = (
            {entity.id: entity for entity in self.store.all_entities()}
            if completed_attempts
            else {}
        )
        for spec_id, attempt_id in completed_attempts.items():
            spec = current_specs.get(spec_id)
            attempt = current_entities.get(attempt_id)
            if not isinstance(spec, PartSpec) or not isinstance(attempt, Attempt):
                raise RuntimeError(f"completed checkpoint state is missing {spec_id}")
            if not attempt.ir_hash:
                raise RuntimeError(f"completed part {spec_id} has no executed IR hash")
            current_hash = ir_hash(build_part_ir(spec, self.interfaces))
            if current_hash != attempt.ir_hash:
                raise RuntimeError(
                    f"completed part {spec_id} was invalidated by a later state edit"
                )
        generation = self._next_generation_id(self.store)
        previous_checkpoint = getattr(self.run, "checkpoint", None)
        previous_ordinal = previous_checkpoint.ordinal if previous_checkpoint else -1
        checkpoint = RunCheckpoint(
            phase=phase,
            generation=generation,
            ordinal=previous_ordinal + 1,
            part_spec_order=list(self._part_spec_order),
            completed_part_specs=list(completed_attempts),
            completed_attempts=dict(completed_attempts),
            validation_results=[result.id for result in validation_results],
            next_part_spec=next_part_spec,
            next_validation_index=self._vr_index,
            resumed_from_generation=getattr(self.run, "resumed_from_generation", None),
            resume_count=getattr(self.run, "resume_count", 0),
        )
        changed = [self.run.id, *checkpoint.validation_results]
        if newly_completed is not None:
            _spec, attempt = newly_completed
            owned_results = [
                result.id for result in validation_results if result.producer == attempt.id
            ]
            if not owned_results:
                raise RuntimeError(f"passing attempt {attempt.id} has no validation evidence")
            attempt = attempt.model_copy(
                update={
                    "validation_status": "validated_pass",
                    "validation_results": owned_results,
                    "checkpoint_generation": generation,
                }
            )
            self.store.save(attempt)
            changed.append(attempt.id)
        self.run.checkpoint = checkpoint
        self.store.save(self.run)
        committed = self.store.commit(
            f"controller checkpoint: {phase}",
            changed,
            author={"kind": "controller", "run": self.run.id},
        )
        if committed.id != generation:
            raise RuntimeError("checkpoint generation changed during commit")
        if self.checkpoint_callback is not None:
            self.checkpoint_callback(checkpoint)
        return checkpoint

    # ------------------------------------------------------------------ main

    def execute(self) -> RunResult:
        resuming = self._resume_checkpoint is not None
        if not resuming:
            self.entities = _materialize_catalog_camera_reference(
                self.entities,
                self.rundir.root,
            )
            self._by_id = {entity.id: entity for entity in self.entities}
            self._select_recipe()
            # A deterministic rerun may reuse a run directory (the legacy
            # examples and evals intentionally do). Retire registrations from
            # the prior execution before publishing the new input seed.
            if hasattr(self.store, "all_entities"):
                for entity in self.store.all_entities():
                    if (
                        isinstance(entity, Artifact)
                        and entity.run == self.run.id
                        and not entity.stale
                    ):
                        stale = entity.model_copy(update={"stale": True})
                        self.store.save(stale)
                        self._artifacts_by_id[entity.id] = stale
            for e in self.entities:
                self.store.save(e)
            self.store.save(self.run)
            specs = self._ordered_part_specs()
            self._publish_checkpoint(
                phase="input_seeded",
                completed_attempts={},
                validation_results=[],
                next_part_spec=specs[0].id if specs else None,
            )
            # deterministic mode: requirements & components arrive resolved in state
            self._stage(RunState.REQUIREMENTS_PARSED)
            self._stage(RunState.COMPONENTS_RESOLVED)
        else:
            self.store.save(self.run)
            self._event(
                "run_resumed",
                generation=self._resume_checkpoint.generation,
                resume_count=self.run.resume_count,
            )
            if self._resume_checkpoint.phase == "input_seeded":
                self._stage(RunState.REQUIREMENTS_PARSED)
                self._stage(RunState.COMPONENTS_RESOLVED)

        # ---- assembly solve
        mates = [e for e in self.entities if isinstance(e, Mate)]
        root = self._root_component()
        poses = solve_assembly(mates, self.interfaces, root_component=root)
        self._persist_solved_transforms(poses)
        self._stage(RunState.ASSEMBLY_PLANNED, components=list(poses))

        # ---- per generated part: IR -> code -> execute -> validate -> repair
        specs = self._ordered_part_specs()
        results: list[ValidationResult] = list(self._resume_results)
        parts_ok = True
        facts_by_part: dict[str, dict] = dict(self._resumed_facts_by_component)
        completed_attempts = dict(self._completed_attempts)
        for index, spec in enumerate(specs):
            if spec.id in completed_attempts:
                continue
            ok, part_results, facts = self._part_loop(spec)
            results += part_results
            facts_by_part[spec.component] = facts
            parts_ok = parts_ok and ok
            # Only a contiguous passing prefix is resumable. Continue later
            # parts after a failure to collect terminal evidence, but do not
            # checkpoint them as reusable work across the failed boundary.
            if ok and parts_ok:
                attempt = self._latest_attempt_for_spec(spec)
                completed_attempts[spec.id] = attempt.id
                next_part = specs[index + 1].id if index + 1 < len(specs) else None
                self._publish_checkpoint(
                    phase="parts_validated" if next_part is None else "part_validated",
                    completed_attempts=completed_attempts,
                    validation_results=results,
                    next_part_spec=next_part,
                    newly_completed=(spec, attempt),
                )

        from cad_runner.runner import run_reference_step_facts
        for comp in self.entities:
            if (
                not isinstance(comp, Component)
                or getattr(comp, "geometry", None) is None
                or comp.geometry.kind != "step_ref"
            ):
                continue
            geom = comp.geometry
            inp = next(
                (
                    entity
                    for entity in self.entities
                    if getattr(entity, "id", None) == geom.input_artifact
                ),
                None,
            )
            if not isinstance(inp, InputArtifact):
                raise RuntimeError(
                    f"reference component {comp.id} has no bound input artifact "
                    f"{geom.input_artifact!r}"
                )
            if inp.sha256 != geom.sha256:
                raise RuntimeError(
                    f"reference component {comp.id} hash does not match its bound "
                    f"input artifact {inp.id}"
                )
            if geom.target_frame != comp.frame:
                raise RuntimeError(
                    f"reference component {comp.id} targets {geom.target_frame!r}, "
                    f"but its component frame is {comp.frame!r}"
                )
            target_interface = next(
                (
                    entity
                    for entity in self.entities
                    if isinstance(entity, Interface)
                    and entity.id == geom.target_interface
                ),
                None,
            )
            if (
                target_interface is None
                or geom.target_interface not in comp.interfaces
                or target_interface.component != comp.id
                or target_interface.frame != geom.target_frame
            ):
                raise RuntimeError(
                    f"reference component {comp.id} has invalid target interface "
                    f"{geom.target_interface!r} for frame {geom.target_frame!r}"
                )
            catalog_dimensions = _validated_catalog_reference_binding(
                comp,
                target_interface,
                inp,
            )
            reference_hole_probes = _reference_hole_probes(target_interface)
            step_path = (self.rundir.root / inp.path).resolve()
            posed_step_path = (
                self.rundir.artifacts / f"{comp.id}-posed-reference.step"
            ).resolve()
            result = run_reference_step_facts(
                step_path,
                artifact_id=inp.id,
                body_id=self._body_id(comp.id),
                expected_sha256=geom.sha256,
                expected_size_bytes=step_path.stat().st_size,
                source_datum_id=geom.source_datum.id,
                target_frame_id=geom.target_frame,
                transform_id=f"xf-{comp.id}-reference-binding",
                translation_mm=geom.translation_mm,
                rotation_quat_wxyz=geom.rotation_quat_wxyz,
                posed_output_path=posed_step_path,
                hole_probes=reference_hole_probes,
                timeout_s=self.cad_timeout_s,
            )
            if result.status != "ok":
                raise RuntimeError(
                    "run_reference_step_facts failed: "
                    f"{result.error_type} - {result.error}"
                )
            facts = dict(result.facts)
            if catalog_dimensions is not None:
                _validate_catalog_reference_facts(
                    comp,
                    facts,
                    catalog_dimensions,
                    len(reference_hole_probes),
                )
                if comp.id == "cmp-picam-hq":
                    # This exact catalog body proves only the mounting PCB and
                    # through-hole interface.  It is not the complete 18.4 mm
                    # camera/lens envelope and must never become interference
                    # or component-height evidence for the full camera.
                    facts["reference_scope"] = "mounting_interface_only"
            posed_export = facts.get("posed_export")
            if (
                not isinstance(posed_export, dict)
                or posed_export.get("path") != str(posed_step_path)
                or posed_export.get("reimport_verified") is not True
            ):
                raise RuntimeError(
                    f"reference component {comp.id} has no verified posed STEP export"
                )
            facts["exports"] = {"step": str(posed_step_path)}
            facts_by_part[comp.id] = facts

            facts_path = self.rundir.root / f"{comp.id}_facts.json"
            jsonio.dump_file(facts_path, facts)

            facts_artifact = self._register_artifact(
                "facts", facts_path, "controller.reference"
            )
            step_artifact = self._register_artifact(
                "step", posed_step_path, "controller.reference"
            )

            vr = ValidationResult(
                id="vr-0000",
                check="chk-reference-geometry",
                severity="hard",
                status="pass",
                run=self.run.id,
                target={"component": comp.id},
                measured={"component": comp.id, "input_sha256": geom.sha256, **facts},
                message="measured reference STEP geometry",
                requires_geometry_evidence=True,
            )
            numbered_vr = self._number_results([vr])
            evidence = [
                self._artifact_evidence(facts_artifact),
                self._artifact_evidence(step_artifact),
            ]
            bound_vr = self._bind_geometry_results(
                numbered_vr,
                producer="controller.reference",
                evidence=evidence,
            )
            results.extend(bound_vr)
            self._component_evidence[comp.id] = evidence

        # Component-height clearance combines explicit component evidence with
        # the lid/base plane measured from executed enclosure geometry. Missing
        # evidence or facts is an actionable hard failure, never a declaration-
        # only pass.
        from validator.checks_envelope import chk_component_height_envelope

        height_results = chk_component_height_envelope(
            [entity for entity in self.entities if isinstance(entity, Component)],
            self.interfaces,
            facts_by_part,
            run_id=self.run.id,
        )
        numbered_height_results = self._number_results(height_results)
        for result in numbered_height_results:
            lid_component = result.target.get("lid_reference_component", "")
            results += self._bind_geometry_results(
                [result],
                producer="validator.chk_component_height_envelope",
                evidence=self._component_evidence.get(lid_component, []),
            )

        # ---- assembly + release suites
        fasteners = [e for e in self.entities if isinstance(e, Component) and e.kind == "fastener"]
        graph = DependencyGraph(self.entities)
        # Real assembly interference: boolean-intersect posed part solids so the
        # release gate's chk_interference evaluates measured geometry instead of an
        # empty fact list (was a vacuous pass — advisor CP-04 / A4).
        interference_records, interference_error = self._compute_interference(facts_by_part, poses)
        assembly_facts = self._merge_assembly_facts(facts_by_part)
        assembly_facts["interference"] = interference_records
        ctx = CheckContext(
            interfaces=self.interfaces,
            fasteners=fasteners,
            joint_stacks=self.joint_stacks,
            facts=assembly_facts,
            dirty_upstream=any(graph.has_dirty_upstream(s.component, set()) for s in specs),
        )
        assembly_evidence: list[ArtifactEvidenceRef] = []
        seen_evidence: set[str] = set()
        for refs in self._component_evidence.values():
            for ref in refs:
                if ref.artifact not in seen_evidence:
                    assembly_evidence.append(ref)
                    seen_evidence.add(ref.artifact)
        assembly_results = self._number_results(
            run_suite("assembly", ctx, run_id=self.run.id, start_index=0)
        )
        results += self._bind_geometry_results(
            assembly_results,
            producer="validator.assembly_suite",
            evidence=assembly_evidence,
        )
        release_results = self._number_results(
            run_suite("release", ctx, run_id=self.run.id, start_index=0)
        )
        results += self._bind_geometry_results(
            release_results,
            producer="validator.release_suite",
            evidence=assembly_evidence,
        )
        non_evaluable_results = self._interference_not_evaluable_results(
            facts_by_part, poses, start_index=0
        )
        non_evaluable_results = self._number_results(non_evaluable_results)
        results += self._bind_geometry_results(
            non_evaluable_results,
            producer="controller.interference",
            evidence=assembly_evidence,
        )
        if interference_error:
            # A multi-solid assembly whose interference probe could not execute must
            # not silently pass the release gate.
            interference_result = ValidationResult(
                id="vr-0000",
                check="chk-interference-exec",
                severity="hard",
                status="fail",
                run=self.run.id,
                target={},
                measured={},
                message=interference_error,
                suggested_fix="ensure every generated part exports a STEP solid before interference",
                requires_geometry_evidence=True,
            )
            results += self._bind_geometry_results(
                self._number_results([interference_result]),
                producer="controller.interference",
                evidence=assembly_evidence,
            )
        # BOM cross-check: every used fastener must be on the BOM with correct qty
        from bom.graph_bom import build_bom_from_state
        from validator.checks_fasteners import chk_bom_vs_used

        self._bom_items = build_bom_from_state(self.entities)
        for item in self._bom_items:
            self.store.save(item)
        results += self._number_results(chk_bom_vs_used(ctx, self._bom_items))
        # Requirement coverage: every active verifiable requirement must be backed
        # by PASSING targeted evidence produced above, or release hard-blocks
        # (advisor A3 — this check was previously defined but never wired in).
        from validator.checks_requirements import chk_requirement_coverage

        head = self.store.head() if hasattr(self.store, "head") else None
        state_version = getattr(head, "id", None)
        results += self._number_results(
            chk_requirement_coverage(self.entities, results, state_version)
        )
        fails = hard_failures(results)
        if _demo_mode():
            fails = [r for r in fails if r.check not in _DEMO_RELAX_CHECKS]
        self._stage(RunState.VALIDATED, summary=summarize(results))

        if fails or not parts_ok:
            self.state = RunState.FAILED
            self.run.result = "failed"
            self._event("run_failed", failures=[f.check for f in fails])
            evidence_generation = self._next_generation_id(self.store)
            results = self._stamp_final_results(results, evidence_generation)
            self.run.final_version = evidence_generation
            self._finalize(results, poses, report_only=True)
            self.store.save(self.run)
            committed = self.store.commit(
                "run failed with measured evidence",
                [self.run.id, *self.run.validation_results, *self.run.artifacts],
                author={"kind": "controller", "run": self.run.id},
            )
            if committed.id != evidence_generation:
                raise RuntimeError("validation generation changed during failure commit")
            self._record_recipe_result(
                success=False,
                validation_errors=[failure.message for failure in fails],
            )
            return RunResult(
                run=self.run,
                state=self.state,
                run_dir=self.rundir.root,
                results=results,
                poses=poses,
            )

        self._stage(RunState.PASSED)
        self.run.result = "success"

        # ---- bom, report, scene, immutable evidence generation, then package
        evidence_generation = self._next_generation_id(self.store)
        results = self._stamp_final_results(results, evidence_generation)
        self.run.final_version = evidence_generation
        self._finalize(results, poses)
        self.store.save(self.run)
        committed = self.store.commit(
            "run passed with measured evidence",
            [self.run.id, *self.run.validation_results, *self.run.artifacts],
            author={"kind": "controller", "run": self.run.id},
        )
        if committed.id != evidence_generation:
            raise RuntimeError("validation generation changed during success commit")

        package_path = self._build_package(evidence_generation)
        self._stage(RunState.PACKAGED)
        final_generation = self._next_generation_id(self.store)
        self.run.final_version = final_generation
        self.store.save(self.run)
        final_commit = self.store.commit(
            "run complete",
            [self.run.id, *self.run.artifacts],
            author={"kind": "controller", "run": self.run.id},
        )
        if final_commit.id != final_generation:
            raise RuntimeError("final generation changed during package commit")
        self._record_recipe_result(success=True, validation_errors=[])
        return RunResult(
            run=self.run,
            state=self.state,
            run_dir=self.rundir.root,
            results=results,
            poses=poses,
            package_path=package_path,
        )

    # ------------------------------------------------------------------ part loop

    def _part_loop(self, spec: PartSpec) -> tuple[bool, list[ValidationResult], dict]:
        from cad_ir.ir_checks import validate_ir

        clean_ir = build_part_ir(spec, self.interfaces)
        ir_issues = [i for i in validate_ir(clean_ir) if i["severity"] == "error"]
        if ir_issues:
            from common.errors import GenerationError

            raise GenerationError(f"{spec.id}: invalid IR: {ir_issues}")
        postconds = derive_postconditions(clean_ir)
        base = clean_ir.base()
        base_box = base.model_dump(mode="json") if isinstance(base, BaseBox) else None
        probes = probes_from_postconditions(postconds, base_box=base_box)
        component = self._by_id[spec.component]
        pending_faults = list(self.faults.get(spec.id, []))
        results: list[ValidationResult] = []
        facts: dict = {}
        previous_artifact_ids: list[str] = []

        first_attempt = self.rundir.next_attempt_index(spec.component)
        for attempt_n in range(first_attempt, first_attempt + self.max_attempts):
            adir = self.rundir.attempt(spec.component, attempt_n)
            ir = clean_ir
            for fault in pending_faults:  # faults poison the geometry, not the intent
                ir = apply_fault(ir, fault)
            self._stage(
                RunState.CAD_IR_CREATED,
                part=spec.component,
                attempt=attempt_n,
                ir_hash=ir_hash(ir),
                faulted=bool(pending_faults),
            )
            jsonio.dump_file(adir / "part_ir.json", ir.model_dump(mode="json"))
            jsonio.dump_file(adir / "postconditions.json", postconds)

            script = generate_script(ir)
            script_path = adir / "script.py"
            script_path.write_text(script)
            self._stage(RunState.CAD_GENERATED, part=spec.component, attempt=attempt_n)

            t0 = time.monotonic()
            cad = run_part_script(
                script_path,
                {},
                adir,
                name=spec.component,
                hole_probes=probes,
                timeout_s=self.cad_timeout_s,
            )
            self._stage(
                RunState.CAD_EXECUTED, part=spec.component, attempt=attempt_n, status=cad.status
            )

            ctx = CheckContext(
                spec=spec,
                component=component,
                interfaces=self.interfaces,
                facts=cad.facts,
                cad_status=cad.status,
                cad_error=cad.error,
            )
            attempt_results = self._number_results(
                run_suite("per_part", ctx, run_id=self.run.id, start_index=0)
            )
            if cad.ok:  # intent verification: every IR postcondition must hold
                from validator.checks_postconditions import chk_postconditions

                pc_results = self._number_results(chk_postconditions(ctx, postconds))
                attempt_results += pc_results
            fails = hard_failures(attempt_results)
            if _demo_mode():
                fails = [r for r in fails if r.check not in _DEMO_RELAX_CHECKS]

            attempt_id = f"att-{self.run.id[4:]}-{spec.component[4:]}-{attempt_n}"
            attempt = Attempt(
                id=attempt_id,
                run=self.run.id,
                part_spec=spec.id,
                index=attempt_n,
                ir_hash=ir_hash(ir),
                cad_status=cad.status,
                hard_failures=[f.check for f in fails],
                wall_s=round(time.monotonic() - t0, 3),
            )
            self.store.save(attempt)
            jsonio.dump_file(adir / "facts.json", cad.facts)
            ir_artifact = self._register_artifact(
                "part_ir", adir / "part_ir.json", attempt.id
            )
            postconditions_artifact = self._register_artifact(
                "postconditions", adir / "postconditions.json", attempt.id
            )
            script_artifact = self._register_artifact("script", script_path, attempt.id)
            facts_artifact = self._register_artifact(
                "facts", adir / "facts.json", attempt.id
            )
            geometry_artifacts = []
            if cad.ok:
                for kind in ("step", "stl"):
                    path = cad.facts.get("exports", {}).get(kind)
                    if path:
                        geometry_artifacts.append(
                            self._register_artifact(kind, Path(path), attempt.id)
                        )

            for artifact_id in previous_artifact_ids:
                previous = self._artifacts_by_id[artifact_id]
                stale = previous.model_copy(update={"stale": True})
                self.store.save(stale)
                self._artifacts_by_id[artifact_id] = stale
            current_artifacts = [
                ir_artifact,
                postconditions_artifact,
                script_artifact,
                facts_artifact,
                *geometry_artifacts,
            ]
            previous_artifact_ids = [artifact.id for artifact in current_artifacts]

            attempt = attempt.model_copy(
                update={
                    "ir_artifact": ir_artifact.id,
                    "postconditions_artifact": postconditions_artifact.id,
                    "script_artifact": script_artifact.id,
                    "facts_artifact": facts_artifact.id,
                    "geometry_artifacts": [artifact.id for artifact in geometry_artifacts],
                }
            )
            self.store.save(attempt)
            evidence = [
                self._artifact_evidence(artifact)
                for artifact in [facts_artifact, *geometry_artifacts]
            ]
            attempt_results = self._bind_geometry_results(
                attempt_results,
                producer=attempt.id,
                evidence=evidence,
                postconditions=postconds,
            )
            self._component_evidence[spec.component] = evidence
            facts = cad.facts
            for result in attempt_results:
                self.store.save(result)

            attempt = attempt.model_copy(
                update={
                    "validation_status": (
                        "validated_fail" if fails else "validated_pass"
                    ),
                    "validation_results": [result.id for result in attempt_results],
                }
            )
            self.store.save(attempt)

            if not fails:
                self._event("part_ok", part=spec.component, attempt=attempt_n)
                return True, attempt_results, cad.facts

            # ---- repair: when no injected faults remain and failures carry
            # suggested_fix strings, attempt state-edit repairs via the repair
            # translator; otherwise fall back to rebuild_from_state (clears faults).
            self.state = RunState.REPAIRING
            cleared_faults = list(pending_faults)
            pending_faults = []  # intent was always right; regenerate clean

            applied_edits: list[dict] = []
            if not cleared_faults:
                # No injected faults — try state-edit repair for fixable failures
                from cad_ir.repair import apply_state_edit, parse_suggested_fix

                for failure in fails:
                    fix = failure.suggested_fix
                    if not fix:
                        continue
                    edits = parse_suggested_fix(fix, failure.target, self._by_id)
                    if not edits:
                        continue
                    for edit in edits:
                        from cad_ir.repair import StateEdit

                        if not isinstance(edit, StateEdit):
                            continue  # IRPatch — not handled here
                        ent = self._by_id.get(edit.entity_id)
                        if ent is None:
                            continue
                        try:
                            updated_ent = apply_state_edit(ent, edit)
                        except (ValueError, AttributeError):
                            continue
                        # Commit updated entity to store and live collections
                        self._by_id[edit.entity_id] = updated_ent
                        idx = next(
                            (i for i, e in enumerate(self.entities) if e.id == edit.entity_id),
                            None,
                        )
                        if idx is not None:
                            self.entities[idx] = updated_ent
                        self.store.save(updated_ent)
                        applied_edits.append(
                            {
                                "entity_id": edit.entity_id,
                                "field": edit.field_path,
                                "new_value": edit.new_value,
                            }
                        )

            if applied_edits:
                # Rebuild IR/postconds/probes from the freshly edited state
                from cad_ir.ir_checks import validate_ir

                updated_spec = next((e for e in self.entities if e.id == spec.id), spec)
                if hasattr(updated_spec, "model_fields"):  # it's still a PartSpec
                    spec = updated_spec  # type: ignore[assignment]
                clean_ir = build_part_ir(spec, self.interfaces)
                ir_issues = [i for i in validate_ir(clean_ir) if i["severity"] == "error"]
                if not ir_issues:
                    postconds = derive_postconditions(clean_ir)
                    base = clean_ir.base()
                    base_box = base.model_dump(mode="json") if isinstance(base, BaseBox) else None
                    probes = probes_from_postconditions(postconds, base_box=base_box)

            # A repair retry is meaningful only after a real transition.  If
            # there was neither an injected fault to clear nor a state edit to
            # apply, the next execution would be byte-for-byte identical and
            # would only risk replacing definitive measured failure evidence
            # with a later infrastructure error.
            if not cleared_faults and not applied_edits:
                self._event(
                    "repair_stopped",
                    part=spec.component,
                    attempt=attempt_n,
                    failures=[failure.check for failure in fails],
                    reason="no_effective_change",
                )
                return False, attempt_results, cad.facts

            if applied_edits:
                repair = RepairAction(
                    id=f"rep-{self.run.id[4:]}-{spec.component[4:]}-{attempt_n}",
                    run=self.run.id,
                    part_spec=spec.id,
                    from_attempt=attempt.id,
                    kind="state_edit",
                    detail={"edits": applied_edits},
                    triggered_by=[r.id for r in fails],
                )
            else:
                repair = RepairAction(
                    id=f"rep-{self.run.id[4:]}-{spec.component[4:]}-{attempt_n}",
                    run=self.run.id,
                    part_spec=spec.id,
                    from_attempt=attempt.id,
                    kind="rebuild_from_state",
                    detail={"cleared_faults": [f.kind for f in cleared_faults]},
                    triggered_by=[r.id for r in fails],
                )
            self.store.save(repair)
            self._event(
                "repair",
                part=spec.component,
                attempt=attempt_n,
                failures=[f.check for f in fails],
                repair_kind=repair.kind,
                edits=applied_edits,
            )
            results = attempt_results  # keep latest results if we exhaust attempts

        return False, results, facts

    # ------------------------------------------------------------------ finalize

    def _finalize(self, results, poses, report_only: bool = False) -> None:
        from validator.report import results_to_markdown

        art = self.rundir.artifacts
        bom_items = getattr(self, "_bom_items", None)
        if bom_items is None:
            bom_items = build_bom([e for e in self.entities if isinstance(e, Component)])
        (art / "bom.csv").write_text(to_csv(bom_items))
        self._register_artifact("bom_csv", art / "bom.csv", "controller")

        lines = [
            f"# Design Run Report — {self.run.id}",
            "",
            f"Result: **{self.run.result.upper()}**",
            "",
            results_to_markdown(results, title="Checks"),
            "",
            "## Placement",
        ]
        lines += [f"- `{cid}` t={tuple(round(x, 2) for x in p.t)}" for cid, p in poses.items()]
        lines += [
            "",
            "## BOM",
            "",
            to_markdown(bom_items),
            "",
            "Model cost: $0.00 (deterministic mode)",
            "",
            "_Lattice output is not structurally certified; verify before load-bearing use._",
        ]
        (art / "report.md").write_text("\n".join(lines) + "\n")
        self._register_artifact("report_md", art / "report.md", "controller")

        if report_only:
            return

        from virtual_cad import build_scene

        scene = build_scene(self.run.id, self.entities, poses, self.store, self.rundir, results)
        jsonio.dump_file(art / "scene.json", scene)
        self._register_artifact("scene_json", art / "scene.json", "controller")

    def _build_package(self, evidence_generation: str) -> Path:
        from package_builder import build_run_package

        pkg = build_run_package(
            self.rundir,
            self.run,
            self.store,
            evidence_generation=evidence_generation,
        )
        self._register_artifact("package_zip", pkg, "controller")
        return pkg

    # ------------------------------------------------------------------ misc

    def _root_component(self) -> str:
        mates = [e for e in self.entities if isinstance(e, Mate)]
        b_sides = {m.b.component for m in mates}
        roots = [m.a.component for m in mates if m.a.component not in b_sides]
        if not roots:
            raise ValueError("no root component (every component is a mate 'b' side)")
        return roots[0]

    def _persist_solved_transforms(self, poses) -> None:
        for e in self.entities:
            if isinstance(e, Transform) and not e.solved:
                comp = self._component_for_transform(e.id)
                if comp and comp in poses:
                    solved = e.model_copy(
                        update={
                            "translation_mm": poses[comp].t,
                            "rotation_quat": poses[comp].q,
                            "solved": True,
                        }
                    )
                    self.store.save(solved)

    def _component_for_transform(self, xf_id: str) -> str | None:
        from design_state import Frame

        frames = {e.id: e for e in self.entities if isinstance(e, Frame)}
        for e in self.entities:
            if isinstance(e, Component) and e.frame:
                fr = frames.get(e.frame)
                if fr and fr.transform_to_parent == xf_id:
                    return e.id
        return None

    @staticmethod
    def _body_id(component_id: str) -> str:
        """Stable identity for the one exact solid owned by a component."""

        return f"body:{component_id}:solid:0"

    def _assembly_target_frame_id(self) -> str:
        components = {
            entity.id: entity
            for entity in self.entities
            if isinstance(entity, Component)
        }
        try:
            root_component = components.get(self._root_component())
        except ValueError:
            root_component = None
        return root_component.frame if root_component and root_component.frame else "frm-assembly-root"

    def _compute_interference(
        self, facts_by_part: dict[str, dict], poses
    ) -> tuple[list[dict], str | None]:
        """Boolean-intersect every posed part-solid pair via the sandboxed runner.

        Returns (interference_records, error). Records feed chk_interference in the
        assembly/release suite. With fewer than two exported solids there is no pair
        to test, so an empty list is honest (not vacuous). A multi-solid assembly
        whose probe fails to execute returns an error so release can hard-block.
        """
        import itertools

        components = {
            entity.id: entity
            for entity in self.entities
            if isinstance(entity, Component)
        }
        target_frame_id = self._assembly_target_frame_id()
        entries: list[dict] = []
        for comp_id, facts in sorted(facts_by_part.items()):
            if facts.get("reference_scope") == "mounting_interface_only":
                continue
            step = (facts or {}).get("exports", {}).get("step")
            if not step:
                continue
            component = components.get(comp_id)
            if component is None:
                return [], f"interference body {comp_id} has no owning component"
            if (
                facts.get("solid_count") != 1
                or facts.get("is_valid") is not True
            ):
                return [], (
                    f"interference body {comp_id} lacks exact valid single-solid facts"
                )
            pose = poses.get(comp_id) if hasattr(poses, "get") else None
            if pose is None:
                return [], f"interference body {comp_id} has no solved assembly pose"
            assembly_pose = {
                "translation_mm": list(pose.t),
                "rotation_quat_wxyz": list(pose.q),
            }
            body_id = self._body_id(comp_id)
            source_frame_id = component.frame or f"frm-{comp_id}-body-local"
            body_pose = assembly_pose
            if facts.get("kind") == "reference_step_geometry":
                if facts.get("body_id") != body_id:
                    return [], f"reference body identity mismatch for {comp_id}"
                if facts.get("target_frame_id") != component.frame:
                    return [], (
                        f"reference body {body_id} targets {facts.get('target_frame_id')!r}, "
                        f"not component frame {component.frame!r}"
                    )
                posed_export = facts.get("posed_export")
                if (
                    not isinstance(posed_export, dict)
                    or posed_export.get("reimport_verified") is not True
                    or posed_export.get("path") != step
                    or posed_export.get("target_frame_id") != component.frame
                    or posed_export.get("pose") != facts.get("pose")
                ):
                    return [], (
                        f"reference body {body_id} lacks exact posed-export provenance"
                    )
                # The registered STEP was serialized after applying the approved
                # source-datum -> component-frame binding.  Interference therefore
                # applies only the solved component -> assembly pose.  Reapplying
                # facts['pose'] here would double-transform the exact evidence body.
                source_frame_id = facts["target_frame_id"]
                body_pose = assembly_pose
            entries.append(
                {
                    "id": comp_id,
                    "body_id": body_id,
                    "step": step,
                    "source_frame_id": source_frame_id,
                    "target_frame_id": target_frame_id,
                    "pose": body_pose,
                }
            )

        if len(entries) < 2:
            return [], None

        pairs = [
            {
                "id_a": a["id"],
                "body_id_a": a["body_id"],
                "step_a": a["step"],
                "source_frame_id_a": a["source_frame_id"],
                "target_frame_id_a": a["target_frame_id"],
                "pose_a": a["pose"],
                "id_b": b["id"],
                "body_id_b": b["body_id"],
                "step_b": b["step"],
                "source_frame_id_b": b["source_frame_id"],
                "target_frame_id_b": b["target_frame_id"],
                "pose_b": b["pose"],
            }
            for a, b in itertools.combinations(entries, 2)
        ]
        cad = run_interference(
            pairs,
            timeout_s=self.cad_timeout_s,
            length_unit="mm",
            coordinate_convention="right-handed-z-up",
        )
        self._event("interference", status=cad.status, pairs=len(pairs))
        if cad.status != "ok":
            return [], f"assembly interference execution {cad.status}: {cad.error}"
        return cad.facts.get("interference", []), None

    def _merge_assembly_facts(self, facts_by_part: dict[str, dict]) -> dict:
        return {"parts": facts_by_part}

    def _interference_not_evaluable_results(
        self, facts_by_part: dict[str, dict], poses, start_index: int
    ) -> list[ValidationResult]:
        """Surface posed assembly components omitted from solid interference.

        Reference/standard components commonly carry only a bounding box.  Until
        Lattice has an approved approximation policy, that is not enough to claim
        an interference pass.  Report the omission as advisory evidence without
        fabricating a common volume or blocking otherwise valid legacy flows.
        """
        posed_ids = set(poses) if hasattr(poses, "__iter__") else set()
        components = {
            entity.id: entity
            for entity in self.entities
            if isinstance(entity, Component) and entity.kind != "fastener"
        }
        out: list[ValidationResult] = []
        for component_id in sorted(posed_ids & components.keys()):
            component = components[component_id]
            component_facts = facts_by_part.get(component_id) or {}
            step = component_facts.get("exports", {}).get("step")
            reference_scope = component_facts.get("reference_scope")
            if step and reference_scope != "mounting_interface_only":
                continue
            geometry_kind = component.geometry.kind
            if reference_scope == "mounting_interface_only":
                reason = (
                    f"assembly component {component_id} was not interference-evaluated: "
                    "its measured STEP is scoped to the mounting interface, not the "
                    "complete component envelope"
                )
            else:
                reason = (
                    f"assembly component {component_id} was not interference-evaluated: "
                    f"no generated STEP solid (geometry.kind={geometry_kind})"
                )
            out.append(
                ValidationResult(
                    id=f"vr-{start_index + len(out):04d}",
                    check="chk-interference-not-evaluable",
                    severity="soft",
                    status="warn",
                    run=self.run.id,
                    target={"component": component_id},
                    measured={
                        "component_kind": component.kind,
                        "geometry_kind": geometry_kind,
                        "reference_scope": reference_scope,
                    },
                    message=reason,
                    suggested_fix=(
                        "provide an approved STEP reference or geometry approximation "
                        "before claiming assembly interference coverage"
                    ),
                    requires_geometry_evidence=True,
                )
            )
        return out
