"""Semantic topology observation and selector resolution for the feature kernel.

OpenCascade sub-shape indexes are useful diagnostics, but they are not stable
references.  This module rebuilds semantic observations from the current shape
on every generation and resolves selectors from geometry, direction,
measurements, ownership snapshots, and deterministic disambiguators.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence


_ROUND_DIGITS = 7
_DEFAULT_LINEAR_TOLERANCE_MM = 1.0e-6
_DEFAULT_ANGULAR_TOLERANCE_DEG = 0.1


class SelectorResolutionError(ValueError):
    """A semantic selector matched no topology or remained ambiguous."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        selector_id: str | None = None,
        candidate_count: int | None = None,
    ) -> None:
        self.code = code
        self.selector_id = selector_id
        self.candidate_count = candidate_count
        super().__init__(message)


def _round(value: float) -> float:
    rounded = round(float(value), _ROUND_DIGITS)
    return 0.0 if rounded == 0.0 else rounded


def _xyz(value: Any) -> tuple[float, float, float]:
    if hasattr(value, "toTuple"):
        value = value.toTuple()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise TypeError("expected a three-component vector")
    if len(value) != 3:
        raise ValueError("expected a three-component vector")
    result = tuple(float(component) for component in value)
    if not all(math.isfinite(component) for component in result):
        raise ValueError("vector components must be finite")
    return result


def _unit(value: Any) -> tuple[float, float, float]:
    x, y, z = _xyz(value)
    magnitude = math.sqrt(x * x + y * y + z * z)
    if magnitude <= 1.0e-15:
        raise ValueError("direction must be non-zero")
    return (x / magnitude, y / magnitude, z / magnitude)


def _dot(left: Sequence[float], right: Sequence[float]) -> float:
    return sum(float(a) * float(b) for a, b in zip(left, right, strict=True))


def _cross(
    left: Sequence[float], right: Sequence[float]
) -> tuple[float, float, float]:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _shape(value: Any) -> Any:
    if hasattr(value, "val"):
        return value.val()
    return value


def _geometry_class(item: Any) -> str:
    try:
        geometry = str(item.geomType()).strip().lower()
    except Exception:
        geometry = type(item).__name__.lower()
    aliases = {
        "beziercurve": "bezier",
        "bsplinecurve": "bspline",
        "offsetcurve": "offset",
        "surfaceofextrusion": "extrusion",
        "surfaceofrevolution": "revolution",
    }
    return aliases.get(geometry, geometry)


def _center(item: Any) -> tuple[float, float, float]:
    try:
        return _xyz(item.Center())
    except Exception:
        box = item.BoundingBox()
        return (
            (float(box.xmin) + float(box.xmax)) / 2.0,
            (float(box.ymin) + float(box.ymax)) / 2.0,
            (float(box.zmin) + float(box.zmax)) / 2.0,
        )


def _face_direction(face: Any) -> tuple[float, float, float] | None:
    try:
        return _unit(face.normalAt())
    except Exception:
        try:
            return _unit(face.normalAt(face.Center()))
        except Exception:
            return None


def _edge_direction(edge: Any, geometry_class: str) -> tuple[float, float, float] | None:
    try:
        tangent = _unit(edge.tangentAt(0.5))
    except Exception:
        return None
    if geometry_class not in {"circle", "ellipse"}:
        return tangent
    try:
        radial = _unit(
            tuple(
                point - center
                for point, center in zip(
                    _xyz(edge.positionAt(0.0)), _center(edge), strict=True
                )
            )
        )
        return _unit(_cross(radial, tangent))
    except Exception:
        return tangent


def _measurements(item: Any, topology_type: str) -> dict[str, float]:
    measured: dict[str, float] = {}
    if topology_type == "edge":
        try:
            measured["length_mm"] = _round(item.Length())
        except Exception:
            pass
        try:
            measured["radius_mm"] = _round(item.radius())
            measured["diameter_mm"] = _round(2.0 * item.radius())
        except Exception:
            pass
    elif topology_type == "face":
        try:
            measured["area_mm2"] = _round(item.Area())
        except Exception:
            pass
        try:
            measured["radius_mm"] = _round(item.radius())
            measured["diameter_mm"] = _round(2.0 * item.radius())
        except Exception:
            pass
    return measured


