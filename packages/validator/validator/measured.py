"""Strict compatibility adapter for canonical STEP measurement facts."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal, Mapping

MeasurementStatus = Literal["measured", "not_evaluated", "execution_error"]


@dataclass(frozen=True, slots=True)
class MeasuredGeometry:
    """One validated view of hash-bound, independently re-imported geometry."""

    status: MeasurementStatus
    facts: Mapping[str, Any] | None = None
    error: str | None = None

    @property
    def usable(self) -> bool:
        return self.status == "measured" and self.facts is not None

    @property
    def artifact_sha256(self) -> str | None:
        if not self.usable:
            return None
        value = self.facts.get("source_sha256")
        return value if isinstance(value, str) else None

    def axis_aligned_bounds(self) -> dict[str, list[float]] | None:
        if not self.usable:
            return None
        bounds = self.facts.get("bounding_box_mm")
        if not isinstance(bounds, Mapping):
            return None
        names = ("x_min", "y_min", "z_min", "x_max", "y_max", "z_max")
        values = [bounds.get(name) for name in names]
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in values
        ):
            return None
        minimum = [float(value) for value in values[:3]]
        maximum = [float(value) for value in values[3:]]
        if any(left >= right for left, right in zip(minimum, maximum, strict=True)):
            return None
        return {"min": minimum, "max": maximum}

    def hole_probe_results(self, prefix: str | None = None) -> list[dict[str, Any]]:
        if not self.usable:
            return []
        probes = self.facts.get("hole_probe_results")
        if not isinstance(probes, list) or not all(isinstance(probe, dict) for probe in probes):
            return []
        if prefix is None:
            return list(probes)
        probe_prefix = f"{prefix}-"
        return [
            probe
            for probe in probes
            if isinstance(probe.get("id"), str)
            and probe["id"].startswith(probe_prefix)
            and probe["id"][len(probe_prefix) :].isdecimal()
        ]


def _full_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _validated_facts(value: object) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    solid_count = value.get("solid_count")
    solids = value.get("solids")
    if (
        value.get("kind") != "verified_step_measurements"
        or value.get("length_unit") != "mm"
        or value.get("coordinate_convention") != "right-handed-z-up"
        or value.get("solid_policy") != "all_relevant_solids"
        or value.get("is_valid") is not True
        or not isinstance(value.get("measurement_method_version"), str)
        or not value["measurement_method_version"]
        or not _full_sha256(value.get("source_sha256"))
        or isinstance(value.get("source_size_bytes"), bool)
        or not isinstance(value.get("source_size_bytes"), int)
        or value["source_size_bytes"] <= 0
        or isinstance(solid_count, bool)
        or not isinstance(solid_count, int)
        or solid_count < 1
        or not isinstance(solids, list)
        or len(solids) != solid_count
    ):
        return None
    for solid in solids:
        if (
            not isinstance(solid, Mapping)
            or not isinstance(solid.get("solid_id"), str)
            or solid.get("artifact_sha256") != value["source_sha256"]
            or solid.get("is_valid") is not True
        ):
            return None
    return value


def _measured_geometry_payload(payload: object) -> MeasuredGeometry:
    """Validate one explicitly selected measurement payload."""

    if not isinstance(payload, Mapping):
        return MeasuredGeometry(
            status="execution_error",
            error="geometry measurement payload is malformed",
        )
    status = payload.get("status")
    if status == "error":
        message = payload.get("error")
        return MeasuredGeometry(
            status="execution_error",
            error=(
                message
                if isinstance(message, str) and message
                else "geometry measurement failed without an error message"
            ),
        )
    if status != "ok":
        return MeasuredGeometry(
            status="execution_error",
            error="geometry measurement payload has an invalid status",
        )
    facts = _validated_facts(payload.get("facts"))
    if facts is None:
        return MeasuredGeometry(
            status="execution_error",
            error="geometry measurement facts are incomplete or not hash-bound",
        )
    return MeasuredGeometry(status="measured", facts=facts)


def measured_geometry(context: Any) -> MeasuredGeometry:
    """Return canonical evidence; legacy facts are never promoted to a pass.

    Legacy facts remain available to individual checks as failure-only
    compatibility signals. This adapter accepts only independently re-imported,
    artifact-hash-bound STEP measurements as positive measured evidence.
    """

    explicit = getattr(context, "geometry_evidence", None)
    parent_facts = getattr(context, "facts", {})
    payload: object
    if explicit:
        payload = explicit
    elif isinstance(parent_facts, Mapping) and "measured_geometry" in parent_facts:
        payload = parent_facts["measured_geometry"]
    elif (
        isinstance(parent_facts, Mapping)
        and parent_facts.get("kind") == "verified_step_measurements"
    ):
        payload = {"status": "ok", "facts": parent_facts}
    else:
        return MeasuredGeometry(
            status="not_evaluated",
            error="no hash-bound STEP measurement evidence is available",
        )
    return _measured_geometry_payload(payload)


def measured_geometry_for_component(
    context: Any,
    component_id: str,
) -> MeasuredGeometry:
    """Select one component's hash-bound evidence from an assembly context.

    Per-part checks carry measurement facts directly.  Assembly checks carry a
    ``parts`` mapping so evidence for two different through-interfaces is never
    silently borrowed from whichever generated part happened to run last.
    """

    parent_facts = getattr(context, "facts", {})
    if isinstance(parent_facts, Mapping) and "parts" in parent_facts:
        parts = parent_facts["parts"]
        if not isinstance(parts, Mapping):
            return MeasuredGeometry(
                status="execution_error",
                error="assembly component measurement map is malformed",
            )
        if component_id not in parts:
            return MeasuredGeometry(
                status="not_evaluated",
                error=f"no hash-bound STEP evidence is available for {component_id}",
            )
        part_facts = parts[component_id]
        if not isinstance(part_facts, Mapping):
            return MeasuredGeometry(
                status="execution_error",
                error=f"measurement facts for {component_id} are malformed",
            )
        if "measured_geometry" in part_facts:
            return _measured_geometry_payload(part_facts["measured_geometry"])
        if part_facts.get("kind") == "verified_step_measurements":
            return _measured_geometry_payload({"status": "ok", "facts": part_facts})
        return MeasuredGeometry(
            status="not_evaluated",
            error=f"no hash-bound STEP evidence is available for {component_id}",
        )
    return measured_geometry(context)


__all__ = [
    "MeasuredGeometry",
    "MeasurementStatus",
    "measured_geometry",
    "measured_geometry_for_component",
]
