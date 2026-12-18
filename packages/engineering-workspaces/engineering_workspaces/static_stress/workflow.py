"""Hash-bound orchestration of Gmsh, CalculiX, parsing, and publication."""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .artifacts import (
    ArtifactPublisher,
    ArtifactResolver,
    EngineeringBoundaryError,
    invocation_checkpoint,
    invocation_generation,
    publish_file,
    read_resolved_bytes,
    sha256_file,
)
from .calculix_adapter import CalculixAdapter
from .contracts import StaticStressRequest
from .gmsh_adapter import GmshAdapter


class StaticStressWorkflowError(EngineeringBoundaryError):
    """The static stress workflow could not produce solver-backed evidence."""


class StaticStressService:
    def __init__(
        self,
        *,
        resolver: ArtifactResolver,
        publisher: ArtifactPublisher,
        gmsh: GmshAdapter,
        calculix: CalculixAdapter,
    ) -> None:
        self.resolver = resolver
        self.publisher = publisher
        self.gmsh = gmsh
        self.calculix = calculix

    def handle(self, invocation: Mapping[str, Any]) -> dict[str, Any]:
        invocation_checkpoint(invocation)
        generation = invocation_generation(invocation)
        request = StaticStressRequest.from_mapping(invocation)
        source = self.resolver.resolve(
            request.geometry_artifact_id,
            expected_sha256=request.geometry_artifact_sha256,
            generation=generation,
        )
        source_ref, source_bytes = read_resolved_bytes(
            self.resolver,
            source,
            expected_id=request.geometry_artifact_id,
            expected_sha256=request.geometry_artifact_sha256,
            generation=generation,
        )
        extension = _geometry_extension(source_ref.kind, source_ref.media_type)
        with tempfile.TemporaryDirectory(prefix="lattice-static-stress-") as temporary:
            workspace = Path(temporary)
            geometry_path = workspace / f"source{extension}"
            geometry_path.write_bytes(source_bytes)
            invocation_checkpoint(invocation)
            mesh_run = self.gmsh.mesh(
                geometry_path,
                request.mesh,
                workspace,
                checkpoint=lambda: invocation_checkpoint(invocation),
            )
            solver_run = self.calculix.solve(
                mesh_run.mesh,
                request,
                workspace,
                checkpoint=lambda: invocation_checkpoint(invocation),
            )
            invocation_checkpoint(invocation)
            summary = solver_run.results.summary(
                yield_strength_mpa=request.material.yield_strength_mpa
            )
            result_path = workspace / "results.json"
            visual_path = workspace / "visual-fields.json"
            _write_json(
                result_path,
                {
                    "schema_version": 1,
                    "backend": "gmsh-calculix",
                    "units": {
                        "length": "mm",
                        "force": "N",
                        "stress": "MPa",
                        "strain": "1",
                    },
                    "summary": summary,
                    "mesh": mesh_run.mesh.stats.as_mapping(),
                    "selections": [item.as_mapping() for item in solver_run.deck.selections],
                    "applied_surface_force_n": list(solver_run.deck.applied_force_n),
                    "applied_body_force_n": list(solver_run.deck.applied_body_force_n),
                    "support_applied_force_correction_n": list(
                        solver_run.deck.support_applied_force_n
                    ),
                    "gravity_mm_s2": [list(item) for item in solver_run.deck.gravity_mm_s2],
                },
            )
            _write_json(visual_path, solver_run.results.visual_fields)
            evidence_path = workspace / "evidence.json"
            _write_json(
                evidence_path,
                {
                    "schema_version": 1,
                    "request_sha256": _digest_json(dict(invocation)),
                    "input": {
                        "artifact_id": source_ref.id,
                        "sha256": source_ref.sha256,
                        "size_bytes": source_ref.size_bytes,
                        "kind": source_ref.kind,
                        "media_type": source_ref.media_type,
                    },
                    "backend": {
                        "mesher": "gmsh",
                        "mesher_version": mesh_run.backend_version,
                        "solver": "calculix",
                        "solver_version": solver_run.backend_version,
                        "element_type": "C3D4",
                    },
                    "converged": solver_run.results.converged,
                    "reaction_evidence": {
                        "source": "CalculiX RF at BCALL nodes",
                        "known_support_load_correction_n": list(
                            solver_run.deck.support_applied_force_n
                        ),
                        "corrected_reaction_force_n": list(
                            solver_run.results.reaction_force_n
                        ),
                    },
                    "mesh": mesh_run.mesh.stats.as_mapping(),
                    "selections": [item.as_mapping() for item in solver_run.deck.selections],
                    "files": {
                        "mesh.msh": sha256_file(mesh_run.mesh_path),
                        "analysis.inp": sha256_file(solver_run.deck_path),
                        "analysis.frd": sha256_file(solver_run.frd_path),
                        "analysis.dat": sha256_file(solver_run.dat_path),
                        "analysis.sta": sha256_file(solver_run.sta_path),
                        "results.json": sha256_file(result_path),
                        "visual-fields.json": sha256_file(visual_path),
                    },
                },
            )
            files = (
                (result_path, "fea-results", "application/json"),
                (visual_path, "fea-visual-fields", "application/json"),
                (evidence_path, "fea-evidence", "application/json"),
                (mesh_run.mesh_path, "fea-mesh", "application/vnd.gmsh"),
                (solver_run.deck_path, "fea-input-deck", "text/plain"),
                (solver_run.frd_path, "fea-solver-field-output", "text/plain"),
                (solver_run.dat_path, "fea-solver-report", "text/plain"),
                (solver_run.sta_path, "fea-solver-status", "text/plain"),
            )
            artifacts = []
            for path, kind, media_type in files:
                invocation_checkpoint(invocation)
                reference = _publish_checked(
                    self.publisher,
                    path,
                    kind=kind,
                    media_type=media_type,
                    generation=generation,
                )
                invocation_checkpoint(invocation)
                artifacts.append(reference)
            output = {
                "status": "completed",
                "backend": "gmsh-calculix",
                "converged": True,
                "max_displacement_mm": summary["max_displacement_mm"],
                "max_von_mises_stress_mpa": summary["max_von_mises_stress_mpa"],
                "max_principal_strain": summary["max_principal_strain"],
                "factor_of_safety_available": summary["factor_of_safety"] is not None,
                "results_artifact_id": artifacts[0]["id"],
                "visual_fields_artifact_id": artifacts[1]["id"],
                "evidence_artifact_id": artifacts[2]["id"],
                "mesh_node_count": mesh_run.mesh.stats.node_count,
                "mesh_element_count": mesh_run.mesh.stats.element_count,
                "mesh_minimum_quality": mesh_run.mesh.stats.minimum_quality,
            }
            if summary["factor_of_safety"] is not None:
                output["factor_of_safety"] = summary["factor_of_safety"]
            return {
                "output": output,
                "artifacts": artifacts,
                "events": [{"kind": "fea-evidence", "sha256": artifacts[2]["sha256"]}],
            }


def _geometry_extension(kind: str, media_type: str) -> str:
    normalized = (kind.casefold(), media_type.casefold())
    if normalized[0] in {"stl", "mesh-stl", "geometry-stl"} or normalized[1] in {
        "model/stl",
        "application/sla",
        "application/vnd.ms-pki.stl",
    }:
        return ".stl"
    if normalized[0] in {"step", "geometry-step"} or normalized[1] in {
        "model/step",
        "application/step",
    }:
        return ".step"
    if normalized[0] in {"brep", "geometry-brep"} or normalized[1] == "model/brep":
        return ".brep"
    raise StaticStressWorkflowError("geometry artifact is not STL, STEP, or BREP")


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise StaticStressWorkflowError("request or evidence is not strict JSON") from exc


def _digest_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.write_text(f"{_canonical_json(value)}\n", encoding="utf-8")


def _publish_checked(
    publisher: ArtifactPublisher,
    path: Path,
    *,
    kind: str,
    media_type: str,
    generation: str,
) -> dict[str, Any]:
    return publish_file(
        publisher,
        path,
        kind=kind,
        media_type=media_type,
        generation=generation,
    )
