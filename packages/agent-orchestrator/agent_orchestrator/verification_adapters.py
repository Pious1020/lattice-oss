"""Headless production adapters for :mod:`agent_orchestrator.cad_verification`.

The verification loop deliberately owns policy while this module supplies the
display-free rendering, kernel-backed measurements, and configured vision
client needed by a server turn.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import re
import stat
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Any

from advanced_cad.inspection import measure as advanced_031_measure
from cad_generation import FEATURE_TOOL_NUMBERS, FeatureExecutionResult, execute_feature_plan
from cad_generation.feature_helpers import build_helper_geometry, interference_check
from cad_ir import BuildPlan, CONTRACT_III_TOOL_IDS, validate_contract_iii_node
from cad_runner.collision_inspector import (
    StepLoadError,
    check_forbidden_zone_clashes,
    load_step_shape,
)
from cad_runner.step_measurements import (
    MAX_FACE_COUNT,
    StepMeasurementError,
    measure_hole_sizes,
    measure_loaded_shape,
    select_solid_set,
)
from cad_runner.runner import verify_generated_step_artifact_with_declared_structure
from cad_runner.stl_verifier import StlVerificationError, verify_stl_mesh
from virtual_cad.png_codec import PNG_SIGNATURE, PngError, decode_png
from virtual_cad.render_contracts import RenderInputError, RenderRequest
from virtual_cad.stl_scene import MAX_STL_BYTES, StlMesh, StlSceneError, parse_stl
from virtual_cad.technical_render import (
    SceneComponent,
    TechnicalRenderError,
    TechnicalScene,
    render_technical,
)

from .construction_replay import replay_construction_record
from .witness_incidence import (
    AnalyticGearFlankWitness,
    IncidenceChecker,
    SpiralCenterlineWitness,
    TriangleBoundaryOracle,
    SweptCenterlineWitness,
    WitnessManifest,
    WitnessClaim,
    WitnessContractError,
    validate_witness_manifest,
    verify_witness_incidence,
)
from .cad_verification import (
    ACKNOWLEDGED_GAP_CHECK_ID,
    ARTIFACT_INTEGRITY_CHECK_ID,
    CANONICAL_VIEW_IDS,
    AXIAL_BORE_CHECK_ID,
    COMPRESSOR_BLADE_CHECK_ID,
    COMPRESSOR_BLADE_PATTERN_CHECK_ID,
    COMPRESSOR_WHEEL_CHECK_ID,
    CONNECTING_ROD_CHECK_ID,
    CRANKSHAFT_CHECK_ID,
    DEFAULT_DIMENSION_TOLERANCE_MM,
    EXHAUST_MANIFOLD_CHECK_ID,
    HARD_PART_CHECK_IDS,
    HELICAL_GEAR_CHECK_ID,
    HOLE_PATTERN_CHECK_ID,
    MAX_ARTIFACT_BRIEF_BYTES,
    MAX_IMAGE_BYTES,
    OPEN_TOP_ENCLOSURE_CHECK_ID,
    ORTHOGONAL_BRACKET_CHECK_ID,
    PLANETARY_MESH_CHECK_ID,
    PUMP_VOLUTE_CHECK_ID,
    RADIAL_BLADE_PATTERN_CHECK_ID,
    RADIAL_IMPELLER_CHECK_ID,
    RUNNER_TOPOLOGY_CHECK_ID,
    SECTION_SYMMETRY_CHECK_ID,
    STEPPED_PROFILE_CHECK_ID,
    VerificationContractError,
    ZAIMultiviewInspector,
    _CERTIFIED_METHOD_CLASS,
    _WITNESS_ASSERTION_IDS_BY_KIND,
    _acknowledged_brep_observation,
    _bounded_note,
    derive_artifact_verification_requirements,
    derive_generated_verification_requirements,
)


_IMAGE_WIDTH = 256
_IMAGE_HEIGHT = 256
_TOPOLOGY_MATCH_TOLERANCE_MM = 1.0e-4
_MAX_CANONICAL_IR_BYTES = 16 * 1024 * 1024
_MAX_STEP_BYTES = 64 * 1024 * 1024
_MAX_CONSTRUCTION_RECORD_BYTES = 512 * 1024
_MAX_CONSTRUCTION_WITNESS_BYTES = 512 * 1024
_MAX_REPLAY_FEATURES = 4_096
_MAX_SELECTED_SHELLS = 8
_MAX_SELECTED_SHELL_PREFIX_FEATURE_WORK = 512
_MAX_SELECTED_SHELL_TERMINAL_BODIES = 32
_MAX_INTERFERENCE_PROVENANCE_FEATURES = 32
_MAX_INTERFERENCE_PLAN_FEATURES = 512
ARTIFACT_VERIFICATION_CONTRACT_VERSION = "lattice.generated-cad-artifact/2"
_ARTIFACT_MAX_VOLUME_DELTA_FRACTION = 0.05
_RADIAL_ANGLE_SAMPLES = 720
_RADIAL_ANNULUS_SAMPLES = 40
_RADIAL_AXIS_CENTER_FRACTION = 0.01
_RADIAL_AXIS_CENTER_MINIMUM_MM = 0.2
_RADIAL_POINT_TOLERANCE_MM = 1.0e-6
_ARTIFACT_MODEL_KEYS = frozenset(
    {
        "construction_record_path",
        "construction_record_sha256",
        "construction_witness_path",
        "construction_witness_sha256",
        "contract_version",
        "original_brief",
        "step_path",
        "step_sha256",
        "step_size_bytes",
        "stl_path",
        "stl_sha256",
        "stl_size_bytes",
        "verification_checks",
    }
)
_ARTIFACT_OPTIONAL_MODEL_KEYS = frozenset(
    {
        "declared_manufacturing_evidence",
        "declared_output_structure",
        # The measurement paths this part's requirements nominate. The expected check set
        # is re-derived from `original_brief` alone, and the brief is plain text, so a
        # part that scheduled metrology by nomination rather than by prose would persist
        # a check set the verifier cannot reproduce. Optional, and absent means nominated
        # nothing: 532 of the 537 persisted production artifacts predate this field and
        # must keep validating byte for byte.
        "nominated_measurements",
    }
)
_ARTIFACT_CHECK_KEYS = frozenset({"check_id", "expected", "kind", "parameters"})
_DECLARED_OUTPUT_STRUCTURE_KEYS = frozenset({"expected_solid_count"})
_MAX_DECLARED_SOLID_COUNT = 4_096
_STEP_OCCURRENCE_LABEL = re.compile(rb"(NEXT_ASSEMBLY_USAGE_OCCURRENCE\(')[0-9]+(')")
_STEP_FILE_NAME_TIMESTAMP = re.compile(
    rb"(FILE_NAME\s*\(\s*'(?:[^']|'')*'\s*,\s*)"
    rb"'(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})'(?=\s*,)"
)
_STEP_CANONICAL_TIMESTAMP = b"0000-00-00T00:00:00"
_CAMERA_DIRECTIONS: Mapping[
    str,
    tuple[tuple[float, float, float], tuple[float, float, float]],
] = {
    "iso": ((1.0, -1.0, 1.0), (0.0, 0.0, 1.0)),
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "bottom": ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
}


class TechnicalViewportCapture:
    """Render canonical CAD views with the deterministic software renderer."""

    def __init__(
        self,
        *,
        workspace_root: str | Path | None = None,
        checkpoint: Callable[[], None] | None = None,
    ) -> None:
        if checkpoint is not None and not callable(checkpoint):
            raise TypeError("viewport checkpoint must be callable")
        self._workspace_root = _validated_workspace_root(workspace_root)
        self._checkpoint = checkpoint if checkpoint is not None else _noop_checkpoint
        self._artifact_verifier = KernelMeasurementRunner()

    def generated_cad_cache_identity(self) -> Mapping[str, object]:
        return {
            "adapter": "technical-viewport-capture",
            "contract_version": 1,
            "workspace_root_restricted": self._workspace_root is not None,
        }

    def capture(self, model: object, view_id: str) -> bytes:
        """Return one bounded PNG for ``view_id`` without a display server."""

        self._checkpoint()
        if view_id not in CANONICAL_VIEW_IDS:
            raise VerificationContractError("canonical viewport ID is unsupported")
        stl_path, step_path, build_plan = _validated_model(
            model,
            workspace_root=self._workspace_root,
        )
        try:
            self._checkpoint()
            bound = self._artifact_verifier._execute(stl_path, step_path, build_plan)
            if bound.execution.status != "success" or bound.execution.shape is None:
                raise VerificationContractError(
                    "technical viewport BuildPlan replay did not produce solid geometry"
                )
            stl_bytes = _bounded_file_bytes(
                stl_path,
                maximum_bytes=MAX_STL_BYTES,
                expected_sha256=bound.artifacts.stl_sha256,
                expected_size=bound.artifacts.stl_size,
                label="STL",
            )
            self._checkpoint()
            mesh = parse_stl(stl_bytes)
            request = _render_request(stl_bytes, mesh, view_id)
            rendered = render_technical(
                TechnicalScene(
                    request=request,
                    components=(SceneComponent(spec=request.components[0], mesh=mesh),),
                    decals=(),
                ),
                checkpoint=self._checkpoint,
            ).png
            if (
                not isinstance(rendered, bytes)
                or not rendered.startswith(PNG_SIGNATURE)
                or len(rendered) > MAX_IMAGE_BYTES
            ):
                raise VerificationContractError("technical renderer returned an invalid PNG")
            decoded = decode_png(rendered)
            if decoded.width != _IMAGE_WIDTH or decoded.height != _IMAGE_HEIGHT:
                raise VerificationContractError("technical renderer returned wrong PNG dimensions")
            self._checkpoint()
            return rendered
        except VerificationContractError:
            raise
        except _MeasurementUnavailable as exc:
            raise VerificationContractError(
                "technical viewport artifacts do not match the replayed BuildPlan"
            ) from exc
        except (OSError, PngError, RenderInputError, StlSceneError, TechnicalRenderError) as exc:
            raise VerificationContractError("technical viewport capture failed") from exc


class _ArtifactVerificationUnavailable(VerificationContractError):
    """Independent artifact verification could not execute to a geometry verdict."""

    def __init__(self, *, status: object, error_type: object, error: object) -> None:
        self.status = _bounded_note(status)
        self.error_type = _bounded_note(error_type)
        self.error = _bounded_note(error)
        super().__init__(
            "artifact verification unavailable "
            f"({self.status}/{self.error_type}): {self.error}"
        )


@dataclass(frozen=True, slots=True)
class _ArtifactGeometryEvidence:
    """Independently derived evidence for one content-addressed artifact pair."""

    mesh: StlMesh
    step_facts: Mapping[str, Any]
    stl_bytes: bytes
    stl_measurements: Mapping[str, Any]


class ArtifactViewportCapture:
    """Render a generated STEP/STL pair without replaying an authored plan.

    This is intentionally separate from :class:`TechnicalViewportCapture`.
    It proves the two immutable artifacts agree with independently imported
    geometry; it never manufactures or accepts a BuildPlan.
    """

    def __init__(
        self,
        *,
        workspace_root: str | Path | None = None,
        checkpoint: Callable[[], None] | None = None,
    ) -> None:
        if checkpoint is not None and not callable(checkpoint):
            raise TypeError("viewport checkpoint must be callable")
        self._workspace_root = _validated_workspace_root(workspace_root)
        self._checkpoint = checkpoint if checkpoint is not None else _noop_checkpoint
        self._lock = RLock()
        self._cached_key: tuple[str, int, str, int] | None = None
        self._cached_evidence: _ArtifactGeometryEvidence | None = None

    def generated_cad_cache_identity(self) -> Mapping[str, object]:
        return {
            "adapter": "artifact-viewport-capture",
            "artifact_contract": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
            "contract_version": 1,
            "workspace_root_restricted": self._workspace_root is not None,
        }

    def capture(self, model: object, view_id: str) -> bytes:
        """Return one bounded canonical PNG for a strictly bound artifact pair."""

        return self._capture(model, view_id, cancel_probe=None, deadline=None)

    def capture_bounded(
        self,
        model: object,
        view_id: str,
        *,
        cancel_probe: Callable[[], bool],
        deadline: float,
    ) -> bytes:
        """Capture inside one caller-owned cancellation/deadline domain."""

        return self._capture(
            model,
            view_id,
            cancel_probe=cancel_probe,
            deadline=deadline,
        )

    def _capture(
        self,
        model: object,
        view_id: str,
        *,
        cancel_probe: Callable[[], bool] | None,
        deadline: float | None,
    ) -> bytes:
        def checkpoint() -> None:
            self._checkpoint()
            if cancel_probe is not None and cancel_probe():
                raise VerificationContractError("artifact viewport capture was canceled")
            if deadline is not None and time.monotonic() >= deadline:
                raise VerificationContractError("artifact viewport capture exceeded its deadline")

        checkpoint()
        if view_id not in CANONICAL_VIEW_IDS:
            raise VerificationContractError("canonical viewport ID is unsupported")
        normalized = validate_artifact_verification_model(
            model,
            workspace_root=self._workspace_root,
        )
        evidence = self._evidence(
            normalized,
            cancel_probe=cancel_probe,
            deadline=deadline,
        )
        try:
            checkpoint()
            request = _render_request(evidence.stl_bytes, evidence.mesh, view_id)
            rendered = render_technical(
                TechnicalScene(
                    request=request,
                    components=(SceneComponent(spec=request.components[0], mesh=evidence.mesh),),
                    decals=(),
                ),
                checkpoint=checkpoint,
            ).png
            if (
                not isinstance(rendered, bytes)
                or not rendered.startswith(PNG_SIGNATURE)
                or len(rendered) > MAX_IMAGE_BYTES
            ):
                raise VerificationContractError(
                    "artifact technical renderer returned an invalid PNG"
                )
            decoded = decode_png(rendered)
            if decoded.width != _IMAGE_WIDTH or decoded.height != _IMAGE_HEIGHT:
                raise VerificationContractError(
                    "artifact technical renderer returned wrong PNG dimensions"
                )
            checkpoint()
            return rendered
        except VerificationContractError:
            raise
        except (OSError, PngError, RenderInputError, StlSceneError, TechnicalRenderError) as exc:
            raise VerificationContractError("artifact technical viewport capture failed") from exc

    def _evidence(
        self,
        normalized: Mapping[str, Any],
        *,
        cancel_probe: Callable[[], bool] | None,
        deadline: float | None,
    ) -> _ArtifactGeometryEvidence:
        key = (
            str(normalized["step_sha256"]),
            int(normalized["step_size_bytes"]),
            str(normalized["stl_sha256"]),
            int(normalized["stl_size_bytes"]),
        )
        with self._lock:
            if self._cached_key == key and self._cached_evidence is not None:
                return self._cached_evidence
            evidence = _load_artifact_geometry_evidence(
                normalized,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
            self._cached_key = key
            self._cached_evidence = evidence
            return evidence


class ArtifactMeasurementRunner:
    """Measure artifact-global facts from an independently imported STEP."""

    def __init__(self, *, workspace_root: str | Path | None = None) -> None:
        self._workspace_root = _validated_workspace_root(workspace_root)
        self._hard_part_cache_key: tuple[str, str, str | None] | None = None
        self._hard_part_cache: dict[str, Any] | None = None

    def generated_cad_cache_identity(self) -> Mapping[str, object]:
        return {
            "adapter": "artifact-measurement-runner",
            "artifact_contract": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
            "contract_version": 3,
            "workspace_root_restricted": self._workspace_root is not None,
        }

    def run(self, model: object, check_id: str) -> Mapping[str, Any]:
        return self._run(model, check_id, cancel_probe=None, deadline=None)

    def run_bounded(
        self,
        model: object,
        check_id: str,
        *,
        cancel_probe: Callable[[], bool],
        deadline: float,
    ) -> Mapping[str, Any]:
        return self._run(
            model,
            check_id,
            cancel_probe=cancel_probe,
            deadline=deadline,
        )

    def _run(
        self,
        model: object,
        check_id: str,
        *,
        cancel_probe: Callable[[], bool] | None,
        deadline: float | None,
    ) -> Mapping[str, Any]:
        normalized = validate_artifact_verification_model(
            model,
            workspace_root=self._workspace_root,
        )
        if check_id not in {
            "overall_envelope",
            ARTIFACT_INTEGRITY_CHECK_ID,
            HOLE_PATTERN_CHECK_ID,
            OPEN_TOP_ENCLOSURE_CHECK_ID,
            ORTHOGONAL_BRACKET_CHECK_ID,
            RADIAL_BLADE_PATTERN_CHECK_ID,
            RADIAL_IMPELLER_CHECK_ID,
            STEPPED_PROFILE_CHECK_ID,
            *HARD_PART_CHECK_IDS,
        }:
            raise VerificationContractError(
                "artifact verification supports only overall_envelope, "
                "artifact_integrity, hole_pattern_metrology, open_top_enclosure_metrology, "
                "orthogonal_bracket_metrology, radial_blade_pattern, "
                "radial_impeller_metrology, or stepped_profile_metrology"
            )
        try:
            evidence = _load_artifact_geometry_evidence(
                normalized,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
        except _ArtifactVerificationUnavailable as exc:
            return {
                "implementation_status": "not_attempted",
                "actual": {
                    "artifact_verification_status": exc.status,
                    "error_type": exc.error_type,
                    "error": exc.error,
                },
                "check_kind": check_id,
                "message": str(exc),
                "method": "artifact_verification_unavailable_transport",
                "parameters": {},
                "tool_id": check_id,
            }
        if check_id == ACKNOWLEDGED_GAP_CHECK_ID:
            brep_observation = _acknowledged_brep_observation(normalized)
            measured_assertions = {
                key
                for key, value in brep_observation.items()
                if isinstance(value, (bool, int, float))
            }
            return {
                "implementation_status": "implemented",
                "actual": {
                    "one_piece_construction": evidence.step_facts.get("solid_count") == 1,
                    **brep_observation,
                },
                "check_kind": ACKNOWLEDGED_GAP_CHECK_ID,
                "method": (
                    "opencascade_acknowledged_feature_metrology"
                    if measured_assertions
                    else "verifier_owned_acknowledged_requirement_ledger"
                ),
                "parameters": {},
                "tool_id": ACKNOWLEDGED_GAP_CHECK_ID,
            }
        checks = {str(item["check_id"]): item for item in normalized["verification_checks"]}
        check = checks[check_id]
        if check_id in HARD_PART_CHECK_IDS:
            family = (
                "compressor"
                if check_id
                in {
                    COMPRESSOR_BLADE_PATTERN_CHECK_ID,
                    COMPRESSOR_WHEEL_CHECK_ID,
                    COMPRESSOR_BLADE_CHECK_ID,
                    AXIAL_BORE_CHECK_ID,
                }
                else "gear"
                if check_id in {HELICAL_GEAR_CHECK_ID, PLANETARY_MESH_CHECK_ID}
                else "manifold"
                if check_id in {EXHAUST_MANIFOLD_CHECK_ID, RUNNER_TOPOLOGY_CHECK_ID}
                else "connecting_rod"
                if check_id in {CONNECTING_ROD_CHECK_ID, SECTION_SYMMETRY_CHECK_ID}
                else check_id
            )
            cache_key = (
                str(normalized["step_sha256"]),
                family,
                (
                    str(normalized["construction_witness_sha256"])
                    if normalized["construction_witness_sha256"] is not None
                    else None
                ),
            )
            try:
                if self._hard_part_cache_key == cache_key and self._hard_part_cache is not None:
                    actual = deepcopy(self._hard_part_cache)
                else:
                    actual = _measure_hard_part_artifact(
                        normalized,
                        check_id,
                        cancel_probe=cancel_probe,
                        deadline=deadline,
                    )
                    self._hard_part_cache_key = cache_key
                    self._hard_part_cache = deepcopy(actual)
            except _MeasurementUnavailable as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": check_id,
                    "expected": deepcopy(check["expected"]),
                    "message": str(exc),
                    "method": "opencascade_hard_part_geometry_metrology",
                    "parameters": {},
                    "tool_id": check_id,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": check_id,
                "expected": deepcopy(check["expected"]),
                "method": (
                    "certified_by_replay_and_incidence"
                    if actual.get("witness_method_class") == "certified_by_replay_and_incidence"
                    else "opencascade_hard_part_geometry_metrology"
                ),
                "parameters": {},
                "tool_id": check_id,
            }
        if check_id == RADIAL_IMPELLER_CHECK_ID:
            try:
                actual = _measure_radial_impeller_artifact(
                    normalized,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            except _MeasurementUnavailable as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": RADIAL_IMPELLER_CHECK_ID,
                    "expected": deepcopy(check["expected"]),
                    "message": str(exc),
                    "method": "opencascade_radial_impeller_axial_composition_metrology",
                    "parameters": {},
                    "tool_id": RADIAL_IMPELLER_CHECK_ID,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": RADIAL_IMPELLER_CHECK_ID,
                "expected": deepcopy(check["expected"]),
                "method": "opencascade_radial_impeller_axial_composition_metrology",
                "parameters": {},
                "tool_id": RADIAL_IMPELLER_CHECK_ID,
            }
        if check_id == OPEN_TOP_ENCLOSURE_CHECK_ID:
            try:
                actual = _measure_open_top_enclosure_artifact(
                    normalized,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            except _MeasurementUnavailable as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": OPEN_TOP_ENCLOSURE_CHECK_ID,
                    "expected": deepcopy(check["expected"]),
                    "message": str(exc),
                    "method": "opencascade_enclosure_wall_opening_and_blind_pilot_metrology",
                    "parameters": {},
                    "tool_id": OPEN_TOP_ENCLOSURE_CHECK_ID,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": OPEN_TOP_ENCLOSURE_CHECK_ID,
                "expected": deepcopy(check["expected"]),
                "method": "opencascade_enclosure_wall_opening_and_blind_pilot_metrology",
                "parameters": {},
                "tool_id": OPEN_TOP_ENCLOSURE_CHECK_ID,
            }
        if check_id == ORTHOGONAL_BRACKET_CHECK_ID:
            try:
                actual = _measure_orthogonal_bracket_artifact(
                    normalized,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            except _MeasurementUnavailable as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": ORTHOGONAL_BRACKET_CHECK_ID,
                    "expected": deepcopy(check["expected"]),
                    "message": str(exc),
                    "method": "opencascade_orthogonal_plate_and_plane_scoped_hole_metrology",
                    "parameters": {},
                    "tool_id": ORTHOGONAL_BRACKET_CHECK_ID,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": ORTHOGONAL_BRACKET_CHECK_ID,
                "expected": deepcopy(check["expected"]),
                "method": "opencascade_orthogonal_plate_and_plane_scoped_hole_metrology",
                "parameters": {},
                "tool_id": ORTHOGONAL_BRACKET_CHECK_ID,
            }
        if check_id == STEPPED_PROFILE_CHECK_ID:
            try:
                actual = _measure_stepped_profile_artifact(
                    normalized,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            except _MeasurementUnavailable as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": STEPPED_PROFILE_CHECK_ID,
                    "expected": deepcopy(check["expected"]),
                    "message": str(exc),
                    "method": "opencascade_axial_stepped_profile_metrology",
                    "parameters": {},
                    "tool_id": STEPPED_PROFILE_CHECK_ID,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": STEPPED_PROFILE_CHECK_ID,
                "expected": deepcopy(check["expected"]),
                "method": "opencascade_axial_stepped_profile_metrology",
                "parameters": {},
                "tool_id": STEPPED_PROFILE_CHECK_ID,
            }
        if check_id == HOLE_PATTERN_CHECK_ID:
            try:
                actual = _measure_hole_pattern_artifact(
                    normalized,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            except _MeasurementUnavailable as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": HOLE_PATTERN_CHECK_ID,
                    "expected": deepcopy(check["expected"]),
                    "message": str(exc),
                    "method": "opencascade_hole_pattern_metrology",
                    "parameters": {},
                    "tool_id": HOLE_PATTERN_CHECK_ID,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": HOLE_PATTERN_CHECK_ID,
                "expected": deepcopy(check["expected"]),
                "method": "opencascade_hole_pattern_metrology",
                "parameters": {},
                "tool_id": HOLE_PATTERN_CHECK_ID,
            }
        if check_id == RADIAL_BLADE_PATTERN_CHECK_ID:
            try:
                actual = _measure_radial_blade_artifact(
                    normalized,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            except _RadialPatternNotAttempted as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": RADIAL_BLADE_PATTERN_CHECK_ID,
                    "expected": deepcopy(check["expected"]),
                    "message": str(exc),
                    "method": "opencascade_radial_section_tracking",
                    "parameters": {},
                    "tool_id": RADIAL_BLADE_PATTERN_CHECK_ID,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": RADIAL_BLADE_PATTERN_CHECK_ID,
                "expected": deepcopy(check["expected"]),
                "method": "opencascade_radial_section_tracking",
                "parameters": {},
                "tool_id": RADIAL_BLADE_PATTERN_CHECK_ID,
            }
        if check_id == ARTIFACT_INTEGRITY_CHECK_ID:
            return {
                "implementation_status": "implemented",
                "actual": {
                    "is_valid": evidence.step_facts["is_valid"],
                    "solid_count": evidence.step_facts["solid_count"],
                    "volume_mm3": evidence.step_facts["volume_mm3"],
                    "watertight": True,
                },
                "check_kind": ARTIFACT_INTEGRITY_CHECK_ID,
                "expected": deepcopy(check["expected"]),
                "method": "opencascade_independent_step_and_canonical_stl",
                "parameters": {},
                "tool_id": ARTIFACT_INTEGRITY_CHECK_ID,
            }
        bounding_box = _artifact_step_bounding_box(evidence.step_facts)
        expected = check["expected"]
        minimum = [bounding_box[f"{axis}_min"] for axis in "xyz"]
        maximum = [bounding_box[f"{axis}_max"] for axis in "xyz"]
        size = [bounding_box[f"{axis}_size"] for axis in "xyz"]
        return {
            "implementation_status": "implemented",
            "actual": {
                "bounds_mm": {"min": minimum, "max": maximum},
                "size_mm": size,
                "solid_count": evidence.step_facts["solid_count"],
                "x_mm": size[0],
                "y_mm": size[1],
                "z_mm": size[2],
            },
            "check_kind": "bounding_box",
            "expected": deepcopy(expected),
            "method": "opencascade_independent_step_bounding_box",
            "parameters": {},
            "tool_id": "overall_envelope",
        }


class KernelMeasurementRunner:
    """Replay a feature plan and dispatch honest CadQuery measurements.

    Native CadQuery/OpenCascade topology is retained because advanced tool 31
    accepts already-extracted references rather than STEP or Workplane input.
    Its exact point-distance primitive is used only after the kernel has found
    the real cylindrical-face centers.
    """

    def __init__(
        self,
        registry: Mapping[str, MeasurementHandler] | None = None,
    ) -> None:
        self.registry = dict(DEFAULT_MEASUREMENT_REGISTRY)
        if registry is not None:
            for kind, handler in registry.items():
                if not isinstance(kind, str) or not kind or not callable(handler):
                    raise TypeError("measurement registry entries must be named callables")
                self.registry[kind] = handler
        self._lock = RLock()
        self._cached_plan_sha256: str | None = None
        self._cached_execution: _BoundExecution | None = None

    def generated_cad_cache_identity(self) -> Mapping[str, object]:
        registry: dict[str, object] = {}
        for kind, handler in sorted(self.registry.items()):
            if DEFAULT_MEASUREMENT_REGISTRY.get(kind) is handler:
                registry[kind] = {
                    "kind": "builtin",
                    "module": getattr(handler, "__module__", ""),
                    "qualname": getattr(handler, "__qualname__", ""),
                }
                continue
            declared = getattr(
                handler,
                "generated_cad_cache_identity",
                None,
            )
            if declared is None:
                raise TypeError(
                    "custom measurement handlers must declare generated_cad_cache_identity"
                )
            identity = declared() if callable(declared) else declared
            registry[kind] = {
                "identity": identity,
                "kind": "custom",
                "module": getattr(handler, "__module__", ""),
                "qualname": getattr(handler, "__qualname__", ""),
            }
        return {
            "adapter": "kernel-measurement-runner",
            "contract_version": 1,
            "registry": registry,
        }

    def run(self, model: object, check_id: str) -> Mapping[str, Any]:
        """Execute the registered kernel measurement for ``check_id``."""

        stl_path, step_path, build_plan = _validated_model(model)
        if not isinstance(check_id, str) or not check_id or len(check_id.encode("utf-8")) > 128:
            raise VerificationContractError("measurement check_id must be bounded text")
        model_checks = model.get("verification_checks") if isinstance(model, Mapping) else None
        request = _measurement_request(build_plan, check_id, raw_checks=model_checks)
        declared_output_structure = (
            validate_declared_output_structure(model["declared_output_structure"])
            if isinstance(model, Mapping) and "declared_output_structure" in model
            else None
        )
        if (
            declared_output_structure is not None
            and request.check_id == ARTIFACT_INTEGRITY_CHECK_ID
        ):
            scoped = scope_artifact_integrity_check(
                {
                    "check_id": request.check_id,
                    "expected": dict(request.expected),
                    "kind": request.kind,
                    "parameters": dict(request.parameters),
                },
                declared_output_structure,
            )
            request = _MeasurementRequest(
                request.check_id,
                request.kind,
                dict(scoped["expected"]),
                request.parameters,
            )
        handler = self.registry.get(request.kind)
        if handler is None and request.kind != RADIAL_BLADE_PATTERN_CHECK_ID:
            return _unimplemented(f"measurement kind {request.kind!r} is not registered")
        # Validate selector syntax before any artifact binding or kernel replay.
        _requested_feature_ids(request)
        try:
            bound = self._execute(stl_path, step_path, build_plan)
        except _MeasurementUnavailable as exc:
            return _unimplemented(str(exc))
        execution = bound.execution
        if execution.status != "success" or execution.shape is None:
            codes = ", ".join(item.code for item in execution.diagnostics[:4])
            return {
                "implementation_status": "error",
                "message": f"feature plan replay failed{': ' + codes if codes else ''}",
            }
        if request.kind == RADIAL_BLADE_PATTERN_CHECK_ID:
            try:
                actual = _measure_radial_blade_step(
                    step_path,
                    expected_sha256=bound.artifacts.step_sha256,
                    expected_size=bound.artifacts.step_size,
                )
            except _RadialPatternNotAttempted as exc:
                return {
                    "implementation_status": "not_attempted",
                    "actual": {"reason": str(exc)},
                    "check_kind": RADIAL_BLADE_PATTERN_CHECK_ID,
                    "expected": deepcopy(request.expected),
                    "message": str(exc),
                    "method": "opencascade_radial_section_tracking",
                    "parameters": deepcopy(request.parameters),
                    "tool_id": check_id,
                }
            return {
                "implementation_status": "implemented",
                "actual": actual,
                "check_kind": RADIAL_BLADE_PATTERN_CHECK_ID,
                "expected": deepcopy(request.expected),
                "method": "opencascade_radial_section_tracking",
                "parameters": deepcopy(request.parameters),
                "tool_id": check_id,
            }
        assert handler is not None
        try:
            measured = _coerce_measurement(handler(execution, request))
        except _MeasurementUnavailable as exc:
            return _unimplemented(str(exc))
        except StepMeasurementError:
            return _unimplemented("OpenCascade could not prove the requested measurement")
        except VerificationContractError:
            raise
        except Exception as exc:
            return {
                "implementation_status": "error",
                "message": f"measurement kernel failed ({type(exc).__name__})",
            }
        return {
            "implementation_status": "implemented",
            "actual": dict(measured.actual),
            "check_kind": request.kind,
            "method": measured.method,
            "tool_id": check_id,
            "expected": deepcopy(dict(request.expected)),
            "parameters": deepcopy(dict(request.parameters)),
        }

    def _execute(
        self,
        stl_path: Path,
        step_path: Path,
        build_plan: dict[str, Any],
    ) -> _BoundExecution:
        document = _feature_document(build_plan)
        try:
            canonical = json.dumps(
                document,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, OverflowError) as exc:
            raise VerificationContractError(
                "verification model build_plan must be JSON-safe"
            ) from exc
        features = document.get("features")
        if (
            len(canonical) > _MAX_CANONICAL_IR_BYTES
            or not isinstance(features, list)
            or len(features) > _MAX_REPLAY_FEATURES
        ):
            raise VerificationContractError(
                "verification model build_plan exceeds the replay bound"
            )
        artifact_fingerprint = _artifact_fingerprint(stl_path, step_path)
        digest = hashlib.sha256(canonical + artifact_fingerprint.cache_key).hexdigest()
        with self._lock:
            if digest == self._cached_plan_sha256 and self._cached_execution is not None:
                return self._cached_execution
            with tempfile.TemporaryDirectory(prefix="lattice-verification-kernel-") as scratch:
                frozen_step = Path(scratch) / "bound-input.step"
                _freeze_bound_artifact(
                    step_path,
                    frozen_step,
                    expected_sha256=artifact_fingerprint.step_sha256,
                    expected_size=artifact_fingerprint.step_size,
                    maximum_bytes=_MAX_STEP_BYTES,
                    label="STEP",
                )
                execution = execute_feature_plan(
                    document,
                    workspace=Path(scratch) / "replay",
                    generation="verification-replay",
                    export_artifacts=True,
                )
                if execution.status == "success" and execution.shape is not None:
                    _require_replay_artifact_binding(
                        execution,
                        artifact_fingerprint,
                        bound_step=frozen_step,
                    )
                    try:
                        imported_shape = load_step_shape(frozen_step)
                    except StepLoadError as exc:
                        raise _MeasurementUnavailable(
                            "verification STEP artifact could not be loaded as solid geometry"
                        ) from exc
                    execution.shape = imported_shape
            bound = _BoundExecution(execution=execution, artifacts=artifact_fingerprint)
            self._cached_plan_sha256 = digest
            self._cached_execution = bound
            return bound


@dataclass(frozen=True, slots=True)
class _MeasurementRequest:
    check_id: str
    kind: str
    expected: Mapping[str, Any]
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _Measurement:
    actual: Mapping[str, Any]
    method: str


MeasurementHandler = Callable[
    [FeatureExecutionResult, _MeasurementRequest],
    _Measurement | Mapping[str, Any],
]


class _MeasurementUnavailable(RuntimeError):
    """The requested fact cannot be proved from the executed topology."""


def _coerce_measurement(value: _Measurement | Mapping[str, Any]) -> _Measurement:
    if isinstance(value, _Measurement):
        return value
    if not isinstance(value, Mapping):
        raise VerificationContractError("measurement registry handler returned an invalid result")
    actual = value.get("actual")
    method = value.get("method")
    if (
        not isinstance(actual, Mapping)
        or not isinstance(method, str)
        or not method
        or len(method.encode("utf-8")) > 128
    ):
        raise VerificationContractError(
            "measurement registry handler must return actual values and a bounded method"
        )
    return _Measurement(actual=dict(actual), method=method)


@dataclass(frozen=True, slots=True)
class _ArtifactFingerprint:
    stl_sha256: str
    stl_size: int
    step_sha256: str
    step_size: int

    @property
    def cache_key(self) -> bytes:
        return (
            f"stl:{self.stl_sha256}:{self.stl_size};step:{self.step_sha256}:{self.step_size}"
        ).encode("ascii")


@dataclass(frozen=True, slots=True)
class _BoundExecution:
    execution: FeatureExecutionResult
    artifacts: _ArtifactFingerprint


def _artifact_fingerprint(stl_path: Path, step_path: Path) -> _ArtifactFingerprint:
    stl_sha256, stl_size = _bounded_file_digest(
        stl_path,
        maximum_bytes=MAX_STL_BYTES,
        label="STL",
    )
    step_sha256, step_size = _bounded_file_digest(
        step_path,
        maximum_bytes=_MAX_STEP_BYTES,
        label="STEP",
    )
    return _ArtifactFingerprint(
        stl_sha256=stl_sha256,
        stl_size=stl_size,
        step_sha256=step_sha256,
        step_size=step_size,
    )


def _bounded_file_digest(
    path: Path,
    *,
    maximum_bytes: int,
    label: str,
) -> tuple[str, int]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise VerificationContractError(
            f"verification {label} artifact could not be opened"
        ) from exc
    digest = hashlib.sha256()
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum_bytes:
            raise VerificationContractError(
                f"verification {label} artifact violates its byte bound"
            )
        remaining = maximum_bytes + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if remaining <= 0 or _file_identity(before) != _file_identity(after):
        raise VerificationContractError(f"verification {label} artifact changed while it was read")
    return digest.hexdigest(), before.st_size


def _file_identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _freeze_bound_artifact(
    source: Path,
    destination: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    maximum_bytes: int,
    label: str,
) -> None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    source_descriptor: int | None = None
    destination_descriptor: int | None = None
    try:
        source_descriptor = os.open(source, flags)
        destination_descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
            0o400,
        )
    except OSError as exc:
        if source_descriptor is not None:
            os.close(source_descriptor)
        raise VerificationContractError(
            f"verification {label} artifact could not be frozen"
        ) from exc
    assert source_descriptor is not None and destination_descriptor is not None
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(source_descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size != expected_size
            or not 0 < before.st_size <= maximum_bytes
        ):
            raise VerificationContractError(
                f"verification {label} artifact changed before it was frozen"
            )
        while size <= maximum_bytes:
            chunk = os.read(source_descriptor, min(1024 * 1024, maximum_bytes + 1 - size))
            if not chunk:
                break
            digest.update(chunk)
            written = 0
            while written < len(chunk):
                count = os.write(destination_descriptor, chunk[written:])
                if count <= 0:
                    raise VerificationContractError(
                        f"verification {label} artifact could not be frozen"
                    )
                written += count
            size += len(chunk)
        os.fsync(destination_descriptor)
        after = os.fstat(source_descriptor)
    finally:
        os.close(source_descriptor)
        os.close(destination_descriptor)
    if (
        size != expected_size
        or size > maximum_bytes
        or digest.hexdigest() != expected_sha256
        or _file_identity(before) != _file_identity(after)
    ):
        raise VerificationContractError(
            f"verification {label} artifact changed while it was frozen"
        )


def _require_replay_artifact_binding(
    execution: FeatureExecutionResult,
    actual: _ArtifactFingerprint,
    *,
    bound_step: Path,
) -> None:
    by_kind: dict[str, list[Mapping[str, Any]]] = {"stl": [], "step": []}
    for artifact in execution.artifacts:
        kind = artifact.get("artifact_type") if isinstance(artifact, Mapping) else None
        if kind in by_kind:
            by_kind[str(kind)].append(artifact)
    if any(len(by_kind[kind]) != 1 for kind in by_kind):
        raise _MeasurementUnavailable(
            "kernel replay did not produce one deterministic STEP and STL pair"
        )
    artifact_evidence = execution.evidence.get("artifacts")
    if (
        not isinstance(artifact_evidence, Mapping)
        or artifact_evidence.get("status") != "passed"
        or artifact_evidence.get("step_reimport_verified") is not True
    ):
        raise _MeasurementUnavailable(
            "kernel replay did not prove its deterministic artifact bundle"
        )
    for kind in ("stl", "step"):
        artifact = by_kind[kind][0]
        replay_digest = artifact.get("sha256")
        replay_size = artifact.get("size_bytes")
        if (
            not isinstance(replay_digest, str)
            or len(replay_digest) != 64
            or any(character not in "0123456789abcdef" for character in replay_digest)
            or isinstance(replay_size, bool)
            or not isinstance(replay_size, int)
            or replay_size <= 0
        ):
            raise _MeasurementUnavailable(
                f"kernel replay returned an invalid {kind.upper()} artifact binding"
            )
        replay_path = artifact.get("path")
        if not isinstance(replay_path, str):
            raise _MeasurementUnavailable(f"kernel replay omitted its {kind.upper()} artifact path")
        path = Path(replay_path)
        try:
            measured_digest, measured_size = _bounded_file_digest(
                path,
                maximum_bytes=MAX_STL_BYTES if kind == "stl" else _MAX_STEP_BYTES,
                label=f"replayed {kind.upper()}",
            )
        except VerificationContractError as exc:
            raise _MeasurementUnavailable(
                f"kernel replay {kind.upper()} artifact could not be verified"
            ) from exc
        if measured_digest != replay_digest or measured_size != replay_size:
            raise _MeasurementUnavailable(
                f"kernel replay {kind.upper()} artifact changed after publication"
            )
        if kind == "stl" and (replay_digest != actual.stl_sha256 or replay_size != actual.stl_size):
            raise _MeasurementUnavailable(
                "verification STL artifact does not match the replayed BuildPlan"
            )
        if kind == "step" and _canonical_step_digest(
            path,
            expected_sha256=replay_digest,
            expected_size=replay_size,
        ) != _canonical_step_digest(
            bound_step,
            expected_sha256=actual.step_sha256,
            expected_size=actual.step_size,
        ):
            raise _MeasurementUnavailable(
                "verification STEP artifact does not match the replayed BuildPlan"
            )


def _canonical_step_digest(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
) -> str:
    payload = _bounded_file_bytes(
        path,
        maximum_bytes=_MAX_STEP_BYTES,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        label="STEP",
    )
    data_offset = payload.find(b"DATA;")
    header = payload if data_offset < 0 else payload[:data_offset]
    timestamps = tuple(_STEP_FILE_NAME_TIMESTAMP.finditer(header))
    if len(timestamps) == 1:
        timestamp_start, timestamp_end = timestamps[0].span("timestamp")
        payload = payload[:timestamp_start] + _STEP_CANONICAL_TIMESTAMP + payload[timestamp_end:]

    occurrence = 0

    def replace(match: re.Match[bytes]) -> bytes:
        nonlocal occurrence
        occurrence += 1
        return match.group(1) + str(occurrence).encode("ascii") + match.group(2)

    return hashlib.sha256(_STEP_OCCURRENCE_LABEL.sub(replace, payload)).hexdigest()


def _bounded_file_bytes(
    path: Path,
    *,
    maximum_bytes: int,
    expected_sha256: str,
    expected_size: int,
    label: str,
) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise _MeasurementUnavailable(f"{label} artifact could not be read") from exc
    chunks: list[bytes] = []
    size = 0
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size != expected_size
            or not 0 < expected_size <= maximum_bytes
        ):
            raise _MeasurementUnavailable(f"{label} artifact has an invalid size")
        while size <= maximum_bytes:
            chunk = os.read(descriptor, min(1024 * 1024, maximum_bytes + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    payload = b"".join(chunks)
    if (
        size != expected_size
        or size > maximum_bytes
        or hashlib.sha256(payload).hexdigest() != expected_sha256
        or _file_identity(before) != _file_identity(after)
    ):
        raise _MeasurementUnavailable(f"{label} artifact changed while it was read")
    return payload


def _render_request(stl_bytes: bytes, mesh: StlMesh, view_id: str) -> RenderRequest:
    return RenderRequest.from_mapping(
        {
            "components": [
                {
                    "artifact_id": "verification-model",
                    "artifact_sha256": hashlib.sha256(stl_bytes).hexdigest(),
                    "material": {
                        "base_color_rgb": [0.15, 0.45, 0.85],
                        "roughness": 0.6,
                        "metallic": 0.1,
                        "opacity": 1.0,
                    },
                    "transform": {},
                }
            ],
            "lights": [
                {
                    "direction_to_light": [1.0, -1.0, 2.0],
                    "color_rgb": [1.0, 1.0, 1.0],
                    "illuminance_lux": 1_600.0,
                },
                {
                    "direction_to_light": [-1.0, 0.4, 0.2],
                    "color_rgb": [0.82, 0.88, 1.0],
                    "illuminance_lux": 600.0,
                },
            ],
            "camera": _camera(mesh, view_id),
            "width": _IMAGE_WIDTH,
            "height": _IMAGE_HEIGHT,
            "environment_illuminance_lux": 250.0,
            "environment_color_rgb": [0.95, 0.98, 1.0],
            "transparent_background": False,
            "background_color_rgb": [0.93, 0.94, 0.96],
            "decals": [],
            "quality": "technical",
        }
    )


def _camera(mesh: StlMesh, view_id: str) -> dict[str, Any]:
    eye, nominal_up = _CAMERA_DIRECTIONS[view_id]
    eye = _normalized(eye)
    forward = tuple(-value for value in eye)
    right = _normalized(_cross(forward, nominal_up))
    true_up = _normalized(_cross(right, forward))
    extents = tuple(mesh.maximum[index] - mesh.minimum[index] for index in range(3))
    horizontal_span = sum(abs(right[index]) * extents[index] for index in range(3))
    vertical_span = sum(abs(true_up[index]) * extents[index] for index in range(3))
    orthographic_width = 1.25 * max(
        horizontal_span,
        vertical_span * _IMAGE_WIDTH / _IMAGE_HEIGHT,
    )
    target = tuple((mesh.minimum[index] + mesh.maximum[index]) / 2.0 for index in range(3))
    diagonal = math.sqrt(sum(value * value for value in extents))
    distance = max(1.0, 2.0 * diagonal)
    position = tuple(target[index] + eye[index] * distance for index in range(3))
    return {
        "projection": "orthographic",
        "position_mm": list(position),
        "target_mm": list(target),
        "up": list(nominal_up),
        "orthographic_width_mm": orthographic_width,
        "near_mm": 0.01,
    }


def _normalized(vector: tuple[float, float, float]) -> tuple[float, float, float]:
    magnitude = math.sqrt(sum(value * value for value in vector))
    if magnitude <= 1.0e-12:
        raise VerificationContractError("canonical camera vector is degenerate")
    return tuple(value / magnitude for value in vector)


def _cross(
    left: tuple[float, float, float],
    right: tuple[float, float, float],
) -> tuple[float, float, float]:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


_DEFAULT_CHECK_REQUESTS: Mapping[str, tuple[str, Mapping[str, Any]]] = MappingProxyType(
    {
        "boss_spacing": (
            "boss_spacing",
            {"x_mm": 58.0, "y_mm": 49.0, "tolerance_mm": 0.1},
        ),
        "m3_hole_spacing": (
            "m3_hole_spacing",
            {"diameter_mm": 3.0, "spacing_mm": 32.0, "tolerance_mm": 0.1},
        ),
        "vent_open_area": ("vent_open_area", {"minimum_ratio": 0.30}),
        "wall_thickness": ("wall_thickness", {"minimum_mm": 2.5}),
        "interference_check": (
            "interference_check",
            {
                "pcb_size_mm": [85.0, 56.0, 1.6],
                "maximum_common_volume_mm3": 1.0e-6,
                "required_pairs": ["base-pcb", "lid-pcb"],
            },
        ),
    }
)


def _measurement_request(
    build_plan: Mapping[str, Any],
    check_id: str,
    *,
    raw_checks: object = None,
) -> _MeasurementRequest:
    if raw_checks is None:
        metadata = build_plan.get("metadata")
        if isinstance(metadata, Mapping):
            raw_checks = metadata.get("verification_checks")
    if raw_checks is None:
        raw_checks = build_plan.get("verification_checks")
    descriptor = _check_descriptor(raw_checks, check_id) if raw_checks is not None else None
    default_kind, default_expected = _DEFAULT_CHECK_REQUESTS.get(
        check_id,
        (check_id, {}),
    )
    if descriptor is None:
        return _MeasurementRequest(check_id, default_kind, dict(default_expected), {})
    kind = descriptor.get("kind", descriptor.get("check_kind", default_kind))
    expected = descriptor.get(
        "expected",
        descriptor.get("expected_parameters", default_expected),
    )
    parameters = descriptor.get("parameters", {})
    if not isinstance(kind, str) or not kind or len(kind.encode("utf-8")) > 128:
        raise VerificationContractError("verification check kind must be bounded text")
    if not isinstance(expected, Mapping) or not isinstance(parameters, Mapping):
        raise VerificationContractError(
            "verification check expected values and parameters must be objects"
        )
    return _MeasurementRequest(
        check_id,
        kind,
        dict(expected),
        dict(parameters),
    )


def _check_descriptor(
    raw_checks: object,
    check_id: str,
) -> Mapping[str, Any] | None:
    if isinstance(raw_checks, Mapping):
        value = raw_checks.get(check_id)
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise VerificationContractError("verification check descriptor must be an object")
        return value
    if isinstance(raw_checks, Sequence) and not isinstance(raw_checks, (str, bytes)):
        match: Mapping[str, Any] | None = None
        for value in raw_checks:
            if not isinstance(value, Mapping):
                raise VerificationContractError("verification check descriptors must be objects")
            value_id = value.get("check_id", value.get("id"))
            if value_id == check_id:
                if match is not None:
                    raise VerificationContractError(
                        "verification check descriptors contain duplicate IDs"
                    )
                match = value
        return match
    raise VerificationContractError("verification_checks must be an object or array")


def _feature_document(build_plan: Mapping[str, Any]) -> dict[str, Any]:
    if "features" in build_plan:
        return dict(build_plan)
    if "feature_nodes" in build_plan:
        document = dict(build_plan)
        document["features"] = document.pop("feature_nodes")
        return document
    if "nodes" in build_plan:
        try:
            plan = BuildPlan.model_validate(build_plan)
        except Exception as exc:
            raise VerificationContractError(
                "verification model contains an invalid BuildPlan"
            ) from exc
        executable_ids = set(plan.executable_node_ids)
        kernel_kinds = set(FEATURE_TOOL_NUMBERS)
        supported = {
            *kernel_kinds,
            *(f"solid.{kind}" for kind in kernel_kinds),
            *CONTRACT_III_TOOL_IDS,
        }
        candidates = [
            node for node in plan.nodes if node.id in executable_ids and not node.suppressed
        ]
        unsupported = [node for node in candidates if node.kind not in supported]
        if unsupported:
            raise VerificationContractError(
                "verification BuildPlan contains executable unsupported feature nodes"
            )
        executable = [node for node in candidates if node.kind in supported]
        included_ids = {node.id for node in executable}
        return {
            "document_id": plan.id,
            "schema_version": 1,
            "features": [
                {
                    **_kernel_feature(node),
                    "dependencies": [
                        dependency for dependency in node.dependencies if dependency in included_ids
                    ],
                }
                for node in executable
            ],
        }
    return dict(build_plan)


def _kernel_feature(node: Any) -> dict[str, Any]:
    feature = node.model_dump(mode="json")
    if node.kind in CONTRACT_III_TOOL_IDS:
        if feature.get("body_id") is None:
            feature.pop("body_id", None)
        feature.pop("sketch_id", None)
    return feature


def _unimplemented(message: str) -> dict[str, str]:
    encoded = " ".join(message.split()).encode("utf-8")[:480]
    return {
        "implementation_status": "unimplemented",
        "message": encoded.decode("utf-8", errors="ignore"),
    }


def _feature_kind(value: Mapping[str, Any]) -> str:
    raw = str(value.get("kind", value.get("tool_id", ""))).casefold()
    return raw.removeprefix("solid.").removeprefix("cad.")


def _feature_nodes(execution: FeatureExecutionResult) -> tuple[Mapping[str, Any], ...]:
    values = execution.canonical_ir.get("features")
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise _MeasurementUnavailable("executed feature plan has no feature array")
    if any(not isinstance(item, Mapping) for item in values):
        raise _MeasurementUnavailable("executed feature plan contains invalid features")
    return tuple(values)  # type: ignore[return-value]


def _requested_feature_ids(request: _MeasurementRequest) -> tuple[str, ...]:
    plural_keys = ("node_ids", "feature_ids")
    singular_keys = ("node_id", "feature_id")
    present = tuple(key for key in (*plural_keys, *singular_keys) if key in request.parameters)
    if not present:
        return ()
    if len(present) != 1:
        raise VerificationContractError("measurement must use exactly one feature selector form")
    selector_key = present[0]
    raw: object = request.parameters[selector_key]
    if selector_key in singular_keys:
        if not isinstance(raw, str) or not raw:
            raise VerificationContractError("measurement feature selector is invalid")
        raw = [raw]
    elif not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or not raw:
        raise VerificationContractError("measurement feature selector array must be nonempty")
    result: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value or value in result:
            raise VerificationContractError("measurement feature_ids are invalid")
        result.append(value)
    return tuple(result)


def _validate_selected_shell_replay_work(
    execution: FeatureExecutionResult,
    selected_ids: Sequence[str],
) -> None:
    if len(selected_ids) > _MAX_SELECTED_SHELLS:
        raise _MeasurementUnavailable("selected-shell measurement exceeds the selected-body bound")
    order = tuple(
        str(item.get("feature_id"))
        for item in execution.feature_results
        if isinstance(item, Mapping)
        and item.get("status") == "success"
        and isinstance(item.get("feature_id"), str)
    )
    positions = {feature_id: index for index, feature_id in enumerate(order)}
    if any(feature_id not in positions for feature_id in selected_ids):
        raise _MeasurementUnavailable("selected shell was not executed")
    prefix_feature_work = sum(positions[feature_id] + 1 for feature_id in selected_ids)
    if prefix_feature_work > _MAX_SELECTED_SHELL_PREFIX_FEATURE_WORK:
        raise _MeasurementUnavailable(
            "selected-shell measurement exceeds the prefix replay work bound"
        )
    if len(_successful_named_body_ids(execution)) > _MAX_SELECTED_SHELL_TERMINAL_BODIES:
        raise _MeasurementUnavailable(
            "selected-shell measurement exceeds the terminal-body binding bound"
        )


def _matching_nodes(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
    *kinds: str,
) -> tuple[Mapping[str, Any], ...]:
    requested = set(_requested_feature_ids(request))
    result = tuple(
        node
        for node in _feature_nodes(execution)
        if _feature_kind(node) in kinds and (not requested or node.get("id") in requested)
    )
    if requested and {str(node.get("id")) for node in result} != requested:
        raise _MeasurementUnavailable("requested measurement features were not executed")
    return result


def _solid_values(execution: FeatureExecutionResult) -> tuple[Any, ...]:
    selections = select_solid_set(execution.shape)
    if not selections:
        raise _MeasurementUnavailable("executed feature plan contains no measurable solids")
    return tuple(item.solid for item in selections)


def _finite_number(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _MeasurementUnavailable(f"{label} is not numeric")
    result = float(value)
    if not math.isfinite(result):
        raise _MeasurementUnavailable(f"{label} is not finite")
    return result


def _point(value: object, *, label: str) -> tuple[float, float, float]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) not in {2, 3}
    ):
        raise _MeasurementUnavailable(f"{label} is not a 2D or 3D point")
    result = tuple(
        _finite_number(item, label=f"{label}[{index}]") for index, item in enumerate(value)
    )
    return (result[0], result[1], result[2] if len(result) == 3 else 0.0)


def _unit_vector(value: object, *, label: str) -> tuple[float, float, float]:
    vector = _point(value, label=label)
    magnitude = math.sqrt(sum(item * item for item in vector))
    if magnitude <= 1.0e-12:
        raise _MeasurementUnavailable(f"{label} is zero length")
    return tuple(item / magnitude for item in vector)


def _distance(first: Sequence[float], second: Sequence[float]) -> float:
    measured = advanced_031_measure("distance", tuple(first), tuple(second))
    return _finite_number(measured.value, label="measured distance")


def _hole_nominals(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> tuple[dict[str, Any], ...]:
    result: list[dict[str, Any]] = []
    for node in _matching_nodes(execution, request, "hole"):
        parameters = node.get("parameters")
        if not isinstance(parameters, Mapping):
            continue
        raw_centers = parameters.get(
            "centers_mm",
            parameters.get("centers", parameters.get("points")),
        )
        if raw_centers is None:
            center = parameters.get("center_mm", parameters.get("center"))
            raw_centers = [center] if center is not None else []
        if not isinstance(raw_centers, Sequence) or isinstance(raw_centers, (str, bytes)):
            continue
        diameter = parameters.get("diameter_mm", parameters.get("diameter"))
        axis = _unit_vector(
            parameters.get("axis", parameters.get("direction", (0.0, 0.0, -1.0))),
            label=f"hole {node.get('id')} axis",
        )
        for index, center in enumerate(raw_centers):
            result.append(
                {
                    "center_mm": _point(
                        center,
                        label=f"hole {node.get('id')} center {index}",
                    ),
                    "diameter_mm": _finite_number(
                        diameter,
                        label=f"hole {node.get('id')} diameter",
                    ),
                    "axis": axis,
                    "feature_id": str(node.get("id")),
                }
            )
    return tuple(result)


def _measured_holes(execution: FeatureExecutionResult) -> tuple[Mapping[str, Any], ...]:
    holes = tuple(hole for solid in _solid_values(execution) for hole in measure_hole_sizes(solid))
    if not holes:
        raise _MeasurementUnavailable("executed topology contains no complete-profile holes")
    return holes


def _match_nominal_holes(
    holes: Sequence[Mapping[str, Any]],
    nominals: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    if len(holes) < len(nominals):
        raise _MeasurementUnavailable("requested hole features outnumber the measured topology")
    available = list(holes)
    matched: list[Mapping[str, Any]] = []
    for nominal in nominals:
        if not available:
            raise _MeasurementUnavailable("requested hole features outnumber the measured topology")
        scored = [(_hole_match_errors(hole, nominal), hole) for hole in available]
        errors, selected = min(scored, key=lambda item: item[0])
        radial_error, axial_error, diameter_error, axis_error = errors
        if (
            radial_error > _TOPOLOGY_MATCH_TOLERANCE_MM
            or axial_error > _TOPOLOGY_MATCH_TOLERANCE_MM
            or diameter_error > _TOPOLOGY_MATCH_TOLERANCE_MM
            or axis_error > 1.0e-7
        ):
            raise _MeasurementUnavailable(
                "requested hole feature was not found in the measured topology"
            )
        matched.append(selected)
        available.remove(selected)
    return tuple(matched)


def _hole_match_errors(
    hole: Mapping[str, Any],
    nominal: Mapping[str, Any],
) -> tuple[float, float, float, float]:
    measured_center = _point(hole["center_mm"], label="hole center")
    measured_axis = _unit_vector(hole["axis"], label="hole axis")
    nominal_center = _point(nominal["center_mm"], label="nominal hole center")
    nominal_axis = _unit_vector(nominal["axis"], label="nominal hole axis")
    length = _finite_number(
        hole.get("length_mm", hole.get("depth_mm")),
        label="hole axial length",
    )
    if length <= 0.0:
        raise _MeasurementUnavailable("measured hole has no positive axial length")
    delta = tuple(nominal_center[index] - measured_center[index] for index in range(3))
    axial_offset = sum(delta[index] * measured_axis[index] for index in range(3))
    radial = tuple(delta[index] - axial_offset * measured_axis[index] for index in range(3))
    return (
        math.sqrt(sum(value * value for value in radial)),
        max(0.0, abs(axial_offset) - length / 2.0),
        abs(
            _finite_number(hole["diameter_mm"], label="hole diameter")
            - _finite_number(nominal["diameter_mm"], label="nominal hole diameter")
        ),
        1.0 - abs(sum(measured_axis[index] * nominal_axis[index] for index in range(3))),
    )


def _selected_holes(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> tuple[Mapping[str, Any], ...]:
    nominals = _hole_nominals(execution, request)
    if _requested_feature_ids(request) and not nominals:
        raise _MeasurementUnavailable("selected measurement features are not cylindrical holes")
    measured = _measured_holes(execution)
    return _match_nominal_holes(measured, nominals) if nominals else measured


def _measure_hole_spacing(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    selected = _selected_holes(execution, request)
    pairs = list(itertools.combinations(selected, 2))
    if not pairs:
        raise _MeasurementUnavailable("hole spacing requires two measured holes")
    spacing_mode = request.parameters.get("spacing_mode", "minimum_pairwise")
    if spacing_mode == "minimum_pairwise":
        pair = min(
            pairs,
            key=lambda items: _distance(items[0]["center_mm"], items[1]["center_mm"]),
        )
    elif spacing_mode == "maximum_pairwise":
        pair = max(
            pairs,
            key=lambda items: _distance(items[0]["center_mm"], items[1]["center_mm"]),
        )
    else:
        raise _MeasurementUnavailable("hole spacing mode is unsupported")
    centers = [list(_point(item["center_mm"], label="measured hole center")) for item in pair]
    diameters = [
        _finite_number(item["diameter_mm"], label="measured hole diameter") for item in selected
    ]
    if max(diameters) - min(diameters) > _TOPOLOGY_MATCH_TOLERANCE_MM:
        raise _MeasurementUnavailable("selected holes do not share one measured diameter")
    return _Measurement(
        actual={
            "diameter_mm": sum(diameters) / len(diameters),
            "spacing_mm": _distance(centers[0], centers[1]),
            "centers_mm": centers,
            "count": len(selected),
            "hole_count": len(selected),
            "diameters_mm": diameters,
        },
        method="cadquery_brep_measurement",
    )


def _measure_hole_diameter(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    selected = _selected_holes(execution, request)
    diameters = [
        _finite_number(item["diameter_mm"], label="measured hole diameter") for item in selected
    ]
    if max(diameters) - min(diameters) > _TOPOLOGY_MATCH_TOLERANCE_MM:
        raise _MeasurementUnavailable("selected hole features do not share one measured diameter")
    centers = [list(_point(item["center_mm"], label="measured hole center")) for item in selected]
    return _Measurement(
        actual={
            "diameter_mm": sum(diameters) / len(diameters),
            "diameters_mm": diameters,
            "count": len(selected),
            "hole_count": len(selected),
            "centers_mm": centers,
            **({"center_mm": centers[0]} if len(centers) == 1 else {}),
        },
        method="cadquery_brep_measurement",
    )


def _measure_radial_impeller(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    if execution.shape is None:
        raise _MeasurementUnavailable("radial impeller measurement has no imported solid")
    return _Measurement(
        actual=_radial_impeller_observation(
            execution.shape,
            cancel_probe=None,
            deadline=None,
        ),
        method="opencascade_radial_impeller_axial_composition_metrology",
    )


def _measure_open_top_enclosure(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    if execution.shape is None:
        raise _MeasurementUnavailable("open-top enclosure measurement has no imported solid")
    return _Measurement(
        actual=_open_top_enclosure_observation(execution.shape),
        method="opencascade_enclosure_wall_opening_and_blind_pilot_metrology",
    )


def _measure_orthogonal_bracket(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    if execution.shape is None:
        raise _MeasurementUnavailable("orthogonal bracket measurement has no imported solid")
    return _Measurement(
        actual=_orthogonal_bracket_observation(execution.shape),
        method="opencascade_orthogonal_plate_and_plane_scoped_hole_metrology",
    )


def _measure_stepped_profile(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    if execution.shape is None:
        raise _MeasurementUnavailable("stepped profile measurement has no imported solid")
    return _Measurement(
        actual=_stepped_profile_observation(execution.shape),
        method="opencascade_axial_stepped_profile_metrology",
    )


def _measure_hole_pattern(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    if execution.shape is None:
        raise _MeasurementUnavailable("hole pattern measurement has no imported solid")
    return _Measurement(
        actual=_hole_pattern_observation(execution.shape),
        method="opencascade_hole_pattern_metrology",
    )


def _cylindrical_faces(execution: FeatureExecutionResult) -> tuple[dict[str, Any], ...]:
    from OCP.TopAbs import TopAbs_REVERSED

    result: list[dict[str, Any]] = []
    for solid in _solid_values(execution):
        faces = solid.Faces()
        if not isinstance(faces, list) or len(faces) > MAX_FACE_COUNT:
            raise _MeasurementUnavailable("executed solid exceeds the face bound")
        for face in faces:
            if face.geomType() != "CYLINDER":
                continue
            try:
                cylinder = face._geomAdaptor().Cylinder()
                axis = cylinder.Axis()
                origin = axis.Location()
                direction = axis.Direction()
                axis_vector = (
                    float(direction.X()),
                    float(direction.Y()),
                    float(direction.Z()),
                )
                surface_center = face.Center()
                offset = sum(
                    (float(getattr(surface_center, name)) - float(getattr(origin, method)()))
                    * axis_vector[index]
                    for index, (name, method) in enumerate((("x", "X"), ("y", "Y"), ("z", "Z")))
                )
                center = [
                    float(getattr(origin, method)()) + offset * axis_vector[index]
                    for index, method in enumerate(("X", "Y", "Z"))
                ]
                vertices = face.Vertices()
                if not isinstance(vertices, list) or not vertices:
                    raise _MeasurementUnavailable(
                        "OpenCascade cylinder has no bounded axial interval"
                    )
                projections = [
                    sum(
                        (float(getattr(vertex.Center(), name)) - float(getattr(origin, method)()))
                        * axis_vector[index]
                        for index, (name, method) in enumerate((("x", "X"), ("y", "Y"), ("z", "Z")))
                    )
                    for vertex in vertices
                ]
                length = max(projections) - min(projections)
                if length <= 0.0:
                    raise _MeasurementUnavailable(
                        "OpenCascade cylinder has no positive axial length"
                    )
                result.append(
                    {
                        "center_mm": center,
                        "diameter_mm": float(cylinder.Radius()) * 2.0,
                        "axis": axis_vector,
                        "length_mm": length,
                        "is_internal": face.wrapped.Orientation() == TopAbs_REVERSED,
                    }
                )
            except Exception as exc:
                raise _MeasurementUnavailable(
                    "OpenCascade could not inspect a cylindrical face"
                ) from exc
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in result:
        key = (
            *(round(value, 7) for value in item["center_mm"]),
            *(round(value, 7) for value in item["axis"]),
            round(item["diameter_mm"], 7),
            round(item["length_mm"], 7),
            item["is_internal"],
        )
        unique.setdefault(key, item)
    return tuple(unique.values())


def _boss_nominals(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> tuple[dict[str, Any], ...]:
    result: list[dict[str, Any]] = []
    for node in _matching_nodes(execution, request, "boss"):
        parameters = node.get("parameters")
        if not isinstance(parameters, Mapping):
            continue
        result.append(
            {
                "base_center_mm": _point(
                    parameters.get("center_mm"),
                    label=f"boss {node.get('id')} center",
                ),
                "diameter_mm": _finite_number(
                    parameters.get("outer_diameter_mm"),
                    label=f"boss {node.get('id')} diameter",
                ),
                "height_mm": _finite_number(
                    parameters.get("height_mm"),
                    label=f"boss {node.get('id')} height",
                ),
            }
        )
    for item in result:
        base = item["base_center_mm"]
        item["center_mm"] = (
            base[0],
            base[1],
            base[2] + item["height_mm"] / 2.0,
        )
        item["axis"] = (0.0, 0.0, 1.0)
    return tuple(result)


def _measure_boss_spacing(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    nominals = _boss_nominals(execution, request)
    available = [item for item in _cylindrical_faces(execution) if not item["is_internal"]]
    if len(nominals) < 2 or len(available) < len(nominals):
        raise _MeasurementUnavailable("boss spacing requires measured external cylinders")
    centers: list[tuple[float, float, float]] = []
    for nominal in nominals:
        selected = min(
            available,
            key=lambda item: (
                sum(
                    (item["center_mm"][index] - nominal["center_mm"][index]) ** 2
                    for index in range(3)
                )
                + (item["diameter_mm"] - nominal["diameter_mm"]) ** 2
                + (item["length_mm"] - nominal["height_mm"]) ** 2
            ),
        )
        center_error = math.dist(
            selected["center_mm"],
            nominal["center_mm"],
        )
        diameter_error = abs(selected["diameter_mm"] - nominal["diameter_mm"])
        height_error = abs(selected["length_mm"] - nominal["height_mm"])
        axis_alignment = abs(
            sum(selected["axis"][index] * nominal["axis"][index] for index in range(3))
        )
        if (
            center_error > _TOPOLOGY_MATCH_TOLERANCE_MM
            or diameter_error > _TOPOLOGY_MATCH_TOLERANCE_MM
            or height_error > _TOPOLOGY_MATCH_TOLERANCE_MM
            or 1.0 - axis_alignment > 1.0e-7
        ):
            raise _MeasurementUnavailable(
                "requested boss feature was not found in the measured topology"
            )
        centers.append(_point(selected["center_mm"], label="measured boss center"))
        available.remove(selected)
    return _Measurement(
        actual={
            "x_mm": max(item[0] for item in centers) - min(item[0] for item in centers),
            "y_mm": max(item[1] for item in centers) - min(item[1] for item in centers),
            "centers_mm": [list(item) for item in centers],
        },
        method="cadquery_brep_measurement",
    )


def _measure_cutout_size(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    import cadquery as cq

    nodes = _matching_nodes(execution, request, "port_cutout")
    if len(nodes) != 1:
        raise _MeasurementUnavailable(
            "cutout-size measurement requires one selected port-cutout feature"
        )
    try:
        node = validate_contract_iii_node(
            nodes[0],
            path=f"features[{nodes[0].get('id')}]",
        )
        parameters = node.parameters
        axis = parameters.axis
        plane, width_axis, height_axis, axial_index = {
            "+x": ("YZ", 1, 2, 0),
            "-x": ("YZ", 1, 2, 0),
            "+y": ("XZ", 0, 2, 1),
            "-y": ("XZ", 0, 2, 1),
            "+z": ("XY", 0, 1, 2),
            "-z": ("XY", 0, 1, 2),
        }[axis]
        margin = max(1.0, 0.1 * max(parameters.width_mm, parameters.height_mm))
        slice_depth = max(1.0e-3, min(0.05, parameters.depth_mm / 10.0))
        probe = (
            cq.Workplane(plane, origin=parameters.center_mm)
            .rect(
                parameters.width_mm + 2.0 * margin,
                parameters.height_mm + 2.0 * margin,
            )
            .extrude(slice_depth / 2.0, both=True, combine=False)
        )
        nominal_cutter, _evidence = build_helper_geometry(cq, node)
        nominal_slice = probe.intersect(nominal_cutter)
        void = probe
        final_solids = _solid_values(execution)
        for solid in final_solids:
            void = void.cut(cq.Workplane(plane).newObject([solid]))
        candidates = void.solids().vals()
        containing = [
            solid
            for solid in candidates
            if solid.isInside(
                cq.Vector(*parameters.center_mm),
                tolerance=1.0e-7,
            )
        ]
        if len(containing) != 1:
            raise _MeasurementUnavailable("selected cutout has no unique local void cross-section")
        cutout = containing[0]
        bounds = cutout.BoundingBox()
        minimum = [float(bounds.xmin), float(bounds.ymin), float(bounds.zmin)]
        maximum = [float(bounds.xmax), float(bounds.ymax), float(bounds.zmax)]
        width = maximum[width_axis] - minimum[width_axis]
        height = maximum[height_axis] - minimum[height_axis]
        axial_depth = maximum[axial_index] - minimum[axial_index]
        if (
            width >= parameters.width_mm + margin
            or height >= parameters.height_mm + margin
            or not math.isclose(
                axial_depth,
                slice_depth,
                rel_tol=0.0,
                abs_tol=1.0e-6,
            )
        ):
            raise _MeasurementUnavailable("selected cutout is not bounded by surrounding material")
        center = [(minimum[index] + maximum[index]) / 2.0 for index in range(3)]
        actual_volume = float(cutout.Volume())
        nominal_value = nominal_slice.val()
        if nominal_value is None:
            raise _MeasurementUnavailable("selected cutout has no nominal kernel cross-section")
        nominal_volume = float(nominal_value.Volume())
        common_value = cq.Workplane(plane).newObject([cutout]).intersect(nominal_slice).val()
        common_volume = float(common_value.Volume()) if common_value is not None else 0.0
        profile_tolerance = max(1.0e-7, nominal_volume * 1.0e-7)
        if (
            nominal_volume <= 0.0
            or abs(actual_volume - nominal_volume) > profile_tolerance
            or nominal_volume - common_volume > profile_tolerance
            or actual_volume - common_volume > profile_tolerance
        ):
            raise _MeasurementUnavailable(
                "selected cutout does not preserve its claimed clear profile"
            )

        # Extend the exact claimed profile just past both authored cutter ends.
        # Any remaining membrane or buried cavity then has positive common volume,
        # while a true wall opening remains clear on its interior and exterior sides.
        axial_clearance = max(
            0.05,
            min(parameters.width_mm, parameters.height_mm, parameters.depth_mm) * 1.0e-3,
        )
        through_mapping = deepcopy(dict(nodes[0]))
        through_parameters = through_mapping.get("parameters")
        if not isinstance(through_parameters, dict):
            raise _MeasurementUnavailable("selected cutout parameters are invalid")
        through_parameters["depth_mm"] = parameters.depth_mm + 2.0 * axial_clearance
        through_node = validate_contract_iii_node(
            through_mapping,
            path=f"features[{nodes[0].get('id')}].through_clearance",
        )
        through_cutter, _through_evidence = build_helper_geometry(cq, through_node)
        clearance_report = check_forbidden_zone_clashes(
            execution.shape,
            {"selected-cutout-through-profile": through_cutter},
            volume_tolerance_mm3=0.0,
        )
        if clearance_report.get("ok") is not True:
            raise _MeasurementUnavailable("selected cutout is not open through the final solid")
        area = actual_volume / slice_depth
    except _MeasurementUnavailable:
        raise
    except Exception as exc:
        raise _MeasurementUnavailable("OpenCascade could not measure the selected cutout") from exc
    return _Measurement(
        actual={
            "width_mm": width,
            "height_mm": height,
            "area_mm2": area,
            "center_mm": center,
            "shape": "rounded_rectangle" if parameters.corner_radius_mm else "rectangle",
            "through_clearance": True,
        },
        method="opencascade_through_profile_clearance",
    )


def _measure_open_area(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    import cadquery as cq

    nodes = _matching_nodes(execution, request, "hex_panel")
    if not nodes:
        raise _MeasurementUnavailable("executed plan has no selected hex panel")
    final_solids = _solid_values(execution)
    try:
        thicknesses: list[float] = []
        panel_union: Any | None = None
        aperture_union: Any | None = None
        for node in nodes:
            validated = validate_contract_iii_node(
                node,
                path=f"features[{node.get('id')}]",
            )
            perforated, _evidence = build_helper_geometry(cq, validated)
            parameters = validated.parameters
            full_panel = (
                cq.Workplane("XY", origin=parameters.center_mm)
                .rect(parameters.width_mm, parameters.height_mm)
                .extrude(parameters.thickness_mm, combine=False)
            )
            apertures = full_panel.cut(perforated)
            panel_union = full_panel if panel_union is None else panel_union.union(full_panel)
            aperture_union = (
                apertures if aperture_union is None else aperture_union.union(apertures)
            )
            thicknesses.append(float(parameters.thickness_mm))
        if (
            panel_union is None
            or aperture_union is None
            or any(
                not math.isclose(value, thicknesses[0], rel_tol=0.0, abs_tol=1.0e-9)
                for value in thicknesses[1:]
            )
        ):
            raise _MeasurementUnavailable(
                "selected hex panels do not share one measurable thickness"
            )
        surviving_void = aperture_union
        for solid in final_solids:
            surviving_void = surviving_void.cut(cq.Workplane("XY").newObject([solid]))
        panel_value = panel_union.val()
        void_value = surviving_void.val()
        if panel_value is None:
            raise _MeasurementUnavailable("selected hex panels have no physical area")
        panel_area = max(0.0, float(panel_value.Volume())) / thicknesses[0]
        open_area = (
            max(0.0, float(void_value.Volume())) / thicknesses[0] if void_value is not None else 0.0
        )
    except _MeasurementUnavailable:
        raise
    except Exception as exc:
        raise _MeasurementUnavailable(
            "OpenCascade could not prove surviving hex-panel apertures"
        ) from exc
    if panel_area <= 0.0 or open_area < 0.0 or open_area > panel_area + 1.0e-6:
        raise _MeasurementUnavailable("hex-panel open area is invalid")
    return _Measurement(
        actual={
            "ratio": open_area / panel_area,
            "open_area_mm2": open_area,
            "panel_area_mm2": panel_area,
        },
        method="opencascade_surviving_aperture_common_volume",
    )


def _measure_wall_thickness(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    raw_probes = request.parameters.get(
        "wall_probes",
        request.parameters.get("probes", ()),
    )
    if (
        not isinstance(raw_probes, Sequence)
        or isinstance(raw_probes, (str, bytes))
        or any(not isinstance(item, Mapping) for item in raw_probes)
    ):
        raise VerificationContractError("wall-thickness probes must be an array of objects")
    if _requested_feature_ids(request):
        if raw_probes:
            raise _MeasurementUnavailable(
                "selected-shell wall measurement does not accept whole-solid probes"
            )
        return _measure_selected_shell_wall_thickness(execution, request)
    measured = measure_loaded_shape(
        execution.shape,
        wall_probes=raw_probes,  # type: ignore[arg-type]
    )
    facts = measured.get("facts")
    if measured.get("status") != "ok" or not isinstance(facts, Mapping):
        raise _MeasurementUnavailable("wall-thickness kernel measurement failed")
    if (
        facts.get("wall_thickness_evidence_complete") is not True
        or facts.get("minimum_wall_thickness_mm") is None
    ):
        raise _MeasurementUnavailable("automatic wall-thickness coverage is incomplete")
    minimum = _finite_number(
        facts["minimum_wall_thickness_mm"],
        label="wall thickness",
    )
    location = facts.get("minimum_wall_thickness_coordinate_mm")
    return _Measurement(
        actual={
            "minimum_mm": minimum,
            "location_mm": (
                list(_point(location, label="wall-thickness location"))
                if location is not None
                else None
            ),
            "scope": facts.get("wall_thickness_scope"),
        },
        method="opencascade_wall_thickness_probes",
    )


def _complete_wall_facts(shape: Any, *, label: str) -> Mapping[str, Any]:
    measured = measure_loaded_shape(shape)
    facts = measured.get("facts")
    if measured.get("status") != "ok" or not isinstance(facts, Mapping):
        raise _MeasurementUnavailable(f"{label} wall-thickness kernel measurement failed")
    if (
        facts.get("wall_thickness_evidence_complete") is not True
        or facts.get("minimum_wall_thickness_mm") is None
    ):
        raise _MeasurementUnavailable(f"{label} wall-thickness coverage is incomplete")
    return facts


def _successful_named_body_ids(execution: FeatureExecutionResult) -> tuple[str, ...]:
    by_id = {str(node.get("id")): node for node in _feature_nodes(execution)}
    body_ids: set[str] = set()
    for result in execution.feature_results:
        if (
            not isinstance(result, Mapping)
            or result.get("status") != "success"
            or not isinstance(result.get("feature_id"), str)
        ):
            continue
        feature_id = str(result["feature_id"])
        node = by_id.get(feature_id)
        if node is None:
            raise _MeasurementUnavailable("named-body replay contains an unknown feature")
        if _feature_kind(node) == "interference_check":
            continue
        mode = execution.feature_modes.get(feature_id)
        body_id = mode.get("body_id") if isinstance(mode, Mapping) else None
        if not isinstance(body_id, str) or not body_id:
            raise _MeasurementUnavailable(
                "wall-thickness feature lacks terminal named-body provenance"
            )
        body_ids.add(body_id)
    if not body_ids or len(body_ids) > _MAX_REPLAY_FEATURES:
        raise _MeasurementUnavailable("wall-thickness named-body coverage is invalid")
    return tuple(sorted(body_ids))


def _kernel_named_body_solids(
    execution: FeatureExecutionResult,
) -> Mapping[str, Any]:
    body_ids = _successful_named_body_ids(execution)
    solids = _solid_values(execution)
    if len(solids) != len(body_ids):
        raise _MeasurementUnavailable(
            "wall-thickness named bodies do not map one-to-one to terminal solids"
        )
    # The body-keyed kernel publishes its non-fusing compound in sorted body-ID
    # order.  This map is used only for in-memory replays; independently loaded
    # STEP solids are rebound below by exact B-rep equality instead of order.
    return dict(zip(body_ids, solids, strict=True))


def _terminal_named_body_solids(
    execution: FeatureExecutionResult,
) -> tuple[FeatureExecutionResult, Mapping[str, Any]]:
    replay = execute_feature_plan(
        deepcopy(dict(execution.canonical_ir)),
        export_artifacts=False,
    )
    if replay.status != "success" or replay.shape is None:
        raise _MeasurementUnavailable("terminal named-body replay failed")
    replay_bodies = _kernel_named_body_solids(replay)
    imported_solids = _solid_values(execution)
    if len(imported_solids) != len(replay_bodies):
        raise _MeasurementUnavailable(
            "terminal named bodies do not cover the imported final solid set"
        )

    import cadquery as cq

    matched_indexes: set[int] = set()
    imported_by_body: dict[str, Any] = {}
    for body_id, replay_solid in replay_bodies.items():
        matches = [
            index
            for index, imported_solid in enumerate(imported_solids)
            if _same_solid(cq, replay_solid, imported_solid)
        ]
        if len(matches) != 1 or matches[0] in matched_indexes:
            raise _MeasurementUnavailable(
                "terminal named body could not be bound uniquely to imported geometry"
            )
        matched_indexes.add(matches[0])
        imported_by_body[body_id] = imported_solids[matches[0]]
    if matched_indexes != set(range(len(imported_solids))):
        raise _MeasurementUnavailable(
            "terminal named bodies do not cover every imported final solid"
        )
    return replay, imported_by_body


def _shell_reference_solid(
    execution: FeatureExecutionResult,
    *,
    feature_id: str,
    body_id: str,
) -> Any:
    features = _feature_nodes(execution)
    by_id = {str(node.get("id")): node for node in features}
    order = _execution_order(execution)
    try:
        shell_index = order.index(feature_id)
    except ValueError as exc:
        raise _MeasurementUnavailable("selected shell was not executed") from exc
    if any(item not in by_id for item in order[: shell_index + 1]):
        raise _MeasurementUnavailable("selected-shell prefix has invalid execution order")
    prefix = deepcopy(dict(execution.canonical_ir))
    prefix["features"] = [deepcopy(dict(by_id[item])) for item in order[: shell_index + 1]]
    replay = execute_feature_plan(prefix, export_artifacts=False)
    if replay.status != "success" or replay.shape is None:
        raise _MeasurementUnavailable("selected-shell prefix replay failed")
    mode = replay.feature_modes.get(feature_id)
    if not isinstance(mode, Mapping) or mode.get("body_id") != body_id:
        raise _MeasurementUnavailable(
            "selected-shell named-body binding changed during prefix replay"
        )
    bodies = _kernel_named_body_solids(replay)
    reference = bodies.get(body_id)
    if reference is None:
        raise _MeasurementUnavailable("selected-shell prefix has no named-body solid")
    return reference


def _require_uninterrupted_shell_body_lineage(
    execution: FeatureExecutionResult,
    *,
    feature_id: str,
    body_id: str,
) -> None:
    order = _execution_order(execution)
    try:
        shell_index = order.index(feature_id)
    except ValueError as exc:
        raise _MeasurementUnavailable("selected shell was not executed") from exc
    for later_id in order[shell_index + 1 :]:
        mode = execution.feature_modes.get(later_id)
        if not isinstance(mode, Mapping) or mode.get("body_id") != body_id:
            continue
        effective = mode.get("effective")
        if not isinstance(effective, str) or not effective:
            raise _MeasurementUnavailable(
                "selected-shell terminal body lineage has an unknown operation"
            )
        operation = effective.split(":", 1)[0].casefold()
        if operation == "new":
            raise _MeasurementUnavailable(
                "selected-shell terminal body lineage was reset by operation='new'"
            )
        if operation not in {"add", "subtract", "intersect", "replace"}:
            raise _MeasurementUnavailable(
                "selected-shell terminal body lineage has an unsupported operation"
            )


def _measure_selected_shell_wall_thickness(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    import cadquery as cq

    selected_ids = _requested_feature_ids(request)
    nodes = _matching_nodes(execution, request, "shell")
    if len(nodes) != len(selected_ids):
        raise _MeasurementUnavailable(
            "wall-thickness scope must select only executed shell features"
        )
    _validate_selected_shell_replay_work(execution, selected_ids)
    replay, terminal_bodies = _terminal_named_body_solids(execution)
    node_by_id = {str(node.get("id")): node for node in nodes}
    selected_body_ids: set[str] = set()
    body_records: list[dict[str, Any]] = []
    minimum_record: dict[str, Any] | None = None

    for feature_id in selected_ids:
        node = node_by_id[feature_id]
        mode = replay.feature_modes.get(feature_id)
        body_id = mode.get("body_id") if isinstance(mode, Mapping) else None
        if not isinstance(body_id, str) or not body_id:
            raise _MeasurementUnavailable("selected shell lacks terminal named-body provenance")
        original_mode = execution.feature_modes.get(feature_id)
        if not isinstance(original_mode, Mapping) or original_mode.get("body_id") != body_id:
            raise _MeasurementUnavailable(
                "selected-shell named-body binding changed during terminal replay"
            )
        if body_id in selected_body_ids:
            raise _MeasurementUnavailable(
                "selected shell features do not resolve to distinct terminal bodies"
            )
        selected_body_ids.add(body_id)
        _require_uninterrupted_shell_body_lineage(
            replay,
            feature_id=feature_id,
            body_id=body_id,
        )
        terminal = terminal_bodies.get(body_id)
        if terminal is None:
            raise _MeasurementUnavailable(
                "selected shell does not resolve to an imported terminal body"
            )

        reference = _shell_reference_solid(
            replay,
            feature_id=feature_id,
            body_id=body_id,
        )
        reference_facts = _complete_wall_facts(
            reference,
            label=f"selected shell {feature_id!r} prefix",
        )
        parameters = node.get("parameters")
        if not isinstance(parameters, Mapping):
            raise _MeasurementUnavailable("selected shell has no parameters")
        nominal = _finite_number(
            parameters.get("thickness_mm", parameters.get("thickness")),
            label="selected shell nominal thickness",
        )
        reference_minimum = _finite_number(
            reference_facts["minimum_wall_thickness_mm"],
            label="selected shell reference thickness",
        )
        nominal_tolerance = max(1.0e-7, nominal * 1.0e-9)
        if nominal <= 0.0 or not math.isclose(
            reference_minimum,
            nominal,
            rel_tol=0.0,
            abs_tol=nominal_tolerance,
        ):
            raise _MeasurementUnavailable(
                "selected shell prefix does not prove its authored wall thickness"
            )

        scoped_shape, common_volume = _common_shape(cq, reference, terminal)
        if scoped_shape is None or common_volume <= 1.0e-7:
            raise _MeasurementUnavailable(
                "selected shell has no surviving material on its terminal body"
            )
        terminal_facts = _complete_wall_facts(
            scoped_shape,
            label=f"selected shell {feature_id!r} terminal material",
        )
        minimum = _finite_number(
            terminal_facts["minimum_wall_thickness_mm"],
            label="selected terminal shell thickness",
        )
        location = terminal_facts.get("minimum_wall_thickness_coordinate_mm")
        record = {
            "feature_id": feature_id,
            "body_id": body_id,
            "minimum_mm": minimum,
            "location_mm": (
                list(_point(location, label="selected terminal shell location"))
                if location is not None
                else None
            ),
            "reference_scope": reference_facts.get("wall_thickness_scope"),
            "terminal_scope": terminal_facts.get("wall_thickness_scope"),
        }
        body_records.append(record)
        if minimum_record is None or minimum < minimum_record["minimum_mm"]:
            minimum_record = record

    if minimum_record is None:
        raise _MeasurementUnavailable("wall-thickness scope selected no shell bodies")
    return _Measurement(
        actual={
            "minimum_mm": minimum_record["minimum_mm"],
            "location_mm": minimum_record["location_mm"],
            "scope": "selected_terminal_named_body_shell_material",
            "feature_ids": list(selected_ids),
            "body_ids": sorted(selected_body_ids),
            "body_measurements": body_records,
        },
        method="opencascade_terminal_named_body_shell_intersection",
    )


def _measure_surface_area(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    area = sum(
        _finite_number(solid.Area(), label="surface area") for solid in _solid_values(execution)
    )
    return _Measurement(
        actual={"area_mm2": area},
        method="opencascade_brep_surface_area",
    )


def _measure_bounding_box(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    boxes = [solid.BoundingBox() for solid in _solid_values(execution)]
    minimum = [
        min(_finite_number(getattr(box, name), label="bounding-box minimum") for box in boxes)
        for name in ("xmin", "ymin", "zmin")
    ]
    maximum = [
        max(_finite_number(getattr(box, name), label="bounding-box maximum") for box in boxes)
        for name in ("xmax", "ymax", "zmax")
    ]
    return _Measurement(
        actual={
            "x_mm": maximum[0] - minimum[0],
            "y_mm": maximum[1] - minimum[1],
            "z_mm": maximum[2] - minimum[2],
            "bounds_mm": {"min": minimum, "max": maximum},
        },
        method="opencascade_brep_bounding_box",
    )


def _measure_artifact_integrity(
    execution: FeatureExecutionResult,
    _request: _MeasurementRequest,
) -> _Measurement:
    solids = _solid_values(execution)
    volume = sum(_finite_number(solid.Volume(), label="solid volume") for solid in solids)
    is_valid = all(bool(solid.isValid()) for solid in solids)
    return _Measurement(
        actual={
            "is_valid": is_valid,
            "solid_count": len(solids),
            "volume_mm3": volume,
            # The kernel derives watertightness the same way elsewhere: a valid
            # BRep solid set is treated as closed.  This is deliberately not a
            # separate manifold/self-intersection proof.
            "watertight": bool(is_valid and len(solids) > 0),
        },
        method="opencascade_brep_solid_integrity",
    )


def _measure_spacing(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    mode = request.parameters.get(
        "spacing_mode",
        request.parameters.get("mode", "minimum_pairwise"),
    )
    if mode == "axis_extents":
        return _measure_boss_spacing(execution, request)
    if mode == "minimum_pairwise":
        return _measure_hole_spacing(execution, request)
    raise _MeasurementUnavailable("spacing mode is unsupported")


def _interference_node(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> Mapping[str, Any]:
    nodes = _matching_nodes(execution, request, "interference_check")
    if len(nodes) == 1:
        return nodes[0]
    matching_id = [node for node in nodes if node.get("id") == request.check_id]
    if len(matching_id) == 1:
        return matching_id[0]
    raise _MeasurementUnavailable("interference check does not select exactly one feature")


def _common_shape(cq: Any, first: Any, second: Any) -> tuple[Any | None, float]:
    common = (
        cq.Workplane("XY")
        .newObject([first])
        .intersect(cq.Workplane("XY").newObject([second]))
        .val()
    )
    return common, max(0.0, float(common.Volume())) if common is not None else 0.0


def _same_solid(cq: Any, first: Any, second: Any) -> bool:
    first_volume = max(0.0, float(first.Volume()))
    second_volume = max(0.0, float(second.Volume()))
    tolerance = max(1.0e-7, max(first_volume, second_volume) * 1.0e-9)
    if abs(first_volume - second_volume) > tolerance:
        return False
    _common, common_volume = _common_shape(cq, first, second)
    return first_volume - common_volume <= tolerance and second_volume - common_volume <= tolerance


def _execution_order(execution: FeatureExecutionResult) -> tuple[str, ...]:
    result = tuple(
        str(item.get("feature_id"))
        for item in execution.feature_results
        if isinstance(item, Mapping)
        and item.get("status") == "success"
        and isinstance(item.get("feature_id"), str)
    )
    if not result:
        raise _MeasurementUnavailable("interference replay has no execution order")
    return result


def _prefix_solids(
    document: Mapping[str, Any],
    ordered_features: Sequence[Mapping[str, Any]],
) -> tuple[Any, ...]:
    if not ordered_features:
        return ()
    prefix = deepcopy(dict(document))
    prefix["features"] = [deepcopy(dict(item)) for item in ordered_features]
    replay = execute_feature_plan(prefix, export_artifacts=False)
    if replay.status != "success" or replay.shape is None:
        raise _MeasurementUnavailable("interference component provenance could not be replayed")
    return _solid_values(replay)


def _component_final_solids(
    execution: FeatureExecutionResult,
    *,
    base_ids: Sequence[str],
    lid_ids: Sequence[str],
) -> Mapping[str, tuple[Any, ...]]:
    import cadquery as cq

    features = _feature_nodes(execution)
    by_id = {str(item.get("id")): item for item in features}
    order = _execution_order(execution)
    if len(order) != len(set(order)) or any(feature_id not in by_id for feature_id in order):
        raise _MeasurementUnavailable("interference execution order is invalid")
    requested = {"base": tuple(base_ids), "lid": tuple(lid_ids)}
    if set(requested["base"]) & set(requested["lid"]):
        raise _MeasurementUnavailable("interference base and lid feature selections overlap")
    if (
        sum(len(values) for values in requested.values()) > _MAX_INTERFERENCE_PROVENANCE_FEATURES
        or len(features) > _MAX_INTERFERENCE_PLAN_FEATURES
    ):
        raise _MeasurementUnavailable("interference component provenance exceeds its replay bound")
    if any(feature_id not in order for values in requested.values() for feature_id in values):
        raise _MeasurementUnavailable("interference component feature was not executed")
    ordered_nodes = [by_id[feature_id] for feature_id in order]
    final_solids = _solid_values(execution)
    assigned_indexes: dict[str, set[int]] = {component: set() for component in requested}
    prefix_cache: dict[int, tuple[Any, ...]] = {0: ()}

    def solids_at(length: int) -> tuple[Any, ...]:
        cached = prefix_cache.get(length)
        if cached is not None:
            return cached
        result = _prefix_solids(execution.canonical_ir, ordered_nodes[:length])
        prefix_cache[length] = result
        return result

    for component, feature_ids in requested.items():
        for feature_id in feature_ids:
            index = order.index(feature_id)
            before = solids_at(index)
            after = solids_at(index + 1)
            changed = [
                solid
                for solid in after
                if not any(_same_solid(cq, solid, prior) for prior in before)
            ]
            matched_for_feature: set[int] = set()
            for changed_solid in changed:
                changed_volume = max(0.0, float(changed_solid.Volume()))
                tolerance = max(1.0e-7, changed_volume * 1.0e-9)
                for final_index, final_solid in enumerate(final_solids):
                    _common, common_volume = _common_shape(
                        cq,
                        changed_solid,
                        final_solid,
                    )
                    if common_volume > tolerance:
                        matched_for_feature.add(final_index)
            # A feature that changes multiple final components is not an ownership
            # witness. Only an exact one-component influence can bind provenance.
            if len(matched_for_feature) == 1:
                assigned_indexes[component].update(matched_for_feature)

    if assigned_indexes["base"] & assigned_indexes["lid"]:
        raise _MeasurementUnavailable("interference component provenance overlaps final solids")
    covered = assigned_indexes["base"] | assigned_indexes["lid"]
    if covered != set(range(len(final_solids))):
        raise _MeasurementUnavailable(
            "interference component provenance does not cover every final solid"
        )
    if not assigned_indexes["base"] or not assigned_indexes["lid"]:
        raise _MeasurementUnavailable("interference components could not be bound to final solids")
    return {
        component: tuple(final_solids[index] for index in sorted(indexes))
        for component, indexes in assigned_indexes.items()
    }


def _union_solids(cq: Any, solids: Sequence[Any]) -> Any:
    union = cq.Workplane("XY").newObject([solids[0]])
    for solid in solids[1:]:
        union = union.union(cq.Workplane("XY").newObject([solid]))
    return union


def _terminal_body_interference_evidence(
    execution: FeatureExecutionResult,
    *,
    node: Mapping[str, Any],
    base_ids: Sequence[str],
    lid_ids: Sequence[str],
) -> Mapping[str, Any] | None:
    def selected_bodies(
        result: FeatureExecutionResult,
        feature_ids: Sequence[str],
    ) -> set[str] | None:
        bodies: set[str] = set()
        for feature_id in feature_ids:
            mode = result.feature_modes.get(feature_id)
            if not isinstance(mode, Mapping) or not isinstance(mode.get("body_id"), str):
                return None
            bodies.add(str(mode["body_id"]))
        return bodies

    base_bodies = selected_bodies(execution, base_ids)
    lid_bodies = selected_bodies(execution, lid_ids)
    if base_bodies is None or lid_bodies is None:
        return None
    if len(base_bodies) != 1 or len(lid_bodies) != 1 or base_bodies & lid_bodies:
        raise _MeasurementUnavailable(
            "interference selections do not resolve to distinct named bodies"
        )

    node_id = node.get("id")
    document = deepcopy(dict(execution.canonical_ir))
    features = document.get("features")
    if not isinstance(features, list):
        raise _MeasurementUnavailable("interference replay has no feature array")
    for feature in features:
        if isinstance(feature, dict) and feature.get("id") == node_id:
            feature_parameters = feature.get("parameters")
            if not isinstance(feature_parameters, dict):
                raise _MeasurementUnavailable("interference replay parameters are invalid")
            # Several selected features may resolve to the same terminal body.
            # The kernel helper works per feature ID, so use one representative
            # per already-proven named body to avoid double-counting that body.
            feature_parameters["base_feature_ids"] = [base_ids[0]]
            feature_parameters["lid_feature_ids"] = [lid_ids[0]]
            feature_parameters["tolerance_mm3"] = 0.0
            break
    else:
        raise _MeasurementUnavailable("interference feature was not replayable")
    exact = execute_feature_plan(document, export_artifacts=False)
    if exact.status != "success" or exact.shape is None:
        raise _MeasurementUnavailable("exact interference replay failed")
    if (
        selected_bodies(exact, base_ids) != base_bodies
        or selected_bodies(exact, lid_ids) != lid_bodies
    ):
        raise _MeasurementUnavailable("interference named-body binding changed during exact replay")
    geometry_bodies = {
        str(mode["body_id"])
        for mode in exact.feature_modes.values()
        if isinstance(mode, Mapping) and isinstance(mode.get("body_id"), str)
    }
    if geometry_bodies != base_bodies | lid_bodies:
        raise _MeasurementUnavailable("interference named bodies do not cover the final assembly")
    results = list(exact.feature_results)
    result_index = next(
        (index for index, item in enumerate(results) if item.get("feature_id") == node_id),
        None,
    )
    if result_index is None or any(
        isinstance(item, Mapping)
        and item.get("status") == "success"
        and isinstance(exact.feature_modes.get(str(item.get("feature_id"))), Mapping)
        and exact.feature_modes[str(item.get("feature_id"))].get("body_id") is not None
        for item in results[result_index + 1 :]
    ):
        raise _MeasurementUnavailable("interference check does not inspect terminal named bodies")
    result = results[result_index]
    evidence = result.get("evidence") if isinstance(result, Mapping) else None
    if not isinstance(evidence, Mapping):
        raise _MeasurementUnavailable("interference feature lacks terminal named-body evidence")
    return evidence


def _measure_interference(
    execution: FeatureExecutionResult,
    request: _MeasurementRequest,
) -> _Measurement:
    import cadquery as cq

    node = _interference_node(execution, request)
    parameters = node.get("parameters")
    if not isinstance(parameters, Mapping):
        raise _MeasurementUnavailable("interference feature has no parameters")
    base_ids = parameters.get("base_feature_ids")
    lid_ids = parameters.get("lid_feature_ids")
    if (
        not isinstance(base_ids, Sequence)
        or isinstance(base_ids, (str, bytes))
        or not 1 <= len(base_ids) <= 256
        or any(not isinstance(item, str) or not item for item in base_ids)
        or len(set(base_ids)) != len(base_ids)
        or not isinstance(lid_ids, Sequence)
        or isinstance(lid_ids, (str, bytes))
        or not 1 <= len(lid_ids) <= 256
        or any(not isinstance(item, str) or not item for item in lid_ids)
        or len(set(lid_ids)) != len(lid_ids)
    ):
        raise _MeasurementUnavailable(
            "interference pairs require bounded base and lid feature arrays"
        )
    base_feature_ids = tuple(str(item) for item in base_ids)
    lid_feature_ids = tuple(str(item) for item in lid_ids)
    evidence = _terminal_body_interference_evidence(
        execution,
        node=node,
        base_ids=base_feature_ids,
        lid_ids=lid_feature_ids,
    )
    if evidence is None:
        component_solids = _component_final_solids(
            execution,
            base_ids=base_feature_ids,
            lid_ids=lid_feature_ids,
        )
        synthetic = deepcopy(dict(node))
        synthetic_parameters = synthetic.get("parameters")
        if not isinstance(synthetic_parameters, dict):
            raise _MeasurementUnavailable("interference replay parameters are invalid")
        synthetic_parameters["base_feature_ids"] = ["verification-base-final"]
        synthetic_parameters["lid_feature_ids"] = ["verification-lid-final"]
        synthetic_parameters["tolerance_mm3"] = 0.0
        exact_node = validate_contract_iii_node(
            synthetic,
            path=f"features[{node.get('id')}].final_geometry",
        )
        evidence = interference_check(
            cq,
            exact_node,
            {
                "verification-base-final": _union_solids(
                    cq,
                    component_solids["base"],
                ),
                "verification-lid-final": _union_solids(
                    cq,
                    component_solids["lid"],
                ),
            },
        )
    if evidence.get("method") != "opencascade_solid_common_volume":
        raise _MeasurementUnavailable("interference feature lacks exact B-rep evidence")
    pcb = parameters.get("pcb") if isinstance(parameters, Mapping) else None
    size = pcb.get("size_mm") if isinstance(pcb, Mapping) else None
    if not isinstance(size, Sequence) or isinstance(size, (str, bytes)) or len(size) != 3:
        raise _MeasurementUnavailable("interference feature has no PCB size")
    pcb_size = [_finite_number(value, label="PCB size") for value in size]
    if any(value <= 0.0 for value in pcb_size):
        raise _MeasurementUnavailable("interference PCB size is not positive")
    collisions = evidence.get("collisions")
    if not isinstance(collisions, Sequence) or isinstance(collisions, (str, bytes)):
        raise _MeasurementUnavailable("interference evidence has no collision array")
    by_component: dict[str, list[Mapping[str, Any]]] = {"base": [], "lid": []}
    for collision in collisions:
        if not isinstance(collision, Mapping) or collision.get("component") not in by_component:
            raise _MeasurementUnavailable("interference collision evidence is invalid")
        by_component[str(collision["component"])].append(collision)
    pairs: list[dict[str, Any]] = []
    for component in ("base", "lid"):
        records = by_component[component]
        volume = sum(
            _finite_number(item.get("volume_mm3"), label="common volume") for item in records
        )
        if volume < 0.0:
            raise _MeasurementUnavailable("interference common volume is negative")
        pair: dict[str, Any] = {
            "pair_id": f"{component}-pcb",
            "common_volume_mm3": volume,
        }
        if volume > 0.0:
            largest = max(
                records,
                key=lambda item: _finite_number(
                    item.get("volume_mm3"),
                    label="common volume",
                ),
            )
            location = largest.get("centroid_mm")
            pair["collision_location_mm"] = list(_point(location, label="collision location"))
        pairs.append(pair)
    return _Measurement(
        actual={"pcb_size_mm": pcb_size, "pairs": pairs},
        method="solid_solid_brep_common_volume",
    )


DEFAULT_MEASUREMENT_REGISTRY: Mapping[str, MeasurementHandler] = MappingProxyType(
    {
        "area": _measure_surface_area,
        ARTIFACT_INTEGRITY_CHECK_ID: _measure_artifact_integrity,
        "bounding_box": _measure_bounding_box,
        "boss_spacing": _measure_boss_spacing,
        "cutout_size": _measure_cutout_size,
        "diameter": _measure_hole_diameter,
        "hole_diameter": _measure_hole_diameter,
        HOLE_PATTERN_CHECK_ID: _measure_hole_pattern,
        "hole_pattern": _measure_hole_spacing,
        "hole_spacing": _measure_hole_spacing,
        "interference": _measure_interference,
        "interference_check": _measure_interference,
        "m3_hole_spacing": _measure_hole_spacing,
        "open_area": _measure_open_area,
        "opening_size": _measure_cutout_size,
        OPEN_TOP_ENCLOSURE_CHECK_ID: _measure_open_top_enclosure,
        ORTHOGONAL_BRACKET_CHECK_ID: _measure_orthogonal_bracket,
        RADIAL_IMPELLER_CHECK_ID: _measure_radial_impeller,
        "rectangular_cutout": _measure_cutout_size,
        "spacing": _measure_spacing,
        STEPPED_PROFILE_CHECK_ID: _measure_stepped_profile,
        "surface_area": _measure_surface_area,
        "thickness": _measure_wall_thickness,
        "vent_open_area": _measure_open_area,
        "wall_thickness": _measure_wall_thickness,
    }
)


def build_vision_inspector() -> ZAIMultiviewInspector:
    """Build the configured multiview inspector without making a model call.

    ROUTER-BACKED, AND WITHOUT A CREDENTIAL. This used to accept an `api_key` and, when the
    configured provider was Z.AI, build a client with it and hand that model to the inspector.
    An injected model is called directly, so that lane never reached `Router`: it made no
    budget reservation and left no invocation receipt, and `LATTICE_MAX_RUN_COST_USD` could
    not govern it. Measured 2026-08-05, that was $0.6043 of real spend the durable ledger
    never saw across three runs.

    `Router` cannot carry a caller-supplied key -- `build_vision_model` constructs its client
    without one because the client reads the environment itself -- and `AGENTS.md` requires
    "keys from env vars only", so threading one deeper was barred. The path was retired
    instead, on the owner's call, and the lane moved onto the configured Gemini credential.

    The provider seam is unchanged: the model id still resolves through `build_vision_model`,
    so `LATTICE_VISION_MODEL` keeps working and the recorded id keeps matching the model that
    answered -- the usage pricing depends on that id being right.
    """

    from model_router.router import Router, build_vision_model

    configured_id = os.environ.get("LATTICE_VISION_MODEL")
    if configured_id is not None and not _is_bounded_http_text(
        configured_id, maximum_bytes=256
    ):
        raise ValueError("vision model ID must be bounded non-empty text")
    model_id = str(
        getattr(build_vision_model(configured_id), "model_id", configured_id or "")
    )
    return ZAIMultiviewInspector(model_id=model_id, router=Router())


def _is_bounded_http_text(value: str, *, maximum_bytes: int) -> bool:
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError:
        return False
    return (
        bool(encoded)
        and len(encoded) <= maximum_bytes
        and all(33 <= byte <= 126 for byte in encoded)
    )


def _noop_checkpoint() -> None:
    return None


def _validated_workspace_root(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    try:
        encoded = os.fspath(value).encode("utf-8")
    except (TypeError, UnicodeEncodeError) as exc:
        raise ValueError("verification workspace root must be a bounded path") from exc
    if not encoded or len(encoded) > 4_096:
        raise ValueError("verification workspace root must be a bounded path")
    path = Path(value)
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("verification workspace root is not a directory") from exc
    if not resolved.is_dir():
        raise ValueError("verification workspace root is not a directory")
    return resolved


def validate_declared_output_structure(value: object) -> dict[str, int]:
    """Validate one host-authored, pre-execution output-structure declaration."""

    if not isinstance(value, Mapping) or set(value) != _DECLARED_OUTPUT_STRUCTURE_KEYS:
        raise VerificationContractError(
            "declared_output_structure must contain only expected_solid_count"
        )
    expected_solid_count = value.get("expected_solid_count")
    if (
        isinstance(expected_solid_count, bool)
        or not isinstance(expected_solid_count, int)
        or not 1 <= expected_solid_count <= _MAX_DECLARED_SOLID_COUNT
    ):
        raise VerificationContractError(
            "declared_output_structure expected_solid_count is outside its bound"
        )
    return {"expected_solid_count": expected_solid_count}


def declared_output_structure_for_build_plan(
    build_plan: BuildPlan | Mapping[str, Any],
) -> dict[str, int]:
    """Derive output structure from the pre-execution BuildPlan declaration.

    Explicit ``body_id`` values declare independently delivered bodies.  Plans
    without explicit body partitioning retain the strict single-solid contract.
    This inspects the plan, never the produced STEP/STL geometry.
    """

    try:
        plan = (
            build_plan
            if isinstance(build_plan, BuildPlan)
            else BuildPlan.model_validate(build_plan)
        )
    except Exception as exc:
        raise VerificationContractError(
            "declared output structure requires a valid BuildPlan"
        ) from exc
    body_ids = {
        node.body_id
        for node in plan.nodes
        if not node.suppressed and node.body_id is not None
    }
    return validate_declared_output_structure(
        {"expected_solid_count": len(body_ids) if body_ids else 1}
    )


def scope_artifact_integrity_check(
    check: Mapping[str, Any],
    declared_output_structure: object,
) -> dict[str, Any]:
    """Bind artifact integrity to an exact, independently declared solid count."""

    if not isinstance(check, Mapping):
        raise VerificationContractError("artifact integrity check must be an object")
    scoped = deepcopy(dict(check))
    if (
        scoped.get("check_id") != ARTIFACT_INTEGRITY_CHECK_ID
        or scoped.get("kind") != ARTIFACT_INTEGRITY_CHECK_ID
    ):
        raise VerificationContractError(
            "declared output structure can scope only artifact_integrity"
        )
    expected = scoped.get("expected")
    if not isinstance(expected, Mapping):
        raise VerificationContractError("artifact integrity expected values must be an object")
    declaration = validate_declared_output_structure(declared_output_structure)
    expected_solid_count = declaration["expected_solid_count"]
    scoped["expected"] = {
        **dict(expected),
        "minimum_solid_count": expected_solid_count,
        "maximum_solid_count": expected_solid_count,
    }
    return scoped


def validate_artifact_verification_model(
    model: object,
    *,
    workspace_root: str | Path | None = None,
) -> dict[str, Any]:
    """Validate and normalize the artifact-only verification contract.

    The descriptor is checked against requirements independently re-derived
    from ``original_brief``.  Consequently a code-authoring model cannot widen
    a tolerance, scope a global check to a convenient feature, or substitute
    its own claimed dimensions.
    """

    if not isinstance(model, Mapping):
        raise VerificationContractError(
            "artifact verification model fields do not match its contract"
        )
    model_keys = set(model)
    if (
        not _ARTIFACT_MODEL_KEYS <= model_keys
        or not model_keys - _ARTIFACT_MODEL_KEYS <= _ARTIFACT_OPTIONAL_MODEL_KEYS
    ):
        raise VerificationContractError(
            "artifact verification model fields do not match its contract"
        )
    if model.get("contract_version") != ARTIFACT_VERIFICATION_CONTRACT_VERSION:
        raise VerificationContractError("artifact verification model contract is unsupported")
    declared_output_structure = (
        validate_declared_output_structure(model["declared_output_structure"])
        if "declared_output_structure" in model
        else None
    )
    declared_manufacturing_evidence = (
        deepcopy(model["declared_manufacturing_evidence"])
        if "declared_manufacturing_evidence" in model
        else None
    )
    nominated_measurements = _artifact_nominated_measurements(
        model.get("nominated_measurements")
        if "nominated_measurements" in model
        else ()
    )
    resolved_root = _validated_workspace_root(workspace_root)
    step_path = _model_path(
        model.get("step_path"),
        label="step_path",
        workspace_root=resolved_root,
    )
    stl_path = _model_path(
        model.get("stl_path"),
        label="stl_path",
        workspace_root=resolved_root,
    )
    construction_record_path = _model_path(
        model.get("construction_record_path"),
        label="construction_record_path",
        workspace_root=resolved_root,
    )
    construction_record_sha256 = _artifact_sha256(
        model.get("construction_record_sha256"),
        label="construction record",
    )
    raw_witness_path = model.get("construction_witness_path")
    raw_witness_sha256 = model.get("construction_witness_sha256")
    if raw_witness_path is None and raw_witness_sha256 is None:
        construction_witness_path = None
        construction_witness_sha256 = None
    elif raw_witness_path is None or raw_witness_sha256 is None:
        raise VerificationContractError(
            "artifact verification construction witness path and hash must be both present or both absent"
        )
    else:
        construction_witness_path = _model_path(
            raw_witness_path,
            label="construction_witness_path",
            workspace_root=resolved_root,
        )
        construction_witness_sha256 = _artifact_sha256(
            raw_witness_sha256,
            label="construction witness",
        )
    step_sha256 = _artifact_sha256(model.get("step_sha256"), label="STEP")
    stl_sha256 = _artifact_sha256(model.get("stl_sha256"), label="STL")
    step_size = _artifact_size(model.get("step_size_bytes"), maximum=_MAX_STEP_BYTES, label="STEP")
    stl_size = _artifact_size(model.get("stl_size_bytes"), maximum=MAX_STL_BYTES, label="STL")
    actual_step_sha256, actual_step_size = _bounded_file_digest(
        step_path,
        maximum_bytes=_MAX_STEP_BYTES,
        label="STEP",
    )
    actual_stl_sha256, actual_stl_size = _bounded_file_digest(
        stl_path,
        maximum_bytes=MAX_STL_BYTES,
        label="STL",
    )
    actual_record_sha256, actual_record_size = _bounded_file_digest(
        construction_record_path,
        maximum_bytes=_MAX_CONSTRUCTION_RECORD_BYTES,
        label="construction record",
    )
    if construction_witness_path is not None:
        actual_witness_sha256, _ = _bounded_file_digest(
            construction_witness_path,
            maximum_bytes=_MAX_CONSTRUCTION_WITNESS_BYTES,
            label="construction witness",
        )
        if actual_witness_sha256 != construction_witness_sha256:
            raise VerificationContractError(
                "artifact verification construction witness identity does not match expected provenance"
            )
    if actual_record_sha256 != construction_record_sha256:
        raise VerificationContractError(
            "artifact verification construction record identity does not match expected provenance"
        )
    if declared_output_structure is not None:
        try:
            construction_record = json.loads(
                _bounded_file_bytes(
                    construction_record_path,
                    maximum_bytes=_MAX_CONSTRUCTION_RECORD_BYTES,
                    expected_sha256=construction_record_sha256,
                    expected_size=actual_record_size,
                    label="construction record",
                )
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VerificationContractError(
                "artifact verification construction record is not valid JSON"
            ) from exc
        if not isinstance(construction_record, Mapping):
            raise VerificationContractError(
                "artifact verification construction record is not an object"
            )
        if construction_record.get("contract_version") != (
            "lattice.cad-construction-record/2"
        ):
            raise VerificationContractError(
                "declared output structure requires v2 construction provenance"
            )
        bound_structure = validate_declared_output_structure(
            construction_record.get("declared_output_structure")
        )
        if bound_structure != declared_output_structure:
            raise VerificationContractError(
                "declared output structure is not bound to construction provenance"
            )
    if (actual_step_sha256, actual_step_size) != (step_sha256, step_size):
        raise VerificationContractError(
            "artifact verification STEP identity does not match expected provenance"
        )
    if (actual_stl_sha256, actual_stl_size) != (stl_sha256, stl_size):
        raise VerificationContractError(
            "artifact verification STL identity does not match expected provenance"
        )

    brief = _artifact_brief(model.get("original_brief"))
    # Both derivations get the same nominations. They share `_hole_pattern_requirement`,
    # and a check scheduled into one contract but not the other would make the candidate
    # match below depend on which contract happened to be tried first.
    artifact_requirements = derive_artifact_verification_requirements(
        brief,
        allow_structural_only=True,
        nominated_measurements=nominated_measurements,
    )
    generated_required, generated_structural = derive_generated_verification_requirements(
        brief,
        nominated_measurements=nominated_measurements,
    )
    raw_checks = model.get("verification_checks")
    if (
        not isinstance(raw_checks, Sequence)
        or isinstance(raw_checks, (str, bytes, bytearray))
        or any(not isinstance(item, Mapping) for item in raw_checks)
    ):
        raise VerificationContractError(
            "artifact verification checks do not match the original brief"
        )
    by_check_id = {str(item.get("check_id")): item for item in raw_checks}
    if len(by_check_id) != len(raw_checks):
        raise VerificationContractError("artifact verification checks contain duplicates")
    check_ids = set(by_check_id)
    candidate_contracts = (
        artifact_requirements.required_checks,
        (*generated_required, *generated_structural),
    )
    expected_checks = next(
        (
            candidate
            for candidate in candidate_contracts
            if len(candidate) == len(raw_checks)
            and {item.check_id for item in candidate} == check_ids
        ),
        None,
    )
    if expected_checks is None:
        raise VerificationContractError(
            "artifact verification checks do not match the original brief"
        )
    normalized_checks: list[dict[str, Any]] = []
    for derived in expected_checks:
        raw_check = by_check_id.get(derived.check_id)
        if raw_check is None or set(raw_check) != _ARTIFACT_CHECK_KEYS:
            raise VerificationContractError(
                "artifact verification check fields do not match its contract"
            )
        if (
            raw_check.get("kind") != derived.kind
            or not isinstance(raw_check.get("parameters"), Mapping)
            or raw_check.get("parameters")
        ):
            raise VerificationContractError(
                "artifact verification check does not match its unscoped contract"
            )
        derived_expected = dict(derived.expected)
        if (
            declared_output_structure is not None
            and derived.check_id == ARTIFACT_INTEGRITY_CHECK_ID
        ):
            scoped = scope_artifact_integrity_check(
                {
                    "check_id": derived.check_id,
                    "expected": derived_expected,
                    "kind": derived.kind,
                    "parameters": {},
                },
                declared_output_structure,
            )
            derived_expected = dict(scoped["expected"])
        expected = raw_check.get("expected")
        if not isinstance(expected, Mapping) or not _artifact_expected_matches(
            expected,
            derived_expected,
        ):
            raise VerificationContractError(
                "artifact verification expectation must match the original brief"
            )
        normalized_checks.append(
            {
                "check_id": derived.check_id,
                "expected": derived_expected,
                "kind": derived.kind,
                "parameters": {},
            }
        )

    return {
        "construction_record_path": str(construction_record_path),
        "construction_record_sha256": construction_record_sha256,
        "construction_witness_path": (
            str(construction_witness_path) if construction_witness_path is not None else None
        ),
        "construction_witness_sha256": construction_witness_sha256,
        "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
        **(
            {"declared_manufacturing_evidence": declared_manufacturing_evidence}
            if "declared_manufacturing_evidence" in model
            else {}
        ),
        **(
            {"declared_output_structure": declared_output_structure}
            if declared_output_structure is not None
            else {}
        ),
        # Emitted only when the part nominated something. The normalized model is
        # content-addressed and `test_strict_model_validator_normalizes_exact_content_addressed_contract`
        # pins `normalized == model`, so a key that always appeared would change the
        # identity of all 537 persisted artifacts rather than only the parts that gain a
        # measurement.
        **(
            {"nominated_measurements": nominated_measurements}
            if nominated_measurements
            else {}
        ),
        "original_brief": brief,
        "step_path": str(step_path),
        "step_sha256": step_sha256,
        "step_size_bytes": step_size,
        "stl_path": str(stl_path),
        "stl_sha256": stl_sha256,
        "stl_size_bytes": stl_size,
        "verification_checks": normalized_checks,
    }


def _artifact_expected_matches(
    actual: Mapping[str, Any],
    expected: Mapping[str, Any],
) -> bool:
    try:
        actual_json = json.dumps(
            dict(actual),
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        expected_json = json.dumps(
            dict(expected),
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError):
        return False
    return actual_json == expected_json


def _artifact_sha256(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise VerificationContractError(f"artifact verification {label} SHA-256 is invalid")
    return value


def _artifact_size(value: object, *, maximum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= maximum:
        raise VerificationContractError(f"artifact verification {label} size is outside its bound")
    return value


def _artifact_nominated_measurements(value: object) -> tuple[str, ...]:
    """Normalize the nominated measurement paths an artifact carries.

    A bare string is the near-miss worth naming: `"hole_pattern.hole_diameter_mm"`
    iterates as characters, so accepting one would silently nominate 29 single-letter
    paths instead of the one real path. Refuse it rather than let a plausible-looking
    value schedule the wrong metrology.
    """

    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise VerificationContractError(
            "artifact verification nominated_measurements must be a list of measurement paths"
        )
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise VerificationContractError(
                "artifact verification nominated_measurements must be a list of measurement paths"
            )
        normalized.append(item.strip())
    if len(set(normalized)) != len(normalized):
        raise VerificationContractError(
            "artifact verification nominated_measurements contain duplicates"
        )
    return tuple(normalized)


def _artifact_brief(value: object) -> str:
    if not isinstance(value, str):
        raise VerificationContractError("artifact verification original_brief must be bounded text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise VerificationContractError(
            "artifact verification original_brief must be bounded text"
        ) from exc
    normalized = value.strip()
    if not normalized or "\x00" in value or len(encoded) > MAX_ARTIFACT_BRIEF_BYTES:
        raise VerificationContractError("artifact verification original_brief must be bounded text")
    return normalized


def _artifact_dimensions(value: object) -> tuple[float, float, float]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or len(value) != 3
    ):
        raise VerificationContractError(
            "artifact overall_envelope size_mm must contain three dimensions"
        )
    return tuple(
        _artifact_number(item, positive=True, label="overall envelope dimension") for item in value
    )  # type: ignore[return-value]


def _artifact_number(
    value: object,
    *,
    positive: bool,
    label: str,
    allow_negative: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VerificationContractError(f"artifact {label} must be finite")
    number = float(value)
    if (
        not math.isfinite(number)
        or (number <= 0.0 if positive else not allow_negative and number < 0.0)
        or abs(number) > 1.0e9
    ):
        raise VerificationContractError(f"artifact {label} must be finite")
    return number


def _load_bound_witness_evidence(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> tuple[Mapping[str, Any], WitnessManifest] | str:
    witness_path_value = normalized.get("construction_witness_path")
    witness_sha256 = normalized.get("construction_witness_sha256")
    record_path_value = normalized.get("construction_record_path")
    record_sha256 = normalized.get("construction_record_sha256")
    if (
        not isinstance(witness_path_value, str)
        or not isinstance(witness_sha256, str)
        or not isinstance(record_path_value, str)
        or not isinstance(record_sha256, str)
    ):
        return "construction witness evidence was not emitted for this run"
    record_path = Path(record_path_value)
    witness_path = Path(witness_path_value)
    try:
        actual_record_sha256, record_size = _bounded_file_digest(
            record_path,
            maximum_bytes=_MAX_CONSTRUCTION_RECORD_BYTES,
            label="construction record",
        )
        actual_witness_sha256, witness_size = _bounded_file_digest(
            witness_path,
            maximum_bytes=_MAX_CONSTRUCTION_WITNESS_BYTES,
            label="construction witness",
        )
        if actual_record_sha256 != record_sha256 or actual_witness_sha256 != witness_sha256:
            return "construction evidence hash binding does not match the artifact model"
        record_payload = _bounded_file_bytes(
            record_path,
            maximum_bytes=_MAX_CONSTRUCTION_RECORD_BYTES,
            expected_sha256=record_sha256,
            expected_size=record_size,
            label="construction record",
        )
        witness_payload = _bounded_file_bytes(
            witness_path,
            maximum_bytes=_MAX_CONSTRUCTION_WITNESS_BYTES,
            expected_sha256=witness_sha256,
            expected_size=witness_size,
            label="construction witness",
        )
    except (VerificationContractError, _MeasurementUnavailable) as exc:
        return f"construction evidence could not be read: {exc}"
    try:
        construction_record = json.loads(record_payload)
        raw_witness = json.loads(witness_payload)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        return f"construction evidence is not bounded JSON: {exc}"
    if not isinstance(construction_record, Mapping) or not isinstance(raw_witness, Mapping):
        return "construction evidence must contain JSON objects"
    replay = replay_construction_record(
        construction_record,
        Path(str(normalized["step_path"])),
        timeout_s=(
            120 if deadline is None else max(1, min(120, math.ceil(deadline - time.monotonic())))
        ),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )
    if not replay.admissible:
        return f"construction replay is not admissible: {replay.outcome}"
    try:
        manifest = validate_witness_manifest(
            raw_witness,
            expected_artifact_sha256=str(normalized["step_sha256"]),
            expected_construction_record_sha256=record_sha256,
        )
    except WitnessContractError as exc:
        return f"construction witness binding could not be verified: {exc}"
    return raw_witness, manifest


def _certified_witness_verdict(
    status: str,
    reason: str,
) -> dict[str, str]:
    if status not in {"verified_correct", "verified_wrong", "not_verifiable"}:
        raise VerificationContractError("witness transport status is invalid")
    bounded_reason = reason.strip()
    if not bounded_reason or len(bounded_reason.encode("utf-8")) > 1_000:
        raise VerificationContractError("witness transport reason is invalid")
    return {
        "method_class": _CERTIFIED_METHOD_CLASS,
        "reason": bounded_reason,
        "status": status,
    }


def _witness_family_verdicts(
    check_statuses: Mapping[str, tuple[str, str]],
) -> dict[str, dict[str, dict[str, str]]]:
    verdicts: dict[str, dict[str, dict[str, str]]] = {}
    for check_id, (status, reason) in check_statuses.items():
        assertion_ids = _WITNESS_ASSERTION_IDS_BY_KIND.get(check_id)
        if assertion_ids is None:
            raise VerificationContractError(
                f"witness transport check {check_id!r} has no verifier sufficiency map"
            )
        verdicts[check_id] = {
            assertion_id: _certified_witness_verdict(status, reason)
            for assertion_id in assertion_ids
        }
    return verdicts


def _manifold_witness_verdicts(
    status: str,
    reason: str,
) -> dict[str, dict[str, dict[str, str]]]:
    return _witness_family_verdicts(
        {
            EXHAUST_MANIFOLD_CHECK_ID: (status, reason),
            RUNNER_TOPOLOGY_CHECK_ID: (status, reason),
        }
    )


def _manifold_unverifiable(reason: str) -> dict[str, Any]:
    return {
        "witness_assertion_verdicts_by_check": _manifold_witness_verdicts(
            "not_verifiable",
            reason,
        )
    }


def _hard_part_expected(
    normalized: Mapping[str, Any],
    check_id: str,
) -> Mapping[str, Any] | None:
    return next(
        (
            item["expected"]
            for item in normalized["verification_checks"]
            if item["check_id"] == check_id
        ),
        None,
    )


def _gear_solid_for_witness(
    shape: object,
    witness: AnalyticGearFlankWitness,
) -> object | None:
    candidates: list[tuple[float, object]] = []
    for solid in shape.Solids():
        vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
        if not vertices:
            continue
        radial_max = max(
            _radial_distance_to_axis(point, witness.origin_mm, witness.axis) for point in vertices
        )
        bbox = solid.BoundingBox()
        center = (
            (float(bbox.xmin) + float(bbox.xmax)) / 2.0,
            (float(bbox.ymin) + float(bbox.ymax)) / 2.0,
            (float(bbox.zmin) + float(bbox.zmax)) / 2.0,
        )
        center_error = _radial_distance_to_axis(
            center,
            witness.origin_mm,
            witness.axis,
        )
        radial_error = abs(radial_max - witness.pitch_radius_mm)
        candidates.append((center_error + radial_error * 0.1, solid))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _gear_tooth_count_from_solid(
    shape: object,
    witness: AnalyticGearFlankWitness,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
    selected_solid: object | None = None,
) -> int | None:
    solid = selected_solid or _gear_solid_for_witness(shape, witness)
    if solid is None:
        return None
    try:
        material = _radial_impeller_material_classifier(solid)
    except _MeasurementUnavailable:
        return None
    basis_u, basis_v = _radial_plane_basis(witness.axis)
    counts: list[int] = []
    for axial_fraction in (-0.25, 0.0, 0.25):
        section_center = _radial_add(
            witness.origin_mm,
            _radial_scale(
                witness.axis,
                witness.face_width_mm * axial_fraction,
            ),
        )
        for radial_fraction in (0.94, 0.97, 1.0, 1.03, 1.06):
            try:
                centers, _widths = _radial_impeller_angular_intervals(
                    material,
                    section_center=section_center,
                    basis_u=basis_u,
                    basis_v=basis_v,
                    radius=witness.pitch_radius_mm * radial_fraction,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                    sample_count=1_440,
                )
            except _MeasurementUnavailable:
                continue
            counts.append(len(centers))
    if not counts:
        return None
    frequencies = {count: counts.count(count) for count in set(counts)}
    count, frequency = max(
        frequencies.items(),
        key=lambda item: (item[1], item[0]),
    )
    return count if frequency >= 2 else None


def _gear_witness_observation(
    normalized: Mapping[str, Any],
    shape: object,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    family_check_ids = (HELICAL_GEAR_CHECK_ID, PLANETARY_MESH_CHECK_ID)
    evidence = _load_bound_witness_evidence(
        normalized,
        cancel_probe=cancel_probe,
        deadline=deadline,
    )
    if isinstance(evidence, str):
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {check_id: ("not_verifiable", evidence) for check_id in family_check_ids}
            )
        }
    _raw_witness, manifest = evidence
    witnesses = tuple(
        item for item in manifest.witnesses if isinstance(item, AnalyticGearFlankWitness)
    )
    expected = _hard_part_expected(normalized, HELICAL_GEAR_CHECK_ID)
    if expected is None or not witnesses:
        reason = "analytic gear witnesses or brief-derived gear check are absent"
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {check_id: ("not_verifiable", reason) for check_id in family_check_ids}
            )
        }
    target_radii = {
        "sun": float(expected["sun_pitch_diameter_mm"]) / 2.0,
        "planet": float(expected["planet_pitch_diameter_mm"]) / 2.0,
        "ring": float(expected["ring_pitch_diameter_mm"]) / 2.0,
    }
    classified: dict[str, list[AnalyticGearFlankWitness]] = {member: [] for member in target_radii}
    radius_tolerance = float(expected["diameter_tolerance_mm"]) / 2.0
    for witness in witnesses:
        member, error = min(
            (
                (member, abs(witness.pitch_radius_mm - radius))
                for member, radius in target_radii.items()
            ),
            key=lambda item: item[1],
        )
        if error <= radius_tolerance:
            classified[member].append(witness)
    expected_planets = int(expected["planet_count"])
    if (
        len(classified["sun"]) != 1
        or len(classified["planet"]) != expected_planets
        or len(classified["ring"]) != 1
    ):
        reason = "incident gear witnesses do not establish the planetary member population"
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {check_id: ("not_verifiable", reason) for check_id in family_check_ids}
            )
        }
    ordered = classified["sun"] + classified["planet"] + classified["ring"]
    try:
        checker = IncidenceChecker(
            TriangleBoundaryOracle.from_cadquery_shape(shape),
            replay_admissible=True,
        )
    except (TypeError, ValueError, WitnessContractError) as exc:
        reason = f"gear member regions could not be measured from the bound solid: {exc}"
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {check_id: ("not_verifiable", reason) for check_id in family_check_ids}
            )
        }
    region_checks = tuple(checker.verify_gear_flank_geometry(witness) for witness in ordered)
    region_status = (
        "verified_wrong"
        if any(item.status == "verified_wrong" for item in region_checks)
        else "not_verifiable"
        if any(item.status == "not_verifiable" for item in region_checks)
        else "verified_correct"
    )
    if region_status != "verified_correct":
        reason = next(item.reason for item in region_checks if item.status == region_status)
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {check_id: (region_status, reason) for check_id in family_check_ids}
            )
        }
    planets = classified["planet"]
    for index, first in enumerate(planets):
        for second in planets[index + 1 :]:
            if abs(_radial_dot(first.axis, second.axis)) < 1.0 - 1.0e-6:
                reason = "certified planet regions do not share one gearset axis direction"
                return {
                    "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                        {check_id: ("not_verifiable", reason) for check_id in family_check_ids}
                    )
                }
            delta = _radial_sub(second.origin_mm, first.origin_mm)
            axial_delta = _radial_dot(delta, first.axis)
            radial_delta = _radial_sub(
                delta,
                _radial_scale(first.axis, axial_delta),
            )
            axis_distance = math.sqrt(_radial_dot(radial_delta, radial_delta))
            required_separation = first.pitch_radius_mm + second.pitch_radius_mm
            if (
                abs(axial_delta) > checker.policy.boundary_tolerance_mm
                or axis_distance <= required_separation + checker.policy.boundary_tolerance_mm
            ):
                reason = "certified planet pitch-cylinder regions overlap or share an axis"
                return {
                    "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                        {check_id: ("not_verifiable", reason) for check_id in family_check_ids}
                    )
                }
    selected_by_witness: dict[str, object] = {}
    for witness in ordered:
        solid = _gear_solid_for_witness(shape, witness)
        if solid is None:
            reason = "gear member region has no bounded solid for tooth measurement"
            return {
                "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                    {check_id: ("not_verifiable", reason) for check_id in family_check_ids}
                )
            }
        selected_by_witness[witness.witness_id] = solid
    measured_counts: dict[str, list[int]] = {member: [] for member in classified}
    count_by_witness: dict[str, int] = {}
    for member, member_witnesses in classified.items():
        for witness in member_witnesses:
            count = _gear_tooth_count_from_solid(
                shape,
                witness,
                cancel_probe=cancel_probe,
                deadline=deadline,
                selected_solid=selected_by_witness[witness.witness_id],
            )
            if count is None:
                reason = f"solid tooth population could not be measured for {member} witness"
                return {
                    "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                        {check_id: ("not_verifiable", reason) for check_id in family_check_ids}
                    )
                }
            measured_counts[member].append(count)
            count_by_witness[witness.witness_id] = count
    if len(set(measured_counts["planet"])) != 1:
        reason = "independently measured planet tooth populations are heterogeneous"
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {check_id: ("verified_wrong", reason) for check_id in family_check_ids}
            )
        }
    checks = tuple(
        checker.verify_gear_flank(
            witness,
            tooth_count=count_by_witness[witness.witness_id],
        )
        for witness in ordered
    )
    aggregate_status = (
        "verified_wrong"
        if any(item.status == "verified_wrong" for item in checks)
        else "not_verifiable"
        if any(item.status == "not_verifiable" for item in checks)
        else "verified_correct"
    )
    reason = (
        "all analytic gear witnesses are two-sided incident to the bound solid"
        if aggregate_status == "verified_correct"
        else next(item.reason for item in checks if item.status == aggregate_status)
    )
    verdicts = _witness_family_verdicts(
        {check_id: (aggregate_status, reason) for check_id in family_check_ids}
    )
    if aggregate_status != "verified_correct":
        return {"witness_assertion_verdicts_by_check": verdicts}
    observed_by_id = {
        witness.witness_id: check for witness, check in zip(ordered, checks, strict=True)
    }
    sun = classified["sun"][0]
    planets = classified["planet"]
    ring = classified["ring"][0]
    planet_hands = {item.hand for item in planets}
    compatible_hands = (
        len(planet_hands) == 1 and sun.hand not in planet_hands and ring.hand in planet_hands
    )
    modules = [
        float(observed_by_id[item.witness_id].observed["module_from_pitch_diameter_mm"])
        for item in ordered
    ]
    return {
        "sun_teeth": measured_counts["sun"][0],
        "planet_count": len(planets),
        "planet_teeth": measured_counts["planet"][0],
        "ring_teeth": measured_counts["ring"][0],
        "sun_pitch_diameter_mm": 2.0 * sun.pitch_radius_mm,
        "planet_pitch_diameter_mm": 2.0 * planets[0].pitch_radius_mm,
        "ring_pitch_diameter_mm": 2.0 * ring.pitch_radius_mm,
        "derived_modules_mm": modules,
        "normal_pressure_angles_deg": [item.normal_pressure_angle_deg for item in ordered],
        "helix_angles_deg": [item.helix_angle_deg for item in ordered],
        "compatible_mesh_hands": compatible_hands,
        "sun_planet_center_distances_mm": [
            math.sqrt(
                _radial_dot(
                    _radial_sub(item.origin_mm, sun.origin_mm),
                    _radial_sub(item.origin_mm, sun.origin_mm),
                )
            )
            for item in planets
        ],
        "witness_assertion_verdicts_by_check": verdicts,
    }


def _volute_witness_observation(
    normalized: Mapping[str, Any],
    shape: object,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    evidence = _load_bound_witness_evidence(
        normalized,
        cancel_probe=cancel_probe,
        deadline=deadline,
    )
    if isinstance(evidence, str):
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {PUMP_VOLUTE_CHECK_ID: ("not_verifiable", evidence)}
            )
        }
    raw_witness, manifest = evidence
    spirals = tuple(
        item for item in manifest.witnesses if isinstance(item, SpiralCenterlineWitness)
    )
    expected = _hard_part_expected(normalized, PUMP_VOLUTE_CHECK_ID)
    if len(spirals) != 1 or expected is None:
        reason = "one bound spiral and throat witness is required for volute claims"
        return {
            "witness_assertion_verdicts_by_check": _witness_family_verdicts(
                {PUMP_VOLUTE_CHECK_ID: ("not_verifiable", reason)}
            )
        }
    witness = spirals[0]
    checks = verify_witness_incidence(
        shape,
        raw_witness,
        claims=(
            WitnessClaim(
                claim_id="volute-passage-incidence",
                kind="spiral_centerline_throat_section",
                witness_ids=(witness.witness_id,),
                expected={
                    "throat_area_mm2": float(expected["outlet_throat_area_mm2"]),
                    "impeller_envelope_diameter_mm": float(
                        expected["impeller_envelope_diameter_mm"]
                    ),
                },
            ),
        ),
        expected_artifact_sha256=str(normalized["step_sha256"]),
        expected_construction_record_sha256=str(normalized["construction_record_sha256"]),
        replay_admissible=True,
    )
    check = checks[0]
    reason = check.reason
    verdicts = _witness_family_verdicts({PUMP_VOLUTE_CHECK_ID: (check.status, reason)})
    if check.status != "verified_correct":
        return {"witness_assertion_verdicts_by_check": verdicts}
    return {
        **dict(check.observed),
        "witness_assertion_verdicts_by_check": verdicts,
    }


def _manifold_witness_observation(
    normalized: Mapping[str, Any],
    shape: object,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    witness_path_value = normalized.get("construction_witness_path")
    witness_sha256 = normalized.get("construction_witness_sha256")
    if not isinstance(witness_path_value, str) or not isinstance(witness_sha256, str):
        return _manifold_unverifiable("manifold witness artifact was not emitted for this run")
    record_path = Path(str(normalized["construction_record_path"]))
    record_sha256 = str(normalized["construction_record_sha256"])
    _, record_size = _bounded_file_digest(
        record_path,
        maximum_bytes=_MAX_CONSTRUCTION_RECORD_BYTES,
        label="construction record",
    )
    witness_path = Path(witness_path_value)
    _, witness_size = _bounded_file_digest(
        witness_path,
        maximum_bytes=_MAX_CONSTRUCTION_WITNESS_BYTES,
        label="construction witness",
    )
    record_payload = _bounded_file_bytes(
        record_path,
        maximum_bytes=_MAX_CONSTRUCTION_RECORD_BYTES,
        expected_sha256=record_sha256,
        expected_size=record_size,
        label="construction record",
    )
    witness_payload = _bounded_file_bytes(
        witness_path,
        maximum_bytes=_MAX_CONSTRUCTION_WITNESS_BYTES,
        expected_sha256=witness_sha256,
        expected_size=witness_size,
        label="construction witness",
    )
    try:
        construction_record = json.loads(record_payload)
        raw_witness = json.loads(witness_payload)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return _manifold_unverifiable("manifold construction evidence is not bounded JSON")
    replay = replay_construction_record(
        construction_record,
        Path(str(normalized["step_path"])),
        timeout_s=(
            120 if deadline is None else max(1, min(120, math.ceil(deadline - time.monotonic())))
        ),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )
    if not replay.admissible:
        return _manifold_unverifiable(
            f"manifold construction replay is not admissible: {replay.outcome}"
        )
    try:
        manifest = validate_witness_manifest(
            raw_witness,
            expected_artifact_sha256=str(normalized["step_sha256"]),
            expected_construction_record_sha256=str(normalized["construction_record_sha256"]),
        )
    except WitnessContractError as exc:
        return _manifold_unverifiable(f"manifold witness binding could not be verified: {exc}")
    runners = tuple(item for item in manifest.witnesses if isinstance(item, SweptCenterlineWitness))
    exhaust_check = next(
        (
            item
            for item in normalized["verification_checks"]
            if item["check_id"] == EXHAUST_MANIFOLD_CHECK_ID
        ),
        None,
    )
    if exhaust_check is None:
        raise _MeasurementUnavailable(
            "manifold witness verification lacks the brief-derived exhaust check"
        )
    expected = exhaust_check["expected"]
    expected_count = int(expected["runner_count"])
    bore = float(expected["primary_bore_diameter_mm"])
    if len(runners) != expected_count:
        return _manifold_unverifiable(
            "manifold witness count does not match the brief-derived runner count"
        )
    claims = [
        WitnessClaim(
            claim_id=f"runner-{index + 1:02d}-incidence",
            kind="swept_centerline",
            witness_ids=(runner.witness_id,),
            expected={"bore_diameter_mm": bore},
        )
        for index, runner in enumerate(runners)
    ]
    claims.append(
        WitnessClaim(
            claim_id="runner-set-topology",
            kind="runner_topology",
            witness_ids=tuple(item.witness_id for item in runners),
            expected={"bore_diameter_mm": bore},
        )
    )
    checks = verify_witness_incidence(
        shape,
        raw_witness,
        claims=claims,
        expected_artifact_sha256=str(normalized["step_sha256"]),
        expected_construction_record_sha256=str(normalized["construction_record_sha256"]),
        replay_admissible=True,
    )
    unverifiable = next(
        (item for item in checks if item.status == "not_verifiable"),
        None,
    )
    if unverifiable is not None:
        return _manifold_unverifiable(
            f"manifold witness incidence could not verify: {unverifiable.reason}"
        )
    wrong = next((item for item in checks if item.status == "verified_wrong"), None)
    if wrong is not None:
        reason = f"manifold witness incidence found wrong geometry: {wrong.reason}"
        return {
            "witness_assertion_verdicts_by_check": _manifold_witness_verdicts(
                "verified_wrong",
                reason,
            )
        }
    runner_checks = checks[:-1]
    topology = checks[-1]
    verdicts = _manifold_witness_verdicts(
        "verified_correct",
        "replay-admissible manifold witness is incident to the bound solid",
    )
    verdicts[EXHAUST_MANIFOLD_CHECK_ID]["collector_outlet_diameter"] = _certified_witness_verdict(
        "not_verifiable",
        "runner witnesses do not locate a unique collector outlet section",
    )
    return {
        "distinct_runner_count": len(runners),
        "runner_count": len(runners),
        "primary_bore_diameters_mm": [
            sum(float(value) for value in item.observed["bore_diameters_mm"])
            / len(item.observed["bore_diameters_mm"])
            for item in runner_checks
        ],
        "runner_centerline_lengths_mm": list(topology.observed["runner_centerline_lengths_mm"]),
        "premerge_runner_intersections": list(topology.observed["premerge_runner_intersections"]),
        "witness_assertion_verdicts_by_check": verdicts,
    }


def _measure_hard_part_artifact(
    normalized: Mapping[str, Any],
    check_id: str,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    step_path = Path(str(normalized["step_path"]))
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-hard-part-") as scratch:
            frozen = Path(scratch).resolve(strict=True) / "artifact.step"
            _freeze_bound_artifact(
                step_path,
                frozen,
                expected_sha256=str(normalized["step_sha256"]),
                expected_size=int(normalized["step_size_bytes"]),
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            if cancel_probe is not None and cancel_probe():
                raise _MeasurementUnavailable("hard-part metrology was canceled")
            if deadline is not None and time.monotonic() >= deadline:
                raise _MeasurementUnavailable("hard-part metrology exceeded its deadline")
            shape = load_step_shape(frozen)
            if check_id in {
                COMPRESSOR_BLADE_PATTERN_CHECK_ID,
                COMPRESSOR_WHEEL_CHECK_ID,
                COMPRESSOR_BLADE_CHECK_ID,
                AXIAL_BORE_CHECK_ID,
            }:
                return _compressor_wheel_observation(
                    shape,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            if check_id in {CONNECTING_ROD_CHECK_ID, SECTION_SYMMETRY_CHECK_ID}:
                return _connecting_rod_observation(shape)
            if check_id == CRANKSHAFT_CHECK_ID:
                return _crankshaft_observation(shape)
            if check_id in {HELICAL_GEAR_CHECK_ID, PLANETARY_MESH_CHECK_ID}:
                return _gear_witness_observation(
                    normalized,
                    shape,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            if check_id in {EXHAUST_MANIFOLD_CHECK_ID, RUNNER_TOPOLOGY_CHECK_ID}:
                return _manifold_witness_observation(
                    normalized,
                    shape,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            if check_id == PUMP_VOLUTE_CHECK_ID:
                return _volute_witness_observation(
                    normalized,
                    shape,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                )
            unavailable = {
                HELICAL_GEAR_CHECK_ID: (
                    "generic STEP topology does not expose a unique pitch surface, normal "
                    "pressure angle, or helix hand without a bounded involute flank fitter"
                ),
                PLANETARY_MESH_CHECK_ID: (
                    "planetary members cannot be classified from generic STEP geometry "
                    "until tooth and pitch-axis fitting is available"
                ),
                EXHAUST_MANIFOLD_CHECK_ID: (
                    "fused swept tubes do not preserve runner centerlines, so equal-length "
                    "metrology requires a bounded medial-axis extractor"
                ),
                RUNNER_TOPOLOGY_CHECK_ID: (
                    "the intended merge boundary is not encoded in STEP, so pre-merge "
                    "pairwise intersections cannot yet be separated from the intended merge"
                ),
                PUMP_VOLUTE_CHECK_ID: (
                    "generic casing STEP does not identify the flow passage, throat section, "
                    "or cutwater without a bounded void-region segmentation pass"
                ),
            }.get(check_id)
            if unavailable is None:
                raise _MeasurementUnavailable("hard-part metrology kind is unsupported")
            raise _MeasurementUnavailable(unavailable)
    except _MeasurementUnavailable:
        raise
    except StepLoadError as exc:
        raise _MeasurementUnavailable(
            "the independently frozen STEP could not be imported for hard-part metrology"
        ) from exc


def _single_bounded_solid(shape: object, *, label: str) -> object:
    solids = list(shape.Solids())
    if len(solids) != 1:
        raise _MeasurementUnavailable(f"{label} requires exactly one imported solid")
    faces = solids[0].Faces()
    if not isinstance(faces, list) or len(faces) > MAX_FACE_COUNT:
        raise _MeasurementUnavailable(f"imported {label} exceeds the face bound")
    return solids[0]


def _compressor_wheel_observation(
    shape: object,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    solid = _single_bounded_solid(shape, label="compressor wheel metrology")
    faces = solid.Faces()
    cylinders = _radial_impeller_cylinders(solid, faces)
    bores = [item for item in cylinders if item["is_bore"] is True and item["through"] is True]
    if not bores:
        raise _MeasurementUnavailable("compressor axial through-bore was not established")
    bbox = solid.BoundingBox()
    center = (
        (float(bbox.xmin) + float(bbox.xmax)) / 2.0,
        (float(bbox.ymin) + float(bbox.ymax)) / 2.0,
        (float(bbox.zmin) + float(bbox.zmax)) / 2.0,
    )
    diagonal = math.sqrt(float(bbox.xlen) ** 2 + float(bbox.ylen) ** 2 + float(bbox.zlen) ** 2)
    axis_tolerance = max(_RADIAL_AXIS_CENTER_MINIMUM_MM, diagonal * _RADIAL_AXIS_CENTER_FRACTION)
    central = [
        item
        for item in bores
        if _radial_distance_to_axis(center, item["origin"], item["axis"]) <= axis_tolerance
    ]
    groups = _radial_axis_groups(central, tolerance=max(0.01, axis_tolerance * 0.05))
    if len(groups) != 1:
        raise _MeasurementUnavailable("compressor axial bore axis is ambiguous")
    bore = min(groups[0], key=lambda item: float(item["radius"]))
    axis = bore["axis"]
    origin = bore["origin"]
    assert isinstance(axis, tuple) and isinstance(origin, tuple)
    vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
    if not vertices:
        raise _MeasurementUnavailable("compressor wheel has no bounded vertices")
    radial_limit = max(_radial_distance_to_axis(point, origin, axis) for point in vertices)
    axial_values = [_radial_dot(_radial_sub(point, origin), axis) for point in vertices]
    axial_min, axial_max = min(axial_values), max(axial_values)
    if radial_limit <= 0.0 or axial_max <= axial_min:
        raise _MeasurementUnavailable("compressor wheel envelope is degenerate")
    material = _radial_impeller_material_classifier(solid)
    basis_u, basis_v = _radial_plane_basis(axis)
    axis_offset = _radial_sub(origin, _radial_scale(axis, _radial_dot(origin, axis)))

    observations: list[tuple[int, float, float, list[float], list[float]]] = []
    for axial_fraction in (0.7,):
        axial = axial_min + (axial_max - axial_min) * axial_fraction
        section_center = _radial_add(
            axis_offset, _radial_scale(axis, _radial_dot(origin, axis) + axial)
        )
        for radial_fraction in (0.5, 0.65, 0.75, 0.85, 0.94):
            if cancel_probe is not None and cancel_probe():
                raise _MeasurementUnavailable("compressor blade metrology was canceled")
            if deadline is not None and time.monotonic() >= deadline:
                raise _MeasurementUnavailable("compressor blade metrology exceeded its deadline")
            radius = radial_limit * radial_fraction
            try:
                centers, widths = _radial_impeller_angular_intervals(
                    material,
                    section_center=section_center,
                    basis_u=basis_u,
                    basis_v=basis_v,
                    radius=radius,
                    cancel_probe=cancel_probe,
                    deadline=deadline,
                    sample_count=360,
                )
            except _MeasurementUnavailable:
                continue
            observations.append((len(centers), radius, axial, centers, widths))
    if not observations:
        raise _MeasurementUnavailable("no bounded compressor blade section was established")
    total_count = max(item[0] for item in observations)
    outer_candidates = [item for item in observations if item[0] == total_count]
    outer = max(outer_candidates, key=lambda item: item[1])
    same_section = [item for item in observations if abs(item[2] - outer[2]) <= 1.0e-8]
    inner_counts = sorted({item[0] for item in same_section if item[0] < total_count})
    main_count = inner_counts[-1] if inner_counts else total_count
    splitter_count = total_count - main_count
    main_probe = max(
        (item for item in same_section if item[0] == main_count),
        key=lambda item: item[1],
        default=outer,
    )

    def angular_distance(first: float, second: float) -> float:
        return abs((first - second + math.pi) % math.tau - math.pi)

    if splitter_count == main_count and total_count == 2 * main_count:
        start_index = min(
            range(total_count),
            key=lambda start: sum(
                angular_distance(
                    main_probe[3][index],
                    outer[3][(start + 2 * index) % total_count],
                )
                for index in range(main_count)
            ),
        )
        main_flags = [(index - start_index) % 2 == 0 for index in range(total_count)]
    else:
        main_flags = [
            min(angular_distance(angle, main) for main in main_probe[3])
            <= math.pi / max(8.0, total_count * 2.0)
            for angle in outer[3]
        ]
    alternating = (
        splitter_count > 0
        and sum(main_flags) == main_count
        and all(
            flag != main_flags[(index + 1) % len(main_flags)]
            for index, flag in enumerate(main_flags)
        )
    )
    spacings = [
        math.degrees((outer[3][(index + 1) % total_count] - outer[3][index]) % math.tau)
        for index in range(total_count)
    ]
    outer_pair_candidates = sorted(
        (item for item in same_section if item[0] == total_count),
        key=lambda item: item[1],
    )
    if len(outer_pair_candidates) < 2:
        raise _MeasurementUnavailable("compressor tip sweep needs two radial blade sections")
    lower, upper = outer_pair_candidates[-2:]
    radial_delta = upper[1] - lower[1]
    if radial_delta <= _RADIAL_POINT_TOLERANCE_MM:
        raise _MeasurementUnavailable("compressor tip sweep radial baseline is degenerate")
    backsweep_angles: list[float] = []
    for upper_angle in upper[3]:
        lower_angle = min(lower[3], key=lambda angle: angular_distance(angle, upper_angle))
        angular_delta = (upper_angle - lower_angle + math.pi) % math.tau - math.pi
        backsweep_angles.append(
            abs(math.degrees(math.atan2((upper[1] + lower[1]) * 0.5 * angular_delta, radial_delta)))
        )
    return {
        "axis": {"direction": [round(value, 9) for value in axis]},
        "total_blade_count": total_count,
        "main_blade_count": main_count,
        "splitter_blade_count": splitter_count,
        "alternating_main_splitter": alternating,
        "angular_spacings_deg": [round(value, 6) for value in spacings],
        "tip_backsweep_angles_deg": [round(value, 6) for value in backsweep_angles],
        "exducer_diameter_mm": round(2.0 * radial_limit, 6),
        "bore_diameter_mm": round(2.0 * float(bore["radius"]), 6),
        "bore_through": bool(bore["through"]),
    }


def _connecting_rod_observation(shape: object) -> dict[str, Any]:
    solid = _single_bounded_solid(shape, label="connecting rod metrology")
    cylinders = _radial_impeller_cylinders(solid, solid.Faces())
    bores = [item for item in cylinders if item["is_bore"] is True and item["through"] is True]
    groups = _radial_axis_groups(bores, tolerance=0.02)
    if len(groups) != 2:
        raise _MeasurementUnavailable(
            "connecting rod requires exactly two distinct through-bore axes"
        )
    bore_items = [min(group, key=lambda item: float(item["radius"])) for group in groups]
    if abs(_radial_dot(bore_items[0]["axis"], bore_items[1]["axis"])) < 1.0 - 1.0e-8:
        raise _MeasurementUnavailable("connecting rod bore axes are not parallel")
    axis = bore_items[0]["axis"]
    section_axial = (
        sum(sum(float(value) for value in item["bounds"]) / 2.0 for item in bore_items) / 2.0
    )
    first_center = _radial_add(
        _radial_sub(
            bore_items[0]["origin"],
            _radial_scale(axis, _radial_dot(bore_items[0]["origin"], axis)),
        ),
        _radial_scale(axis, section_axial),
    )
    second_center = _radial_add(
        _radial_sub(
            bore_items[1]["origin"],
            _radial_scale(axis, _radial_dot(bore_items[1]["origin"], axis)),
        ),
        _radial_scale(axis, section_axial),
    )
    longitudinal_vector = _radial_sub(second_center, first_center)
    center_distance = math.sqrt(_radial_dot(longitudinal_vector, longitudinal_vector))
    if center_distance <= _RADIAL_POINT_TOLERANCE_MM:
        raise _MeasurementUnavailable("connecting rod bore centers are coincident")
    longitudinal = _radial_scale(longitudinal_vector, 1.0 / center_distance)
    symmetry_normal = _radial_canonical_axis(_cross(longitudinal, axis))
    midpoint = _radial_scale(_radial_add(first_center, second_center), 0.5)
    material = _radial_impeller_material_classifier(solid)
    bbox = solid.BoundingBox()
    scan_limit = math.sqrt(float(bbox.xlen) ** 2 + float(bbox.ylen) ** 2 + float(bbox.zlen) ** 2)

    def centered_material_width(
        point: tuple[float, float, float], direction: tuple[float, float, float]
    ) -> float | None:
        if not material(point):
            return None
        step = scan_limit / 512.0
        bounds: list[float] = []
        for sign in (-1.0, 1.0):
            occupied = 0.0
            while occupied < scan_limit and material(
                _radial_add(point, _radial_scale(direction, sign * (occupied + step)))
            ):
                occupied += step
            if occupied >= scan_limit:
                return None
            void = occupied + step
            for _index in range(40):
                candidate = (occupied + void) / 2.0
                if material(_radial_add(point, _radial_scale(direction, sign * candidate))):
                    occupied = candidate
                else:
                    void = candidate
            bounds.append((occupied + void) / 2.0)
        return sum(bounds)

    web_widths: list[float] = []
    flange_ratios: list[float] = []
    axial_values = [
        _radial_dot(_radial_point(vertex.Center()), axis) for vertex in solid.Vertices()
    ]
    axial_half_span = (max(axial_values) - min(axial_values)) * 0.35
    for fraction in (0.25, 0.4, 0.5, 0.6, 0.75):
        centerline = _radial_add(
            first_center, _radial_scale(longitudinal, center_distance * fraction)
        )
        central_width = centered_material_width(centerline, symmetry_normal)
        if central_width is None:
            continue
        web_widths.append(central_width)
        flange_widths = [
            centered_material_width(
                _radial_add(centerline, _radial_scale(axis, offset)), symmetry_normal
            )
            for offset in (-axial_half_span, axial_half_span)
        ]
        finite_flange = [value for value in flange_widths if value is not None]
        if finite_flange:
            flange_ratios.append(max(finite_flange) / central_width)
    if not web_widths:
        raise _MeasurementUnavailable("connecting rod shank web could not be sectioned")
    section_type = "i_beam" if flange_ratios and max(flange_ratios) >= 1.2 else "other"

    vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
    plane_origin = midpoint
    maximum_asymmetry = 0.0
    try:
        import cadquery as cq

        for point in vertices[:4096]:
            signed = _radial_dot(_radial_sub(point, plane_origin), symmetry_normal)
            reflected = _radial_sub(point, _radial_scale(symmetry_normal, 2.0 * signed))
            distance = float(solid.distance(cq.Vertex.makeVertex(*reflected)))
            maximum_asymmetry = max(maximum_asymmetry, distance)
    except Exception as exc:
        raise _MeasurementUnavailable(
            "connecting rod symmetry distance could not be evaluated"
        ) from exc
    radii = sorted((float(item["radius"]) for item in bore_items), reverse=True)
    return {
        "bore_center_distance_mm": round(center_distance, 6),
        "big_end_bore_diameter_mm": round(2.0 * radii[0], 6),
        "small_end_bore_diameter_mm": round(2.0 * radii[1], 6),
        "section_type": section_type,
        "minimum_web_thickness_mm": round(min(web_widths), 6),
        "longitudinal_mirror_symmetric": maximum_asymmetry <= 1.0e-5,
        "maximum_asymmetry_mm": round(maximum_asymmetry, 6),
    }


def _crankshaft_observation(shape: object) -> dict[str, Any]:
    solid = _single_bounded_solid(shape, label="crankshaft metrology")
    cylinders = [
        item
        for item in _radial_impeller_cylinders(solid, solid.Faces())
        if item["is_outer"] is True
    ]
    if not cylinders:
        raise _MeasurementUnavailable("crankshaft has no complete outer journal cylinders")
    parallel_groups: list[list[dict[str, Any]]] = []
    for cylinder in cylinders:
        for group in parallel_groups:
            if abs(_radial_dot(cylinder["axis"], group[0]["axis"])) >= 1.0 - 1.0e-8:
                group.append(cylinder)
                break
        else:
            parallel_groups.append([cylinder])
    family = max(parallel_groups, key=len)
    axis = family[0]["axis"]
    line_groups = _radial_axis_groups(family, tolerance=0.02)
    main_group = max(line_groups, key=len)
    main_axis_item = main_group[0]
    main_origin = main_axis_item["origin"]
    main_radius_counts: dict[float, int] = {}
    for item in main_group:
        radius = round(float(item["radius"]), 5)
        main_radius_counts[radius] = main_radius_counts.get(radius, 0) + 1
    main_radius = max(main_radius_counts, key=main_radius_counts.get)
    mains = [item for item in main_group if abs(float(item["radius"]) - main_radius) <= 1.0e-4]
    rods = [
        item
        for group in line_groups
        if group is not main_group
        for item in group
        if _radial_distance_to_axis(item["origin"], main_origin, axis) > 0.02
    ]
    if not mains or not rods:
        raise _MeasurementUnavailable("main and offset rod journals were not both established")
    mains.sort(key=lambda item: sum(item["bounds"]) / 2.0)
    rods.sort(key=lambda item: sum(item["bounds"]) / 2.0)
    basis_u, basis_v = _radial_plane_basis(axis)
    offsets: list[float] = []
    phases: list[float] = []
    for rod in rods:
        projected = _radial_sub(
            _radial_sub(rod["origin"], main_origin),
            _radial_scale(axis, _radial_dot(_radial_sub(rod["origin"], main_origin), axis)),
        )
        offsets.append(math.sqrt(_radial_dot(projected, projected)))
        phases.append(
            math.degrees(
                math.atan2(_radial_dot(projected, basis_v), _radial_dot(projected, basis_u))
            )
            % 360.0
        )
    vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
    journal_envelope = max(float(item["radius"]) for item in mains)
    counterweight_hits = 0
    for rod in rods:
        lower, upper = sorted(float(value) for value in rod["bounds"])
        width = upper - lower
        nearby = [
            point
            for point in vertices
            if lower - width <= _radial_dot(_radial_sub(point, main_origin), axis) <= upper + width
            and _radial_distance_to_axis(point, main_origin, axis) > journal_envelope * 1.25
        ]
        if nearby:
            counterweight_hits += 1
    return {
        "main_journal_count": len(mains),
        "rod_journal_count": len(rods),
        "main_journal_diameters_mm": [round(2.0 * float(item["radius"]), 6) for item in mains],
        "rod_journal_diameters_mm": [round(2.0 * float(item["radius"]), 6) for item in rods],
        "crank_throw_offsets_mm": [round(value, 6) for value in offsets],
        "rod_journal_phase_angles_deg": [round(value, 6) for value in phases],
        "counterweights_present": counterweight_hits == len(rods),
    }


def _measure_radial_impeller_artifact(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    return _measure_radial_impeller_step(
        Path(str(normalized["step_path"])),
        expected_sha256=str(normalized["step_sha256"]),
        expected_size=int(normalized["step_size_bytes"]),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def _measure_radial_impeller_step(
    step_path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    _radial_impeller_checkpoint(cancel_probe, deadline)
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-radial-impeller-") as scratch:
            frozen = Path(scratch).resolve(strict=True) / "artifact.step"
            _freeze_bound_artifact(
                step_path,
                frozen,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            shape = load_step_shape(frozen)
            _radial_impeller_checkpoint(cancel_probe, deadline)
            return _radial_impeller_observation(
                shape,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
    except _MeasurementUnavailable:
        raise
    except StepLoadError as exc:
        raise _MeasurementUnavailable(
            "the independently frozen STEP could not be imported for impeller metrology"
        ) from exc


def _radial_impeller_checkpoint(
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> None:
    if cancel_probe is not None and cancel_probe():
        raise _MeasurementUnavailable("radial impeller metrology was canceled")
    if deadline is not None and time.monotonic() >= deadline:
        raise _MeasurementUnavailable("radial impeller metrology exceeded its deadline")


def _radial_impeller_observation(
    shape: object,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    solids = list(shape.Solids())
    if len(solids) != 1:
        raise _MeasurementUnavailable(
            "radial impeller metrology requires exactly one imported solid"
        )
    solid = solids[0]
    faces = solid.Faces()
    if not isinstance(faces, list) or len(faces) > MAX_FACE_COUNT:
        raise _MeasurementUnavailable("imported radial impeller exceeds the face bound")
    vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
    if not vertices:
        raise _MeasurementUnavailable("radial impeller has no bounded vertices")
    cylinders = _radial_impeller_cylinders(solid, faces)
    bores = [item for item in cylinders if item["is_bore"] is True]
    if not bores:
        raise _MeasurementUnavailable("the central impeller bore axis is absent")
    bbox = solid.BoundingBox()
    bbox_center = (
        (float(bbox.xmin) + float(bbox.xmax)) / 2.0,
        (float(bbox.ymin) + float(bbox.ymax)) / 2.0,
        (float(bbox.zmin) + float(bbox.zmax)) / 2.0,
    )
    diagonal = math.sqrt(float(bbox.xlen) ** 2 + float(bbox.ylen) ** 2 + float(bbox.zlen) ** 2)
    central_tolerance = max(
        _RADIAL_AXIS_CENTER_MINIMUM_MM,
        diagonal * _RADIAL_AXIS_CENTER_FRACTION,
    )
    central_bores = [
        item
        for item in bores
        if _radial_distance_to_axis(bbox_center, item["origin"], item["axis"]) <= central_tolerance
    ]
    bore_groups = _radial_axis_groups(
        central_bores,
        tolerance=max(0.01, central_tolerance * 0.05),
    )
    if len(bore_groups) != 1:
        raise _MeasurementUnavailable("the central impeller bore axis is ambiguous")
    bore = min(bore_groups[0], key=lambda item: float(item["radius"]))
    axis = bore["axis"]
    origin = bore["origin"]
    assert isinstance(axis, tuple) and isinstance(origin, tuple)

    external = [
        item
        for item in cylinders
        if item["is_outer"] is True
        and abs(_radial_dot(axis, item["axis"])) >= 1.0 - 1.0e-8
        and _radial_distance_to_axis(item["origin"], origin, axis)
        <= max(0.01, central_tolerance * 0.05)
    ]
    if len(external) != 2:
        raise _MeasurementUnavailable(
            "distinct coaxial back-plate and hub cylinders could not be established"
        )
    plate = max(external, key=lambda item: float(item["radius"]))
    hub = min(external, key=lambda item: float(item["radius"]))
    if float(plate["radius"]) <= float(hub["radius"]):
        raise _MeasurementUnavailable("the back plate does not extend beyond the hub")
    shared_boundaries = [
        plate_value
        for plate_value in plate["bounds"]
        for hub_value in hub["bounds"]
        if abs(plate_value - hub_value) <= _TOPOLOGY_MATCH_TOLERANCE_MM
    ]
    if len(shared_boundaries) != 1:
        raise _MeasurementUnavailable(
            "the hub and back plate do not establish one shared front-face plane"
        )
    plate_front = shared_boundaries[0]
    plate_rear = (
        plate["bounds"][1]
        if abs(plate["bounds"][0] - plate_front) <= _TOPOLOGY_MATCH_TOLERANCE_MM
        else plate["bounds"][0]
    )
    hub_top = (
        hub["bounds"][1]
        if abs(hub["bounds"][0] - plate_front) <= _TOPOLOGY_MATCH_TOLERANCE_MM
        else hub["bounds"][0]
    )
    plate_direction = plate_front - plate_rear
    hub_direction = hub_top - plate_front
    if plate_direction * hub_direction <= 0.0:
        raise _MeasurementUnavailable("the hub does not rise from the back-plate front face")
    rise_sign = 1.0 if plate_direction > 0.0 else -1.0
    up_axis = _radial_scale(axis, rise_sign)
    plate_rear_up = rise_sign * plate_rear
    plate_front_up = rise_sign * plate_front
    hub_top_up = rise_sign * hub_top
    plate_thickness = plate_front_up - plate_rear_up
    hub_height = hub_top_up - plate_rear_up
    if plate_thickness <= 0.0 or hub_height <= plate_thickness:
        raise _MeasurementUnavailable("impeller axial plate-and-hub composition is invalid")

    hub_radius = float(hub["radius"])
    plate_radius = float(plate["radius"])
    blade_vertices = [
        point
        for point in vertices
        if _radial_distance_to_axis(point, origin, axis) > hub_radius + 0.01
        and _radial_distance_to_axis(point, origin, axis) < plate_radius - 0.01
        and _radial_dot(point, up_axis) >= plate_front_up - 0.01
    ]
    if not blade_vertices:
        raise _MeasurementUnavailable(
            "no elevated blade vertices were distinct from the back plate and hub"
        )
    blade_axial_values = [_radial_dot(point, up_axis) for point in blade_vertices]
    blade_base = min(blade_axial_values)
    blade_top = max(blade_axial_values)
    blade_height = blade_top - blade_base
    if blade_height <= _RADIAL_POINT_TOLERANCE_MM:
        raise _MeasurementUnavailable("impeller blades have no positive axial height")
    blades_on_front_face = abs(blade_base - plate_front_up) <= 0.01
    blade_radial_values = [
        _radial_distance_to_axis(point, origin, axis) for point in blade_vertices
    ]
    probe_radius = (min(blade_radial_values) + max(blade_radial_values)) / 2.0
    if not hub_radius < probe_radius < plate_radius:
        raise _MeasurementUnavailable("no bounded radial blade probe could be placed")
    section_axial = (blade_base + blade_top) / 2.0
    section_center = _radial_add(
        _radial_scale(up_axis, section_axial),
        _radial_sub(origin, _radial_scale(axis, _radial_dot(origin, axis))),
    )
    basis_u, basis_v = _radial_plane_basis(axis)
    material = _radial_impeller_material_classifier(solid)
    centers, blade_thicknesses = _radial_impeller_angular_intervals(
        material,
        section_center=section_center,
        basis_u=basis_u,
        basis_v=basis_v,
        radius=probe_radius,
        cancel_probe=cancel_probe,
        deadline=deadline,
    )
    if len(centers) < 2:
        raise _MeasurementUnavailable("fewer than two elevated blades establish no radial pattern")
    angular_spacings = [
        math.degrees((centers[(index + 1) % len(centers)] - centers[index]) % math.tau)
        for index in range(len(centers))
    ]
    inner_radii: list[float] = []
    outer_radii: list[float] = []
    for center_angle in centers:
        _radial_impeller_checkpoint(cancel_probe, deadline)
        inner_radius, outer_radius = _radial_impeller_radial_interval(
            material,
            section_center=section_center,
            basis_u=basis_u,
            basis_v=basis_v,
            angle=center_angle,
            probe_radius=probe_radius,
            radial_limit=plate_radius * 1.02,
        )
        inner_radii.append(inner_radius)
        outer_radii.append(outer_radius)

    return {
        "axis": {
            "direction": [round(value, 9) for value in up_axis],
            "origin_mm": [round(value, 9) for value in origin],
        },
        "back_plate_outside_diameter_mm": round(2.0 * plate_radius, 6),
        "back_plate_thickness_mm": round(plate_thickness, 6),
        "hub_diameter_mm": round(2.0 * hub_radius, 6),
        "hub_height_mm": round(hub_height, 6),
        "bore_diameter_mm": round(2.0 * float(bore["radius"]), 6),
        "bore_through": bool(bore["through"]),
        "blade_count": len(centers),
        "angular_spacings_deg": [round(value, 6) for value in angular_spacings],
        "blade_thicknesses_mm": [round(value, 6) for value in blade_thicknesses],
        "inner_radii_mm": [round(value, 6) for value in inner_radii],
        "outer_radii_mm": [round(value, 6) for value in outer_radii],
        "blade_height_mm": round(blade_height, 6),
        "blades_on_front_face": blades_on_front_face,
        "axial_composition_mm": {
            "back_plate_rear": round(plate_rear_up, 6),
            "back_plate_front": round(plate_front_up, 6),
            "blade_base": round(blade_base, 6),
            "blade_top": round(blade_top, 6),
            "hub_top": round(hub_top_up, 6),
        },
        "radial_probe_mm": round(probe_radius, 6),
    }


def _radial_impeller_cylinders(
    solid: object,
    faces: Sequence[object],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    material = _radial_impeller_material_classifier(solid)
    for face in faces:
        if face.geomType() != "CYLINDER":
            continue
        try:
            cylinder = face._geomAdaptor().Cylinder()
            raw_axis = cylinder.Axis()
            raw_origin = raw_axis.Location()
            raw_direction = raw_axis.Direction()
            origin = (
                float(raw_origin.X()),
                float(raw_origin.Y()),
                float(raw_origin.Z()),
            )
            axis = _radial_canonical_axis(
                (
                    float(raw_direction.X()),
                    float(raw_direction.Y()),
                    float(raw_direction.Z()),
                )
            )
            radius = float(cylinder.Radius())
            face_vertices = [_radial_point(vertex.Center()) for vertex in face.Vertices()]
        except Exception:
            continue
        if not math.isfinite(radius) or radius <= 0.0 or not face_vertices:
            continue
        axial_values = [_radial_dot(_radial_sub(point, origin), axis) for point in face_vertices]
        axial_min, axial_max = min(axial_values), max(axial_values)
        length = axial_max - axial_min
        if length <= _RADIAL_POINT_TOLERANCE_MM:
            continue
        axial_mid = (axial_min + axial_max) / 2.0
        lower_point = _radial_add(
            origin,
            _radial_scale(axis, axial_min - min(0.05, length * 0.01)),
        )
        upper_point = _radial_add(
            origin,
            _radial_scale(axis, axial_max + min(0.05, length * 0.01)),
        )
        adjacent_material = (material(lower_point), material(upper_point))
        candidates.append(
            {
                "origin": origin,
                "axis": axis,
                "radius": radius,
                "bounds": (
                    _radial_dot(
                        _radial_add(origin, _radial_scale(axis, axial_min)),
                        axis,
                    ),
                    _radial_dot(
                        _radial_add(origin, _radial_scale(axis, axial_max)),
                        axis,
                    ),
                ),
                "length": length,
                "is_bore": _radial_is_complete_bore(
                    solid,
                    origin=origin,
                    axis=axis,
                    radius=radius,
                    axial_position=axial_mid,
                ),
                "is_outer": _stepped_is_complete_outer_cylinder(
                    solid,
                    origin=origin,
                    axis=axis,
                    radius=radius,
                    axial_position=axial_mid,
                ),
                "through": not any(adjacent_material),
            }
        )
    unique: dict[tuple[float, ...], dict[str, Any]] = {}
    for candidate in candidates:
        unique.setdefault(
            (
                *(round(value, 7) for value in candidate["axis"]),
                round(float(candidate["radius"]), 6),
                *(round(value, 6) for value in candidate["bounds"]),
            ),
            candidate,
        )
    return list(unique.values())


def _radial_impeller_material_classifier(
    solid: object,
) -> Callable[[tuple[float, float, float]], bool]:
    try:
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON
        from OCP.gp import gp_Pnt

        classifier = BRepClass3d_SolidClassifier(solid.wrapped)
    except Exception as exc:
        raise _MeasurementUnavailable(
            "impeller material classifier could not inspect the imported solid"
        ) from exc

    def material(point: tuple[float, float, float]) -> bool:
        classifier.Perform(gp_Pnt(*point), _RADIAL_POINT_TOLERANCE_MM)
        return classifier.State() in {TopAbs_IN, TopAbs_ON}

    return material


def _radial_impeller_polar_point(
    section_center: tuple[float, float, float],
    basis_u: tuple[float, float, float],
    basis_v: tuple[float, float, float],
    radius: float,
    angle: float,
) -> tuple[float, float, float]:
    radial = _radial_add(
        _radial_scale(basis_u, radius * math.cos(angle)),
        _radial_scale(basis_v, radius * math.sin(angle)),
    )
    return _radial_add(section_center, radial)


def _radial_impeller_transition(
    material_at: Callable[[float], bool],
    lower: float,
    upper: float,
    *,
    lower_material: bool,
) -> float:
    for _index in range(40):
        midpoint = (lower + upper) / 2.0
        if material_at(midpoint) is lower_material:
            lower = midpoint
        else:
            upper = midpoint
    return (lower + upper) / 2.0


def _radial_impeller_angular_intervals(
    material: Callable[[tuple[float, float, float]], bool],
    *,
    section_center: tuple[float, float, float],
    basis_u: tuple[float, float, float],
    basis_v: tuple[float, float, float],
    radius: float,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
    sample_count: int = 1_440,
) -> tuple[list[float], list[float]]:
    step = math.tau / sample_count

    def material_at(angle: float) -> bool:
        return material(
            _radial_impeller_polar_point(
                section_center,
                basis_u,
                basis_v,
                radius,
                angle,
            )
        )

    occupied: list[bool] = []
    for index in range(sample_count):
        if index % 90 == 0:
            _radial_impeller_checkpoint(cancel_probe, deadline)
        occupied.append(material_at(index * step))
    starts = [
        index
        for index, value in enumerate(occupied)
        if value and not occupied[(index - 1) % sample_count]
    ]
    if not 2 <= len(starts) <= 128:
        raise _MeasurementUnavailable(
            "the elevated annulus does not establish a bounded blade count"
        )
    observations: list[tuple[float, float]] = []
    for start in starts:
        length = 1
        while length < sample_count and occupied[(start + length) % sample_count]:
            length += 1
        if length >= sample_count:
            raise _MeasurementUnavailable("the elevated annulus is fully occupied")
        start_boundary = _radial_impeller_transition(
            material_at,
            (start - 1) * step,
            start * step,
            lower_material=False,
        )
        end_boundary = _radial_impeller_transition(
            material_at,
            (start + length - 1) * step,
            (start + length) * step,
            lower_material=True,
        )
        angular_width = end_boundary - start_boundary
        center = (start_boundary + angular_width / 2.0) % math.tau
        chord_width = 2.0 * radius * math.sin(angular_width / 2.0)
        observations.append((center, chord_width))
    observations.sort(key=lambda item: item[0])
    return (
        [item[0] for item in observations],
        [item[1] for item in observations],
    )


def _radial_impeller_radial_interval(
    material: Callable[[tuple[float, float, float]], bool],
    *,
    section_center: tuple[float, float, float],
    basis_u: tuple[float, float, float],
    basis_v: tuple[float, float, float],
    angle: float,
    probe_radius: float,
    radial_limit: float,
) -> tuple[float, float]:
    def material_at(radius: float) -> bool:
        return material(
            _radial_impeller_polar_point(
                section_center,
                basis_u,
                basis_v,
                radius,
                angle,
            )
        )

    if not material_at(probe_radius):
        raise _MeasurementUnavailable("a measured blade center is not materially occupied")
    step = radial_limit / 512.0
    inner_material = probe_radius
    while inner_material > 0.0 and material_at(max(0.0, inner_material - step)):
        inner_material -= step
    inner_void = max(0.0, inner_material - step)
    if inner_void <= 0.0 and material_at(0.0):
        raise _MeasurementUnavailable("the elevated radial feature is not distinct from the hub")
    outer_material = probe_radius
    while outer_material < radial_limit and material_at(min(radial_limit, outer_material + step)):
        outer_material += step
    outer_void = min(radial_limit, outer_material + step)
    if outer_void >= radial_limit and material_at(radial_limit):
        raise _MeasurementUnavailable("a blade extends beyond the bounded radial probe")
    inner = _radial_impeller_transition(
        material_at,
        inner_void,
        inner_material,
        lower_material=False,
    )
    outer = _radial_impeller_transition(
        material_at,
        outer_material,
        outer_void,
        lower_material=True,
    )
    return inner, outer


def _measure_open_top_enclosure_artifact(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    return _measure_open_top_enclosure_step(
        Path(str(normalized["step_path"])),
        expected_sha256=str(normalized["step_sha256"]),
        expected_size=int(normalized["step_size_bytes"]),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def _measure_open_top_enclosure_step(
    step_path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    _open_top_enclosure_checkpoint(cancel_probe, deadline)
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-open-top-enclosure-") as scratch:
            frozen = Path(scratch).resolve(strict=True) / "artifact.step"
            _freeze_bound_artifact(
                step_path,
                frozen,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            shape = load_step_shape(frozen)
            _open_top_enclosure_checkpoint(cancel_probe, deadline)
            return _open_top_enclosure_observation(shape)
    except _MeasurementUnavailable:
        raise
    except StepLoadError as exc:
        raise _MeasurementUnavailable(
            "the independently frozen STEP could not be imported for enclosure metrology"
        ) from exc


def _open_top_enclosure_checkpoint(
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> None:
    if cancel_probe is not None and cancel_probe():
        raise _MeasurementUnavailable("open-top enclosure metrology was canceled")
    if deadline is not None and time.monotonic() >= deadline:
        raise _MeasurementUnavailable("open-top enclosure metrology exceeded its deadline")


def _open_top_enclosure_observation(shape: object) -> dict[str, Any]:
    solids = list(shape.Solids())
    if len(solids) != 1:
        raise _MeasurementUnavailable(
            "open-top enclosure metrology requires exactly one imported solid"
        )
    solid = solids[0]
    faces = solid.Faces()
    if not isinstance(faces, list) or len(faces) > MAX_FACE_COUNT:
        raise _MeasurementUnavailable("imported enclosure exceeds the face bound")
    cylinders = _open_top_enclosure_cylinders(solid, faces)
    outer_cylinders = [item for item in cylinders if item["is_outer"] is True]
    pilot_cylinders = [item for item in cylinders if item["is_bore"] is True]
    pairs: list[dict[str, Any]] = []
    used_pilots: set[int] = set()
    for outer in outer_cylinders:
        matches: list[tuple[int, dict[str, Any], float]] = []
        for index, pilot in enumerate(pilot_cylinders):
            if (
                abs(_radial_dot(outer["axis"], pilot["axis"])) < 1.0 - 1.0e-8
                or _radial_distance_to_axis(
                    pilot["origin"],
                    outer["origin"],
                    outer["axis"],
                )
                > 0.01
                or float(pilot["diameter"]) >= float(outer["diameter"])
            ):
                continue
            shared = [
                outer_value
                for outer_value in outer["bounds"]
                for pilot_value in pilot["bounds"]
                if abs(outer_value - pilot_value) <= _TOPOLOGY_MATCH_TOLERANCE_MM
            ]
            if len(shared) == 1:
                matches.append((index, pilot, shared[0]))
        if len(matches) > 1:
            raise _MeasurementUnavailable("multiple pilot bores match one enclosure boss axis")
        if not matches:
            continue
        index, pilot, shared = matches[0]
        if index in used_pilots:
            raise _MeasurementUnavailable("one pilot bore matches multiple enclosure bosses")
        used_pilots.add(index)
        floor_boundary = (
            outer["bounds"][1]
            if abs(outer["bounds"][0] - shared) <= _TOPOLOGY_MATCH_TOLERANCE_MM
            else outer["bounds"][0]
        )
        pairs.append(
            {
                "outer": outer,
                "pilot": pilot,
                "boss_top": shared,
                "boss_floor": floor_boundary,
            }
        )
    if len(pairs) < 2:
        raise _MeasurementUnavailable(
            "fewer than two coaxial boss-and-pilot features establish no enclosure axis"
        )
    vertical_axis = pairs[0]["outer"]["axis"]
    if any(
        abs(_radial_dot(vertical_axis, pair["outer"]["axis"])) < 1.0 - 1.0e-8 for pair in pairs[1:]
    ):
        raise _MeasurementUnavailable("boss-and-pilot features do not establish one enclosure axis")
    rise_signs = {1 if pair["boss_top"] > pair["boss_floor"] else -1 for pair in pairs}
    if len(rise_signs) != 1:
        raise _MeasurementUnavailable(
            "boss-and-pilot features disagree about the enclosure floor direction"
        )
    rise_sign = rise_signs.pop()
    up_axis = _radial_scale(vertical_axis, float(rise_sign))
    floor_coordinates = [rise_sign * float(pair["boss_floor"]) for pair in pairs]
    floor_coordinate = sum(floor_coordinates) / len(floor_coordinates)
    if max(floor_coordinates) - min(floor_coordinates) > 0.01:
        raise _MeasurementUnavailable("boss bases do not establish one inside-floor plane")

    all_vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
    if not all_vertices:
        raise _MeasurementUnavailable("open-top enclosure has no bounded vertices")
    axial_values = [_radial_dot(point, up_axis) for point in all_vertices]
    bottom_coordinate, top_coordinate = min(axial_values), max(axial_values)
    bottom_thickness = floor_coordinate - bottom_coordinate
    if (
        bottom_thickness <= _RADIAL_POINT_TOLERANCE_MM
        or floor_coordinate >= top_coordinate - _RADIAL_POINT_TOLERANCE_MM
    ):
        raise _MeasurementUnavailable(
            "boss bases do not establish a positive enclosure bottom thickness"
        )

    # The runner's minimum-wall estimate is intentionally artifact-global; on this
    # enclosure the boss-to-pilot annulus can be thinner than every planar wall.
    # Pair the cavity planes directly so a valid boss cannot rewrite wall thickness.
    planar_groups: list[dict[str, Any]] = []
    floor_plane_found = False
    for face in faces:
        if face.geomType() != "PLANE":
            continue
        try:
            plane = face._geomAdaptor()
            direction = plane.Axis().Direction()
            normal = _radial_canonical_axis(
                (
                    float(direction.X()),
                    float(direction.Y()),
                    float(direction.Z()),
                )
            )
            center = _radial_point(face.Center())
        except Exception:
            continue
        if abs(_radial_dot(normal, up_axis)) >= 1.0 - 1.0e-8:
            if abs(_radial_dot(center, up_axis) - floor_coordinate) <= _TOPOLOGY_MATCH_TOLERANCE_MM:
                floor_plane_found = True
            continue
        if abs(_radial_dot(normal, up_axis)) > 1.0e-8:
            continue
        coordinate = _radial_dot(center, normal)
        for group in planar_groups:
            if abs(_radial_dot(normal, group["normal"])) >= 1.0 - 1.0e-8:
                group["coordinates"].append(coordinate)
                break
        else:
            planar_groups.append({"normal": normal, "coordinates": [coordinate]})
    if not floor_plane_found:
        raise _MeasurementUnavailable(
            "boss bases are not bound to an independently observed inside-floor plane"
        )
    if (
        len(planar_groups) != 2
        or abs(_radial_dot(planar_groups[0]["normal"], planar_groups[1]["normal"])) > 1.0e-8
    ):
        raise _MeasurementUnavailable(
            "exactly two orthogonal side-wall directions could not be established"
        )

    side_axes: list[dict[str, Any]] = []
    side_thicknesses: list[float] = []
    for group in planar_groups:
        normal = group["normal"]
        projected = [_radial_dot(point, normal) for point in all_vertices]
        outer_min, outer_max = min(projected), max(projected)
        levels = _orthogonal_bracket_coordinate_levels(group["coordinates"])
        inner_levels = [
            value
            for value in levels
            if value > outer_min + _TOPOLOGY_MATCH_TOLERANCE_MM
            and value < outer_max - _TOPOLOGY_MATCH_TOLERANCE_MM
        ]
        if len(inner_levels) < 2:
            raise _MeasurementUnavailable("side-wall inner and outer planes could not be separated")
        inner_min, inner_max = min(inner_levels), max(inner_levels)
        if inner_min >= inner_max - _TOPOLOGY_MATCH_TOLERANCE_MM:
            raise _MeasurementUnavailable("the enclosure cavity has no positive width")
        side_thicknesses.extend((inner_min - outer_min, outer_max - inner_max))
        side_axes.append(
            {
                "axis": normal,
                "outer": (outer_min, outer_max),
                "inner": (inner_min, inner_max),
            }
        )
    if any(value <= _RADIAL_POINT_TOLERANCE_MM for value in side_thicknesses):
        raise _MeasurementUnavailable("an enclosure side wall has no positive thickness")

    minimum_feature = min(*side_thicknesses, bottom_thickness)
    probe_offset = max(0.01, min(0.1, minimum_feature * 0.05))
    first_axis, second_axis = side_axes
    first_inner = first_axis["inner"]
    second_inner = second_axis["inner"]
    fractions = (0.1, 0.3, 0.5, 0.7, 0.9)
    aperture_points = [
        _open_top_enclosure_point(
            up_axis,
            first_axis["axis"],
            second_axis["axis"],
            top_coordinate - probe_offset,
            first_inner[0] + (first_inner[1] - first_inner[0]) * first_fraction,
            second_inner[0] + (second_inner[1] - second_inner[0]) * second_fraction,
        )
        for first_fraction in fractions
        for second_fraction in fractions
    ]
    exterior_points = [
        _open_top_enclosure_point(
            up_axis,
            first_axis["axis"],
            second_axis["axis"],
            top_coordinate + probe_offset,
            first_inner[0] + (first_inner[1] - first_inner[0]) * first_fraction,
            second_inner[0] + (second_inner[1] - second_inner[0]) * second_fraction,
        )
        for first_fraction in fractions
        for second_fraction in fractions
    ]
    first_center = sum(first_inner) / 2.0
    second_center = sum(second_inner) / 2.0
    rim_points = [
        _open_top_enclosure_point(
            up_axis,
            first_axis["axis"],
            second_axis["axis"],
            top_coordinate - probe_offset,
            (first_axis["outer"][0] + first_inner[0]) / 2.0,
            second_center,
        ),
        _open_top_enclosure_point(
            up_axis,
            first_axis["axis"],
            second_axis["axis"],
            top_coordinate - probe_offset,
            (first_axis["outer"][1] + first_inner[1]) / 2.0,
            second_center,
        ),
        _open_top_enclosure_point(
            up_axis,
            first_axis["axis"],
            second_axis["axis"],
            top_coordinate - probe_offset,
            first_center,
            (second_axis["outer"][0] + second_inner[0]) / 2.0,
        ),
        _open_top_enclosure_point(
            up_axis,
            first_axis["axis"],
            second_axis["axis"],
            top_coordinate - probe_offset,
            first_center,
            (second_axis["outer"][1] + second_inner[1]) / 2.0,
        ),
    ]
    aperture_material = _open_top_enclosure_material_states(solid, aperture_points)
    exterior_material = _open_top_enclosure_material_states(solid, exterior_points)
    rim_material = _open_top_enclosure_material_states(solid, rim_points)
    open_top = not any(aperture_material) and not any(exterior_material) and all(rim_material)

    bosses = [
        cylinder
        for cylinder in outer_cylinders
        if abs(_radial_dot(cylinder["axis"], vertical_axis)) >= 1.0 - 1.0e-8
        and any(
            abs(bound - pair["boss_floor"]) <= _TOPOLOGY_MATCH_TOLERANCE_MM
            for bound in cylinder["bounds"]
            for pair in pairs
        )
    ]
    unique_bosses = _open_top_enclosure_unique_cylinders(bosses)
    unique_pairs = sorted(
        pairs,
        key=lambda pair: tuple(round(value, 6) for value in pair["outer"]["center"]),
    )
    return {
        "side_thicknesses_mm": [round(value, 6) for value in side_thicknesses],
        "bottom_thickness_mm": round(bottom_thickness, 6),
        "open_top": open_top,
        "topology_evidence": {
            "aperture_sample_count": len(aperture_points),
            "aperture_material_sample_count": sum(aperture_material),
            "exterior_sample_count": len(exterior_points),
            "exterior_material_sample_count": sum(exterior_material),
            "rim_sample_count": len(rim_points),
            "rim_material_sample_count": sum(rim_material),
            "top_coordinate_mm": round(top_coordinate, 6),
        },
        "boss_count": len(unique_bosses),
        "boss_diameters_mm": [round(float(item["diameter"]), 6) for item in unique_bosses],
        "boss_heights_mm": [round(float(item["length"]), 6) for item in unique_bosses],
        "pilot_count": len(unique_pairs),
        "pilot_diameters_mm": [round(float(pair["pilot"]["diameter"]), 6) for pair in unique_pairs],
        "pilot_depths_mm": [round(float(pair["pilot"]["length"]), 6) for pair in unique_pairs],
        "pilot_blind": [bool(pair["pilot"]["blind"]) for pair in unique_pairs],
        "boss_centers_mm": [
            [round(value, 6) for value in item["center"]] for item in unique_bosses
        ],
    }


def _open_top_enclosure_cylinders(
    solid: object,
    faces: Sequence[object],
) -> list[dict[str, Any]]:
    cylinders: list[dict[str, Any]] = []
    for face in faces:
        if face.geomType() != "CYLINDER":
            continue
        try:
            cylinder = face._geomAdaptor().Cylinder()
            raw_axis = cylinder.Axis()
            raw_origin = raw_axis.Location()
            raw_direction = raw_axis.Direction()
            origin = (
                float(raw_origin.X()),
                float(raw_origin.Y()),
                float(raw_origin.Z()),
            )
            axis = _radial_canonical_axis(
                (
                    float(raw_direction.X()),
                    float(raw_direction.Y()),
                    float(raw_direction.Z()),
                )
            )
            radius = float(cylinder.Radius())
            vertices = [_radial_point(vertex.Center()) for vertex in face.Vertices()]
        except Exception:
            continue
        if not math.isfinite(radius) or radius <= 0.0 or not vertices:
            continue
        projections = [_radial_dot(_radial_sub(point, origin), axis) for point in vertices]
        axial_min, axial_max = min(projections), max(projections)
        length = axial_max - axial_min
        if length <= _RADIAL_POINT_TOLERANCE_MM:
            continue
        axial_mid = (axial_min + axial_max) / 2.0
        center = _radial_add(origin, _radial_scale(axis, axial_mid))
        is_bore = _radial_is_complete_bore(
            solid,
            origin=origin,
            axis=axis,
            radius=radius,
            axial_position=axial_mid,
        )
        is_outer = _stepped_is_complete_outer_cylinder(
            solid,
            origin=origin,
            axis=axis,
            radius=radius,
            axial_position=axial_mid,
        )
        lower_point = _radial_add(
            origin,
            _radial_scale(axis, axial_min - min(0.05, length * 0.01)),
        )
        upper_point = _radial_add(
            origin,
            _radial_scale(axis, axial_max + min(0.05, length * 0.01)),
        )
        adjacent_material = _open_top_enclosure_material_states(
            solid,
            (lower_point, upper_point),
        )
        cylinders.append(
            {
                "axis": axis,
                "origin": origin,
                "center": center,
                "bounds": (
                    _radial_dot(
                        _radial_add(origin, _radial_scale(axis, axial_min)),
                        axis,
                    ),
                    _radial_dot(
                        _radial_add(origin, _radial_scale(axis, axial_max)),
                        axis,
                    ),
                ),
                "diameter": 2.0 * radius,
                "length": length,
                "is_bore": is_bore,
                "is_outer": is_outer,
                "blind": is_bore and sum(adjacent_material) == 1,
            }
        )
    return _open_top_enclosure_unique_cylinders(cylinders)


def _open_top_enclosure_unique_cylinders(
    cylinders: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    unique: dict[tuple[float, ...], dict[str, Any]] = {}
    for cylinder in cylinders:
        unique.setdefault(
            (
                *(round(value, 6) for value in cylinder["center"]),
                *(round(value, 7) for value in cylinder["axis"]),
                round(float(cylinder["diameter"]), 6),
                round(float(cylinder["length"]), 6),
            ),
            cylinder,
        )
    return sorted(
        unique.values(),
        key=lambda item: tuple(round(value, 6) for value in item["center"]),
    )


def _open_top_enclosure_point(
    up_axis: tuple[float, float, float],
    first_axis: tuple[float, float, float],
    second_axis: tuple[float, float, float],
    axial: float,
    first: float,
    second: float,
) -> tuple[float, float, float]:
    return _radial_add(
        _radial_scale(up_axis, axial),
        _radial_add(
            _radial_scale(first_axis, first),
            _radial_scale(second_axis, second),
        ),
    )


def _open_top_enclosure_material_states(
    solid: object,
    points: Sequence[tuple[float, float, float]],
) -> list[bool]:
    try:
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON
        from OCP.gp import gp_Pnt

        classifier = BRepClass3d_SolidClassifier(solid.wrapped)
        result: list[bool] = []
        for point in points:
            classifier.Perform(gp_Pnt(*point), _RADIAL_POINT_TOLERANCE_MM)
            result.append(classifier.State() in {TopAbs_IN, TopAbs_ON})
        return result
    except Exception as exc:
        raise _MeasurementUnavailable(
            "enclosure material probes could not classify the imported solid"
        ) from exc


def _measure_orthogonal_bracket_artifact(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    return _measure_orthogonal_bracket_step(
        Path(str(normalized["step_path"])),
        expected_sha256=str(normalized["step_sha256"]),
        expected_size=int(normalized["step_size_bytes"]),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def _measure_orthogonal_bracket_step(
    step_path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    _orthogonal_bracket_checkpoint(cancel_probe, deadline)
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-orthogonal-bracket-") as scratch:
            frozen = Path(scratch).resolve(strict=True) / "artifact.step"
            _freeze_bound_artifact(
                step_path,
                frozen,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            shape = load_step_shape(frozen)
            _orthogonal_bracket_checkpoint(cancel_probe, deadline)
            return _orthogonal_bracket_observation(shape)
    except _MeasurementUnavailable:
        raise
    except StepLoadError as exc:
        raise _MeasurementUnavailable(
            "the independently frozen STEP could not be imported for orthogonal-bracket metrology"
        ) from exc


def _orthogonal_bracket_checkpoint(
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> None:
    if cancel_probe is not None and cancel_probe():
        raise _MeasurementUnavailable("orthogonal-bracket metrology was canceled")
    if deadline is not None and time.monotonic() >= deadline:
        raise _MeasurementUnavailable("orthogonal-bracket metrology exceeded its deadline")


def _orthogonal_bracket_observation(shape: object) -> dict[str, Any]:
    solids = list(shape.Solids())
    if not 1 <= len(solids) <= _MAX_SELECTED_SHELL_TERMINAL_BODIES:
        raise _MeasurementUnavailable(
            "orthogonal-bracket metrology requires a bounded imported solid set"
        )
    planar_groups: list[dict[str, Any]] = []
    face_count = 0
    for solid in solids:
        faces = solid.Faces()
        if not isinstance(faces, list):
            raise _MeasurementUnavailable("imported bracket has invalid face topology")
        face_count += len(faces)
        if face_count > MAX_FACE_COUNT:
            raise _MeasurementUnavailable("imported bracket exceeds the face bound")
        for face in faces:
            if face.geomType() != "PLANE":
                continue
            try:
                plane = face._geomAdaptor()
                direction = plane.Axis().Direction()
                normal = _radial_canonical_axis(
                    (
                        float(direction.X()),
                        float(direction.Y()),
                        float(direction.Z()),
                    )
                )
                vertices = [_radial_point(vertex.Center()) for vertex in face.Vertices()]
                center = _radial_point(face.Center())
            except Exception:
                continue
            if not vertices:
                continue
            coordinate = _radial_dot(center, normal)
            for group in planar_groups:
                if abs(_radial_dot(normal, group["normal"])) >= 1.0 - 1.0e-8:
                    group["coordinates"].append(coordinate)
                    break
            else:
                planar_groups.append({"normal": normal, "coordinates": [coordinate]})

    all_vertices = [
        _radial_point(vertex.Center()) for solid in solids for vertex in solid.Vertices()
    ]
    if not all_vertices:
        raise _MeasurementUnavailable("orthogonal bracket has no bounded vertices")

    plate_groups: list[dict[str, Any]] = []
    for group in planar_groups:
        normal = group["normal"]
        levels = _orthogonal_bracket_coordinate_levels(group["coordinates"])
        if len(levels) < 2:
            continue
        closest = min(
            zip(levels, levels[1:], strict=False),
            key=lambda pair: pair[1] - pair[0],
        )
        thickness = closest[1] - closest[0]
        projected = [_radial_dot(point, normal) for point in all_vertices]
        overall_min, overall_max = min(projected), max(projected)
        overall_span = overall_max - overall_min
        if (
            thickness <= _RADIAL_POINT_TOLERANCE_MM
            or overall_span <= _RADIAL_POINT_TOLERANCE_MM
            or thickness / overall_span >= 0.25
        ):
            continue
        plate_groups.append(
            {
                "normal": normal,
                "interval": closest,
                "thickness": thickness,
                "overall_min": overall_min,
                "overall_max": overall_max,
                "overall_span": overall_span,
            }
        )
    if len(plate_groups) != 2:
        raise _MeasurementUnavailable(
            "exactly two thin plate-normal directions could not be established"
        )
    first, second = plate_groups
    alignment = abs(_radial_dot(first["normal"], second["normal"]))
    if alignment > math.sin(math.radians(15.0)):
        raise _MeasurementUnavailable(
            "the two plate-normal directions are not unambiguously orthogonal"
        )
    if abs(first["overall_span"] - second["overall_span"]) <= 0.01:
        raise _MeasurementUnavailable(
            "base and flange roles are ambiguous because their axial extents are equal"
        )
    flange_group, base_group = (
        (first, second) if first["overall_span"] > second["overall_span"] else (second, first)
    )
    base_normal = base_group["normal"]
    flange_normal = flange_group["normal"]
    width_axis = _normalized(_cross(base_normal, flange_normal))
    width_values = [_radial_dot(point, width_axis) for point in all_vertices]
    width = max(width_values) - min(width_values)
    if width <= _RADIAL_POINT_TOLERANCE_MM:
        raise _MeasurementUnavailable("the shared bracket width is not positive")

    base_interval = base_group["interval"]
    base_below = base_interval[0] - base_group["overall_min"]
    base_above = base_group["overall_max"] - base_interval[1]
    if min(base_below, base_above) > _TOPOLOGY_MATCH_TOLERANCE_MM:
        raise _MeasurementUnavailable(
            "the flange does not rise from one side of the base thickness interval"
        )
    flange_height = max(base_below, base_above)
    if flange_height <= _RADIAL_POINT_TOLERANCE_MM:
        raise _MeasurementUnavailable("the vertical flange has no positive rise")

    base_holes = _orthogonal_bracket_holes(
        solids,
        normal=base_normal,
        interval=base_group["interval"],
        thickness=base_group["thickness"],
    )
    flange_holes = _orthogonal_bracket_holes(
        solids,
        normal=flange_normal,
        interval=flange_group["interval"],
        thickness=flange_group["thickness"],
    )
    angle = math.degrees(math.acos(max(-1.0, min(1.0, alignment))))
    return {
        "base": {
            "length_mm": round(float(flange_group["overall_span"]), 6),
            "width_mm": round(width, 6),
            "thickness_mm": round(float(base_group["thickness"]), 6),
            "normal": [round(value, 9) for value in base_normal],
            "thickness_interval_mm": [round(value, 6) for value in base_interval],
        },
        "flange": {
            "width_mm": round(width, 6),
            "height_mm": round(flange_height, 6),
            "thickness_mm": round(float(flange_group["thickness"]), 6),
            "normal": [round(value, 9) for value in flange_normal],
            "thickness_interval_mm": [round(value, 6) for value in flange_group["interval"]],
        },
        "joint": {
            "solid_count": len(solids),
            "one_piece": len(solids) == 1,
            "angle_deg": round(angle, 6),
        },
        "base_holes": base_holes,
        "flange_holes": flange_holes,
    }


def _orthogonal_bracket_coordinate_levels(
    coordinates: Sequence[float],
) -> list[float]:
    levels: list[list[float]] = []
    for coordinate in sorted(coordinates):
        if (
            levels
            and abs(coordinate - sum(levels[-1]) / len(levels[-1])) <= _TOPOLOGY_MATCH_TOLERANCE_MM
        ):
            levels[-1].append(coordinate)
        else:
            levels.append([coordinate])
    return [sum(level) / len(level) for level in levels]


def _orthogonal_bracket_holes(
    solids: Sequence[object],
    *,
    normal: tuple[float, float, float],
    interval: tuple[float, float],
    thickness: float,
) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    midpoint = (interval[0] + interval[1]) / 2.0
    for solid in solids:
        for face in solid.Faces():
            if face.geomType() != "CYLINDER":
                continue
            try:
                cylinder = face._geomAdaptor().Cylinder()
                raw_axis = cylinder.Axis()
                raw_origin = raw_axis.Location()
                raw_direction = raw_axis.Direction()
                origin = (
                    float(raw_origin.X()),
                    float(raw_origin.Y()),
                    float(raw_origin.Z()),
                )
                axis = _radial_canonical_axis(
                    (
                        float(raw_direction.X()),
                        float(raw_direction.Y()),
                        float(raw_direction.Z()),
                    )
                )
                radius = float(cylinder.Radius())
                vertices = [_radial_point(vertex.Center()) for vertex in face.Vertices()]
            except Exception:
                continue
            if (
                not math.isfinite(radius)
                or radius <= 0.0
                or not vertices
                or abs(_radial_dot(axis, normal)) < 1.0 - 1.0e-8
            ):
                continue
            projections = [_radial_dot(_radial_sub(point, origin), axis) for point in vertices]
            axial_min, axial_max = min(projections), max(projections)
            length = axial_max - axial_min
            axial_mid = (axial_min + axial_max) / 2.0
            center = _radial_add(origin, _radial_scale(axis, axial_mid))
            if (
                abs(length - thickness) > _TOPOLOGY_MATCH_TOLERANCE_MM
                or abs(_radial_dot(center, normal) - midpoint) > _TOPOLOGY_MATCH_TOLERANCE_MM
                or not _radial_is_complete_bore(
                    solid,
                    origin=origin,
                    axis=axis,
                    radius=radius,
                    axial_position=axial_mid,
                )
            ):
                continue
            candidates.append(
                {
                    "axis": axis,
                    "center": center,
                    "diameter": 2.0 * radius,
                }
            )
    unique: dict[tuple[float, ...], dict[str, Any]] = {}
    for candidate in candidates:
        unique.setdefault(
            (
                *(round(value, 6) for value in candidate["center"]),
                round(float(candidate["diameter"]), 6),
            ),
            candidate,
        )
    selected = list(unique.values())
    centers = [candidate["center"] for candidate in selected]
    spacing = math.dist(centers[0], centers[1]) if len(centers) == 2 else None
    plane_origin = (
        tuple(sum(center[index] for center in centers) / len(centers) for index in range(3))
        if centers
        else _radial_scale(normal, midpoint)
    )
    return {
        "hole_count": len(selected),
        "diameters_mm": [round(float(candidate["diameter"]), 6) for candidate in selected],
        "spacing_mm": round(spacing, 6) if spacing is not None else None,
        "centers_mm": [[round(value, 6) for value in center] for center in centers],
        "plane": {
            "normal": [round(value, 9) for value in normal],
            "origin_mm": [round(value, 6) for value in plane_origin],
            "pierced_thickness_interval_mm": [round(value, 6) for value in interval],
        },
    }


def _measure_stepped_profile_artifact(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    return _measure_stepped_profile_step(
        Path(str(normalized["step_path"])),
        expected_sha256=str(normalized["step_sha256"]),
        expected_size=int(normalized["step_size_bytes"]),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def _measure_stepped_profile_step(
    step_path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    _radial_checkpoint(cancel_probe, deadline)
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-stepped-profile-") as scratch:
            frozen = Path(scratch).resolve(strict=True) / "artifact.step"
            _freeze_bound_artifact(
                step_path,
                frozen,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            shape = load_step_shape(frozen)
            _radial_checkpoint(cancel_probe, deadline)
            return _stepped_profile_observation(shape)
    except _MeasurementUnavailable:
        raise
    except StepLoadError as exc:
        raise _MeasurementUnavailable(
            "the independently frozen STEP could not be imported for stepped-profile metrology"
        ) from exc


def _stepped_profile_observation(shape: object) -> dict[str, Any]:
    solids = list(shape.Solids())
    if len(solids) != 1:
        raise _MeasurementUnavailable(
            "stepped-profile metrology requires exactly one imported solid"
        )
    solid = solids[0]
    faces = solid.Faces()
    if not isinstance(faces, list) or len(faces) > MAX_FACE_COUNT:
        raise _MeasurementUnavailable("imported stepped profile exceeds the face bound")
    cylinders: list[dict[str, Any]] = []
    for face in faces:
        if face.geomType() != "CYLINDER":
            continue
        try:
            cylinder = face._geomAdaptor().Cylinder()
            raw_axis = cylinder.Axis()
            raw_origin = raw_axis.Location()
            raw_direction = raw_axis.Direction()
            origin = (
                float(raw_origin.X()),
                float(raw_origin.Y()),
                float(raw_origin.Z()),
            )
            axis = _radial_canonical_axis(
                (
                    float(raw_direction.X()),
                    float(raw_direction.Y()),
                    float(raw_direction.Z()),
                )
            )
            radius = float(cylinder.Radius())
            vertices = [_radial_point(vertex.Center()) for vertex in face.Vertices()]
        except Exception:
            continue
        if not math.isfinite(radius) or radius <= 0.0 or not vertices:
            continue
        axial_values = [_radial_dot(_radial_sub(point, origin), axis) for point in vertices]
        axial_min, axial_max = min(axial_values), max(axial_values)
        if axial_max - axial_min <= _RADIAL_POINT_TOLERANCE_MM:
            continue
        axial_mid = (axial_min + axial_max) / 2.0
        cylinders.append(
            {
                "axis": axis,
                "origin": origin,
                "radius": radius,
                "vertices": vertices,
                "is_bore": _radial_is_complete_bore(
                    solid,
                    origin=origin,
                    axis=axis,
                    radius=radius,
                    axial_position=axial_mid,
                ),
                "is_outer": _stepped_is_complete_outer_cylinder(
                    solid,
                    origin=origin,
                    axis=axis,
                    radius=radius,
                    axial_position=axial_mid,
                ),
            }
        )
    if not cylinders:
        raise _MeasurementUnavailable(
            "no cylindrical axis could be established for the stepped profile"
        )

    bore_axes = _radial_axis_groups(
        [candidate for candidate in cylinders if candidate["is_bore"]],
        tolerance=0.01,
    )
    if len(bore_axes) == 1:
        axis_group = bore_axes[0]
    elif len(bore_axes) > 1:
        raise _MeasurementUnavailable("multiple bore axes make the stepped profile ambiguous")
    else:
        outer_axes = _radial_axis_groups(
            [candidate for candidate in cylinders if candidate["is_outer"]],
            tolerance=0.01,
        )
        if not outer_axes:
            raise _MeasurementUnavailable("no external cylindrical axis could be established")
        maximum = max(len(group) for group in outer_axes)
        winners = [group for group in outer_axes if len(group) == maximum]
        if maximum < 2 or len(winners) != 1:
            raise _MeasurementUnavailable(
                "external cylindrical axes do not establish one stepped profile"
            )
        axis_group = winners[0]
    axis = axis_group[0]["axis"]
    origin = axis_group[0]["origin"]
    assert isinstance(axis, tuple) and isinstance(origin, tuple)

    solid_vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
    if not solid_vertices:
        raise _MeasurementUnavailable("stepped profile has no bounded vertices")
    overall_positions = [_radial_dot(_radial_sub(point, origin), axis) for point in solid_vertices]
    overall_min, overall_max = min(overall_positions), max(overall_positions)
    total_length = overall_max - overall_min
    if total_length <= _RADIAL_POINT_TOLERANCE_MM:
        raise _MeasurementUnavailable("stepped profile has no positive axial length")

    outer_segments: list[dict[str, float]] = []
    for candidate in cylinders:
        candidate_axis = candidate["axis"]
        candidate_origin = candidate["origin"]
        assert isinstance(candidate_axis, tuple) and isinstance(candidate_origin, tuple)
        if (
            candidate["is_outer"] is not True
            or abs(_radial_dot(axis, candidate_axis)) < 1.0 - 1.0e-8
            or _radial_distance_to_axis(candidate_origin, origin, axis) > 0.01
        ):
            continue
        positions = [
            _radial_dot(_radial_sub(point, origin), axis) for point in candidate["vertices"]
        ]
        outer_segments.append(
            {
                "axial_min": min(positions),
                "axial_max": max(positions),
                "radius": float(candidate["radius"]),
            }
        )
    unique_segments: dict[tuple[float, float, float], dict[str, float]] = {}
    for segment in outer_segments:
        unique_segments.setdefault(
            (
                round(segment["axial_min"], 6),
                round(segment["axial_max"], 6),
                round(segment["radius"], 6),
            ),
            segment,
        )
    ordered = sorted(
        unique_segments.values(),
        key=lambda item: (item["axial_min"], item["axial_max"], item["radius"]),
    )
    if len(ordered) < 2:
        raise _MeasurementUnavailable(
            "fewer than two external cylindrical sections establish no stepped profile"
        )
    for previous, following in zip(ordered, ordered[1:], strict=False):
        if following["axial_min"] < previous["axial_min"] - 1.0e-6:
            raise _MeasurementUnavailable("stepped-profile sections are not ordered")
    boundaries = [overall_min]
    boundaries.extend(
        (previous["axial_max"] + following["axial_min"]) / 2.0
        for previous, following in zip(ordered, ordered[1:], strict=False)
    )
    boundaries.append(overall_max)
    lengths = [boundaries[index + 1] - boundaries[index] for index in range(len(boundaries) - 1)]
    if any(value <= _RADIAL_POINT_TOLERANCE_MM for value in lengths):
        raise _MeasurementUnavailable("stepped-profile section lengths are ambiguous")

    bore_candidates = []
    for candidate in cylinders:
        candidate_axis = candidate["axis"]
        candidate_origin = candidate["origin"]
        assert isinstance(candidate_axis, tuple) and isinstance(candidate_origin, tuple)
        if (
            candidate["is_bore"] is True
            and abs(_radial_dot(axis, candidate_axis)) >= 1.0 - 1.0e-8
            and _radial_distance_to_axis(candidate_origin, origin, axis) <= 0.01
        ):
            bore_candidates.append(candidate)
    bore_present = bool(bore_candidates)
    bore_diameter: float | None = None
    bore_through = False
    if bore_candidates:
        radii = sorted({round(float(item["radius"]), 6) for item in bore_candidates})
        if len(radii) != 1:
            raise _MeasurementUnavailable(
                "multiple coaxial bore diameters make through-bore metrology ambiguous"
            )
        bore_diameter = 2.0 * radii[0]
        bore_through = _stepped_axis_channel_is_through(
            solid,
            origin=origin,
            axis=axis,
            axial_min=overall_min,
            axial_max=overall_max,
        )

    return {
        "axis": {
            "direction": [round(value, 9) for value in axis],
            "origin_mm": [round(value, 9) for value in origin],
        },
        "step_diameters_mm": [round(2.0 * segment["radius"], 6) for segment in ordered],
        "step_lengths_mm": [round(value, 6) for value in lengths],
        "total_length_mm": round(total_length, 6),
        "axial_boundaries_mm": [round(value, 6) for value in boundaries],
        "bore_present": bore_present,
        "bore_diameter_mm": (round(bore_diameter, 6) if bore_diameter is not None else None),
        "bore_through": bore_through,
    }


def _stepped_is_complete_outer_cylinder(
    solid: object,
    *,
    origin: tuple[float, float, float],
    axis: tuple[float, float, float],
    radius: float,
    axial_position: float,
) -> bool:
    try:
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON
        from OCP.gp import gp_Pnt

        classifier = BRepClass3d_SolidClassifier(solid.wrapped)
        basis_u, basis_v = _radial_plane_basis(axis)
        center = _radial_add(origin, _radial_scale(axis, axial_position))
        offset = max(0.01, min(0.1, radius * 0.01))
        for index in range(16):
            angle = math.tau * index / 16.0
            radial = _radial_add(
                _radial_scale(basis_u, math.cos(angle)),
                _radial_scale(basis_v, math.sin(angle)),
            )
            inward = _radial_add(center, _radial_scale(radial, radius - offset))
            outward = _radial_add(center, _radial_scale(radial, radius + offset))
            classifier.Perform(gp_Pnt(*inward), _RADIAL_POINT_TOLERANCE_MM)
            inward_material = classifier.State() in {TopAbs_IN, TopAbs_ON}
            classifier.Perform(gp_Pnt(*outward), _RADIAL_POINT_TOLERANCE_MM)
            outward_material = classifier.State() in {TopAbs_IN, TopAbs_ON}
            if not inward_material or outward_material:
                return False
        return True
    except Exception:
        return False


def _stepped_axis_channel_is_through(
    solid: object,
    *,
    origin: tuple[float, float, float],
    axis: tuple[float, float, float],
    axial_min: float,
    axial_max: float,
) -> bool:
    try:
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON
        from OCP.gp import gp_Pnt

        classifier = BRepClass3d_SolidClassifier(solid.wrapped)
        for index in range(65):
            fraction = index / 64.0
            axial = axial_min + (axial_max - axial_min) * fraction
            point = _radial_add(origin, _radial_scale(axis, axial))
            classifier.Perform(gp_Pnt(*point), _RADIAL_POINT_TOLERANCE_MM)
            if classifier.State() in {TopAbs_IN, TopAbs_ON}:
                return False
        return True
    except Exception:
        return False


def _measure_hole_pattern_artifact(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    return _measure_hole_pattern_step(
        Path(str(normalized["step_path"])),
        expected_sha256=str(normalized["step_sha256"]),
        expected_size=int(normalized["step_size_bytes"]),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def _measure_hole_pattern_step(
    step_path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    _radial_checkpoint(cancel_probe, deadline)
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-hole-pattern-") as scratch:
            frozen = Path(scratch).resolve(strict=True) / "artifact.step"
            _freeze_bound_artifact(
                step_path,
                frozen,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            shape = load_step_shape(frozen)
            _radial_checkpoint(cancel_probe, deadline)
            return _hole_pattern_observation(shape)
    except _MeasurementUnavailable:
        raise
    except StepLoadError as exc:
        raise _MeasurementUnavailable(
            "the independently frozen STEP could not be imported for hole metrology"
        ) from exc


def _hole_pattern_observation(shape: object) -> dict[str, Any]:
    solids = list(shape.Solids())
    if len(solids) != 1:
        raise _MeasurementUnavailable("hole pattern metrology requires exactly one imported solid")
    solid = solids[0]
    faces = solid.Faces()
    if not isinstance(faces, list) or len(faces) > MAX_FACE_COUNT:
        raise _MeasurementUnavailable("imported solid exceeds the face bound")

    candidates: list[dict[str, Any]] = []
    for face in faces:
        if face.geomType() != "CYLINDER":
            continue
        try:
            cylinder = face._geomAdaptor().Cylinder()
            raw_axis = cylinder.Axis()
            raw_origin = raw_axis.Location()
            raw_direction = raw_axis.Direction()
            origin = (
                float(raw_origin.X()),
                float(raw_origin.Y()),
                float(raw_origin.Z()),
            )
            axis = _radial_canonical_axis(
                (
                    float(raw_direction.X()),
                    float(raw_direction.Y()),
                    float(raw_direction.Z()),
                )
            )
            radius = float(cylinder.Radius())
            vertices = [_radial_point(vertex.Center()) for vertex in face.Vertices()]
        except Exception:
            continue
        if not math.isfinite(radius) or radius <= 0.0 or not vertices:
            continue
        projections = [_radial_dot(_radial_sub(point, origin), axis) for point in vertices]
        axial_min, axial_max = min(projections), max(projections)
        if axial_max - axial_min <= _RADIAL_POINT_TOLERANCE_MM:
            continue
        axial_mid = (axial_min + axial_max) / 2.0
        if not _radial_is_complete_bore(
            solid,
            origin=origin,
            axis=axis,
            radius=radius,
            axial_position=axial_mid,
        ):
            continue
        candidates.append(
            {
                "axis": axis,
                "center": _radial_add(origin, _radial_scale(axis, axial_mid)),
                "diameter": 2.0 * radius,
                "length": axial_max - axial_min,
            }
        )
    unique: dict[tuple[float, ...], dict[str, Any]] = {}
    for candidate in candidates:
        unique.setdefault(
            (
                *(round(value, 6) for value in candidate["center"]),
                *(round(value, 7) for value in candidate["axis"]),
                round(float(candidate["diameter"]), 6),
            ),
            candidate,
        )
    candidates = list(unique.values())
    if not candidates:
        raise _MeasurementUnavailable(
            "no complete cylindrical through-hole plane could be established"
        )

    groups: list[list[dict[str, Any]]] = []
    for candidate in candidates:
        for group in groups:
            reference = group[0]
            alignment = abs(_radial_dot(candidate["axis"], reference["axis"]))
            axial_offset = abs(
                _radial_dot(
                    _radial_sub(candidate["center"], reference["center"]),
                    reference["axis"],
                )
            )
            if (
                alignment >= 1.0 - 1.0e-8
                and abs(candidate["diameter"] - reference["diameter"])
                <= _TOPOLOGY_MATCH_TOLERANCE_MM
                and axial_offset <= _TOPOLOGY_MATCH_TOLERANCE_MM
            ):
                group.append(candidate)
                break
        else:
            groups.append([candidate])
    maximum_count = max(len(group) for group in groups)
    winners = [group for group in groups if len(group) == maximum_count]
    if maximum_count < 2:
        raise _MeasurementUnavailable(
            "fewer than two coplanar, parallel holes establish no pattern plane"
        )
    if len(winners) != 1:
        raise _MeasurementUnavailable("multiple hole sets make the pattern axis or plane ambiguous")
    selected = winners[0]
    axis = selected[0]["axis"]
    centers = [candidate["center"] for candidate in selected]
    plane_origin = tuple(
        sum(center[index] for center in centers) / len(centers) for index in range(3)
    )
    basis_u, basis_v = _radial_plane_basis(axis)
    projected = [
        (
            _radial_dot(_radial_sub(center, plane_origin), basis_u),
            _radial_dot(_radial_sub(center, plane_origin), basis_v),
        )
        for center in centers
    ]
    rectangular_spacing = _hole_pattern_rectangular_spacing(projected)
    radii = [math.hypot(point[0], point[1]) for point in projected]
    mean_radius = sum(radii) / len(radii)
    maximum_radius_deviation = max(abs(radius - mean_radius) for radius in radii)
    angles = sorted(math.atan2(point[1], point[0]) % math.tau for point in projected)
    gaps = [
        (angles[(index + 1) % len(angles)] - angles[index]) % math.tau
        for index in range(len(angles))
    ]
    nominal_gap = math.tau / len(angles)
    maximum_angular_deviation = max(abs(gap - nominal_gap) for gap in gaps)
    diameters = [float(candidate["diameter"]) for candidate in selected]
    return {
        "axis": [round(value, 9) for value in axis],
        "plane": {
            "normal": [round(value, 9) for value in axis],
            "origin_mm": [round(value, 9) for value in plane_origin],
        },
        "hole_count": len(selected),
        "hole_diameter_mm": round(sum(diameters) / len(diameters), 6),
        "diameters_mm": [round(value, 6) for value in diameters],
        "centers_mm": [[round(value, 6) for value in center] for center in centers],
        "rectangular_spacing_mm": [round(value, 6) for value in rectangular_spacing],
        "bolt_circle_diameter_mm": round(2.0 * mean_radius, 6),
        "maximum_bolt_radius_deviation_mm": round(
            maximum_radius_deviation,
            6,
        ),
        "angular_spacings_deg": [round(math.degrees(value), 6) for value in gaps],
        "maximum_angular_spacing_deviation_deg": round(
            math.degrees(maximum_angular_deviation),
            6,
        ),
    }


def _hole_pattern_rectangular_spacing(
    points: Sequence[tuple[float, float]],
) -> tuple[float, float]:
    distances = sorted(
        math.dist(left, right)
        for left, right in itertools.combinations(points, 2)
        if math.dist(left, right) > _TOPOLOGY_MATCH_TOLERANCE_MM
    )
    if len(distances) < 2:
        raise _MeasurementUnavailable("hole centers do not establish rectangular pattern spacing")
    clusters: list[list[float]] = []
    for distance in distances:
        if (
            clusters
            and abs(distance - sum(clusters[-1]) / len(clusters[-1]))
            <= _TOPOLOGY_MATCH_TOLERANCE_MM
        ):
            clusters[-1].append(distance)
        else:
            clusters.append([distance])
    representatives = [sum(cluster) / len(cluster) for cluster in clusters]
    side_lengths = representatives[:-1] if len(representatives) > 1 else representatives
    if len(side_lengths) == 1:
        return (side_lengths[0], side_lengths[0])
    return (side_lengths[-1], side_lengths[-2])


class _RadialPatternNotAttempted(RuntimeError):
    """The kernel method exists but could not produce radial-pattern evidence."""


def _measure_radial_blade_artifact(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    return _measure_radial_blade_step(
        Path(str(normalized["step_path"])),
        expected_sha256=str(normalized["step_sha256"]),
        expected_size=int(normalized["step_size_bytes"]),
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def _measure_radial_blade_step(
    step_path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    _radial_checkpoint(cancel_probe, deadline)
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-radial-pattern-") as scratch:
            frozen = Path(scratch).resolve(strict=True) / "artifact.step"
            _freeze_bound_artifact(
                step_path,
                frozen,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            shape = load_step_shape(frozen)
            _radial_checkpoint(cancel_probe, deadline)
            return _radial_blade_observation(
                shape,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
    except _RadialPatternNotAttempted:
        raise
    except StepLoadError as exc:
        raise _RadialPatternNotAttempted(
            "the independently frozen STEP could not be imported"
        ) from exc


def _radial_blade_observation(
    shape: object,
    *,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> dict[str, Any]:
    solids = list(shape.Solids())
    if len(solids) != 1:
        raise _RadialPatternNotAttempted(
            "radial blade measurement requires exactly one imported solid"
        )
    solid = solids[0]
    vertices = [_radial_point(vertex.Center()) for vertex in solid.Vertices()]
    if not vertices:
        raise _RadialPatternNotAttempted("the imported solid has no bounded vertices")
    bbox = solid.BoundingBox()
    bbox_center = (
        (float(bbox.xmin) + float(bbox.xmax)) / 2.0,
        (float(bbox.ymin) + float(bbox.ymax)) / 2.0,
        (float(bbox.zmin) + float(bbox.zmax)) / 2.0,
    )
    diagonal = math.sqrt(float(bbox.xlen) ** 2 + float(bbox.ylen) ** 2 + float(bbox.zlen) ** 2)
    central_tolerance = max(
        _RADIAL_AXIS_CENTER_MINIMUM_MM,
        diagonal * _RADIAL_AXIS_CENTER_FRACTION,
    )
    candidates = []
    for face in solid.Faces():
        _radial_checkpoint(cancel_probe, deadline)
        if face.geomType() != "CYLINDER":
            continue
        try:
            cylinder = face._geomAdaptor().Cylinder()
            axis = cylinder.Axis()
            location = axis.Location()
            direction = axis.Direction()
            origin = (
                float(location.X()),
                float(location.Y()),
                float(location.Z()),
            )
            vector = _radial_canonical_axis(
                (float(direction.X()), float(direction.Y()), float(direction.Z()))
            )
            radius = float(cylinder.Radius())
            face_vertices = [_radial_point(vertex.Center()) for vertex in face.Vertices()]
        except Exception:
            continue
        if not math.isfinite(radius) or radius <= 0.0 or not face_vertices:
            continue
        center_distance = _radial_distance_to_axis(bbox_center, origin, vector)
        if center_distance > central_tolerance:
            continue
        axial_values = [_radial_dot(_radial_sub(point, origin), vector) for point in face_vertices]
        axial_min, axial_max = min(axial_values), max(axial_values)
        if axial_max - axial_min <= _RADIAL_POINT_TOLERANCE_MM:
            continue
        axial_mid = (axial_min + axial_max) / 2.0
        if not _radial_is_complete_bore(
            solid,
            origin=origin,
            axis=vector,
            radius=radius,
            axial_position=axial_mid,
        ):
            continue
        candidates.append(
            {
                "origin": origin,
                "axis": vector,
                "radius": radius,
                "axial_min": axial_min,
                "axial_max": axial_max,
            }
        )
    groups = _radial_axis_groups(
        candidates,
        tolerance=max(0.01, central_tolerance * 0.05),
    )
    if len(groups) != 1:
        reason = "absent" if not groups else "ambiguous"
        raise _RadialPatternNotAttempted(f"the central bore cylinder axis is {reason}")
    bore = min(groups[0], key=lambda item: float(item["radius"]))
    origin = bore["origin"]
    axis = bore["axis"]
    assert isinstance(origin, tuple) and isinstance(axis, tuple)
    axial_positions = [_radial_dot(_radial_sub(point, origin), axis) for point in vertices]
    overall_axial_min = min(axial_positions)
    overall_axial_max = max(axial_positions)
    bore_axial_min = float(bore["axial_min"])
    bore_axial_max = float(bore["axial_max"])
    negative_span = bore_axial_min - overall_axial_min
    positive_span = overall_axial_max - bore_axial_max
    axial_tolerance = max(_RADIAL_AXIS_CENTER_MINIMUM_MM, diagonal * 1.0e-4)
    if positive_span > axial_tolerance and negative_span <= axial_tolerance:
        blade_axial_min, blade_axial_max = bore_axial_max, overall_axial_max
    elif negative_span > axial_tolerance and positive_span <= axial_tolerance:
        blade_axial_min, blade_axial_max = overall_axial_min, bore_axial_min
    elif max(positive_span, negative_span) > 2.0 * max(
        axial_tolerance, min(positive_span, negative_span)
    ):
        if positive_span > negative_span:
            blade_axial_min, blade_axial_max = bore_axial_max, overall_axial_max
        else:
            blade_axial_min, blade_axial_max = overall_axial_min, bore_axial_min
    else:
        try:
            impeller = _radial_impeller_observation(
                shape,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
            impeller_axis = _normalized(
                tuple(float(value) for value in impeller["axis"]["direction"])
            )
            composition = impeller["axial_composition_mm"]
            blade_base = float(composition["blade_base"])
            blade_top = float(composition["blade_top"])
            inner_radii = [float(value) for value in impeller["inner_radii_mm"]]
            outer_radii = [float(value) for value in impeller["outer_radii_mm"]]
        except (KeyError, TypeError, ValueError, _MeasurementUnavailable) as exc:
            raise _RadialPatternNotAttempted(
                "mid-blade height is ambiguous relative to the central bore"
            ) from exc
        if abs(_radial_dot(axis, impeller_axis)) < 1.0 - 1.0e-8:
            raise _RadialPatternNotAttempted(
                "impeller composition disagrees with the central bore axis"
            )
        return {
            "axis": {
                "direction": impeller["axis"]["direction"],
                "origin_mm": impeller["axis"]["origin_mm"],
                "bore_diameter_mm": impeller["bore_diameter_mm"],
            },
            "blade_count": impeller["blade_count"],
            "radial_extent_mm": {
                "minimum": round(min(inner_radii), 6),
                "maximum": round(max(outer_radii), 6),
            },
            "axial_extent_mm": {
                "minimum": round(blade_base, 6),
                "maximum": round(blade_top, 6),
                "section": round((blade_base + blade_top) / 2.0, 6),
            },
            "sweep_measurement_status": "not_attempted",
            "sweep_measurement_reason": (
                "the hub spans the blade band; this fallback proves count only"
            ),
        }
    section_axial = (blade_axial_min + blade_axial_max) / 2.0
    section_center = _radial_add(origin, _radial_scale(axis, section_axial))
    radial_max = max(_radial_distance_to_axis(point, origin, axis) for point in vertices)
    bore_radius = float(bore["radius"])
    radial_min = bore_radius * 1.05
    radial_limit = radial_max * 0.985
    if radial_limit <= radial_min + axial_tolerance:
        raise _RadialPatternNotAttempted("the bore leaves no measurable radial blade span")
    basis_u, basis_v = _radial_plane_basis(axis)
    annulus_rows = _radial_annulus_rows(
        solid,
        section_center=section_center,
        basis_u=basis_u,
        basis_v=basis_v,
        radial_min=radial_min,
        radial_max=radial_limit,
        cancel_probe=cancel_probe,
        deadline=deadline,
    )
    tracks = _radial_stable_tracks(annulus_rows)
    if not tracks:
        raise _RadialPatternNotAttempted(
            "no stable angular blade tracks crossed the sampled annuli"
        )
    per_blade_sweep = [_radial_track_sweep(track) for track in tracks]
    if any(value is None for value in per_blade_sweep):
        raise _RadialPatternNotAttempted(
            "stable blade tracks did not support a tangent fit at 75 percent span"
        )
    sweep_values = [float(value) for value in per_blade_sweep if value is not None]
    measured_radial_min = min(radius for radius, _centers in annulus_rows)
    measured_radial_max = max(radius for radius, _centers in annulus_rows)
    return {
        "axis": {
            "direction": [round(value, 9) for value in axis],
            "origin_mm": [round(value, 9) for value in origin],
            "bore_diameter_mm": round(2.0 * bore_radius, 6),
        },
        "blade_count": len(tracks),
        "per_blade_sweep_deg": [round(value, 6) for value in sweep_values],
        "median_sweep_deg": round(float(_radial_median(sweep_values)), 6),
        "radial_extent_mm": {
            "minimum": round(measured_radial_min, 6),
            "maximum": round(measured_radial_max, 6),
        },
        "axial_extent_mm": {
            "minimum": round(blade_axial_min, 6),
            "maximum": round(blade_axial_max, 6),
            "section": round(section_axial, 6),
        },
    }


def _radial_checkpoint(
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> None:
    if cancel_probe is not None and cancel_probe():
        raise _RadialPatternNotAttempted("radial blade measurement was canceled")
    if deadline is not None and time.monotonic() >= deadline:
        raise _RadialPatternNotAttempted("radial blade measurement exceeded its deadline")


def _radial_point(value: object) -> tuple[float, float, float]:
    return (float(value.x), float(value.y), float(value.z))


def _radial_dot(left: tuple[float, float, float], right: tuple[float, float, float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def _radial_add(
    left: tuple[float, float, float], right: tuple[float, float, float]
) -> tuple[float, float, float]:
    return tuple(a + b for a, b in zip(left, right, strict=True))  # type: ignore[return-value]


def _radial_sub(
    left: tuple[float, float, float], right: tuple[float, float, float]
) -> tuple[float, float, float]:
    return tuple(a - b for a, b in zip(left, right, strict=True))  # type: ignore[return-value]


def _radial_scale(vector: tuple[float, float, float], scale: float) -> tuple[float, float, float]:
    return tuple(value * scale for value in vector)  # type: ignore[return-value]


def _radial_canonical_axis(
    vector: tuple[float, float, float],
) -> tuple[float, float, float]:
    normalized = _normalized(vector)
    major = max(range(3), key=lambda index: abs(normalized[index]))
    return (
        tuple(-value for value in normalized)  # type: ignore[return-value]
        if normalized[major] < 0.0
        else normalized
    )


def _radial_distance_to_axis(
    point: tuple[float, float, float],
    origin: tuple[float, float, float],
    axis: tuple[float, float, float],
) -> float:
    offset = _radial_sub(point, origin)
    axial = _radial_scale(axis, _radial_dot(offset, axis))
    return math.sqrt(sum(value * value for value in _radial_sub(offset, axial)))


def _radial_plane_basis(
    axis: tuple[float, float, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    references = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    reference = min(references, key=lambda item: abs(_radial_dot(axis, item)))
    first = _normalized(_cross(axis, reference))
    second = _normalized(_cross(axis, first))
    return first, second


def _radial_is_complete_bore(
    solid: object,
    *,
    origin: tuple[float, float, float],
    axis: tuple[float, float, float],
    radius: float,
    axial_position: float,
) -> bool:
    try:
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON
        from OCP.gp import gp_Pnt

        classifier = BRepClass3d_SolidClassifier(solid.wrapped)
        basis_u, basis_v = _radial_plane_basis(axis)
        center = _radial_add(origin, _radial_scale(axis, axial_position))
        offset = max(0.01, min(0.1, radius * 0.01))
        for index in range(16):
            angle = math.tau * index / 16.0
            radial = _radial_add(
                _radial_scale(basis_u, math.cos(angle)),
                _radial_scale(basis_v, math.sin(angle)),
            )
            inward = _radial_add(center, _radial_scale(radial, radius - offset))
            outward = _radial_add(center, _radial_scale(radial, radius + offset))
            classifier.Perform(gp_Pnt(*inward), _RADIAL_POINT_TOLERANCE_MM)
            inward_material = classifier.State() in {TopAbs_IN, TopAbs_ON}
            classifier.Perform(gp_Pnt(*outward), _RADIAL_POINT_TOLERANCE_MM)
            outward_material = classifier.State() in {TopAbs_IN, TopAbs_ON}
            if inward_material or not outward_material:
                return False
        return True
    except Exception:
        return False


def _radial_axis_groups(
    candidates: Sequence[Mapping[str, object]], *, tolerance: float
) -> list[list[Mapping[str, object]]]:
    groups: list[list[Mapping[str, object]]] = []
    for candidate in candidates:
        axis = candidate["axis"]
        origin = candidate["origin"]
        assert isinstance(axis, tuple) and isinstance(origin, tuple)
        for group in groups:
            other_axis = group[0]["axis"]
            other_origin = group[0]["origin"]
            assert isinstance(other_axis, tuple) and isinstance(other_origin, tuple)
            alignment = abs(_radial_dot(axis, other_axis))
            if (
                alignment >= 1.0 - 1.0e-8
                and _radial_distance_to_axis(origin, other_origin, other_axis) <= tolerance
            ):
                group.append(candidate)
                break
        else:
            groups.append([candidate])
    return groups


def _radial_annulus_rows(
    solid: object,
    *,
    section_center: tuple[float, float, float],
    basis_u: tuple[float, float, float],
    basis_v: tuple[float, float, float],
    radial_min: float,
    radial_max: float,
    cancel_probe: Callable[[], bool] | None,
    deadline: float | None,
) -> list[tuple[float, list[float]]]:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt

    classifier = BRepClass3d_SolidClassifier(solid.wrapped)
    rows: list[tuple[float, list[float]]] = []
    for radial_index in range(_RADIAL_ANNULUS_SAMPLES):
        _radial_checkpoint(cancel_probe, deadline)
        fraction = (radial_index + 0.5) / _RADIAL_ANNULUS_SAMPLES
        radius = radial_min + (radial_max - radial_min) * fraction
        occupied = []
        for angular_index in range(_RADIAL_ANGLE_SAMPLES):
            angle = math.tau * angular_index / _RADIAL_ANGLE_SAMPLES
            radial = _radial_add(
                _radial_scale(basis_u, radius * math.cos(angle)),
                _radial_scale(basis_v, radius * math.sin(angle)),
            )
            point = _radial_add(section_center, radial)
            classifier.Perform(gp_Pnt(*point), _RADIAL_POINT_TOLERANCE_MM)
            occupied.append(classifier.State() in {TopAbs_IN, TopAbs_ON})
        coverage = sum(occupied) / len(occupied)
        centers = _radial_interval_centers(occupied)
        if 2 <= len(centers) <= 128 and coverage < 0.75:
            rows.append((radius, centers))
    return rows


def _radial_interval_centers(occupied: Sequence[bool]) -> list[float]:
    count = len(occupied)
    starts = [
        index for index, value in enumerate(occupied) if value and not occupied[(index - 1) % count]
    ]
    centers = []
    for start in starts:
        length = 1
        while length < count and occupied[(start + length) % count]:
            length += 1
        center = (start + (length - 1) / 2.0) % count
        centers.append(math.tau * center / count)
    return sorted(centers)


def _radial_stable_tracks(
    rows: Sequence[tuple[float, list[float]]],
) -> list[list[tuple[float, float]]]:
    if not rows:
        return []
    counts: dict[int, int] = {}
    for _radius, centers in rows:
        counts[len(centers)] = counts.get(len(centers), 0) + 1
    blade_count = max(counts, key=lambda value: (counts[value], value))
    retained = [(radius, centers) for radius, centers in rows if len(centers) == blade_count]
    if len(retained) < max(8, _RADIAL_ANNULUS_SAMPLES // 4):
        return []
    radial_span = retained[-1][0] - retained[0][0]
    total_span = rows[-1][0] - rows[0][0]
    if total_span <= 0.0 or radial_span < 0.5 * total_span:
        return []
    first_radius, first_centers = retained[0]
    tracks = [[(first_radius, center)] for center in first_centers]
    previous = list(first_centers)
    for radius, centers in retained[1:]:
        best: list[float] | None = None
        best_cost = math.inf
        for shift in range(blade_count):
            candidate = centers[shift:] + centers[:shift]
            unwrapped = [
                prior + ((angle - prior + math.pi) % math.tau - math.pi)
                for prior, angle in zip(previous, candidate, strict=True)
            ]
            cost = sum(abs(value - prior) for value, prior in zip(unwrapped, previous, strict=True))
            if cost < best_cost:
                best_cost = cost
                best = unwrapped
        assert best is not None
        if any(
            abs(value - prior) > math.radians(15.0)
            for value, prior in zip(best, previous, strict=True)
        ):
            return []
        for track, angle in zip(tracks, best, strict=True):
            track.append((radius, angle))
        previous = best
    return tracks


def _radial_track_sweep(track: Sequence[tuple[float, float]]) -> float | None:
    if len(track) < 5:
        return None
    radial_min, radial_max = track[0][0], track[-1][0]
    target = radial_min + 0.75 * (radial_max - radial_min)
    local = sorted(track, key=lambda item: abs(item[0] - target))[: min(9, len(track))]
    mean_radius = sum(item[0] for item in local) / len(local)
    mean_angle = sum(item[1] for item in local) / len(local)
    denominator = sum((item[0] - mean_radius) ** 2 for item in local)
    if denominator <= 1.0e-12:
        return None
    slope = (
        sum((radius - mean_radius) * (angle - mean_angle) for radius, angle in local) / denominator
    )
    return math.degrees(math.atan(target * slope))


def _radial_median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    midpoint = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[midpoint]
    return (ordered[midpoint - 1] + ordered[midpoint]) / 2.0


def _load_artifact_geometry_evidence(
    normalized: Mapping[str, Any],
    *,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> _ArtifactGeometryEvidence:
    step_path = Path(str(normalized["step_path"]))
    stl_path = Path(str(normalized["stl_path"]))
    step_sha256 = str(normalized["step_sha256"])
    stl_sha256 = str(normalized["stl_sha256"])
    step_size = int(normalized["step_size_bytes"])
    stl_size = int(normalized["stl_size_bytes"])
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-artifact-verification-") as scratch:
            # Canonicalize the scratch root: on macOS the temp dir resolves under
            # the /var -> /private/var symlink, and the contained generated-artifact
            # verifier rejects any output path that traverses or aliases a symlink.
            scratch_path = Path(scratch).resolve(strict=True)
            frozen_step = scratch_path / "artifact.step"
            frozen_stl = scratch_path / "artifact.stl"
            _freeze_bound_artifact(
                step_path,
                frozen_step,
                expected_sha256=step_sha256,
                expected_size=step_size,
                maximum_bytes=_MAX_STEP_BYTES,
                label="STEP",
            )
            _freeze_bound_artifact(
                stl_path,
                frozen_stl,
                expected_sha256=stl_sha256,
                expected_size=stl_size,
                maximum_bytes=MAX_STL_BYTES,
                label="STL",
            )
            rederived_stl = scratch_path / "step-derived.stl"
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise VerificationContractError("artifact verification deadline elapsed")
                timeout_s = max(1, min(60, math.ceil(remaining)))
            else:
                timeout_s = 60
            declared_output_structure = normalized.get("declared_output_structure")
            expected_solid_count = (
                validate_declared_output_structure(declared_output_structure)[
                    "expected_solid_count"
                ]
                if declared_output_structure is not None
                else 1
            )
            measured_step = verify_generated_step_artifact_with_declared_structure(
                frozen_step,
                expected_sha256=step_sha256,
                expected_size_bytes=step_size,
                expected_solid_count=expected_solid_count,
                canonical_stl_path=rederived_stl,
                expected_stl_sha256=stl_sha256,
                expected_stl_size_bytes=stl_size,
                timeout_s=timeout_s,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
            if not measured_step.ok:
                status = _bounded_note(measured_step.status)
                error_type = _bounded_note(measured_step.error_type)
                error = _bounded_note(measured_step.error)
                if status == "containment_error":
                    raise _ArtifactVerificationUnavailable(
                        status=status,
                        error_type=error_type,
                        error=error,
                    )
                raise VerificationContractError(
                    "artifact STEP could not be independently imported and bound to its STL "
                    f"({status}/{error_type}): {error}"
                )
            facts = measured_step.facts
            if (
                not isinstance(facts, Mapping)
                or facts.get("kind") != "verified_generated_step_artifact"
                or facts.get("is_valid") is not True
                or facts.get("source_sha256") != step_sha256
                or facts.get("source_size_bytes") != step_size
                or facts.get("canonical_stl_sha256") != stl_sha256
                or facts.get("canonical_stl_size_bytes") != stl_size
                or facts.get("solid_count") != expected_solid_count
            ):
                raise VerificationContractError(
                    "artifact STEP could not be independently imported and bound to its STL"
                )
            bounding_box = _artifact_step_bounding_box(facts)
            volume = _artifact_number(
                facts.get("volume_mm3"),
                positive=True,
                label="STEP volume",
            )
            stl_measurements = verify_stl_mesh(
                frozen_stl,
                expected_volume_mm3=volume,
                maximum_volume_delta_fraction=_ARTIFACT_MAX_VOLUME_DELTA_FRACTION,
            ).as_metadata()
            stl_bytes = _bounded_file_bytes(
                frozen_stl,
                maximum_bytes=MAX_STL_BYTES,
                expected_sha256=stl_sha256,
                expected_size=stl_size,
                label="STL",
            )
            mesh = parse_stl(stl_bytes)
            _require_artifact_mesh_matches_step(mesh, bounding_box)
    except VerificationContractError:
        raise
    except (
        _MeasurementUnavailable,
        StepMeasurementError,
        StlSceneError,
        StlVerificationError,
    ) as exc:
        # Carry the cause. `from exc` preserves the chain for a debugger, but the
        # MESSAGE is what reaches a report, a log line and a person -- and
        # "do not prove matching solid geometry" names neither which check failed nor
        # by how much. Diagnosing it meant re-deriving the whole comparison by hand.
        raise VerificationContractError(
            "artifact STEP and STL do not prove matching solid geometry "
            f"({type(exc).__name__}): {exc}"
        ) from exc
    return _ArtifactGeometryEvidence(
        mesh=mesh,
        step_facts=dict(facts),
        stl_bytes=stl_bytes,
        stl_measurements=stl_measurements,
    )


def _artifact_step_bounding_box(facts: Mapping[str, Any]) -> dict[str, float]:
    value = facts.get("bounding_box_mm")
    if not isinstance(value, Mapping):
        raise VerificationContractError(
            "artifact STEP omitted its independently measured bounding box"
        )
    result: dict[str, float] = {}
    for axis in "xyz":
        for suffix in ("min", "max", "size"):
            key = f"{axis}_{suffix}"
            result[key] = _artifact_number(
                value.get(key),
                positive=suffix == "size",
                label=f"STEP bounding box {key}",
                allow_negative=suffix != "size",
            )
        if not math.isclose(
            result[f"{axis}_max"] - result[f"{axis}_min"],
            result[f"{axis}_size"],
            rel_tol=1.0e-9,
            abs_tol=1.0e-7,
        ):
            raise VerificationContractError("artifact STEP bounding box evidence is inconsistent")
    return result


def _require_artifact_mesh_matches_step(
    mesh: StlMesh,
    bounding_box: Mapping[str, float],
) -> None:
    for index, axis in enumerate("xyz"):
        if (
            abs(mesh.minimum[index] - bounding_box[f"{axis}_min"]) > DEFAULT_DIMENSION_TOLERANCE_MM
            or abs(mesh.maximum[index] - bounding_box[f"{axis}_max"])
            > DEFAULT_DIMENSION_TOLERANCE_MM
        ):
            raise VerificationContractError(
                "artifact STL envelope does not match the independently imported STEP"
            )


def _validated_model(
    model: object,
    *,
    workspace_root: Path | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    if not isinstance(model, Mapping):
        raise VerificationContractError("verification model must be an object")
    stl_path = _model_path(
        model.get("stl_path"),
        label="stl_path",
        workspace_root=workspace_root,
    )
    step_path = _model_path(
        model.get("step_path"),
        label="step_path",
        workspace_root=workspace_root,
    )
    build_plan = model.get("build_plan")
    if not isinstance(build_plan, dict):
        raise VerificationContractError("verification model build_plan must be an object")
    return stl_path, step_path, build_plan


def _model_path(
    value: object,
    *,
    label: str,
    workspace_root: Path | None = None,
) -> Path:
    try:
        encoded = value.encode("utf-8") if isinstance(value, str) else b""
    except UnicodeEncodeError as exc:
        raise VerificationContractError(
            f"verification model {label} must be a bounded path"
        ) from exc
    if not isinstance(value, str) or not encoded or len(encoded) > 4_096:
        raise VerificationContractError(f"verification model {label} must be a bounded path")
    path = Path(value)
    if not path.is_absolute():
        raise VerificationContractError(f"verification model {label} must be absolute")
    if path.is_symlink():
        raise VerificationContractError(f"verification model {label} must not be a symlink")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise VerificationContractError(f"verification model {label} is not a file") from exc
    if not resolved.is_file():
        raise VerificationContractError(f"verification model {label} is not a file")
    if workspace_root is not None and not resolved.is_relative_to(workspace_root):
        raise VerificationContractError(
            f"verification model {label} is outside the executor workspace"
        )
    return resolved


__all__ = [
    "ARTIFACT_VERIFICATION_CONTRACT_VERSION",
    "ArtifactMeasurementRunner",
    "ArtifactViewportCapture",
    "DEFAULT_MEASUREMENT_REGISTRY",
    "KernelMeasurementRunner",
    "TechnicalViewportCapture",
    "build_vision_inspector",
    "declared_output_structure_for_build_plan",
    "scope_artifact_integrity_check",
    "validate_artifact_verification_model",
    "validate_declared_output_structure",
]
