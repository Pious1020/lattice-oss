"""Typed public contracts for the part generation proof engine."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Self


_CANONICAL_ID = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")
_FACTS = {
    "bbox_size_x_mm",
    "bbox_size_y_mm",
    "bbox_size_z_mm",
    "minimum_wall_mm",
    "volume_mm3",
}


def _finite_number(value: object, field_name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be numeric")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0.0):
        qualifier = "positive " if positive else "finite "
        raise ValueError(f"{field_name} must be a {qualifier}number")
    return result


@dataclass(frozen=True, slots=True)
class DimensionalAssertion:
    """One deterministic assertion over a geometry-derived scalar fact."""

    fact: str
    operator: str
    expected: float
    tolerance: float = 0.0

    def __post_init__(self) -> None:
        if self.fact not in _FACTS:
            raise ValueError(f"unsupported dimensional fact {self.fact!r}")
        if self.operator not in {"within", "minimum", "maximum"}:
            raise ValueError(f"unsupported dimensional operator {self.operator!r}")
        _finite_number(self.expected, "assertion.expected", positive=True)
        tolerance = _finite_number(self.tolerance, "assertion.tolerance")
        if tolerance < 0.0:
            raise ValueError("assertion.tolerance cannot be negative")
        if self.operator != "within" and tolerance != 0.0:
            raise ValueError("tolerance is only valid with the within operator")

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> Self:
        return cls(
            fact=str(value["fact"]),
            operator=str(value["operator"]),
            expected=_finite_number(value["expected"], "assertion.expected", positive=True),
            tolerance=_finite_number(value.get("tolerance", 0.0), "assertion.tolerance"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected": self.expected,
            "fact": self.fact,
            "operator": self.operator,
            "tolerance": self.tolerance,
        }


@dataclass(frozen=True, slots=True)
class FastenerSpec:
    """A brief fastener hole plus the probe needed to verify its opening."""

    id: str
    size: str
    fit: str
    diameter_mm: float
    origin: tuple[float, float, float]
    axis: tuple[float, float, float] = (0.0, 0.0, 1.0)
    thru: bool = True

    def __post_init__(self) -> None:
        if not _CANONICAL_ID.fullmatch(self.id):
            raise ValueError(f"fastener id is not canonical: {self.id!r}")
        if not re.fullmatch(r"M(?:2|2\.5|3|4|5|6|8|10|12|16)", self.size):
            raise ValueError(f"unsupported metric fastener size {self.size!r}")
        if self.fit not in {"close", "normal", "loose"}:
            raise ValueError(f"unsupported clearance fit {self.fit!r}")
        _finite_number(self.diameter_mm, "fastener.diameter_mm", positive=True)
        if len(self.origin) != 3 or len(self.axis) != 3:
            raise ValueError("fastener origin and axis must have three coordinates")
        for index, coordinate in enumerate((*self.origin, *self.axis)):
            _finite_number(coordinate, f"fastener.coordinate[{index}]")
        magnitude = math.sqrt(sum(float(value) ** 2 for value in self.axis))
        if magnitude <= 1e-12:
            raise ValueError("fastener axis cannot be the zero vector")

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> Self:
        return cls(
            id=str(value["id"]),
            size=str(value["size"]),
            fit=str(value.get("fit", "normal")),
            diameter_mm=_finite_number(
                value["diameter_mm"], "fastener.diameter_mm", positive=True
            ),
            origin=tuple(value["origin"]),
            axis=tuple(value.get("axis", (0.0, 0.0, 1.0))),
            thru=bool(value.get("thru", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "axis": list(self.axis),
            "diameter_mm": self.diameter_mm,
            "fit": self.fit,
            "id": self.id,
            "origin": list(self.origin),
            "size": self.size,
            "thru": self.thru,
        }

    def to_probe(self) -> dict[str, Any]:
        return {
            "axis": list(self.axis),
            "dia_mm": self.diameter_mm,
            "id": self.id,
            "kind": "bore_clear",
            "origin": list(self.origin),
            "thru": self.thru,
        }


# A PROMPT BOUND, NOT A MIRROR OF THE ALLOCATOR'S CAP.
#
# `AllocatedFeature` lists are capped at 8 in design-planner, for its own reason: each
# feature becomes a mandatory requirement and that caps how much one allocation may commit
# the author to. Writing 8 here as well would be two copies of one number that must agree,
# and a silent truncation the day either moves -- this repository's most-found bug, nine
# instances and counting.
#
# So this is a different fact with a different number: the point past which a feature list
# is too long to belong in a prompt at all. Any real allocation arrives well under it, and
# if one ever does not, the drop is bounded by a rule that is about prompts.
_MAX_BRIEFED_FEATURES = 32


def _briefable_features(value: Any) -> list[dict[str, Any]]:
    """The internal features that can be handed to an author, bounded and clean.

    Skips rather than raises on anything malformed. This runs on the authoring path, where
    raising loses the whole part, and it runs inside `spec_dict`, which `brief_hash`
    digests through `json.dumps(..., allow_nan=False)` -- so one NaN reaching here would
    take out content addressing, not just one brief. That is what the finite check is for;
    it is not a second opinion on the allocator's validation.
    """

    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        return []
    kept: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        measurement = str(item.get("measurement") or "").strip()
        raw = item.get("value")
        if not measurement or isinstance(raw, bool) or not isinstance(raw, (int, float)):
            continue
        if not math.isfinite(float(raw)):
            continue
        kept.append(
            {
                "comparison": str(item.get("comparison") or "equals"),
                "measurement": measurement,
                "name": str(item.get("name") or "").strip(),
                "unit": str(item.get("unit") or "").strip(),
                "value": float(raw),
            }
        )
        if len(kept) == _MAX_BRIEFED_FEATURES:
            break
    return kept


@dataclass(frozen=True, slots=True)
class PartBrief:
    """Structured mechanical brief consumed by :func:`generate_part`."""

    brief_id: str
    title: str
    category: str
    description: str
    parameters: dict[str, float | int | bool | str]
    assertions: tuple[DimensionalAssertion, ...]
    fasteners: tuple[FastenerSpec, ...] = ()
    process: str = "unknown"
    process_source: str = "unspecified"
    process_evidence: tuple[str, ...] = ()
    output_root: Path = Path("runs")
    recipe_db_path: Path | None = None
    allow_no_assertions: bool = False
    # THE INTERNAL VALUES THE PART IS MEASURED AGAINST, given to the author that builds it.
    #
    # Measured 2026-08-06 on the 311-piece V8: `assembly.json` carried the cylinder block's
    # eight 96 mm bores as feature records, and the prompt that authored that block
    # contained neither `hole_count` nor `largest_hole_diameter` anywhere in it. The block
    # was told "hollow block, 450 x 420 x 380 mm" and then measured against bores it was
    # never given.
    #
    # NOT IN `description`, deliberately. The brief is the claim source and every clause of
    # the description becomes a mandatory requirement, so a feature written there would be
    # a second copy of a fact that is already a requirement, and two copies of one fact
    # drift. This carries them as construction input and nothing parses it as a claim.
    internal_features: Any = ()

    def __post_init__(self) -> None:
        if self.process == "machined":
            object.__setattr__(self, "process", "CNC")
        if not _CANONICAL_ID.fullmatch(self.brief_id) or len(self.brief_id) > 64:
            raise ValueError(f"brief_id is not canonical: {self.brief_id!r}")
        if not _CANONICAL_ID.fullmatch(self.category) or len(self.category) > 64:
            raise ValueError(f"category is not canonical: {self.category!r}")
        if not self.title.strip() or len(self.title) > 256:
            raise ValueError("title must be 1 through 256 characters")
        if not self.description.strip() or len(self.description) > 4_096:
            raise ValueError("description must be 1 through 4096 characters")
        if self.process not in {
            "FDM",
            "SLA",
            "CNC",
            "machined",
            "sheet",
            "injection_molded",
            "none",
            "unknown",
        }:
            raise ValueError(f"unsupported process {self.process!r}")
        if self.process != "unknown" and self.process_source == "unspecified":
            object.__setattr__(self, "process_source", "legacy")
        if self.process_source not in {
            "explicit",
            "ambiguous",
            "unspecified",
            "legacy",
            "template",
        }:
            raise ValueError(f"unsupported process source {self.process_source!r}")
        if (
            len(self.process_evidence) > 16
            or any(
                not isinstance(item, str)
                or not item.strip()
                or len(item.encode("utf-8")) > 256
                for item in self.process_evidence
            )
        ):
            raise ValueError("process evidence must contain bounded non-empty text")
        if self.process == "unknown" and self.process_source == "explicit":
            raise ValueError("an explicit process source must identify a process")
        if self.process != "unknown" and self.process_source in {"ambiguous", "unspecified"}:
            raise ValueError("a resolved process requires explicit or legacy provenance")
        if not isinstance(self.allow_no_assertions, bool):
            raise ValueError("allow_no_assertions must be boolean")
        if not self.assertions and not self.allow_no_assertions:
            raise ValueError("a part brief requires at least one dimensional assertion")
        if len(self.parameters) > 32:
            raise ValueError("a part brief supports at most 32 parameters")
        for key, value in self.parameters.items():
            if not _CANONICAL_ID.fullmatch(key) or len(key) > 64:
                raise ValueError(f"parameter name is not canonical: {key!r}")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                _finite_number(value, f"parameters.{key}")
            elif not isinstance(value, (bool, str)):
                raise ValueError(f"parameters.{key} has an unsupported value type")
        if len({item.id for item in self.fasteners}) != len(self.fasteners):
            raise ValueError("fastener ids must be unique")
        object.__setattr__(self, "output_root", Path(self.output_root))
        if self.recipe_db_path is not None:
            object.__setattr__(self, "recipe_db_path", Path(self.recipe_db_path))

    @classmethod
    def from_mapping(
        cls,
        value: dict[str, Any],
        *,
        output_root: str | Path = "runs",
        recipe_db_path: str | Path | None = None,
    ) -> Self:
        allow_no_assertions = value.get("allow_no_assertions", False)
        if not isinstance(allow_no_assertions, bool):
            raise ValueError("allow_no_assertions must be boolean")
        process_evidence = value.get("process_evidence", ())
        if not isinstance(process_evidence, (list, tuple)):
            raise ValueError("process_evidence must be a sequence")
        return cls(
            brief_id=str(value["brief_id"]),
            title=str(value["title"]),
            category=str(value["category"]),
            description=str(value["description"]),
            parameters=dict(value.get("parameters", {})),
            assertions=tuple(
                DimensionalAssertion.from_mapping(item)
                for item in value.get("assertions", ())
            ),
            fasteners=tuple(
                FastenerSpec.from_mapping(item) for item in value.get("fasteners", ())
            ),
            process=str(value.get("process", "unknown")),
            process_source=str(value.get("process_source", "unspecified")),
            process_evidence=tuple(process_evidence),
            output_root=Path(output_root),
            recipe_db_path=Path(recipe_db_path) if recipe_db_path is not None else None,
            allow_no_assertions=allow_no_assertions,
        )

    def with_runtime_paths(
        self, *, output_root: str | Path, recipe_db_path: str | Path | None = None
    ) -> Self:
        return replace(
            self,
            output_root=Path(output_root),
            recipe_db_path=Path(recipe_db_path) if recipe_db_path is not None else None,
        )

    def spec_dict(self) -> dict[str, Any]:
        spec = {
            "assertions": [item.to_dict() for item in self.assertions],
            "brief_id": self.brief_id,
            "category": self.category,
            "description": self.description,
            "fasteners": [item.to_dict() for item in self.fasteners],
            "parameters": dict(sorted(self.parameters.items())),
            "process": self.process,
            "process_source": self.process_source,
            "process_evidence": list(self.process_evidence),
            "title": self.title,
        }
        if self.allow_no_assertions:
            spec["allow_no_assertions"] = True
        features = _briefable_features(self.internal_features)
        if features:
            spec["internal_features"] = features
        return spec

    @property
    def brief_hash(self) -> str:
        encoded = json.dumps(
            self.spec_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class Verdict(StrEnum):
    PASS = "PASS"
    REPAIRABLE = "REPAIRABLE"
    FAIL = "FAIL"


@dataclass(frozen=True, slots=True)
class PartResult:
    """Complete generation outcome with retained evidence paths."""

    brief_id: str
    brief_hash: str
    model_id: str
    source: str | None
    stl_path: Path | None
    step_path: Path | None
    measured_facts: dict[str, Any]
    verdict: Verdict
    evidence: dict[str, Any]
    attempt_count: int
    failure_reasons: tuple[str, ...]
    run_dir: Path
    recipe_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_count": self.attempt_count,
            "brief_hash": self.brief_hash,
            "brief_id": self.brief_id,
            "evidence": self.evidence,
            "failure_reasons": list(self.failure_reasons),
            "measured_facts": self.measured_facts,
            "model_id": self.model_id,
            "recipe_id": self.recipe_id,
            "run_dir": str(self.run_dir),
            "source": self.source,
            "step_path": str(self.step_path) if self.step_path is not None else None,
            "stl_path": str(self.stl_path) if self.stl_path is not None else None,
            "verdict": self.verdict.value,
        }


@dataclass(frozen=True, slots=True)
class AssertionResult:
    fact: str
    operator: str
    expected: float
    actual: float | None
    tolerance: float
    passed: bool
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "actual": self.actual,
            "expected": self.expected,
            "fact": self.fact,
            "message": self.message,
            "operator": self.operator,
            "passed": self.passed,
            "tolerance": self.tolerance,
        }


@dataclass(frozen=True, slots=True)
class ExtractedParameter:
    key: str
    value: float | int | bool | str
    required: bool
    default: float | int | bool | str | None = field(default=None)