def _topology_items(value: Any, topology_type: str) -> list[Any]:
    shape = _shape(value)
    method_name = {
        "edge": "Edges",
        "face": "Faces",
        "vertex": "Vertices",
    }.get(topology_type)
    if method_name is None:
        raise ValueError("topology_type must be edge, face, or vertex")
    method = getattr(shape, method_name, None)
    if method is None:
        return []
    return list(method())


@dataclass(frozen=True, slots=True)
class TopologyCandidate:
    """One freshly observed OpenCascade sub-shape."""

    topology_type: str
    geometry_class: str
    centroid_mm: tuple[float, float, float]
    direction: tuple[float, float, float] | None
    dimensions: Mapping[str, float]
    fingerprint: str
    debug_kernel_index: int
    shape: Any

    def as_observation(self) -> dict[str, Any]:
        fingerprint: dict[str, Any] = {
            "geometry_class": self.geometry_class,
            "centroid_mm": [_round(value) for value in self.centroid_mm],
            "dimensions": dict(sorted(self.dimensions.items())),
            "topology_type": self.topology_type,
        }
        if self.direction is not None:
            fingerprint["direction"] = [_round(value) for value in self.direction]
        return {
            "fingerprint": fingerprint,
            "fingerprint_id": self.fingerprint,
            # Diagnostic only. Resolver inputs deliberately never accept this field.
            "debug_kernel_index": self.debug_kernel_index,
        }


