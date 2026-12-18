"""Validation-tier metadata for the existing deterministic controller."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from agent_orchestrator import DesignRunController
from design_state import Assumption, Requirement, ValidationResult

from .models import ValidationTier


MOCKUP_DISCLOSURE = (
    "Required checks were not all derived, measured, and passing; validation remains mockup-only."
)
_VERIFIER_METHOD_CLASSES = frozenset({"measured_from_solid", "certified_by_replay_and_incidence"})


def _artifact_evidence_kind(value: object) -> str | None:
    if isinstance(value, dict):
        kind = value.get("artifact_kind")
    else:
        kind = getattr(value, "artifact_kind", None)
    return kind if isinstance(kind, str) else None


def _required_geometry_evidence_is_sufficient(
    results: Sequence[ValidationResult],
) -> bool:
    geometric_results = [result for result in results if result.requires_geometry_evidence]
    kinds = {
        kind
        for result in geometric_results
        for evidence in result.evidence
        if (kind := _artifact_evidence_kind(evidence)) is not None
    }
    if "facts" not in kinds or not ({"step", "stl"} & kinds):
        return False
    for result in geometric_results:
        if result.measured.get("method_class") != "generated_cad_authoring":
            continue
        raw_methods = result.measured.get("verification_method_classes")
        methods = (
            {item for item in raw_methods if isinstance(item, str)}
            if isinstance(raw_methods, list)
            else set()
        )
        if not methods & _VERIFIER_METHOD_CLASSES or "other" not in kinds:
            return False
    return True


def validation_tier_from_evidence(
    entities: Sequence[object],
    results: Sequence[ValidationResult],
    *,
    run_passed: bool,
) -> ValidationTier:
    """Return proven only when every active requirement has passing evidence."""

    requirements = [
        entity
        for entity in entities
        if isinstance(entity, Requirement) and entity.status == "active"
    ]
    if not run_passed or not requirements:
        return "mockup"
    for requirement in requirements:
        if requirement.unverifiable or not requirement.verified_by:
            return "mockup"
        matches = [
            result
            for result in results
            if result.check in requirement.verified_by and result.status == "pass"
        ]
        if not matches:
            return "mockup"
        if requirement.kind in {
            "geometric",
            "interface",
            "manufacturing",
        } and not _required_geometry_evidence_is_sufficient(matches):
            return "mockup"
    return "proven"


class TieredDesignRunController(DesignRunController):
    """Stamp controller-native reports and scenes before their evidence commit."""

    def __init__(
        self,
        *args,
        validation_tier: ValidationTier | Literal["evidence"],
        validation_assumptions: list[str] | tuple[str, ...] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        entity_assumptions = [
            entity.text for entity in self.entities if isinstance(entity, Assumption)
        ]
        self._evidence_driven_tier = validation_tier == "evidence"
        self._declared_assumptions = tuple(
            dict.fromkeys(validation_assumptions or entity_assumptions)
        )
        self.validation_tier: ValidationTier = "mockup"
        if validation_tier != "evidence":
            self.validation_tier = validation_tier
        self._refresh_tier_metadata()

    def _refresh_tier_metadata(self) -> None:
        assumptions = list(self._declared_assumptions)
        if self.validation_tier == "mockup" and MOCKUP_DISCLOSURE not in assumptions:
            assumptions.append(MOCKUP_DISCLOSURE)
        self.validation_assumptions = tuple(assumptions)
        self.run.trigger.update(
            {
                "validation_tier": self.validation_tier,
                "validation_assumptions": json.dumps(
                    self.validation_assumptions, separators=(",", ":")
                ),
            }
        )

    def _finalize(self, results, poses, report_only: bool = False) -> None:
        if self._evidence_driven_tier:
            self.validation_tier = validation_tier_from_evidence(
                self.entities,
                results,
                run_passed=not report_only,
            )
            self._refresh_tier_metadata()
        super()._finalize(results, poses, report_only=report_only)
        self._stamp_report()
        if not report_only:
            self._stamp_scene()

    def _stamp_report(self) -> None:
        path = self.rundir.artifacts / "report.md"
        # Controller recovery tests deliberately replace _finalize with a tiny
        # no-artifact harness. Tier metadata must not make that harness invent
        # files its package contract explicitly omits.
        if not path.is_file():
            return
        content = path.read_text(encoding="utf-8")
        lines = [
            f"Validation tier: **{self.validation_tier.upper()}**",
            "",
            "## Assumptions",
            "",
            *(
                [f"- {assumption}" for assumption in self.validation_assumptions]
                or ["- None recorded."]
            ),
            "",
        ]
        title, separator, remainder = content.partition("\n")
        path.write_text(title + separator + "\n".join(lines) + remainder, encoding="utf-8")
        self._refresh_artifact(path, "report_md")

    def _stamp_scene(self) -> None:
        path = self.rundir.artifacts / "scene.json"
        if not path.is_file():
            return
        scene = json.loads(path.read_text(encoding="utf-8"))
        scene["tier"] = self.validation_tier
        scene["assumptions"] = list(self.validation_assumptions)
        path.write_text(
            json.dumps(scene, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        self._refresh_artifact(path, "scene_json")

    def _refresh_artifact(self, path: Path, kind: str) -> None:
        matches = [
            artifact
            for artifact in self._artifacts_by_id.values()
            if artifact.kind == kind and Path(artifact.path).name == path.name
        ]
        if len(matches) != 1:
            raise RuntimeError(f"expected one registered {kind} artifact")
        artifact = matches[0]
        refreshed = artifact.model_copy(
            update={"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        )
        self.store.save(refreshed)
        self._artifacts_by_id[artifact.id] = refreshed