def observe_topology(value: Any, topology_type: str) -> tuple[TopologyCandidate, ...]:
    """Observe and deterministically order the requested current topology."""

    records: list[tuple[dict[str, Any], Any, int]] = []
    for kernel_index, item in enumerate(_topology_items(value, topology_type)):
        geometry_class = _geometry_class(item)
        centroid = tuple(_round(component) for component in _center(item))
        if topology_type == "face":
            direction = _face_direction(item)
        elif topology_type == "edge":
            direction = _edge_direction(item, geometry_class)
        else:
            direction = None
        if direction is not None:
            direction = tuple(_round(component) for component in direction)
        dimensions = _measurements(item, topology_type)
        semantic = {
            "centroid_mm": centroid,
            "dimensions": dimensions,
            "direction": direction,
            "geometry_class": geometry_class,
            "topology_type": topology_type,
        }
        records.append((semantic, item, kernel_index))

    records.sort(
        key=lambda record: (
            json.dumps(record[0], sort_keys=True, separators=(",", ":")),
            record[2],
        )
    )
    candidates: list[TopologyCandidate] = []
    duplicate_counts: dict[str, int] = {}
    for semantic, item, kernel_index in records:
        payload = json.dumps(semantic, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
        ordinal = duplicate_counts.get(digest, 0)
        duplicate_counts[digest] = ordinal + 1
        fingerprint = f"{topology_type}:{digest}:{ordinal}"
        candidates.append(
            TopologyCandidate(
                topology_type=topology_type,
                geometry_class=semantic["geometry_class"],
                centroid_mm=semantic["centroid_mm"],
                direction=semantic["direction"],
                dimensions=semantic["dimensions"],
                fingerprint=fingerprint,
                debug_kernel_index=kernel_index,
                shape=item,
            )
        )
    return tuple(candidates)


def snapshot_topology(value: Any) -> dict[str, list[dict[str, Any]]]:
    """Create a JSON-safe semantic snapshot for one feature output."""

    return {
        topology_type: [
            candidate.as_observation()
            for candidate in observe_topology(value, topology_type)
        ]
        for topology_type in ("face", "edge", "vertex")
    }


def _selector_type(selector: Mapping[str, Any]) -> str:
    topology_type = selector.get("topology_type", selector.get("target_kind"))
    if topology_type is None and selector.get("kind") in {"face", "edge", "vertex"}:
        topology_type = selector["kind"]
    if topology_type not in {"face", "edge", "vertex"}:
        raise SelectorResolutionError(
            "selector_invalid",
            "selector topology_type must be edge, face, or vertex",
            selector_id=_selector_id(selector),
        )
    return str(topology_type)


def _selector_id(selector: Mapping[str, Any]) -> str:
    raw = selector.get("id", "anonymous-selector")
    return str(raw)[:128]


_EDGE_INTENT_ALIASES = {
    "outside_corner_edges": "rectangular_plate_outside_corner_edges",
    "outside_corners": "rectangular_plate_outside_corner_edges",
    "outside_end_edges": "shaft_outside_end_edges",
    "outside_start_edge": "shaft_outside_start_edge",
    "outside_end_edge": "shaft_outside_end_edge",
}


def _selector_invalid(selector: Mapping[str, Any], message: str) -> SelectorResolutionError:
    return SelectorResolutionError(
        "selector_invalid",
        message,
        selector_id=_selector_id(selector),
    )


def _intent_default(
    selector: Mapping[str, Any],
    normalized: dict[str, Any],
    key: str,
    value: Any,
) -> None:
    if key in normalized and normalized[key] != value:
        raise _selector_invalid(
            selector,
            f"semantic intent {normalized['intent']!r} requires {key}={value!r}",
        )
    normalized[key] = value


def _normalize_selector_intent(
    selector: Mapping[str, Any], topology_type: str
) -> dict[str, Any]:
    """Expand the small, auditable vocabulary used by CAD authoring plans."""

    normalized = dict(selector)
    raw_intent = selector.get("intent", selector.get("semantic_role"))
    if raw_intent is None:
        return normalized
    intent = str(raw_intent).strip().lower().replace("-", "_").replace(" ", "_")
    intent = _EDGE_INTENT_ALIASES.get(intent, intent)
    supported = {
        "rectangular_plate_outside_corner_edges",
        "shaft_outside_end_edges",
        "shaft_outside_start_edge",
        "shaft_outside_end_edge",
    }
    if intent not in supported:
        raise _selector_invalid(selector, f"unsupported semantic selector intent {intent!r}")
    if topology_type != "edge":
        raise _selector_invalid(selector, f"semantic intent {intent!r} requires target_kind='edge'")

    direction = selector.get("direction", selector.get("axis"))
    if direction is None:
        raise _selector_invalid(selector, f"semantic intent {intent!r} requires a direction axis")
    try:
        direction = list(_unit(direction))
    except (TypeError, ValueError, OverflowError) as exc:
        raise _selector_invalid(selector, f"semantic intent {intent!r} has an invalid direction axis") from exc

    normalized["intent"] = intent
    normalized["direction"] = direction
    if intent == "rectangular_plate_outside_corner_edges":
        _intent_default(selector, normalized, "geometry_class", "line")
        _intent_default(selector, normalized, "cardinality", "all")
        _intent_default(selector, normalized, "expected_count", 4)
        return normalized

    _intent_default(selector, normalized, "geometry_class", "circle")
    _intent_default(selector, normalized, "cardinality", "all")
    if intent == "shaft_outside_end_edges":
        expected_count = 2
        sense = "both"
    elif intent == "shaft_outside_start_edge":
        expected_count = 1
        sense = "min"
    else:
        expected_count = 1
        sense = "max"
    _intent_default(selector, normalized, "expected_count", expected_count)
    _intent_default(
        selector,
        normalized,
        "disambiguator",
        {
            "kind": "extremum_along",
            "direction": direction,
            "sense": sense,
            "retain_ties": True,
            "per_extremum": {"kind": "largest", "field": "radius_mm"},
        },
    )
    return normalized


def _owner_fingerprints(
    owner_snapshots: Mapping[str, Any] | None,
    owner_id: str,
    topology_type: str,
) -> set[str]:
    if not owner_snapshots or owner_id not in owner_snapshots:
        return set()
    snapshot = owner_snapshots[owner_id]
    if not isinstance(snapshot, Mapping):
        return set()
    values = snapshot.get(topology_type, ())
    result: set[str] = set()
    if isinstance(values, Iterable) and not isinstance(values, (str, bytes, Mapping)):
        for value in values:
            if isinstance(value, Mapping) and isinstance(value.get("fingerprint_id"), str):
                result.add(value["fingerprint_id"])
    return result


def _geometry_matches(candidate: TopologyCandidate, expected: Any) -> bool:
    if isinstance(expected, str):
        expected_values = {expected.lower()}
    elif isinstance(expected, Sequence) and not isinstance(expected, (str, bytes)):
        expected_values = {str(value).lower() for value in expected}
    else:
        return False
    return candidate.geometry_class.lower() in expected_values


def _axis_matches(
    candidate: TopologyCandidate,
    direction: Any,
    tolerance_degrees: float,
    *,
    signed: bool,
) -> bool:
    if candidate.direction is None:
        return False
    expected = _unit(direction)
    observed = _unit(candidate.direction)
    cosine = _dot(expected, observed)
    if not signed:
        cosine = abs(cosine)
    return cosine >= math.cos(math.radians(float(tolerance_degrees)))


def _measure_matches(candidate: TopologyCandidate, predicate: Mapping[str, Any]) -> bool:
    field = str(predicate.get("field", ""))
    if field not in candidate.dimensions:
        return False
    try:
        expected = float(predicate["value"])
        actual = float(candidate.dimensions[field])
        tolerance = float(
            predicate.get(
                "tol_mm",
                predicate.get("tolerance", _DEFAULT_LINEAR_TOLERANCE_MM),
            )
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    operation = str(predicate.get("op", "eq"))
    if operation == "eq":
        return abs(actual - expected) <= tolerance
    if operation == "gt":
        return actual > expected
    if operation == "gte":
        return actual >= expected - tolerance
    if operation == "lt":
        return actual < expected
    if operation == "lte":
        return actual <= expected + tolerance
    return False


def _centroid_matches(candidate: TopologyCandidate, predicate: Mapping[str, Any]) -> bool:
    try:
        expected = _xyz(predicate.get("value", predicate.get("point_mm")))
        tolerance = float(
            predicate.get("tol_mm", predicate.get("tolerance", _DEFAULT_LINEAR_TOLERANCE_MM))
        )
    except (TypeError, ValueError, OverflowError):
        return False
    return math.dist(candidate.centroid_mm, expected) <= tolerance


def _predicate_matches(
    candidate: TopologyCandidate,
    predicate: Mapping[str, Any],
    owner_snapshots: Mapping[str, Any] | None,
    topology_type: str,
) -> bool:
    kind = str(predicate.get("kind", "")).lower()
    if kind in {"surface", "curve", "geometry_class"}:
        return _geometry_matches(candidate, predicate.get("value"))
    if kind == "axis_parallel":
        return _axis_matches(
            candidate,
            predicate.get("direction"),
            float(predicate.get("tol_deg", _DEFAULT_ANGULAR_TOLERANCE_DEG)),
            signed=False,
        )
    if kind in {"direction", "normal"}:
        return _axis_matches(
            candidate,
            predicate.get("direction", predicate.get("value")),
            float(predicate.get("tol_deg", _DEFAULT_ANGULAR_TOLERANCE_DEG)),
            signed=True,
        )
    if kind == "measure":
        return _measure_matches(candidate, predicate)
    if kind in {"centroid", "center"}:
        return _centroid_matches(candidate, predicate)
    if kind in {"adjacent_owner", "owner"}:
        owner_id = str(predicate.get("feature_id", predicate.get("value", "")))
        return candidate.fingerprint in _owner_fingerprints(
            owner_snapshots, owner_id, topology_type
        )
    if kind == "fingerprint":
        return candidate.fingerprint == predicate.get("value")
    return False


def _direct_predicates(selector: Mapping[str, Any]) -> list[dict[str, Any]]:
    predicates: list[dict[str, Any]] = []
    geometry = selector.get("geometry_class")
    if geometry is not None:
        predicates.append({"kind": "geometry_class", "value": geometry})
    direction = selector.get("direction")
    if direction is not None:
        predicates.append(
            {
                "kind": "axis_parallel",
                "direction": direction,
                "tol_deg": selector.get(
                    "angular_tolerance_deg", _DEFAULT_ANGULAR_TOLERANCE_DEG
                ),
            }
        )
    dimensions = selector.get("dimensions")
    if isinstance(dimensions, Mapping):
        tolerance = selector.get(
            "tolerance_mm",
            selector.get("tolerance", _DEFAULT_LINEAR_TOLERANCE_MM),
        )
        for field, value in sorted(dimensions.items()):
            predicates.append(
                {
                    "kind": "measure",
                    "field": field,
                    "op": "eq",
                    "value": value,
                    "tol_mm": tolerance,
                }
            )
    return predicates


def _disambiguate(
    candidates: list[TopologyCandidate], disambiguator: Mapping[str, Any]
) -> list[TopologyCandidate]:
    kind = str(disambiguator.get("kind", ""))
    order_by = str(disambiguator.get("order_by", ""))
    one_based_rank = False
    if not kind and order_by in {"min_projection", "max_projection"}:
        kind = "extremum_along"
        one_based_rank = True
        disambiguator = {
            **disambiguator,
            "sense": "min" if order_by == "min_projection" else "max",
        }
    elif not kind and order_by in {"nearest_origin", "farthest_origin"}:
        direction = (0.0, 0.0, 0.0)
        reverse = order_by == "farthest_origin"
        ordered = sorted(
            candidates,
            key=lambda candidate: (
                math.dist(candidate.centroid_mm, direction),
                candidate.fingerprint,
            ),
            reverse=reverse,
        )
        rank = int(disambiguator.get("rank", 1)) - 1
        return [ordered[rank]] if 0 <= rank < len(ordered) else []
    if kind == "extremum_along":
        direction = _unit(disambiguator.get("direction", (0.0, 0.0, 1.0)))
        sense = str(disambiguator.get("sense", "max")).lower()
        retain_ties = bool(disambiguator.get("retain_ties", False))
        per_extremum = disambiguator.get("per_extremum")
        if sense == "both":
            if not retain_ties or not isinstance(per_extremum, Mapping):
                return []
            selected: list[TopologyCandidate] = []
            for side in ("min", "max"):
                tied = _disambiguate(
                    candidates,
                    {
                        "kind": "extremum_along",
                        "direction": direction,
                        "sense": side,
                        "retain_ties": True,
                        "tolerance_mm": disambiguator.get(
                            "tolerance_mm", _DEFAULT_LINEAR_TOLERANCE_MM
                        ),
                    },
                )
                selected.extend(_disambiguate(tied, per_extremum))
            return list({candidate.fingerprint: candidate for candidate in selected}.values())
        if sense not in {"min", "max"}:
            return []
        reverse = sense == "max"
        ordered = sorted(
            candidates,
            key=lambda candidate: (
                _dot(candidate.centroid_mm, direction),
                candidate.fingerprint,
            ),
            reverse=reverse,
        )
        if retain_ties:
            if not ordered:
                return []
            tolerance = float(
                disambiguator.get("tolerance_mm", _DEFAULT_LINEAR_TOLERANCE_MM)
            )
            extreme = _dot(ordered[0].centroid_mm, direction)
            tied = [
                candidate
                for candidate in ordered
                if abs(_dot(candidate.centroid_mm, direction) - extreme) <= tolerance
            ]
            if isinstance(per_extremum, Mapping):
                return _disambiguate(tied, per_extremum)
            return tied
        try:
            rank = int(disambiguator.get("rank", 1 if one_based_rank else 0))
            if one_based_rank:
                rank -= 1
        except (TypeError, ValueError, OverflowError):
            return []
        return [ordered[rank]] if 0 <= rank < len(ordered) else []
    if kind == "nearest_to":
        try:
            point = _xyz(disambiguator.get("point_mm", disambiguator.get("value")))
        except (TypeError, ValueError):
            return []
        return [
            min(
                candidates,
                key=lambda candidate: (
                    math.dist(candidate.centroid_mm, point),
                    candidate.fingerprint,
                ),
            )
        ]
    if kind in {"largest", "smallest"}:
        field = str(disambiguator.get("field", "length_mm"))
        with_field = [candidate for candidate in candidates if field in candidate.dimensions]
        if not with_field:
            return []
        reverse = kind == "largest"
        return [
            sorted(
                with_field,
                key=lambda candidate: (
                    candidate.dimensions[field],
                    candidate.fingerprint,
                ),
                reverse=reverse,
            )[0]
        ]
    return candidates


@dataclass(frozen=True, slots=True)
class ResolvedSelection:
    """Resolved shapes plus the audit observation that justified them."""

    selector_id: str
    topology_type: str
    shapes: tuple[Any, ...]
    observation: Mapping[str, Any]


def resolve_semantic_selector(
    value: Any,
    selector: Mapping[str, Any],
    *,
    owner_snapshots: Mapping[str, Any] | None = None,
) -> ResolvedSelection:
    """Resolve one semantic selector against freshly observed topology.

    ``debug_kernel_index`` is intentionally ignored even when a caller places
    it in the selector mapping.  It appears only in the returned observation.
    """

    selector_id = _selector_id(selector)
    topology_type = _selector_type(selector)
    selector = _normalize_selector_intent(selector, topology_type)
    candidates = list(observe_topology(value, topology_type))

    owner_id = selector.get("owner_feature_id", selector.get("owning_feature_id"))
    if owner_id is not None:
        fingerprints = _owner_fingerprints(
            owner_snapshots, str(owner_id), topology_type
        )
        candidates = [
            candidate for candidate in candidates if candidate.fingerprint in fingerprints
        ]

    raw_predicates = selector.get("predicates", ())
    predicates = list(_direct_predicates(selector))
    if isinstance(raw_predicates, Sequence) and not isinstance(raw_predicates, (str, bytes)):
        predicates.extend(
            predicate for predicate in raw_predicates if isinstance(predicate, Mapping)
        )
    for predicate in predicates:
        candidates = [
            candidate
            for candidate in candidates
            if _predicate_matches(
                candidate, predicate, owner_snapshots, topology_type
            )
        ]

    disambiguator = selector.get("disambiguator", selector.get("disambiguation"))
    if isinstance(disambiguator, Mapping) and candidates:
        candidates = _disambiguate(candidates, disambiguator)

    cardinality = str(selector.get("cardinality", "exactly_one"))
    if not candidates:
        raise SelectorResolutionError(
            "selector_no_match",
            f"semantic selector {selector_id!r} matched no {topology_type}",
            selector_id=selector_id,
            candidate_count=0,
        )
    if cardinality == "exactly_one" and len(candidates) != 1:
        raise SelectorResolutionError(
            "selector_ambiguous",
            (
                f"semantic selector {selector_id!r} matched {len(candidates)} "
                f"{topology_type}s; add a semantic disambiguator"
            ),
            selector_id=selector_id,
            candidate_count=len(candidates),
        )
    if cardinality not in {"exactly_one", "all", "at_least_one"}:
        raise SelectorResolutionError(
            "selector_invalid",
            f"semantic selector {selector_id!r} has invalid cardinality",
            selector_id=selector_id,
            candidate_count=len(candidates),
        )
    expected_count = selector.get("expected_count")
    if expected_count is not None:
        if (
            isinstance(expected_count, bool)
            or not isinstance(expected_count, int)
            or expected_count <= 0
        ):
            raise SelectorResolutionError(
                "selector_invalid",
                f"semantic selector {selector_id!r} expected_count must be a positive integer",
                selector_id=selector_id,
                candidate_count=len(candidates),
            )
        if len(candidates) != expected_count:
            raise SelectorResolutionError(
                "selector_count_mismatch",
                (
                    f"semantic selector {selector_id!r} matched {len(candidates)} "
                    f"{topology_type}s; expected exactly {expected_count}"
                ),
                selector_id=selector_id,
                candidate_count=len(candidates),
            )

    selected = tuple(candidates)
    observation = {
        "selector_id": selector_id,
        "status": "resolved",
        "topology_type": topology_type,
        "observed": [candidate.as_observation() for candidate in selected],
    }
    if expected_count is not None:
        observation["expected_count"] = expected_count
    if selector.get("intent") is not None:
        observation["intent"] = selector["intent"]
    return ResolvedSelection(
        selector_id=selector_id,
        topology_type=topology_type,
        shapes=tuple(candidate.shape for candidate in selected),
        observation=observation,
    )


__all__ = [
    "ResolvedSelection",
    "SelectorResolutionError",
    "TopologyCandidate",
    "observe_topology",
    "resolve_semantic_selector",
    "snapshot_topology",
]
