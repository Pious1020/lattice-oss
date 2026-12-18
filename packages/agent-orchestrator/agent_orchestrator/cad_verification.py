"""Bounded render, vision, and measured verification for authored CAD models.

The loop is intentionally adapter-driven.  The native product supplies viewport
captures, the vision adapter supplies model-backed inspection, and the measurement
adapter supplies kernel results.  Fixtures can exercise the exact same completion
gate without a live model or WindowServer session.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from design_state.manufacturing import (
    DECLARED_FROM_BRIEF_METHOD,
    DECLARED_MATERIAL_PROCESS_SCOPE,
)


CANONICAL_VIEW_IDS = ("iso", "front", "back", "left", "right", "top", "bottom")
CLAMSHELL_FEATURE_IDS = (
    "base_shell",
    "lid_shell",
    "bosses",
    "m3_holes",
    "vent_panel",
    "port_cutouts",
    "tongue_groove_lip",
    "standoffs",
)
DEFAULT_MAX_VERIFICATION_ITERATIONS = 3
MAX_VERIFICATION_ITERATIONS = 5
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_ARTIFACT_BRIEF_BYTES = 16 * 1024
MAX_VISION_RESPONSE_BYTES = 64 * 1024
MAX_PUBLIC_NOTE_BYTES = 1_000
MAX_REPORT_SEQUENCE_ENTRIES = 128
DEFAULT_DIMENSION_TOLERANCE_MM = 0.1
ARTIFACT_WHOLE_FEATURE_ID = "whole_artifact"
ARTIFACT_INTEGRITY_CHECK_ID = "artifact_integrity"
RADIAL_BLADE_PATTERN_CHECK_ID = "radial_blade_pattern"
HOLE_PATTERN_CHECK_ID = "hole_pattern_metrology"
STEPPED_PROFILE_CHECK_ID = "stepped_profile_metrology"
ORTHOGONAL_BRACKET_CHECK_ID = "orthogonal_bracket_metrology"
OPEN_TOP_ENCLOSURE_CHECK_ID = "open_top_enclosure_metrology"
RADIAL_IMPELLER_CHECK_ID = "radial_impeller_metrology"
COMPRESSOR_BLADE_PATTERN_CHECK_ID = "compressor_blade_pattern"
COMPRESSOR_WHEEL_CHECK_ID = "compressor_wheel_metrology"
COMPRESSOR_BLADE_CHECK_ID = "compressor_blade_metrology"
AXIAL_BORE_CHECK_ID = "axial_bore_metrology"
HELICAL_GEAR_CHECK_ID = "helical_gear_metrology"
PLANETARY_MESH_CHECK_ID = "planetary_mesh_metrology"
EXHAUST_MANIFOLD_CHECK_ID = "exhaust_manifold_metrology"
RUNNER_TOPOLOGY_CHECK_ID = "runner_topology_metrology"
CONNECTING_ROD_CHECK_ID = "connecting_rod_metrology"
SECTION_SYMMETRY_CHECK_ID = "section_symmetry_metrology"
PUMP_VOLUTE_CHECK_ID = "pump_volute_metrology"
CRANKSHAFT_CHECK_ID = "crankshaft_metrology"
ACKNOWLEDGED_GAP_CHECK_ID = "acknowledged_requirement_gaps"
DECLARED_MANUFACTURING_EVIDENCE_KEY = "declared_manufacturing_evidence"
_DECLARED_MANUFACTURING_EVIDENCE_SCHEMA = "lattice.workspace-manufacturing-evidence/v1"
HARD_PART_CHECK_IDS = frozenset(
    {
        COMPRESSOR_BLADE_PATTERN_CHECK_ID,
        COMPRESSOR_WHEEL_CHECK_ID,
        COMPRESSOR_BLADE_CHECK_ID,
        AXIAL_BORE_CHECK_ID,
        HELICAL_GEAR_CHECK_ID,
        PLANETARY_MESH_CHECK_ID,
        EXHAUST_MANIFOLD_CHECK_ID,
        RUNNER_TOPOLOGY_CHECK_ID,
        CONNECTING_ROD_CHECK_ID,
        SECTION_SYMMETRY_CHECK_ID,
        PUMP_VOLUTE_CHECK_ID,
        CRANKSHAFT_CHECK_ID,
        ACKNOWLEDGED_GAP_CHECK_ID,
    }
)
DEFAULT_SWEEP_TOLERANCE_DEG = 2.0
DEFAULT_PATTERN_TOLERANCE_MM = 0.1
DEFAULT_ANGULAR_PATTERN_TOLERANCE_DEG = 2.0
ASSEMBLY_ARTIFACT_CONTRACT_VERSION = "lattice.generated-cad-assembly/1"
MAX_ASSEMBLY_BODIES = 128
MAX_ASSEMBLY_STEP_BYTES = 128 * 1024 * 1024
MAX_ASSEMBLY_CONSTRUCTION_RECORD_BYTES = 512 * 1024
ASSEMBLY_CONTACT_DISTANCE_TOLERANCE_MM = 1.0e-4
ASSEMBLY_CONTACT_COMMON_VOLUME_TOLERANCE_MM3 = 1.0e-6
MANIFOLD_G1_ANGULAR_TOLERANCE_DEG = 0.25

_ASSEMBLY_MODEL_KEYS = frozenset(
    {"assembly_id", "assembly_sha256", "bodies", "contract_version"}
)
_ASSEMBLY_BODY_KEYS = frozenset(
    {
        "body_id",
        "construction_record_path",
        "construction_record_sha256",
        "part_id",
        "pose",
        "semantic_role",
        "step_path",
        "step_sha256",
        "step_size_bytes",
    }
)
_ASSEMBLY_POSE_KEYS = frozenset({"quaternion_wxyz", "translation_mm"})
_SHA256_PATTERN = re.compile(r"\A[0-9a-f]{64}\Z")
_ASSEMBLY_ID_PATTERN = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}\Z")

_VISION_JSON_FENCE = re.compile(
    r"\A```json\r?\n(?P<payload>.*?)\r?\n```\Z",
    re.DOTALL,
)
_VISION_FEATURE_KEYS = frozenset({"feature_id", "status", "note"})

# PUBLISHED RATES ARE DEFINED IN `model_router.pricing`, NOT HERE.
#
# These names are kept because callers use them, but they now READ the governance price
# table instead of restating it. The reason is measured, not stylistic: this module held
# the correct Gemini 3.6 Flash rate ($1.5/$7.5) while the router billed the very same
# calls at the legacy `mid` tier rate ($3/$15). Nothing compared the two, so 6,272 calls
# were charged $254.13 against a true $127.06 -- exactly 2x -- and the phantom spend
# tripped the budget cap, refusing 64 parts that had produced nothing and cost nothing.
#
# Two independently maintained copies of a fact that must agree is the bug class this
# repo keeps rediscovering. A rate now has exactly one home, and this is not it.
def _published_rate(model_id: str) -> tuple[float, float]:
    from model_router.pricing import (
        DEFAULT_PRICE_REGISTRY,
        PUBLISHED_MODEL_PRICE_VERSION,
        published_model_rate_id,
    )

    rate_id = published_model_rate_id(model_id)
    if rate_id is None:  # pragma: no cover - the ids below are registered by construction
        raise VerificationContractError(f"no published rate is registered for {model_id!r}")
    rate = DEFAULT_PRICE_REGISTRY.rate(PUBLISHED_MODEL_PRICE_VERSION, rate_id)
    return float(rate.input_per_million), float(rate.output_per_million)


GLM_INPUT_USD_PER_MTOK, GLM_OUTPUT_USD_PER_MTOK = _published_rate("glm-5.2")
(
    CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK,
    CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK,
) = _published_rate("gpt-oss-120b")
(
    GEMINI_3_6_FLASH_INPUT_USD_PER_MTOK,
    GEMINI_3_6_FLASH_OUTPUT_USD_PER_MTOK,
) = _published_rate("gemini-3.6-flash")
(
    GEMINI_3_5_FLASH_LITE_INPUT_USD_PER_MTOK,
    GEMINI_3_5_FLASH_LITE_OUTPUT_USD_PER_MTOK,
) = _published_rate("gemini-3.5-flash-lite")


def authoring_usage_rates(model_id: str) -> tuple[str, float, float]:
    """Return ``(provider, input_usd_per_mtok, output_usd_per_mtok)``.

    Refuses an unknown model rather than defaulting to a rate. A wrong rate is
    silently wrong forever: it lands in the durable spend ledger and in retained
    reports, so guessing here corrupts cost history in a way that cannot be
    distinguished later from real spend.

    RESOLVED FROM THE GOVERNANCE PRICE TABLE, not from a second copy kept here. This
    function used to hold its own constants while `model_router` priced the same calls
    by TIER, and the two disagreed by exactly 2x on Gemini 3.6 Flash for 6,272 calls
    without anything detecting it. One number, one home.
    """

    from model_router.pricing import (
        DEFAULT_PRICE_REGISTRY,
        PUBLISHED_MODEL_PRICE_VERSION,
        published_model_rate_id,
    )

    rate_id = published_model_rate_id(model_id)
    if rate_id is not None:
        rate = DEFAULT_PRICE_REGISTRY.rate(PUBLISHED_MODEL_PRICE_VERSION, rate_id)
        return (
            rate.provider_id,
            float(rate.input_per_million),
            float(rate.output_per_million),
        )
    raise VerificationContractError(
        f"no published rate is registered for authoring model {model_id!r}; "
        "add its rate rather than billing it at another model's price"
    )


class VerificationContractError(ValueError):
    """A verifier dependency returned data outside Contract II."""


class VisionResponseContractError(VerificationContractError):
    """A vision response failed strict validation with bounded raw text retained."""

    def __init__(self, message: str, *, raw_response: str | None) -> None:
        super().__init__(message)
        self.raw_response = raw_response


class VerificationCancelled(RuntimeError):
    """Verification stopped because its owning turn was cancelled."""


@dataclass(frozen=True, slots=True)
class CheckRequirement:
    """One measured check and the request-derived values it must prove."""

    check_id: str
    expected: Mapping[str, Any]
    kind: str = ""

    def __post_init__(self) -> None:
        if not self.kind:
            object.__setattr__(self, "kind", self.check_id)


@dataclass(frozen=True, slots=True)
class VerificationRequirements:
    """Visual and measured requirements derived from one authored BuildPlan."""

    required_feature_ids: tuple[str, ...]
    required_checks: tuple[CheckRequirement, ...]

    @property
    def required_check_ids(self) -> tuple[str, ...]:
        return tuple(item.check_id for item in self.required_checks)


# The historical acceptance fixture remains the default public profile.  Its
# values now travel through the same requirement objects as every other brief;
# evaluators no longer contain a private clamshell expectation table.
CLAMSHELL_CHECK_REQUIREMENTS = (
    CheckRequirement(
        "boss_spacing",
        {"x_mm": 58.0, "y_mm": 49.0, "tolerance_mm": 0.1},
    ),
    CheckRequirement(
        "m3_hole_spacing",
        {"diameter_mm": 3.0, "spacing_mm": 32.0, "tolerance_mm": 0.1},
    ),
    CheckRequirement("vent_open_area", {"minimum_ratio": 0.30}),
    CheckRequirement("wall_thickness", {"minimum_mm": 2.5}),
    CheckRequirement(
        "interference_check",
        {
            "pcb_size_mm": [85.0, 56.0, 1.6],
            "maximum_common_volume_mm3": 1e-6,
            "required_pairs": ["base-pcb", "lid-pcb"],
        },
    ),
)
CLAMSHELL_CHECK_IDS = tuple(item.check_id for item in CLAMSHELL_CHECK_REQUIREMENTS)


@dataclass(frozen=True, slots=True)
class RenderedView:
    view_id: str
    media_type: str
    sha256: str
    byte_count: int
    content: bytes = b""

    def public_dict(self) -> dict[str, Any]:
        return {
            "view_id": self.view_id,
            "media_type": self.media_type,
            "sha256": self.sha256,
            "byte_count": self.byte_count,
        }


@dataclass(frozen=True, slots=True)
class FeatureInspection:
    feature_id: str
    status: str
    note: str = ""

    @property
    def passed(self) -> bool:
        return self.status == "pass"

    def to_dict(self) -> dict[str, Any]:
        return {
            "feature_id": self.feature_id,
            "status": self.status,
            "note": self.note,
        }


@dataclass(frozen=True, slots=True)
class MeasuredCheck:
    check_id: str
    tool_id: str
    status: str
    expected: Mapping[str, Any]
    actual: Mapping[str, Any]
    method: str
    message: str = ""
    failure_location_mm: tuple[float, float, float] | None = None

    @property
    def passed(self) -> bool:
        return self.status in {"pass", "verified_correct"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "tool_id": self.tool_id,
            "status": self.status,
            "expected": dict(self.expected),
            "actual": dict(self.actual),
            "method": self.method,
            "message": self.message,
            "failure_location_mm": (
                list(self.failure_location_mm) if self.failure_location_mm is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class ModelUsage:
    provider: str
    model_id: str
    purpose: str
    input_tokens: int
    output_tokens: int
    input_usd_per_mtok: float
    output_usd_per_mtok: float

    @property
    def usd(self) -> float:
        return (
            self.input_tokens * self.input_usd_per_mtok
            + self.output_tokens * self.output_usd_per_mtok
        ) / 1_000_000

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model_id": self.model_id,
            "purpose": self.purpose,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "input_usd_per_mtok": self.input_usd_per_mtok,
            "output_usd_per_mtok": self.output_usd_per_mtok,
            "usd": round(self.usd, 9),
        }


@dataclass(frozen=True, slots=True)
class VisionInspection:
    features: tuple[FeatureInspection, ...]
    usage: ModelUsage


@dataclass(frozen=True, slots=True)
class ReauthorResult:
    model: object
    usage: ModelUsage | tuple[ModelUsage, ...]


@dataclass(frozen=True, slots=True)
class VerificationReport:
    iteration: int
    max_iterations: int
    required_feature_ids: tuple[str, ...]
    required_check_ids: tuple[str, ...]
    rendered_views: tuple[RenderedView, ...]
    feature_inspections: tuple[FeatureInspection, ...]
    measured_checks: tuple[MeasuredCheck, ...]
    model_usage: tuple[ModelUsage, ...]

    @property
    def missing_or_failed(self) -> tuple[str, ...]:
        gaps: list[str] = []
        view_ids = {item.view_id for item in self.rendered_views}
        if len(view_ids) != len(self.rendered_views):
            gaps.append("views:duplicate_canonical_view")
        for view_id in CANONICAL_VIEW_IDS:
            if view_id not in view_ids:
                gaps.append(f"view:{view_id}:not_rendered")
        features = {item.feature_id: item for item in self.feature_inspections}
        for feature_id in self.required_feature_ids:
            feature = features.get(feature_id)
            if feature is None:
                gaps.append(f"feature:{feature_id}:not_inspected")
            elif not feature.passed:
                gaps.append(f"feature:{feature_id}:{feature.status}")
        checks = {item.check_id: item for item in self.measured_checks}
        if len(checks) != len(self.measured_checks):
            gaps.append("measurements:duplicate_check")
        if not self.measured_checks or all(
            item.status == "not_run" for item in self.measured_checks
        ):
            gaps.append("measurements:0_validations")
        for check_id in self.required_check_ids:
            check = checks.get(check_id)
            if check is None:
                gaps.append(f"check:{check_id}:not_run")
            elif not check.passed:
                gaps.append(f"check:{check_id}:{check.status}")
        structural_integrity = checks.get(ARTIFACT_INTEGRITY_CHECK_ID)
        if (
            ARTIFACT_INTEGRITY_CHECK_ID not in self.required_check_ids
            and structural_integrity is not None
            and not structural_integrity.passed
        ):
            gaps.append(f"check:{ARTIFACT_INTEGRITY_CHECK_ID}:{structural_integrity.status}")
        if not any(item.purpose == "vision_inspection" for item in self.model_usage):
            gaps.append("vision:model_usage_missing")
        return tuple(gaps)

    @property
    def authoring_defect_established(self) -> bool:
        """Whether independent evidence names geometry that an author can change."""

        return any(item.status == "fail" for item in self.feature_inspections) or any(
            item.status in {"fail", "verified_wrong"} for item in self.measured_checks
        )

    @property
    def success(self) -> bool:
        return not self.missing_or_failed

    @property
    def total_cost_usd(self) -> float:
        return sum(item.usd for item in self.model_usage)

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": "lattice.cad-verification/2",
            "status": "pass" if self.success else "fail",
            "iteration": self.iteration,
            "max_iterations": self.max_iterations,
            "required_feature_ids": list(self.required_feature_ids),
            "required_check_ids": list(self.required_check_ids),
            "rendered_views": [item.public_dict() for item in self.rendered_views],
            "feature_inspections": [item.to_dict() for item in self.feature_inspections],
            "measured_checks": [item.to_dict() for item in self.measured_checks],
            "missing_or_failed": list(self.missing_or_failed),
            "model_usage": [item.to_dict() for item in self.model_usage],
            "total_cost_usd": round(self.total_cost_usd, 9),
        }


class ViewportCapture(Protocol):
    """Capture one native viewport image at an explicit canonical camera."""

    def capture(self, model: object, view_id: str) -> bytes: ...


class VisionInspector(Protocol):
    """Inspect all rendered views and return one decision per required feature."""

    def inspect(
        self,
        brief: str,
        required_feature_ids: Sequence[str],
        views: Sequence[RenderedView],
    ) -> VisionInspection: ...


class MeasurementRunner(Protocol):
    """Run one stable Contract III measurement tool against the executed model."""

    def run(self, model: object, check_id: str) -> Mapping[str, Any]: ...


class Reauthor(Protocol):
    """Rewrite a model after receiving exact visual or measured gaps."""

    def rewrite(
        self,
        model: object,
        brief: str,
        report: VerificationReport,
    ) -> ReauthorResult: ...


@dataclass(frozen=True, slots=True)
class _RequestedFeature:
    feature_id: str
    description: str
    acceptable_kinds: tuple[str, ...]
    minimum_count: int


_VISIBLE_GEOMETRY_TOKENS = frozenset(
    {
        "angular",
        "arc",
        "arched",
        "artifact",
        "asymmetric",
        "axis",
        "bevel",
        "blade",
        "block",
        "bore",
        "boss",
        "box",
        "bracket",
        "chamfer",
        "circular",
        "concave",
        "cone",
        "conical",
        "continuous",
        "convex",
        "crown",
        "cubic",
        "curved",
        "cutout",
        "cylinder",
        "cylindrical",
        "deck",
        "dome",
        "domed",
        "enclosure",
        "elliptical",
        "envelope",
        "external",
        "extruded",
        "face",
        "fillet",
        "flange",
        "flanged",
        "flat",
        "gear",
        "geometry",
        "groove",
        "gusset",
        "hex",
        "hexagonal",
        "hole",
        "hollow",
        "hub",
        "impeller",
        "internal",
        "liner",
        "lip",
        "lobe",
        "lobed",
        "lofted",
        "open",
        "opening",
        "oval",
        "part",
        "pattern",
        "pin",
        "plate",
        "pocket",
        "pocketed",
        "polygonal",
        "profile",
        "pulley",
        "rectangular",
        "rib",
        "ribbed",
        "ring",
        "root",
        "round",
        "rounded",
        "runner",
        "sculpted",
        "sculptural",
        "shaft",
        "shell",
        "skirt",
        "slot",
        "slotted",
        "solid",
        "sphere",
        "spherical",
        "spline",
        "square",
        "standoff",
        "symmetric",
        "taper",
        "tapered",
        "teeth",
        "tooth",
        "triangular",
        "twisted",
        "vent",
        "vane",
        "volute",
        "wall",
        "wheel",
    }
)
_MATERIAL_TERM_TOKENS = frozenset(
    {
        "abs",
        "alloy",
        "aluminium",
        "aluminum",
        "brass",
        "bronze",
        "ceramic",
        "copper",
        "iron",
        "nylon",
        "petg",
        "pla",
        "plastic",
        "resin",
        "rubber",
        "steel",
        "stainless",
        "titanium",
        "wood",
    }
)
_TREATMENT_TERM_TOKENS = frozenset(
    {
        "anodized",
        "cast",
        "forged",
        "hardened",
        "heat-treated",
        "machined",
        "tempered",
        "treated",
    }
)
_QUANTITATIVE_TERM_TOKENS = frozenset(
    {
        "count",
        "counts",
        "eight",
        "eighteen",
        "eleven",
        "fifteen",
        "five",
        "forty",
        "four",
        "fourteen",
        "diameter",
        "dimension",
        "dimensions",
        "height",
        "length",
        "mm",
        "nine",
        "nineteen",
        "nominal",
        "number",
        "one",
        "overall",
        "radius",
        "rated",
        "seven",
        "seventeen",
        "six",
        "sixteen",
        "ten",
        "thirteen",
        "thirty",
        "thickness",
        "three",
        "tolerance",
        "total",
        "twelve",
        "twenty",
        "two",
        "width",
        "zero",
    }
)


def route_verification_term(term: str) -> str:
    """Route one atomic brief term to its honest verification contract.

    Only allowlisted geometry reaches vision. Materials and treatments remain
    explicit semantic obligations, quantitative terms stay available to typed
    metrology, and unknown terms fail closed as ``not_verifiable``.
    """

    if not isinstance(term, str) or not term.strip() or "\x00" in term:
        return "not_verifiable"
    normalized = term.casefold().replace("_", "-")
    tokens = tuple(re.findall(r"[a-z]+", normalized))
    if not tokens:
        return "quantitative" if re.search(r"\d", normalized) else "not_verifiable"
    if any(token in _MATERIAL_TERM_TOKENS for token in tokens):
        return "material"
    if any(
        token in _TREATMENT_TERM_TOKENS
        or "-".join(tokens[index : index + 2]) in _TREATMENT_TERM_TOKENS
        for index, token in enumerate(tokens)
    ):
        return "treatment"
    if re.search(r"\d", normalized) or any(
        token in _QUANTITATIVE_TERM_TOKENS for token in tokens
    ):
        return "quantitative"
    geometry_tokens = set(tokens)
    geometry_tokens.update(token[:-1] for token in tokens if token.endswith("s"))
    geometry_tokens.update(token[:-2] for token in tokens if token.endswith("es"))
    return (
        "visible_geometry"
        if geometry_tokens.intersection(_VISIBLE_GEOMETRY_TOKENS)
        else "not_verifiable"
    )


_NUMBER_PATTERN = r"(?:\d+(?:\.\d+)?|\.\d+)"
_MM_PATTERN = r"(?:mm|millimet(?:er|re)s?)"
_OVERALL_DIMENSIONS = re.compile(
    rf"(?<![\w.])({_NUMBER_PATTERN})\s*(?:{_MM_PATTERN})?\s*(?:x|×|by)\s*"
    rf"({_NUMBER_PATTERN})\s*(?:{_MM_PATTERN})?\s*(?:x|×|by)\s*"
    rf"({_NUMBER_PATTERN})\s*{_MM_PATTERN}\b",
    re.IGNORECASE,
)
_ARTIFACT_OVERALL_DIMENSIONS = re.compile(
    rf"\b(?:overall(?:\s+(?:size|dimensions?|envelope|external\s+footprint))?|"
    rf"external\s+footprint|envelope)\s*(?:is|of)?\s*[:=]?\s*"
    rf"({_NUMBER_PATTERN})\s*(?:{_MM_PATTERN})?\s*(?:x|×|by)\s*"
    rf"({_NUMBER_PATTERN})\s*(?:{_MM_PATTERN})?\s*(?:x|×|by)\s*"
    rf"({_NUMBER_PATTERN})\s*{_MM_PATTERN}\b",
    re.IGNORECASE,
)
_ARTIFACT_QUANTITATIVE_UNIT = re.compile(
    rf"(?<![\w.])(?:{_NUMBER_PATTERN})\s*"
    r"(?:mm|millimet(?:er|re)s?|cm|centimet(?:er|re)s?|m|met(?:er|re)s?|"
    r"in(?:ch(?:es)?)?|ft|feet|deg(?:rees?)?|°|percent|%|"
    r"n|kn|lbf|pa|kpa|mpa|psi|bar|nm|n-m|w|kw|rpm)\b",
    re.IGNORECASE,
)
# The nouns a stated COUNT can attach to. One list, referenced by both the digit and
# the number-word pattern below, because two copies of this list is two things to
# drift -- this file has already been bitten by exactly that.
_COUNTABLE_NOUN_PATTERN = (
    r"(?:parts?|bodies|solids|features?|teeth|tooth|holes?|bores?|slots?|"
    r"ribs?|pockets?|grooves?|threads?|turns?|blades?|vanes?|fasteners?|"
    r"bearings?|interfaces?|joints?|mates?|patterns?|instances?|stages?)"
)
# ADJECTIVES BETWEEN THE COUNT AND ITS NOUN.
#
# WHY THIS EXISTS
# Both patterns required the noun IMMEDIATELY after the quantity, so a single
# describing word defeated them and the count silently stopped being an obligation.
# Measured 2026-08-02 on the live patterns:
#
#     "32 teeth"                                -> matched
#     "32 involute teeth"                       -> NOT matched
#     "8 clearance holes"                       -> NOT matched
#     "three ring grooves"                      -> NOT matched
#     "eleven mounting holes"                   -> NOT matched
#     "exactly eleven full-length main blades"  -> NOT matched
#
# Every one of those is how a real brief states a count, and the last is verbatim the
# phrase the hardcoded turbocharger family matches on. A count that raises no
# coverage class is a stated quantity the host will certify as fully verified without
# ever measuring it -- a false green, which is the one failure this stack exists to
# prevent. A count is also the single thing this repo has PROVEN it can measure: a
# bored disc reads face_count 4 where a 17-tooth gear reads 51.
#
# THE BOUNDARY IS THE CLAUSE, NOT A TOKEN COUNT.
#
# A first version allowed at most three intervening tokens, each purely alphabetic
# and hyphen-joined. Adversarial review found that still misses how briefs are really
# written -- measured 2026-08-02 on that version, every one of these classified as
# having NO obligation:
#
#     "32 hardened precision-ground full-depth involute teeth"   four adjectives
#     "8 counterbored/countersunk holes"                         a slash
#     "8 pilot's clearance holes"                                an apostrophe
#     "8 1/4-inch holes"                                         digits and a slash
#
# Counting tokens was the wrong control. What must never happen is a number reaching
# ACROSS a clause to borrow an unrelated noun, and clauses are delimited by `,`, `;`
# and `.` -- so the token character class excludes exactly those, and the span stops
# at them on its own. A generous token cap then costs nothing, because the separator
# rule is what provides the safety.
_COUNT_ADJECTIVE_TOKEN = r"[A-Za-z0-9][A-Za-z0-9/'’-]*"
_COUNT_ADJECTIVES_PATTERN = rf"(?:\s+{_COUNT_ADJECTIVE_TOKEN}){{0,6}}"
_ARTIFACT_QUANTIFIED_NOUN = re.compile(
    rf"(?<![\w.])(?:{_NUMBER_PATTERN})\s*(?:[- ]\s*)?"
    rf"{_COUNT_ADJECTIVES_PATTERN}\s*{_COUNTABLE_NOUN_PATTERN}\b",
    re.IGNORECASE,
)
_ARTIFACT_METRIC_FASTENER = re.compile(r"\bm(?:[1-9]\d?)(?:\.\d+)?\b", re.IGNORECASE)
_NUMBER_WORD_TOKEN = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|"
    r"twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|"
    r"thousand|point|half|quarter)"
)
_ARTIFACT_WORD_QUANTITY = re.compile(
    rf"\b{_NUMBER_WORD_TOKEN}(?:[-\s]+{_NUMBER_WORD_TOKEN}){{0,7}}"
    # Units take describing words too. An earlier version bound them tightly, on the
    # theory that an adjective would let a number borrow a unit from the next clause.
    # Measured 2026-08-02, that asymmetry was itself a false green: "cable length ten
    # linear feet" and "travel six linear inches" both classified as having no
    # obligation. The borrow risk is already prevented by the token class, which
    # cannot cross `,`, `;` or `.`, so the clause -- not the adjacency -- is the fence.
    rf"{_COUNT_ADJECTIVES_PATTERN}\s+"
    r"(?:mm|millimet(?:er|re)s?|cm|centimet(?:er|re)s?|m|met(?:er|re)s?|"
    r"in(?:ch(?:es)?)?|ft|feet|deg(?:rees?)?|percent|"
    rf"{_COUNTABLE_NOUN_PATTERN[3:-1]})\b",
    re.IGNORECASE,
)
_RADIAL_BLADE_COUNT = re.compile(
    rf"(?<![\w.])({_NUMBER_PATTERN})\s*(?:[- ]\s*)?"
    r"(?:radial\s+)?(?:blades?|vanes?)\b",
    re.IGNORECASE,
)
_RADIAL_BLADE_SWEEP = re.compile(
    rf"\b(?:blades?|vanes?)\b[^.;]{{0,80}}?\b(?:swept|sweep(?:\s+angle)?)\b"
    rf"[^.;\d]{{0,32}}({_NUMBER_PATTERN})\s*(?:deg(?:rees?)?|°)\b",
    re.IGNORECASE,
)
_ROTATION_DIRECTION = re.compile(
    r"\b(?:clockwise|counter[- ]?clockwise|anticlockwise|anti[- ]clockwise|cw|ccw)\b",
    re.IGNORECASE,
)
_BACKWARD_SWEEP = re.compile(
    r"\b(?:swept\s+back(?:wards?)?|backward[- ]swept)\b",
    re.IGNORECASE,
)
_HOLE_COUNT_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_HOLE_PATTERN_COUNT = re.compile(
    r"\b(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve)\s+(?:(?:\d+(?:\.\d+)?|\.\d+)\s*(?:mm|millimet(?:er|re)s?)\s+)?"
    r"(?:diameter\s+)?(?:through[- ]?)?holes?\b",
    re.IGNORECASE,
)
_HOLE_PATTERN_DIAMETER = re.compile(
    rf"(?<![\w.])({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+"
    r"(?:diameter\s+)?(?:through[- ]?)?holes?\b",
    re.IGNORECASE,
)
_HOLE_RECTANGULAR_PATTERN = re.compile(
    rf"(?<![\w.])({_NUMBER_PATTERN})\s*(?:{_MM_PATTERN})?\s*(?:x|×|by)\s*"
    rf"({_NUMBER_PATTERN})\s*{_MM_PATTERN}\b[^.;]{{0,40}}?"
    r"(?:centered\s+)?(?:mounting[- ]?)?holes?\s+pattern\b",
    re.IGNORECASE,
)
_HOLE_BOLT_CIRCLE = re.compile(
    rf"(?<![\w.])({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+"
    r"(?:bolt|pitch)[\s-]+circle(?:[\s-]+diameter)?\b|"
    rf"\b({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+(?:pcd|bcd)\b",
    re.IGNORECASE,
)
_HOLE_EVEN_SPACING = re.compile(
    r"(?:\bholes?\b[^.;]{0,48}\b(?:evenly|equally|uniformly)\s+"
    r"(?:angularly\s+)?spaced\b|\b(?:evenly|equally|uniformly)\s+"
    r"(?:angularly\s+)?spaced\b[^.;]{0,48}\bholes?\b)",
    re.IGNORECASE,
)
_STEPPED_SHAFT_REQUEST = re.compile(
    r"\b(?:stepped|shouldered)\b[^.;]{0,80}\b(?:hollow\s+)?shaft\b|"
    r"\bshaft\b[^.;]{0,80}\b(?:stepped|shouldered)\b",
    re.IGNORECASE,
)
_STEPPED_DIAMETER_SEQUENCE = re.compile(
    rf"(?P<sequence>(?:[Ø⌀]\s*{_NUMBER_PATTERN}\s*(?:[/,]\s*)?){{2,}})"
    r"(?:diameter\s+)?sections?\b",
    re.IGNORECASE,
)
_STEPPED_LENGTH_SEQUENCE = re.compile(
    rf"\b(?:over|with)\s+(?P<sequence>{_NUMBER_PATTERN}"
    rf"(?:\s*[/,]\s*{_NUMBER_PATTERN}){{1,}})\s*{_MM_PATTERN}\s+"
    r"(?:section\s+)?lengths?\b",
    re.IGNORECASE,
)
_STEPPED_NATURAL_SECTION = re.compile(
    rf"(?P<length>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+length\s+at\s+"
    rf"(?P<diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+diameter\b",
    re.IGNORECASE,
)
_STEPPED_TOTAL_LENGTH = re.compile(
    rf"(?<![\w.])({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+total(?:\s+shaft)?\s+length\b|"
    rf"\btotal(?:\s+shaft)?\s+length(?:\s+(?:of|is|=))?\s*({_NUMBER_PATTERN})\s*{_MM_PATTERN}\b",
    re.IGNORECASE,
)
_STEPPED_BORE = re.compile(
    rf"(?:[Ø⌀]\s*({_NUMBER_PATTERN})|({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+"
    r"(?:diameter\s+)?)\s*(?:axial\s+)?(?P<through>through[- ]+)?bore\b",
    re.IGNORECASE,
)
_ORTHOGONAL_BRACKET_REQUEST = re.compile(
    r"\b(?:right[- ]angle|orthogonal)\b[^.;]{0,80}\bbracket\b|"
    r"\bbracket\b[^.;]{0,80}\b(?:right[- ]angle|orthogonal)\b",
    re.IGNORECASE,
)
_ORTHOGONAL_BRACKET_ONE_PIECE = re.compile(r"\bone[- ]piece\b", re.IGNORECASE)
_ORTHOGONAL_BRACKET_THICKNESS = re.compile(
    rf"\buniform\s+({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+thickness\b",
    re.IGNORECASE,
)
_ORTHOGONAL_BRACKET_BASE = re.compile(
    rf"\bhorizontal\s+base\s+(?:is\s+)?({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+long\s+"
    rf"(?:by\s+)?({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+wide\b",
    re.IGNORECASE,
)
_ORTHOGONAL_BRACKET_FLANGE = re.compile(
    rf"\bvertical\s+flange\s+rises\s+({_NUMBER_PATTERN})\s*{_MM_PATTERN}\b"
    rf"[^.;]{{0,120}}?\b(?:and\s+)?(?:is\s+)?({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+wide\b",
    re.IGNORECASE,
)
_ORTHOGONAL_BRACKET_BASE_HOLES = re.compile(
    rf"\b(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    rf"(?P<diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+diameter\s+through[- ]?holes?\s+"
    rf"(?:through|in)\s+the\s+(?:horizontal\s+)?base\b[^.;]{{0,160}}?"
    rf"(?P<spacing>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+apart\b",
    re.IGNORECASE,
)
_ORTHOGONAL_BRACKET_FLANGE_HOLES = re.compile(
    rf"\b(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    rf"(?P<diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+diameter\s+through[- ]?holes?\s+"
    rf"(?:through|in)\s+the\s+(?:vertical\s+)?flange\b[^.;]{{0,160}}?"
    rf"(?P<spacing>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+apart\b",
    re.IGNORECASE,
)
_OPEN_TOP_ENCLOSURE_REQUEST = re.compile(
    r"\bsingle[- ]piece\s+open[- ]top\s+rectangular\b[^.;]{0,80}\benclosure\b",
    re.IGNORECASE,
)
_OPEN_TOP_ENCLOSURE_THICKNESS = re.compile(
    rf"(?P<wall>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+wall\s+thickness\s+and\s+"
    rf"(?:a\s+)?(?P<bottom>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+bottom\s+thickness\b",
    re.IGNORECASE,
)
_OPEN_TOP_ENCLOSURE_OPENING = re.compile(r"\bfully\s+open\s+top\b", re.IGNORECASE)
_OPEN_TOP_ENCLOSURE_BOSSES = re.compile(
    rf"\b(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    r"internal\s+cylindrical\s+mounting\s+bosses\b[^.;]{0,120}?"
    rf"each\s+(?P<boss_diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+outside\s+diameter\s+and\s+"
    rf"(?P<boss_height>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+tall\b[^.;]{{0,120}}?"
    rf"(?P<pilot_diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+diameter\s+blind\s+pilot\s+hole\s+"
    rf"(?P<pilot_depth>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+deep\b",
    re.IGNORECASE,
)
_RADIAL_IMPELLER_REQUEST = re.compile(
    rf"\bsingle\s+(?P<count>{_NUMBER_PATTERN})[- ]blade\s+radial\s+impeller\b",
    re.IGNORECASE,
)
_RADIAL_IMPELLER_BACK_PLATE = re.compile(
    rf"(?P<diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+outside[- ]diameter\s+by\s+"
    rf"(?P<thickness>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+thick\s+back\s+plate\b",
    re.IGNORECASE,
)
_RADIAL_IMPELLER_HUB = re.compile(
    rf"\bcentral\s+hub\s+(?P<diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+outside\s+diameter\s+and\s+"
    rf"(?P<height>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+tall\s+measured\s+from\s+the\s+back\s+plate\s+rear\s+face\b",
    re.IGNORECASE,
)
_RADIAL_IMPELLER_BORE = re.compile(
    rf"(?P<diameter>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+diameter\s+through[- ]bore\s+on\s+the\s+axis\b",
    re.IGNORECASE,
)
_RADIAL_IMPELLER_SPACING = re.compile(
    rf"\bexactly\s+(?P<count>{_NUMBER_PATTERN})\s+straight\s+radial\s+blades\b"
    rf"[^.;]{{0,80}}?equally\s+spaced\s+by\s+(?P<spacing>{_NUMBER_PATTERN})\s+degrees\b",
    re.IGNORECASE,
)
_RADIAL_IMPELLER_BLADE_GEOMETRY = re.compile(
    rf"\beach\s+blade\s+is\s+(?P<thickness>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+thick\s*,\s*"
    rf"extends\s+radially\s+from\s+(?P<inner>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+to\s+"
    rf"(?P<outer>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+radius\s*,\s*and\s+rises\s+"
    rf"(?P<height>{_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+above\s+the\s+front\s+face\s+of\s+the\s+back\s+plate\b",
    re.IGNORECASE,
)
_TWO_AXIS_PATTERN = re.compile(
    rf"({_NUMBER_PATTERN})\s*(?:{_MM_PATTERN})?\s*(?:x|×|by)\s*"
    rf"({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s*"
    r"(?:mounting[- ]hole\s+|hole\s+|bolt\s+)?(?:pattern|spacing)\b",
    re.IGNORECASE,
)
_RECTANGULAR_FAN_CUTOUT = re.compile(
    rf"({_NUMBER_PATTERN})\s*(?:{_MM_PATTERN})?\s*(?:x|×|by)\s*"
    rf"({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+fan\s+cutout\b",
    re.IGNORECASE,
)
_WALL_THICKNESS_PATTERNS = (
    re.compile(
        rf"\b(?:minimum\s+)?wall\s+thickness(?:\s+(?:of|is|=))?\s*"
        rf"({_NUMBER_PATTERN})\s*(?:mm|millimet(?:er|re)s?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b({_NUMBER_PATTERN})\s*(?:mm|millimet(?:er|re)s?)\s+"
        r"(?:thick\s+)?walls?\b",
        re.IGNORECASE,
    ),
)
_OPEN_AREA_PERCENT = re.compile(
    rf"\b(?:at\s+least\s+|minimum\s+)?({_NUMBER_PATTERN})\s*(?:%|percent)"
    r"\s+(?:vent\s+)?open\s+area\b",
    re.IGNORECASE,
)


def _hard_part_requirements(request: str) -> tuple[CheckRequirement, ...]:
    """Derive typed hard-part checks only from their complete semantic briefs.

    These parsers deliberately require the characteristic nouns and relationships for
    each archetype. A partial numeric mention must not silently acquire a strong,
    unrelated metrology contract.
    """

    def number(pattern: str, *, label: str) -> float:
        match = re.search(pattern, request, re.IGNORECASE)
        if match is None:
            raise VerificationContractError(f"{label} is missing from the hard-part brief")
        value = float(match.group(1))
        if not math.isfinite(value) or value <= 0.0:
            raise VerificationContractError(f"{label} must be positive")
        return value

    def count(pattern: str, *, label: str) -> int:
        match = re.search(pattern, request, re.IGNORECASE)
        if match is None:
            raise VerificationContractError(f"{label} is missing from the hard-part brief")
        token = match.group(1).casefold()
        words = {
            "one": 1,
            "two": 2,
            "three": 3,
            "four": 4,
            "five": 5,
            "six": 6,
            "seven": 7,
            "eight": 8,
            "nine": 9,
            "ten": 10,
            "eleven": 11,
            "twelve": 12,
        }
        value = int(token) if token.isdigit() else words.get(token, 0)
        if not 1 <= value <= 128:
            raise VerificationContractError(f"{label} must be an integer from 1 to 128")
        return value

    checks: list[CheckRequirement] = []
    lowered = request.casefold()
    if "turbocharger compressor wheel" in lowered:
        main_count = count(
            r"exactly\s+(\d+|eleven)\s+full-length\s+main\s+blades", label="main blade count"
        )
        splitter_count = count(
            r"and\s+(\d+|eleven)\s+shorter\s+splitter\s+blades", label="splitter blade count"
        )
        total_count = count(r"for\s+(\d+)\s+blades\s+total", label="total blade count")
        if main_count + splitter_count != total_count:
            raise VerificationContractError("compressor blade populations contradict the total")
        checks.extend(
            (
                CheckRequirement(
                    COMPRESSOR_BLADE_PATTERN_CHECK_ID,
                    {
                        "alternating_main_splitter": True,
                        "main_blade_count": main_count,
                        "splitter_blade_count": splitter_count,
                        "total_blade_count": total_count,
                        "angular_spacing_deg": round(360.0 / total_count, 6),
                        "angular_tolerance_deg": 0.5,
                    },
                ),
                CheckRequirement(
                    COMPRESSOR_WHEEL_CHECK_ID,
                    {
                        "exducer_diameter_mm": number(
                            r"([\d.]+)\s*mm\s+exducer\s+outside\s+diameter",
                            label="exducer diameter",
                        ),
                        "diameter_tolerance_mm": 0.2,
                    },
                ),
                CheckRequirement(
                    COMPRESSOR_BLADE_CHECK_ID,
                    {
                        "tip_backsweep_angle_deg": number(
                            r"tip\s+([\d.]+)\s+degrees\s+of\s+backsweep", label="tip backsweep"
                        ),
                        "angular_tolerance_deg": 1.0,
                    },
                ),
                CheckRequirement(
                    AXIAL_BORE_CHECK_ID,
                    {
                        "bore_diameter_mm": number(
                            r"([\d.]+)\s*mm\s+diameter\s+axial\s+through-bore",
                            label="axial bore diameter",
                        ),
                        "bore_through": True,
                        "diameter_tolerance_mm": 0.1,
                    },
                ),
            )
        )
    elif "helical planetary gearset" in lowered:
        module = number(r"module\s+([\d.]+)", label="gear module")
        pressure_angle = number(
            r"([\d.]+)\s+degree\s+normal\s+pressure\s+angle", label="normal pressure angle"
        )
        helix_angle = number(r"([\d.]+)\s+degree\s+helix\s+angle", label="helix angle")
        sun = count(r"(\d+)-tooth\s+sun\s+gear", label="sun tooth count")
        planet_count = count(
            r"(\d+|three)\s+identical\s+\d+-tooth\s+planet\s+gears", label="planet count"
        )
        planet = count(
            r"(?:\d+|three)\s+identical\s+(\d+)-tooth\s+planet\s+gears", label="planet tooth count"
        )
        ring = count(r"(\d+)-tooth\s+internal\s+ring\s+gear", label="ring tooth count")
        center_distance = number(
            r"planet\s+axes\s+([\d.]+)\s*mm\s+from\s+the\s+sun\s+axis",
            label="planet center distance",
        )
        checks.extend(
            (
                CheckRequirement(
                    HELICAL_GEAR_CHECK_ID,
                    {
                        "planet_count": planet_count,
                        "planet_teeth": planet,
                        "ring_teeth": ring,
                        "sun_teeth": sun,
                        "module_mm": module,
                        "planet_pitch_diameter_mm": module * planet,
                        "ring_pitch_diameter_mm": module * ring,
                        "sun_pitch_diameter_mm": module * sun,
                        "normal_pressure_angle_deg": pressure_angle,
                        "helix_angle_deg": helix_angle,
                        "compatible_mesh_hands": True,
                        "diameter_tolerance_mm": 0.1,
                        "module_tolerance_mm": 0.02,
                        "angular_tolerance_deg": 0.5,
                    },
                ),
                CheckRequirement(
                    PLANETARY_MESH_CHECK_ID,
                    {
                        "planet_count": planet_count,
                        "sun_planet_center_distance_mm": center_distance,
                        "constraint_satisfied": sun + 2 * planet == ring,
                        "ring_teeth": ring,
                        "sun_plus_twice_planet_teeth": sun + 2 * planet,
                        "distance_tolerance_mm": 0.1,
                    },
                ),
            )
        )
    elif "four-into-one exhaust manifold" in lowered:
        runner_count = count(
            r"with\s+(\d+|four)\s+distinct\s+hollow\s+primary\s+runners", label="runner count"
        )
        checks.extend(
            (
                CheckRequirement(
                    EXHAUST_MANIFOLD_CHECK_ID,
                    {
                        "distinct_runner_count": runner_count,
                        "runner_count": runner_count,
                        "primary_bore_diameter_mm": number(
                            r"each\s+with\s+a\s+([\d.]+)\s*mm\s+internal\s+bore",
                            label="primary bore",
                        ),
                        "maximum_runner_length_delta_mm": number(
                            r"equal\s+to\s+within\s+([\d.]+)\s*mm", label="runner length equality"
                        ),
                        "collector_outlet_diameter_mm": number(
                            r"collector\s+with\s+a\s+([\d.]+)\s*mm\s+internal\s+outlet",
                            label="collector outlet",
                        ),
                        "diameter_tolerance_mm": 0.2,
                        "length_measurement_tolerance_mm": 0.5,
                    },
                ),
                CheckRequirement(
                    RUNNER_TOPOLOGY_CHECK_ID,
                    {
                        "premerge_self_intersection_free": True,
                        "runner_count": runner_count,
                    },
                ),
            )
        )
    elif "one-piece connecting rod" in lowered:
        checks.extend(
            (
                CheckRequirement(
                    CONNECTING_ROD_CHECK_ID,
                    {
                        "bore_center_distance_mm": number(
                            r"with\s+([\d.]+)\s*mm\s+center-to-center", label="bore center distance"
                        ),
                        "big_end_bore_diameter_mm": number(
                            r"a\s+([\d.]+)\s*mm\s+diameter\s+big-end\s+bore", label="big-end bore"
                        ),
                        "small_end_bore_diameter_mm": number(
                            r"a\s+([\d.]+)\s*mm\s+diameter\s+small-end\s+bore",
                            label="small-end bore",
                        ),
                        "section_type": "i_beam",
                        "minimum_web_thickness_mm": number(
                            r"web\s+is\s+at\s+least\s+([\d.]+)\s*mm\s+thick",
                            label="minimum web thickness",
                        ),
                        "distance_tolerance_mm": 0.1,
                        "diameter_tolerance_mm": 0.1,
                        "thickness_measurement_tolerance_mm": 0.1,
                    },
                ),
                CheckRequirement(
                    SECTION_SYMMETRY_CHECK_ID,
                    {
                        "longitudinal_mirror_symmetric": True,
                        "maximum_asymmetry_mm": 0.1,
                        "symmetry_measurement_tolerance_mm": 0.05,
                    },
                ),
            )
        )
    elif "radial-pump volute casing" in lowered:
        checks.append(
            CheckRequirement(
                PUMP_VOLUTE_CHECK_ID,
                {
                    "impeller_envelope_diameter_mm": number(
                        r"around\s+a\s+([\d.]+)\s*mm\s+diameter\s+impeller\s+envelope",
                        label="impeller envelope",
                    ),
                    "outlet_throat_area_mm2": number(
                        r"outlet\s+throat\s+with\s+([\d.]+)\s*mm2\s+flow\s+area",
                        label="outlet throat area",
                    ),
                    "radius_monotonically_growing": True,
                    "cutwater_clearance_mm": number(
                        r"hold\s+([\d.]+)\s*mm\s+radial\s+clearance", label="cutwater clearance"
                    ),
                    "cutwater_present": True,
                    "diameter_tolerance_mm": 0.2,
                    "area_tolerance_mm2": 5.0,
                    "clearance_tolerance_mm": 0.1,
                },
            )
        )
    elif "inline-four crankshaft" in lowered:
        phase_match = re.search(
            r"phase\s+the\s+four\s+rod\s+journals\s+at\s+([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*and\s*([\d.]+)\s+degrees",
            request,
            re.IGNORECASE,
        )
        if phase_match is None:
            raise VerificationContractError("rod-journal phase sequence is missing")
        phases = [float(phase_match.group(index)) for index in range(1, 5)]
        checks.append(
            CheckRequirement(
                CRANKSHAFT_CHECK_ID,
                {
                    "main_journal_count": count(
                        r"with\s+(\d+|five)\s+coaxial\s+main\s+journals", label="main journal count"
                    ),
                    "rod_journal_count": count(
                        r"and\s+(\d+|four)\s+rod\s+journals", label="rod journal count"
                    ),
                    "main_journal_diameter_mm": number(
                        r"main\s+journals\s+of\s+([\d.]+)\s*mm\s+diameter",
                        label="main journal diameter",
                    ),
                    "rod_journal_diameter_mm": number(
                        r"rod\s+journals\s+of\s+([\d.]+)\s*mm\s+diameter",
                        label="rod journal diameter",
                    ),
                    "crank_throw_mm": number(
                        r"use\s+a\s+([\d.]+)\s*mm\s+crank\s+throw", label="crank throw"
                    ),
                    "allow_global_rotation": True,
                    "rod_journal_phase_angles_deg": phases,
                    "counterweights_present": True,
                    "diameter_tolerance_mm": 0.1,
                    "throw_tolerance_mm": 0.1,
                    "angular_tolerance_deg": 1.0,
                },
            )
        )
    return tuple(checks)


def _radial_blade_requirement(request: str) -> CheckRequirement | None:
    count_match = _RADIAL_BLADE_COUNT.search(request)
    if count_match is None:
        return None
    blade_count = float(count_match.group(1))
    if (
        not math.isfinite(blade_count)
        or not blade_count.is_integer()
        or not 1 <= blade_count <= 128
    ):
        raise VerificationContractError("radial blade count must be an integer from 1 to 128")

    expected: dict[str, Any] = {"blade_count": int(blade_count)}
    sweep_match = _RADIAL_BLADE_SWEEP.search(request)
    if sweep_match is not None:
        sweep_deg = float(sweep_match.group(1))
        if not math.isfinite(sweep_deg) or not 0.0 <= sweep_deg < 90.0:
            raise VerificationContractError(
                "radial blade sweep must be at least 0 and less than 90 degrees"
            )
        expected.update(
            sweep_deg=sweep_deg,
            sweep_tolerance_deg=DEFAULT_SWEEP_TOLERANCE_DEG,
        )
    if _BACKWARD_SWEEP.search(request) is not None:
        expected["rotation_sense"] = "backward"
        direction = _ROTATION_DIRECTION.search(request)
        expected["rotation_direction"] = (
            direction.group(0).casefold().replace(" ", "-") if direction is not None else None
        )
    return CheckRequirement(
        RADIAL_BLADE_PATTERN_CHECK_ID,
        expected,
        RADIAL_BLADE_PATTERN_CHECK_ID,
    )


# A nominated measurement whose value lives under the `hole_pattern` namespace. The
# catalogue owns those paths; this is the set that CANNOT bind unless the hole-pattern
# metrology runs.
_HOLE_PATTERN_NAMESPACE = "hole_pattern."


def _hole_pattern_requirement(
    request: str,
    *,
    nominated_measurements: Sequence[str] = (),
) -> CheckRequirement | None:
    count_match = _HOLE_PATTERN_COUNT.search(request)
    diameter_match = _HOLE_PATTERN_DIAMETER.search(request)
    rectangular_match = _HOLE_RECTANGULAR_PATTERN.search(request)
    bolt_circle_match = _HOLE_BOLT_CIRCLE.search(request)
    evenly_spaced = _HOLE_EVEN_SPACING.search(request) is not None
    # A NOMINATION SCHEDULES ITS OWN MEASUREMENT.
    #
    # Whether this check runs was decided entirely by regexes over the request text, so
    # a part could nominate a measurement the host is fully capable of taking and the
    # host would not take it. Measured 2026-08-03 across the latest run of every design:
    # 21 of 53 refusals read "nominated hole_pattern.hole_diameter_mm and no measurement
    # was produced", and on every one of them the allocation stated `hole_count` of 2, 4
    # or 8, the author cut the holes, and the kernel measured them
    # (`hole_count = 2`, `largest_hole_diameter_mm = 6.0` on the desk leg). The brief --
    # "a simple desk with a flat rectangular top, four straight legs, and a rear cross
    # brace" -- simply contained no hole words.
    #
    # The prose route is kept, not replaced: a brief that names a bolt circle still
    # schedules this without any nomination. Only the measurement actually nominated is
    # honoured, because a rule that fires on unrelated input is the defect being fixed.
    nominated = any(
        str(name).startswith(_HOLE_PATTERN_NAMESPACE) for name in nominated_measurements
    )
    if (
        rectangular_match is None
        and bolt_circle_match is None
        and not evenly_spaced
        and not nominated
    ):
        return None

    expected: dict[str, Any] = {}
    if count_match is not None:
        token = count_match.group("count").casefold()
        hole_count = int(token) if token.isdigit() else _HOLE_COUNT_WORDS[token]
        if not 2 <= hole_count <= 128:
            raise VerificationContractError("hole pattern count must be an integer from 2 to 128")
        expected["hole_count"] = hole_count
    if diameter_match is not None:
        diameter = float(diameter_match.group(1))
        if not math.isfinite(diameter) or diameter <= 0.0:
            raise VerificationContractError("hole pattern diameter must be positive")
        expected.update(
            hole_diameter_mm=diameter,
            diameter_tolerance_mm=DEFAULT_PATTERN_TOLERANCE_MM,
        )
    if rectangular_match is not None:
        spacing = [float(rectangular_match.group(index)) for index in (1, 2)]
        if any(not math.isfinite(value) or value <= 0.0 for value in spacing):
            raise VerificationContractError("rectangular hole spacing must be positive")
        expected.update(
            rectangular_spacing_mm=spacing,
            spacing_tolerance_mm=DEFAULT_PATTERN_TOLERANCE_MM,
        )
    if bolt_circle_match is not None:
        raw_diameter = bolt_circle_match.group(1) or bolt_circle_match.group(2)
        bolt_circle_diameter = float(raw_diameter)
        if not math.isfinite(bolt_circle_diameter) or bolt_circle_diameter <= 0.0:
            raise VerificationContractError("bolt-circle diameter must be positive")
        expected.update(
            bolt_circle_diameter_mm=bolt_circle_diameter,
            pattern_tolerance_mm=DEFAULT_PATTERN_TOLERANCE_MM,
        )
    if evenly_spaced:
        expected.update(
            evenly_spaced=True,
            angular_tolerance_deg=DEFAULT_ANGULAR_PATTERN_TOLERANCE_DEG,
        )
    return CheckRequirement(
        HOLE_PATTERN_CHECK_ID,
        expected,
        HOLE_PATTERN_CHECK_ID,
    )


def _stepped_profile_requirement(request: str) -> CheckRequirement | None:
    if _STEPPED_SHAFT_REQUEST.search(request) is None:
        return None
    diameter_match = _STEPPED_DIAMETER_SEQUENCE.search(request)
    length_match = _STEPPED_LENGTH_SEQUENCE.search(request)
    natural_sections = tuple(_STEPPED_NATURAL_SECTION.finditer(request))
    total_match = _STEPPED_TOTAL_LENGTH.search(request)
    bore_match = _STEPPED_BORE.search(request)
    expected: dict[str, Any] = {}
    if diameter_match is not None:
        diameters = [
            float(value) for value in re.findall(_NUMBER_PATTERN, diameter_match.group("sequence"))
        ]
    else:
        diameters = [float(match.group("diameter")) for match in natural_sections]
    if diameters:
        if not 2 <= len(diameters) <= 128 or any(
            not math.isfinite(value) or value <= 0.0 for value in diameters
        ):
            raise VerificationContractError("stepped shaft diameters are invalid")
        expected["step_diameters_mm"] = diameters
    if length_match is not None:
        lengths = [
            float(value) for value in re.findall(_NUMBER_PATTERN, length_match.group("sequence"))
        ]
    else:
        lengths = [float(match.group("length")) for match in natural_sections]
    if lengths:
        if not 2 <= len(lengths) <= 128 or any(
            not math.isfinite(value) or value <= 0.0 for value in lengths
        ):
            raise VerificationContractError("stepped shaft lengths are invalid")
        expected["step_lengths_mm"] = lengths
    if total_match is not None:
        total_length = float(total_match.group(1) or total_match.group(2))
        if not math.isfinite(total_length) or total_length <= 0.0:
            raise VerificationContractError("stepped shaft total length is invalid")
        expected["total_length_mm"] = total_length
    if bore_match is not None:
        bore_diameter = float(bore_match.group(1) or bore_match.group(2))
        if not math.isfinite(bore_diameter) or bore_diameter <= 0.0:
            raise VerificationContractError("stepped shaft bore diameter is invalid")
        expected.update(
            bore_diameter_mm=bore_diameter,
            bore_through=bore_match.group("through") is not None,
        )
    if not expected:
        return None
    diameters = expected.get("step_diameters_mm")
    lengths = expected.get("step_lengths_mm")
    if isinstance(diameters, list) and isinstance(lengths, list) and len(diameters) != len(lengths):
        raise VerificationContractError(
            "stepped shaft diameter and length sequences have different counts"
        )
    if (
        isinstance(lengths, list)
        and "total_length_mm" in expected
        and not math.isclose(
            sum(lengths),
            float(expected["total_length_mm"]),
            rel_tol=0.0,
            abs_tol=DEFAULT_PATTERN_TOLERANCE_MM,
        )
    ):
        raise VerificationContractError("stepped shaft section lengths contradict the total length")
    expected.update(
        diameter_tolerance_mm=DEFAULT_PATTERN_TOLERANCE_MM,
        length_tolerance_mm=DEFAULT_PATTERN_TOLERANCE_MM,
        allow_reversed_order=True,
    )
    return CheckRequirement(
        STEPPED_PROFILE_CHECK_ID,
        expected,
        STEPPED_PROFILE_CHECK_ID,
    )


def _orthogonal_bracket_requirement(request: str) -> CheckRequirement | None:
    if (
        _ORTHOGONAL_BRACKET_REQUEST.search(request) is None
        or _ORTHOGONAL_BRACKET_ONE_PIECE.search(request) is None
    ):
        return None
    thickness_match = _ORTHOGONAL_BRACKET_THICKNESS.search(request)
    base_match = _ORTHOGONAL_BRACKET_BASE.search(request)
    flange_match = _ORTHOGONAL_BRACKET_FLANGE.search(request)
    base_holes_match = _ORTHOGONAL_BRACKET_BASE_HOLES.search(request)
    flange_holes_match = _ORTHOGONAL_BRACKET_FLANGE_HOLES.search(request)
    if any(
        match is None
        for match in (
            thickness_match,
            base_match,
            flange_match,
            base_holes_match,
            flange_holes_match,
        )
    ):
        return None
    assert thickness_match is not None
    assert base_match is not None
    assert flange_match is not None
    assert base_holes_match is not None
    assert flange_holes_match is not None

    thickness = float(thickness_match.group(1))
    base_length, base_width = (float(base_match.group(index)) for index in (1, 2))
    flange_height, flange_width = (float(flange_match.group(index)) for index in (1, 2))

    def hole_expectation(match: re.Match[str]) -> dict[str, Any]:
        count_token = match.group("count").casefold()
        count = int(count_token) if count_token.isdigit() else _HOLE_COUNT_WORDS[count_token]
        diameter = float(match.group("diameter"))
        spacing = float(match.group("spacing"))
        if not 2 <= count <= 128:
            raise VerificationContractError(
                "orthogonal bracket hole count must be an integer from 2 to 128"
            )
        if any(not math.isfinite(value) or value <= 0.0 for value in (diameter, spacing)):
            raise VerificationContractError("orthogonal bracket hole dimensions must be positive")
        return {
            "hole_count": count,
            "hole_diameter_mm": diameter,
            "spacing_mm": spacing,
        }

    dimensions = (
        thickness,
        base_length,
        base_width,
        flange_height,
        flange_width,
    )
    if any(not math.isfinite(value) or value <= 0.0 for value in dimensions):
        raise VerificationContractError("orthogonal bracket plate dimensions must be positive")
    return CheckRequirement(
        ORTHOGONAL_BRACKET_CHECK_ID,
        {
            "base": {
                "length_mm": base_length,
                "width_mm": base_width,
                "thickness_mm": thickness,
            },
            "flange": {
                "width_mm": flange_width,
                "height_mm": flange_height,
                "thickness_mm": thickness,
            },
            "base_holes": hole_expectation(base_holes_match),
            "flange_holes": hole_expectation(flange_holes_match),
            "joint": {"one_piece": True, "angle_deg": 90.0},
            "dimension_tolerance_mm": DEFAULT_PATTERN_TOLERANCE_MM,
            "angle_tolerance_deg": DEFAULT_ANGULAR_PATTERN_TOLERANCE_DEG,
        },
        ORTHOGONAL_BRACKET_CHECK_ID,
    )


def _open_top_enclosure_requirement(request: str) -> CheckRequirement | None:
    if _OPEN_TOP_ENCLOSURE_REQUEST.search(request) is None:
        return None
    thickness_match = _OPEN_TOP_ENCLOSURE_THICKNESS.search(request)
    boss_match = _OPEN_TOP_ENCLOSURE_BOSSES.search(request)
    if (
        thickness_match is None
        or boss_match is None
        or _OPEN_TOP_ENCLOSURE_OPENING.search(request) is None
    ):
        return None
    count_token = boss_match.group("count").casefold()
    boss_count = int(count_token) if count_token.isdigit() else _HOLE_COUNT_WORDS[count_token]
    values = {
        "wall_thickness_mm": float(thickness_match.group("wall")),
        "bottom_thickness_mm": float(thickness_match.group("bottom")),
        "boss_diameter_mm": float(boss_match.group("boss_diameter")),
        "boss_height_mm": float(boss_match.group("boss_height")),
        "pilot_diameter_mm": float(boss_match.group("pilot_diameter")),
        "pilot_depth_mm": float(boss_match.group("pilot_depth")),
    }
    if not 1 <= boss_count <= 128:
        raise VerificationContractError(
            "open-top enclosure boss count must be an integer from 1 to 128"
        )
    if any(not math.isfinite(value) or value <= 0.0 for value in values.values()):
        raise VerificationContractError("open-top enclosure dimensions must be positive")
    return CheckRequirement(
        OPEN_TOP_ENCLOSURE_CHECK_ID,
        {
            **values,
            "boss_count": boss_count,
            "open_top": True,
            "pilot_blind": True,
            "tolerance_mm": DEFAULT_PATTERN_TOLERANCE_MM,
        },
        OPEN_TOP_ENCLOSURE_CHECK_ID,
    )


def _radial_impeller_requirement(request: str) -> CheckRequirement | None:
    request_match = _RADIAL_IMPELLER_REQUEST.search(request)
    back_plate_match = _RADIAL_IMPELLER_BACK_PLATE.search(request)
    hub_match = _RADIAL_IMPELLER_HUB.search(request)
    bore_match = _RADIAL_IMPELLER_BORE.search(request)
    spacing_match = _RADIAL_IMPELLER_SPACING.search(request)
    blade_match = _RADIAL_IMPELLER_BLADE_GEOMETRY.search(request)
    if any(
        match is None
        for match in (
            request_match,
            back_plate_match,
            hub_match,
            bore_match,
            spacing_match,
            blade_match,
        )
    ):
        return None
    assert request_match is not None
    assert back_plate_match is not None
    assert hub_match is not None
    assert bore_match is not None
    assert spacing_match is not None
    assert blade_match is not None
    blade_count = float(request_match.group("count"))
    spacing_count = float(spacing_match.group("count"))
    if not blade_count.is_integer() or not 2 <= blade_count <= 128 or spacing_count != blade_count:
        raise VerificationContractError(
            "radial impeller blade counts must agree and be integers from 2 to 128"
        )
    values = {
        "outside_diameter_mm": float(back_plate_match.group("diameter")),
        "back_plate_thickness_mm": float(back_plate_match.group("thickness")),
        "hub_diameter_mm": float(hub_match.group("diameter")),
        "hub_height_mm": float(hub_match.group("height")),
        "bore_diameter_mm": float(bore_match.group("diameter")),
        "angular_spacing_deg": float(spacing_match.group("spacing")),
        "blade_thickness_mm": float(blade_match.group("thickness")),
        "inner_radius_mm": float(blade_match.group("inner")),
        "outer_radius_mm": float(blade_match.group("outer")),
        "blade_height_mm": float(blade_match.group("height")),
    }
    if any(not math.isfinite(value) or value <= 0.0 for value in values.values()):
        raise VerificationContractError("radial impeller dimensions must be positive")
    if values["inner_radius_mm"] >= values["outer_radius_mm"]:
        raise VerificationContractError(
            "radial impeller inner blade radius must be less than its outer radius"
        )
    return CheckRequirement(
        RADIAL_IMPELLER_CHECK_ID,
        {
            **values,
            "blade_count": int(blade_count),
            "bore_through": True,
            "blades_on_front_face": True,
            "tolerance_mm": DEFAULT_PATTERN_TOLERANCE_MM,
            "angular_tolerance_deg": DEFAULT_ANGULAR_PATTERN_TOLERANCE_DEG,
        },
        RADIAL_IMPELLER_CHECK_ID,
    )


_GENERIC_STRUCTURAL_BODY_TOKENS = frozenset(
    {
        "block",
        "box",
        "cone",
        "cube",
        "cuboid",
        "cylinder",
        "disc",
        "disk",
        "form",
        "geometry",
        "plate",
        "prism",
        "profile",
        "ring",
        "shape",
        "shell",
        "solid",
        "sphere",
        "vase",
    }
)
_GENERIC_STRUCTURAL_MODIFIER_TOKENS = frozenset(
    {
        "abstract",
        "asymmetric",
        "basic",
        "circular",
        "concave",
        "conical",
        "continuous",
        "convex",
        "cubic",
        "curved",
        "cylindrical",
        "decorative",
        "elliptical",
        "flat",
        "generic",
        "hexagonal",
        "lofted",
        "organic",
        "oval",
        "planar",
        "plane",
        "polygonal",
        "rectangular",
        "round",
        "rounded",
        "sculpted",
        "sculptural",
        "simple",
        "smooth",
        "spherical",
        "square",
        "symmetric",
        "tapered",
        "torsion",
        "triangular",
        "twisted",
        "unfamiliar",
    }
)
_GENERIC_STRUCTURAL_IGNORED_TOKENS = frozenset(
    {
        "a",
        "an",
        "and",
        "build",
        "create",
        "design",
        "draw",
        "for",
        "generate",
        "just",
        "make",
        "me",
        "model",
        "of",
        "one",
        "part",
        "please",
        "produce",
        "requested",
        "single",
        "the",
        "to",
        "us",
    }
)


def structural_floor_covers_request(request: str) -> bool:
    """Return whether whole-solid integrity covers the request's object semantics.

    This predicate is intentionally an allowlist. A structural check can establish
    that a generic geometric form exists, but it cannot establish that an arbitrary
    concrete object noun such as ``engine`` or ``turbine`` was understood.
    """

    if not isinstance(request, str) or not request.strip() or "\x00" in request:
        return False
    tokens = re.findall(r"[a-z]+", request.casefold())
    normalized = [
        token[:-1]
        if token.endswith("s")
        and token[:-1] in (_GENERIC_STRUCTURAL_BODY_TOKENS | _GENERIC_STRUCTURAL_MODIFIER_TOKENS)
        else token
        for token in tokens
    ]
    body_tokens = {token for token in normalized if token in _GENERIC_STRUCTURAL_BODY_TOKENS}
    if not body_tokens:
        return False
    allowed = (
        _GENERIC_STRUCTURAL_BODY_TOKENS
        | _GENERIC_STRUCTURAL_MODIFIER_TOKENS
        | _GENERIC_STRUCTURAL_IGNORED_TOKENS
    )
    return all(token in allowed for token in normalized)


def derive_verification_requirements(
    *,
    build_plan: object,
    request: str,
    allow_structural_only: bool = False,
    nominated_measurements: Sequence[str] = (),
) -> VerificationRequirements:
    """Derive visual IDs and measured expectations from an authored plan.

    ``build_plan`` may be a ``cad_ir.BuildPlan`` or its public mapping.  The
    function intentionally reads the authored requested-feature floor instead
    of re-extracting feature presence from prose; prose is used only for the
    numeric expectations the measurement tools must prove.

    When no numeric or feature expectation can be derived the result is empty
    and the verification loop fails closed.  ``allow_structural_only`` lets a
    caller that already holds a structural generation proof substitute the
    bounded artifact-integrity floor instead.  It never substitutes unrelated
    canonical-family defaults.
    """

    if not isinstance(request, str) or not request.strip():
        raise VerificationContractError("verification request must be non-empty")
    requested = tuple(
        _requested_feature(item)
        for item in _plan_sequence(build_plan, "requested_features", required=True)
    )
    feature_ids = _unique_ids(
        tuple(item.feature_id for item in requested), label="required feature"
    )
    if not feature_ids:
        raise VerificationContractError("BuildPlan requested_features must be non-empty")

    checks: list[CheckRequirement] = list(_hard_part_requirements(request))
    radial_blades = (
        None
        if any(check.check_id == COMPRESSOR_BLADE_PATTERN_CHECK_ID for check in checks)
        else _radial_blade_requirement(request)
    )
    if radial_blades is not None:
        checks.append(radial_blades)
    hole_pattern = _hole_pattern_requirement(
        request, nominated_measurements=nominated_measurements
    )
    if hole_pattern is not None:
        checks.append(hole_pattern)
    stepped_profile = _stepped_profile_requirement(request)
    if stepped_profile is not None:
        checks.append(stepped_profile)
    orthogonal_bracket = _orthogonal_bracket_requirement(request)
    if orthogonal_bracket is not None:
        checks.append(orthogonal_bracket)
    open_top_enclosure = _open_top_enclosure_requirement(request)
    if open_top_enclosure is not None:
        checks.append(open_top_enclosure)
    radial_impeller = _radial_impeller_requirement(request)
    if radial_impeller is not None:
        checks.append(radial_impeller)
    overall = _first_dimensions_mm(request)
    if overall is not None:
        checks.append(
            CheckRequirement(
                "overall_envelope",
                {
                    "size_mm": list(overall),
                    "tolerance_mm": DEFAULT_DIMENSION_TOLERANCE_MM,
                },
                "bounding_box",
            )
        )

    hole_features = tuple(feature for feature in requested if _feature_matches(feature, "hole"))
    hole_scopes = {
        feature.feature_id: _feature_request_scope(request, feature, noun="hole")
        for feature in hole_features
    }
    _reject_ambiguous_hole_scopes(hole_features, hole_scopes)
    for feature in requested:
        feature_scope = _feature_request_scope(request, feature)
        boss_pattern = (
            _feature_pattern_mm(feature_scope, noun=r"boss(?:es)?")
            if feature_scope is not None
            else None
        )
        if _feature_matches(feature, "boss") and boss_pattern is not None:
            checks.append(
                CheckRequirement(
                    _available_check_id("boss_spacing", feature.feature_id, checks),
                    {
                        "feature_id": feature.feature_id,
                        "x_mm": boss_pattern[0],
                        "y_mm": boss_pattern[1],
                        "tolerance_mm": DEFAULT_DIMENSION_TOLERANCE_MM,
                    },
                    "boss_spacing",
                )
            )
        if _feature_matches(feature, "hole"):
            hole_scope = hole_scopes.get(feature.feature_id)
            hole_diameter = _hole_diameter_mm(hole_scope) if hole_scope is not None else None
            hole_spacing = _hole_spacing_mm(hole_scope) if hole_scope is not None else None
            diameter_expected: dict[str, Any] = {
                "feature_id": feature.feature_id,
                "minimum_count": feature.minimum_count,
            }
            if hole_diameter is not None:
                diameter_expected.update(
                    diameter_mm=hole_diameter,
                    tolerance_mm=DEFAULT_DIMENSION_TOLERANCE_MM,
                )
            checks.append(
                CheckRequirement(
                    _available_check_id("hole_diameter", feature.feature_id, checks),
                    diameter_expected,
                    "hole_diameter",
                )
            )
            if hole_spacing is not None:
                checks.append(
                    CheckRequirement(
                        _available_check_id("hole_spacing", feature.feature_id, checks),
                        {
                            "feature_id": feature.feature_id,
                            "spacing_mm": (
                                list(hole_spacing)
                                if isinstance(hole_spacing, tuple)
                                else hole_spacing
                            ),
                            "tolerance_mm": DEFAULT_DIMENSION_TOLERANCE_MM,
                        },
                        "hole_spacing",
                    )
                )
        if _feature_matches(feature, "fan") and _feature_matches(feature, "cutout"):
            fan_size = (
                _rectangular_fan_cutout_mm(feature_scope) if feature_scope is not None else None
            )
            fan_diameter = (
                _fan_cutout_diameter_mm(feature_scope) if feature_scope is not None else None
            )
            if fan_size is not None:
                checks.append(
                    CheckRequirement(
                        _available_check_id("cutout_size", feature.feature_id, checks),
                        {
                            "feature_id": feature.feature_id,
                            "width_mm": fan_size[0],
                            "height_mm": fan_size[1],
                            "tolerance_mm": DEFAULT_DIMENSION_TOLERANCE_MM,
                        },
                        "cutout_size",
                    )
                )
            elif fan_diameter is not None:
                checks.append(
                    CheckRequirement(
                        _available_check_id("cutout_diameter", feature.feature_id, checks),
                        {
                            "feature_id": feature.feature_id,
                            "diameter_mm": fan_diameter,
                            "tolerance_mm": DEFAULT_DIMENSION_TOLERANCE_MM,
                        },
                        "diameter",
                    )
                )
        if _feature_matches(feature, "vent"):
            vent_ratio = (
                _minimum_open_area_ratio(feature_scope) if feature_scope is not None else None
            )
            if vent_ratio is not None:
                checks.append(
                    CheckRequirement(
                        _available_check_id("vent_open_area", feature.feature_id, checks),
                        {
                            "feature_id": feature.feature_id,
                            "minimum_ratio": vent_ratio,
                        },
                        "vent_open_area",
                    )
                )

    wall_thickness = _minimum_wall_thickness_mm(request)
    if wall_thickness is not None:
        checks.append(CheckRequirement("wall_thickness", {"minimum_mm": wall_thickness}))

    referenced_object_ids = _referenced_object_ids(build_plan)
    if referenced_object_ids:
        checks.append(
            CheckRequirement(
                "interference_check",
                {
                    "referenced_object_ids": list(referenced_object_ids),
                    "maximum_common_volume_mm3": 1e-6,
                },
            )
        )

    if not checks and allow_structural_only:
        # Neither an explicit overall envelope nor any recognized feature
        # vocabulary (boss/hole/cutout/vent/wall) applied to this request, so no
        # dimensional expectation could be derived. Callers that already hold a
        # structural generation proof may opt into a bounded solid-integrity floor
        # only for generic geometric forms. A taxonomy collapse to whole-part-solid
        # cannot prove that a concrete unknown object noun was understood.
        if feature_ids == ("whole-part-solid",) and not structural_floor_covers_request(request):
            raise VerificationContractError(
                "structural-only verification does not cover the request's "
                "unrecognized concrete object"
            )
        checks.append(
            CheckRequirement(
                ARTIFACT_INTEGRITY_CHECK_ID,
                {
                    "minimum_solid_count": 1,
                    "maximum_solid_count": 1,
                    "minimum_volume_mm3": 0.0,
                    "require_valid": True,
                    "require_watertight": True,
                },
                ARTIFACT_INTEGRITY_CHECK_ID,
            )
        )

    return VerificationRequirements(
        required_feature_ids=feature_ids,
        required_checks=_validated_check_requirements(checks),
    )


_ACKNOWLEDGED_GAP_REASONS = {
    "unmeasured_brief_requirement": "no requirement-specific metrology was derived from the brief",
}
_SEMANTIC_PROPERTY_GAP_REASONS = {
    "material": "material identity cannot be established from canonical geometry renders",
    "treatment": "material treatment cannot be established from canonical geometry renders",
}
_EXPLICIT_MATERIAL_DECLARATION = re.compile(
    r"\bmaterial\s*(?::|=|\bis\b)\s*"
    r"(?P<value>[a-z0-9][a-z0-9+./-]*(?:\s+[a-z0-9][a-z0-9+./-]*){0,4}?)"
    r"(?=\s*(?:[,;.\n]|$|\b(?:and|for|having|using|with)\b))",
    re.IGNORECASE,
)


def _semantic_property_slug(value: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", value.casefold()))


def derive_acknowledged_gap_requirements(
    brief: str,
) -> tuple[CheckRequirement, ...]:
    """Expose explicit brief requirements that current metrology cannot establish."""

    if not isinstance(brief, str) or not brief.strip():
        raise VerificationContractError("verification brief must be non-empty")
    normalized = " ".join(brief.lower().split())
    expected: dict[str, Any] = {}
    semantic_tokens = set(re.findall(r"[a-z]+", normalized))
    # The spans an explicit declaration already speaks for.
    #
    # WHY THIS EXISTS
    # A declared value raises one obligation for itself, and the bare-token scan
    # below raised another for every known material word it contains. A declaration
    # can satisfy the value it stated; it cannot separately satisfy each word inside
    # it, because claims bind by exact slug equality. Measured 2026-08-01 on the
    # cohort of parts that reached geometry verification:
    #
    #     "material: 4140 steel"          material:4140-steel, material:steel
    #                                     both bind, family is 'steel'
    #     "material: 304 stainless steel" material:304-stainless-steel binds;
    #                                     material:stainless and material:steel
    #                                     cannot, because the family is the whole
    #                                     phrase 'stainless steel'
    #
    # So a two-word family blocked publication by owing obligations that its own
    # declaration could never pay. Nine parts declaring 4140 steel and seven
    # declaring 6061-T6 aluminium cleared; the two declaring 304 stainless steel did
    # not, on nothing but the shape of the phrase.
    #
    # Tokens OUTSIDE every declaration still raise their own obligation, and that is
    # the point rather than an exception: a material named somewhere the allocator
    # did not declare it is exactly the claim nothing has established, and it must
    # keep blocking. Only the words a declaration has already spoken for are dropped.
    declared_spans = [
        match.span("value") for match in _EXPLICIT_MATERIAL_DECLARATION.finditer(normalized)
    ]

    def _inside_a_declaration(start: int, end: int) -> bool:
        return any(start >= span_start and end <= span_end for span_start, span_end in declared_spans)

    undeclared_material_tokens = {
        match.group(0)
        for match in re.finditer(r"[a-z]+", normalized)
        if match.group(0) in _MATERIAL_TERM_TOKENS
        and not _inside_a_declaration(match.start(), match.end())
    }
    for material in sorted(undeclared_material_tokens):
        expected[f"material:{material}"] = True
    for match in _EXPLICIT_MATERIAL_DECLARATION.finditer(normalized):
        material = _semantic_property_slug(match.group("value"))
        if material:
            expected[f"material:{material}"] = True
    for treatment in sorted(_TREATMENT_TERM_TOKENS):
        treatment_tokens = treatment.split("-")
        if all(token in semantic_tokens for token in treatment_tokens):
            expected[f"treatment:{treatment}"] = True
    if "turbocharger compressor wheel" in normalized and "contoured hub" in normalized:
        expected["contoured_hub_profile"] = True
    if "helical planetary gearset" in normalized:
        expected["physical_mesh_contact"] = True
        expected["equal_planet_angular_spacing"] = True
    if "four-into-one exhaust manifold" in normalized and "smooth merge" in normalized:
        expected["smooth_manifold_merge"] = True
    if "one-piece connecting rod" in normalized:
        expected["one_piece_construction"] = True
    if "inline-four crankshaft" in normalized and "counterweights adjacent" in normalized:
        expected["counterweight_adjacency"] = True
    if "radial-pump volute casing" in normalized and "continuous spiral flow passage" in normalized:
        expected["continuous_volute_flow_passage"] = True
    if re.search(r"\bpiston\b", normalized):
        bore = re.search(
            rf"\b(?P<value>{_NUMBER_PATTERN})\s*mm\s+(?:engine\s+)?bore\b",
            normalized,
        )
        grooves = re.search(r"\b(?P<count>\d+)\s+ring\s+grooves?\b", normalized)
        wrist_pin = re.search(
            rf"\b(?P<value>{_NUMBER_PATTERN})\s*mm\s+wrist[ -]pin\s+bore\b",
            normalized,
        )
        if bore is not None:
            expected["piston_bore_diameter_mm"] = float(bore.group("value"))
        if grooves is not None:
            expected["piston_ring_groove_count"] = int(grooves.group("count"))
        if wrist_pin is not None:
            expected["piston_wrist_pin_bore_diameter_mm"] = float(wrist_pin.group("value"))
        if "domed crown" in normalized:
            expected["piston_domed_crown"] = True
    if not expected:
        return ()
    return (
        CheckRequirement(
            ACKNOWLEDGED_GAP_CHECK_ID,
            expected,
            ACKNOWLEDGED_GAP_CHECK_ID,
        ),
    )


def derive_artifact_verification_requirements(
    request: str,
    *,
    allow_structural_only: bool = False,
    nominated_measurements: Sequence[str] = (),
) -> VerificationRequirements:
    """Derive the deliberately narrow proof floor for generated artifacts.

    An artifact-only run has no trusted authored feature graph, so it must not
    claim authored feature provenance. The only synthetic visual subject is the
    complete artifact. Objective proof is limited to an unambiguous overall
    envelope, independently inspectable radial-blade, radial-impeller,
    hole-pattern, stepped-profile, orthogonal-bracket, or open-top-enclosure
    metrology, or, when a caller already has a structural generation proof, a bounded
    artifact-integrity measurement.
    """

    if not isinstance(request, str):
        raise VerificationContractError("artifact verification request must be text")
    try:
        encoded = request.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise VerificationContractError(
            "artifact verification request must be valid UTF-8"
        ) from exc
    if not request.strip() or "\x00" in request or len(encoded) > MAX_ARTIFACT_BRIEF_BYTES:
        raise VerificationContractError(
            "artifact verification request must be bounded non-empty text"
        )
    checks: list[CheckRequirement] = list(_hard_part_requirements(request))
    radial_blades = (
        None
        if any(check.check_id == COMPRESSOR_BLADE_PATTERN_CHECK_ID for check in checks)
        else _radial_blade_requirement(request)
    )
    if radial_blades is not None:
        checks.append(radial_blades)
    hole_pattern = _hole_pattern_requirement(
        request, nominated_measurements=nominated_measurements
    )
    if hole_pattern is not None:
        checks.append(hole_pattern)
    stepped_profile = _stepped_profile_requirement(request)
    if stepped_profile is not None:
        checks.append(stepped_profile)
    orthogonal_bracket = _orthogonal_bracket_requirement(request)
    if orthogonal_bracket is not None:
        checks.append(orthogonal_bracket)
    open_top_enclosure = _open_top_enclosure_requirement(request)
    if open_top_enclosure is not None:
        checks.append(open_top_enclosure)
    radial_impeller = _radial_impeller_requirement(request)
    if radial_impeller is not None:
        checks.append(radial_impeller)
    overall = _explicit_artifact_dimensions_mm(request)
    if overall is not None:
        checks.append(
            CheckRequirement(
                "overall_envelope",
                {
                    "size_mm": list(overall),
                    "tolerance_mm": DEFAULT_DIMENSION_TOLERANCE_MM,
                },
                "bounding_box",
            )
        )
    if not checks and allow_structural_only:
        checks.append(
            CheckRequirement(
                ARTIFACT_INTEGRITY_CHECK_ID,
                {
                    "minimum_solid_count": 1,
                    "maximum_solid_count": 1,
                    "minimum_volume_mm3": 0.0,
                    "require_valid": True,
                    "require_watertight": True,
                },
                ARTIFACT_INTEGRITY_CHECK_ID,
            )
        )
    if not checks:
        raise VerificationContractError(
            "artifact verification requires an unambiguous explicit overall envelope, "
            "radial blade pattern, radial impeller, hole pattern, stepped profile, "
            "orthogonal bracket, or open-top enclosure"
        )
    return VerificationRequirements(
        required_feature_ids=(ARTIFACT_WHOLE_FEATURE_ID,),
        required_checks=_validated_check_requirements(checks),
    )


def derive_generated_verification_requirements(
    brief: str,
    *,
    nominated_measurements: Sequence[str] = (),
) -> tuple[tuple[CheckRequirement, ...], tuple[CheckRequirement, ...]]:
    """Return brief-required and structural checks for one generated part.

    `nominated_measurements` are the measurement paths this part's requirements actually
    nominate. They schedule their own metrology: a measurement the host can take must be
    taken when a requirement depends on it, rather than only when the request text
    happens to contain a matching phrase.

    BOTH CALLERS MUST PASS THE SAME VALUE. `_requirement_set_sha256` folds these checks
    into the reuse identity and `_verify_and_publish` schedules them; if one learns about
    nominations and the other does not, the identity and the real check set disagree.
    That is the defect class this change exists to remove, so it must not be recreated
    here.
    """

    derived = derive_artifact_verification_requirements(
        brief,
        allow_structural_only=True,
        nominated_measurements=nominated_measurements,
    )
    artifact_integrity = CheckRequirement(
        ARTIFACT_INTEGRITY_CHECK_ID,
        {
            "minimum_solid_count": 1,
            "maximum_solid_count": 1,
            "minimum_volume_mm3": 0.0,
            "require_valid": True,
            "require_watertight": True,
        },
        ARTIFACT_INTEGRITY_CHECK_ID,
    )
    required = tuple(
        item for item in derived.required_checks if item.check_id != ARTIFACT_INTEGRITY_CHECK_ID
    ) + derive_acknowledged_gap_requirements(brief)
    if not required:
        return (artifact_integrity,), ()
    return required, (artifact_integrity,)


def _validate_artifact_quantitative_request(request: str) -> None:
    if not isinstance(request, str):
        raise VerificationContractError("artifact verification request must be text")
    try:
        encoded = request.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise VerificationContractError(
            "artifact verification request must be valid UTF-8"
        ) from exc
    if not request.strip() or "\x00" in request or len(encoded) > MAX_ARTIFACT_BRIEF_BYTES:
        raise VerificationContractError(
            "artifact verification request must be bounded non-empty text"
        )


def _unverified_artifact_quantitative_classes(request: str) -> tuple[str, ...]:
    # Remove only the exact span whose three values are covered by the trusted
    # bounding-box measurement. Any other number remains a separate obligation.
    masked = list(request)
    for match in _ARTIFACT_OVERALL_DIMENSIONS.finditer(request):
        masked[match.start() : match.end()] = " " * (match.end() - match.start())
    remainder = "".join(masked)
    return tuple(
        label
        for label, pattern in (
            ("unit-bearing-scalar", _ARTIFACT_QUANTITATIVE_UNIT),
            ("feature-or-body-count", _ARTIFACT_QUANTIFIED_NOUN),
            ("metric-fastener-size", _ARTIFACT_METRIC_FASTENER),
            ("worded-quantity", _ARTIFACT_WORD_QUANTITY),
        )
        if pattern.search(remainder) is not None
    )


def unverified_artifact_quantitative_requirement_fragment(
    request: str,
) -> tuple[str, ...]:
    """Classify one canonical requirement fragment without treating it as a brief."""

    _validate_artifact_quantitative_request(request)
    return _unverified_artifact_quantitative_classes(request)


def unverified_artifact_quantitative_requirements(request: str) -> tuple[str, ...]:
    """Classify quantitative claims not proven by artifact-only verification.

    The compatibility verifier can objectively prove only an explicitly labelled
    overall envelope (plus generic topology/integrity).  It must not promote a
    render or whole-artifact integrity result into evidence for pitch, bore,
    feature-count, fastener-size, load, or other quantitative claims.
    """

    _validate_artifact_quantitative_request(request)

    # A complete hard-part brief is bound to typed checks above. This only permits
    # the verification attempt; any unavailable kernel observation still returns
    # ``not_attempted`` and fails the completion gate.
    if _hard_part_requirements(request):
        return ()
    return _unverified_artifact_quantitative_classes(request)


def _explicit_artifact_dimensions_mm(
    request: str,
) -> tuple[float, float, float] | None:
    matches = tuple(_ARTIFACT_OVERALL_DIMENSIONS.finditer(request))
    if not matches:
        return None
    triplets = tuple(_positive_dimensions(match, count=3) for match in matches)
    if any(item is None for item in triplets):
        return None
    first = triplets[0]
    assert first is not None
    if any(item != first for item in triplets[1:]):
        return None
    return (first[0], first[1], first[2])


def _measured_check_precedence(
    features: Sequence[FeatureInspection],
    measured: Sequence[MeasuredCheck],
) -> tuple[FeatureInspection, ...]:
    """Prevent visual uncertainty from contradicting stronger BREP metrology."""

    overall_passed = any(
        check.check_id == "overall_envelope" and check.passed for check in measured
    )
    piston_assertions: Mapping[str, Any] = {}
    piston_check = next(
        (check for check in measured if check.check_id == ACKNOWLEDGED_GAP_CHECK_ID),
        None,
    )
    if piston_check is not None:
        raw_assertions = piston_check.actual.get("assertions")
        if isinstance(raw_assertions, Mapping):
            piston_assertions = raw_assertions

    def piston_assertion_for(feature_id: str) -> str | None:
        if "wrist" in feature_id or "pin-bore" in feature_id:
            return "piston_wrist_pin_bore_diameter_mm"
        if "ring" in feature_id and "groove" in feature_id:
            return "piston_ring_groove_count"
        if "domed" in feature_id or "crown" in feature_id:
            return "piston_domed_crown"
        if "piston" in feature_id and "bore" in feature_id:
            return "piston_bore_diameter_mm"
        return None

    reconciled: list[FeatureInspection] = []
    for feature in features:
        if feature.status == "pass":
            reconciled.append(feature)
            continue
        if overall_passed and any(
            token in feature.feature_id for token in ("overall", "envelope")
        ):
            reconciled.append(
                replace(
                    feature,
                    status="pass",
                    note="satisfied by measured overall-envelope evidence from the solid",
                )
            )
            continue
        assertion_id = piston_assertion_for(feature.feature_id)
        assertion = piston_assertions.get(assertion_id) if assertion_id is not None else None
        if isinstance(assertion, Mapping) and assertion.get("status") == "verified_correct":
            reconciled.append(
                replace(
                    feature,
                    status="pass",
                    note=f"satisfied by measured {assertion_id} evidence from the BREP solid",
                )
            )
            continue
        reconciled.append(feature)
    return tuple(reconciled)


class CADVerificationLoop:
    """Render, inspect, measure, and optionally rewrite within a hard turn bound."""

    def __init__(
        self,
        *,
        capture: ViewportCapture,
        inspector: VisionInspector,
        measurements: MeasurementRunner,
        reauthor: Reauthor | None = None,
        max_iterations: int = DEFAULT_MAX_VERIFICATION_ITERATIONS,
    ) -> None:
        if (
            isinstance(max_iterations, bool)
            or not isinstance(max_iterations, int)
            or not 1 <= max_iterations <= MAX_VERIFICATION_ITERATIONS
        ):
            raise ValueError("max_iterations must be between 1 and 5")
        self.capture = capture
        self.inspector = inspector
        self.measurements = measurements
        self.reauthor = reauthor
        self.max_iterations = max_iterations

    def run(
        self,
        *,
        brief: str,
        model: object,
        required_feature_ids: Sequence[str] = CLAMSHELL_FEATURE_IDS,
        required_check_ids: Sequence[str] = CLAMSHELL_CHECK_IDS,
        initial_model_usage: Sequence[ModelUsage] = (),
        required_checks: Sequence[CheckRequirement] | None = None,
        structural_checks: Sequence[CheckRequirement] = (),
        cancelled: Callable[[], bool] | None = None,
    ) -> VerificationReport:
        features = _unique_ids(required_feature_ids, label="required feature")
        brief_check_requirements = (
            _legacy_check_requirements(required_check_ids)
            if required_checks is None
            else _validated_check_requirements(required_checks)
        )
        structural_check_requirements = _validated_check_requirements(structural_checks)
        check_requirements = _validated_check_requirements(
            (*brief_check_requirements, *structural_check_requirements)
        )
        check_ids = tuple(item.check_id for item in brief_check_requirements)
        if not features or not check_ids:
            raise VerificationContractError("verification requirements must be non-empty")
        if not isinstance(brief, str) or not brief.strip():
            raise VerificationContractError("verification brief must be non-empty")
        if cancelled is not None and not callable(cancelled):
            raise VerificationContractError("verification cancellation probe must be callable")

        current = model
        usage: list[ModelUsage] = []
        _extend_model_usage(usage, initial_model_usage, reserve=1)
        for iteration in range(1, self.max_iterations + 1):
            _raise_if_cancelled(cancelled)
            views = tuple(
                _render_view(self.capture, current, view_id) for view_id in CANONICAL_VIEW_IDS
            )
            vision = self.inspector.inspect(brief, features, views)
            inspected = _validated_feature_inspections(vision.features, features)
            _extend_model_usage(usage, (vision.usage,))
            measured = tuple(
                _evaluate_check(
                    requirement,
                    _safe_measurement_result(self.measurements, current, requirement.check_id),
                )
                for requirement in check_requirements
            )
            inspected = _measured_check_precedence(inspected, measured)
            report = VerificationReport(
                iteration=iteration,
                max_iterations=self.max_iterations,
                required_feature_ids=features,
                required_check_ids=check_ids,
                rendered_views=views,
                feature_inspections=inspected,
                measured_checks=measured,
                model_usage=tuple(usage),
            )
            required_measurement_outage = any(
                item.check_id in check_ids
                and item.status in {"not_verifiable", "not_attempted"}
                for item in measured
            )
            visual_not_verifiable = any(item.status == "not_verifiable" for item in inspected)
            if (
                report.success
                or not report.authoring_defect_established
                or required_measurement_outage
                or visual_not_verifiable
                or iteration == self.max_iterations
                or self.reauthor is None
            ):
                return report
            _raise_if_cancelled(cancelled)
            if len(usage) + 2 > MAX_REPORT_SEQUENCE_ENTRIES:
                raise VerificationContractError(
                    "model usage cannot fit a reauthor call and another vision iteration"
                )
            rewritten = self.reauthor.rewrite(current, brief, report)
            current = rewritten.model
            _extend_model_usage(
                usage,
                _validated_reauthor_usage(rewritten.usage),
                reserve=1,
            )
        raise AssertionError("bounded verification loop exhausted unexpectedly")


def truthful_completion_report(value: object) -> VerificationReport:
    """Parse an outcome report and independently recompute its success state."""

    if not isinstance(value, Mapping):
        raise VerificationContractError("verification report is missing")
    if value.get("contract_version") not in {
        "lattice.cad-verification/1",
        "lattice.cad-verification/2",
    }:
        raise VerificationContractError("verification report contract is unsupported")
    required_features = _unique_ids(
        _sequence(value.get("required_feature_ids")), label="required feature"
    )
    required_checks = _unique_ids(
        _sequence(value.get("required_check_ids")), label="required check"
    )
    if not required_features or not required_checks:
        raise VerificationContractError("verification report requirements are empty")
    iteration = _bounded_integer(value.get("iteration"), label="iteration", minimum=1, maximum=5)
    maximum = _bounded_integer(
        value.get("max_iterations"), label="max_iterations", minimum=1, maximum=5
    )
    if iteration > maximum:
        raise VerificationContractError("verification iteration exceeds its bound")

    views = tuple(_public_view(item) for item in _mapping_sequence(value.get("rendered_views")))
    features = tuple(
        _public_feature(item) for item in _mapping_sequence(value.get("feature_inspections"))
    )
    measured = tuple(
        _public_measured(item) for item in _mapping_sequence(value.get("measured_checks"))
    )
    usage = tuple(_public_usage(item) for item in _mapping_sequence(value.get("model_usage")))
    report = VerificationReport(
        iteration=iteration,
        max_iterations=maximum,
        required_feature_ids=required_features,
        required_check_ids=required_checks,
        rendered_views=views,
        feature_inspections=_validated_feature_inspections(features, required_features),
        measured_checks=measured,
        model_usage=usage,
    )
    advertised = value.get("status")
    if advertised not in {"pass", "fail"}:
        raise VerificationContractError("verification report status is invalid")
    if (advertised == "pass") != report.success:
        raise VerificationContractError("verification report status contradicts its evidence")
    return report


# 2,048 was measured too small for real parts. Thinking tokens are billed against this same
# output budget, so a medium-thinking vision call spent most of it reasoning over seven
# renders and the report ended mid-document -- "JSON syntax at line 9 column 21" on a part
# whose geometry was fine. The provider clients now refuse a truncated candidate outright,
# which converts that into an honest truncation failure; this budget is what lets a
# multi-feature report finish in the first place. Cost is charged on tokens produced, not on
# the cap, so the headroom is free unless it is used.
_VISION_MAX_OUTPUT_TOKENS = 8_192

# A wall-clock bound on the governed call. The inspector passed no deadline to the provider
# at all before, so any finite bound is stricter than what it replaced.
_VISION_TIMEOUT_SECONDS = 300.0


class ZAIMultiviewInspector:
    """Single configurable Z.AI vision seam used only for image inspection.

    GLM-5.2 remains the text orchestrator.  Z.AI documents that language-model
    family as text-only, so the default inspection model is GLM-5V-Turbo.  A
    deployment can change only this seam with ``LATTICE_VISION_MODEL``.
    """

    def __init__(
        self,
        model: Any | None = None,
        *,
        model_id: str | None = None,
        failure_recorder: Callable[[str, str], None] | None = None,
        router: Any | None = None,
    ) -> None:
        resolved_id = model_id or os.environ.get("LATTICE_VISION_MODEL")
        # SPEND THROUGH THE BUDGET, LIKE THE OTHER VISION LANE.
        #
        # `Router.call_multimodal_with_usage_bounded` already governs a bounded vision
        # call under the durable model budget -- it reserves, opens a receipt scope, and
        # binds every image by SHA-256 into the prompt hash. Measured 2026-08-05 it had
        # exactly one caller, `universal_runtime.py:407`, and this lane was not it. So the
        # lane the fleet runs for every part's visual verification made no reservation and
        # left no receipt: `LATTICE_MAX_RUN_COST_USD` could not govern it and a refusal
        # could not be traced to a call. Across three variance runs that was $0.6043 the
        # durable ledger never saw.
        #
        # The INJECTED-MODEL SEAM IS KEPT. Handing in a model is how vision is faked
        # without a provider, and those callers still get a direct call. Only the lane that
        # builds its own model goes through the Router, which is exactly the lane that
        # spends real money.
        if model is None and router is None:
            # Built through the router's provider seam, not as a hardcoded Z.AI
            # client. Constructing the provider here meant LATTICE_VISION_MODEL
            # could change the model id but never the provider, so an unfunded
            # Z.AI account failed every inspection while a healthy provider sat
            # configured and unused.
            from model_router.router import Router

            router = Router()
        if failure_recorder is not None and not callable(failure_recorder):
            raise TypeError("vision failure recorder must be callable")
        self.model = model
        self._router = router
        self.model_id = str(getattr(model, "model_id", None) or resolved_id or "")
        self._failure_recorder = failure_recorder

    def with_failure_recorder(
        self,
        recorder: Callable[[str, str], None],
    ) -> "ZAIMultiviewInspector":
        """Return a per-execution inspector that durably records strict failures."""

        return ZAIMultiviewInspector(
            model=self.model,
            model_id=self.model_id,
            failure_recorder=recorder,
        )

    def generated_cad_cache_identity(self) -> Mapping[str, object]:
        model_type = type(self.model)
        return {
            "adapter": "zai-multiview-inspector",
            "contract_version": 1,
            "model_id": self.model_id,
            "model_type": (f"{model_type.__module__}:{model_type.__qualname__}"),
            "model_contract_version": getattr(
                self.model,
                "bounded_multimodal_completion_version",
                None,
            ),
        }

    def inspect(
        self,
        brief: str,
        required_feature_ids: Sequence[str],
        views: Sequence[RenderedView],
    ) -> VisionInspection:
        prompt = _vision_prompt(brief, required_feature_ids)
        from model_router.router import normalize_completion

        if self._router is not None:
            # `cancel` and `deadline` mirror the governed caller in universal_runtime:
            # an Event nobody sets, and a wall-clock bound. The inspector passed NEITHER
            # to the provider before, so this changes no cancellation semantics and adds
            # a bound where there was none.
            import threading
            import time as _time

            text, input_tokens, output_tokens = self._router.call_multimodal_with_usage_bounded(
                "design_review",
                prompt,
                [(item.view_id, item.media_type, item.content) for item in views],
                max_tokens=_VISION_MAX_OUTPUT_TOKENS,
                cancel=threading.Event(),
                deadline=_time.monotonic() + _VISION_TIMEOUT_SECONDS,
            )
        else:
            complete = getattr(self.model, "complete_multimodal", None)
            if not callable(complete):
                raise VerificationContractError(
                    "configured vision model lacks image input"
                )
            text, input_tokens, output_tokens, _cache_read = normalize_completion(
                complete(
                    prompt,
                    [
                        (item.view_id, item.media_type, item.content)
                        for item in views
                    ],
                    max_tokens=_VISION_MAX_OUTPUT_TOKENS,
                )
            )
        try:
            payload = _parse_vision_response(text)
            if set(payload) != {"feature_inspections"}:
                raise VerificationContractError(
                    "vision inspection must contain exactly feature_inspections"
                )
            features = tuple(
                _vision_feature(item)
                for item in _mapping_sequence(payload.get("feature_inspections"))
            )
            validated = _validated_feature_inspections(features, required_feature_ids)
        except VerificationContractError as exc:
            bounded_raw = _bounded_raw_vision_response(text)
            failure = (
                exc
                if isinstance(exc, VisionResponseContractError)
                else VisionResponseContractError(str(exc), raw_response=bounded_raw)
            )
            if self._failure_recorder is not None and bounded_raw is not None:
                try:
                    self._failure_recorder(bounded_raw, str(failure))
                except Exception as recorder_exc:
                    raise VisionResponseContractError(
                        f"{failure}; raw vision response retention failed with "
                        f"{type(recorder_exc).__name__}",
                        raw_response=bounded_raw,
                    ) from recorder_exc
            if failure is exc:
                raise
            raise failure from exc
        # PRICED FROM THE MODEL THAT SERVED THE CALL, not from a hardcoded family.
        #
        # This recorded `provider="z.ai"` and the GLM-5.2 rate constants whatever actually
        # answered. `build_vision_model` resolves the provider from configuration and
        # returned Gemini on the fleet runs, so every retained record contradicted itself:
        # measured 2026-08-05, all 33 vision records across the three variance runs read
        # `provider='z.ai' model_id='gemini-3.6-flash' rates=1.2/4.1`, while the governance
        # table prices that model at 1.5/7.5. On 259,230 input and 28,723 output tokens the
        # recorded $0.4288 should have been $0.6043 -- and the error runs both ways, since
        # `gemini-3.5-flash-lite` is priced at 0.3 and was being charged at 1.2.
        #
        # `authoring_usage_rates` already resolves provider and rates from the governance
        # price table, and its docstring records this exact defect being found and fixed for
        # the authoring lane -- two copies that "disagreed by exactly 2x on Gemini 3.6 Flash
        # for 6,272 calls without anything detecting it". The vision lane never got that fix.
        # One number, one home, now here too.
        provider, input_rate, output_rate = authoring_usage_rates(self.model_id)
        return VisionInspection(
            features=validated,
            usage=ModelUsage(
                provider=provider,
                model_id=self.model_id,
                purpose="vision_inspection",
                input_tokens=_usage_integer(input_tokens, "input_tokens"),
                output_tokens=_usage_integer(output_tokens, "output_tokens"),
                input_usd_per_mtok=input_rate,
                output_usd_per_mtok=output_rate,
            ),
        )


def _vision_prompt(brief: str, required_feature_ids: Sequence[str]) -> str:
    return (
        "Inspect the seven labeled canonical CAD renders against the brief. "
        "Output exactly one raw JSON object with exactly one top-level key: "
        '"feature_inspections". Do not use Markdown, code fences, or surrounding '
        "prose. The array must contain exactly one object per required feature, "
        'and every object must contain exactly the keys "feature_id", "status", '
        'and "note". Set "status" to "pass", "fail", or "not_verifiable" and '
        'make "note" a short string describing what the renders visibly prove. '
        "Do not infer hidden geometry. Use fail only when the views visibly "
        "contradict the requirement; use not_verifiable when the property cannot "
        "be determined from renders.\n"
        f"Brief: {brief}\nRequired features: {json.dumps(list(required_feature_ids))}"
    )


def _bounded_raw_vision_response(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return text if len(encoded) <= MAX_VISION_RESPONSE_BYTES else None


def _parse_vision_response(text: object) -> Mapping[str, Any]:
    bounded_raw = _bounded_raw_vision_response(text)
    if not isinstance(text, str):
        raise VisionResponseContractError(
            "vision inspection returned invalid JSON: response is not text",
            raw_response=None,
        )
    if not text.strip():
        raise VisionResponseContractError(
            "vision inspection returned invalid JSON: response content is empty",
            raw_response=bounded_raw,
        )
    if bounded_raw is None:
        try:
            text.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise VisionResponseContractError(
                "vision inspection returned invalid JSON: response is not valid UTF-8",
                raw_response=None,
            ) from exc
        raise VisionResponseContractError(
            "vision inspection returned invalid JSON: response exceeds the byte limit",
            raw_response=None,
        )

    serialized = text.strip()
    fence = _VISION_JSON_FENCE.fullmatch(serialized)
    fenced = fence is not None
    if fenced:
        serialized = fence.group("payload")
    decoder = json.JSONDecoder(
        object_pairs_hook=_json_object_without_duplicates,
        parse_constant=_reject_json_constant,
    )
    start = len(serialized) - len(serialized.lstrip())
    try:
        payload, end = decoder.raw_decode(serialized, start)
    except json.JSONDecodeError as exc:
        stripped = serialized.lstrip()
        if not fenced and stripped.startswith("```"):
            detail = "model output starts with a Markdown fence"
        elif stripped and stripped[0] != "{":
            detail = "model output starts with a non-JSON prefix"
        else:
            location = f"line {exc.lineno} column {exc.colno}"
            detail = (
                f"JSON syntax inside the accepted Markdown fence at {location}"
                if fenced
                else f"JSON syntax at {location}"
            )
        raise VisionResponseContractError(
            f"vision inspection returned invalid JSON: {detail}",
            raw_response=bounded_raw,
        ) from exc
    except ValueError as exc:
        raise VisionResponseContractError(
            f"vision inspection returned invalid JSON: {exc}",
            raw_response=bounded_raw,
        ) from exc
    if serialized[end:].strip():
        raise VisionResponseContractError(
            "vision inspection returned invalid JSON: JSON must not be followed by prose",
            raw_response=bounded_raw,
        )
    if not isinstance(payload, Mapping):
        raise VisionResponseContractError(
            "vision inspection must return an object",
            raw_response=bounded_raw,
        )
    return payload


def _json_object_without_duplicates(
    pairs: Sequence[tuple[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"invalid JSON constant: {value}")


def _vision_feature(value: Mapping[str, Any]) -> FeatureInspection:
    if set(value) != _VISION_FEATURE_KEYS or not isinstance(value.get("note"), str):
        raise VerificationContractError(
            "vision feature inspection must contain exactly feature_id, status, and note"
        )
    return _public_feature(value)


def _render_view(capture: ViewportCapture, model: object, view_id: str) -> RenderedView:
    content = capture.capture(model, view_id)
    if not isinstance(content, bytes) or not content or len(content) > MAX_IMAGE_BYTES:
        raise VerificationContractError(f"canonical view {view_id} is not a bounded image")
    media_type = "image/png" if content.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
    if media_type == "image/jpeg" and not content.startswith(b"\xff\xd8"):
        raise VerificationContractError(f"canonical view {view_id} is not PNG or JPEG")
    return RenderedView(
        view_id=view_id,
        media_type=media_type,
        sha256=hashlib.sha256(content).hexdigest(),
        byte_count=len(content),
        content=content,
    )


@dataclass(frozen=True, slots=True)
class _BrepCylinder:
    """One bounded cylindrical BREP face in axis-invariant coordinates."""

    axis: tuple[float, float, float]
    axis_offset_mm: tuple[float, float, float]
    radius_mm: float
    interval_mm: tuple[float, float]
    internal: bool


_PISTON_BREP_METHODS = {
    "piston_bore_diameter_mm": "opencascade_largest_outer_cylinder_diameter",
    "piston_ring_groove_count": "opencascade_coaxial_annular_groove_count",
    "piston_wrist_pin_bore_diameter_mm": "opencascade_cylindrical_through_hole_diameter",
    "piston_domed_crown": "opencascade_convex_axial_end_profile",
}

_ACKNOWLEDGED_BREP_METHODS = {
    "contoured_hub_profile": "opencascade_coaxial_varying_radius_hub_surface",
    "physical_mesh_contact": "opencascade_hash_bound_body_boundary_contact",
    "equal_planet_angular_spacing": "opencascade_parallel_axis_angular_spacing",
    "smooth_manifold_merge": "opencascade_segmented_void_junction_g1_continuity",
    "counterweight_adjacency": "opencascade_rod_throw_opposed_mass_adjacency",
    "continuous_volute_flow_passage": "opencascade_contained_void_component_continuity",
}
_ACKNOWLEDGED_BREP_UNAVAILABLE_REASONS = {
    "contoured_hub_profile": "no metrology exists for contoured hub profile",
    "physical_mesh_contact": "no contact metrology exists for planetary meshing",
    "equal_planet_angular_spacing": "no angular-spacing metrology exists for planetary members",
    "smooth_manifold_merge": "no metrology exists for smooth manifold merge profile",
    "counterweight_adjacency": "no metrology exists for counterweight adjacency to rod-journal throws",
    "continuous_volute_flow_passage": "no metrology exists for global continuity of the volute flow passage",
}


def _canonical_axis(values: Sequence[float]) -> tuple[float, float, float]:
    length = math.sqrt(sum(float(value) ** 2 for value in values))
    if not math.isfinite(length) or length <= 0.0:
        raise ValueError("BREP surface has an invalid axis")
    axis = tuple(float(value) / length for value in values)
    for value in axis:
        if abs(value) > 1.0e-12:
            if value < 0.0:
                axis = tuple(-item for item in axis)
            break
    return axis  # type: ignore[return-value]


def _axis_offset(
    origin: Sequence[float], axis: Sequence[float]
) -> tuple[float, float, float]:
    along = sum(float(origin[index]) * float(axis[index]) for index in range(3))
    return tuple(float(origin[index]) - along * float(axis[index]) for index in range(3))  # type: ignore[return-value]


def _brep_cylinders(shape: object) -> tuple[_BrepCylinder, ...]:
    """Extract bounded cylinders without relying on feature names or authoring history."""

    from OCP.TopAbs import TopAbs_REVERSED

    faces = shape.Faces()  # type: ignore[attr-defined]
    if not isinstance(faces, list) or len(faces) > 10_000:
        raise ValueError("BREP face count is outside the metrology bound")
    cylinders: list[_BrepCylinder] = []
    for face in faces:
        if face.geomType() != "CYLINDER":
            continue
        cylinder = face._geomAdaptor().Cylinder()
        direction = cylinder.Axis().Direction()
        axis = _canonical_axis((direction.X(), direction.Y(), direction.Z()))
        location = cylinder.Axis().Location()
        origin = (float(location.X()), float(location.Y()), float(location.Z()))
        projections = [
            sum(
                float(getattr(vertex.Center(), coordinate)) * axis[index]
                for index, coordinate in enumerate(("x", "y", "z"))
            )
            for vertex in face.Vertices()
        ]
        if not projections or max(projections) - min(projections) <= 1.0e-9:
            continue
        cylinders.append(
            _BrepCylinder(
                axis=axis,
                axis_offset_mm=_axis_offset(origin, axis),
                radius_mm=float(cylinder.Radius()),
                interval_mm=(min(projections), max(projections)),
                internal=face.wrapped.Orientation() == TopAbs_REVERSED,
            )
        )
    return tuple(cylinders)


def _parallel(left: Sequence[float], right: Sequence[float], tolerance: float = 1.0e-7) -> bool:
    return abs(abs(sum(left[index] * right[index] for index in range(3))) - 1.0) <= tolerance


def _coaxial(left: _BrepCylinder, right: _BrepCylinder, tolerance_mm: float = 1.0e-4) -> bool:
    return _parallel(left.axis, right.axis) and math.dist(
        left.axis_offset_mm, right.axis_offset_mm
    ) <= tolerance_mm


def _shape_projection_interval(shape: object, axis: Sequence[float]) -> tuple[float, float]:
    projections = [
        sum(
            float(getattr(vertex.Center(), coordinate)) * axis[index]
            for index, coordinate in enumerate(("x", "y", "z"))
        )
        for vertex in shape.Vertices()  # type: ignore[attr-defined]
    ]
    if not projections:
        raise ValueError("BREP has no vertices")
    return min(projections), max(projections)


def _largest_outer_cylinder(cylinders: Sequence[_BrepCylinder]) -> _BrepCylinder:
    available = [item for item in cylinders if not item.internal]
    if not available:
        raise ValueError("BREP has no outer cylindrical face")
    return max(
        available,
        key=lambda item: (
            item.radius_mm,
            item.interval_mm[1] - item.interval_mm[0],
        ),
    )


def _count_coaxial_annular_grooves(
    cylinders: Sequence[_BrepCylinder], outer: _BrepCylinder
) -> tuple[int, list[dict[str, float]]]:
    """Count reduced-radius intervals bracketed by full-radius cylindrical lands."""

    tolerance = max(1.0e-4, outer.radius_mm * 1.0e-6)
    lands = [
        item.interval_mm
        for item in cylinders
        if not item.internal
        and _coaxial(item, outer)
        and abs(item.radius_mm - outer.radius_mm) <= tolerance
    ]
    candidates = [
        item
        for item in cylinders
        if not item.internal
        and _coaxial(item, outer)
        and outer.radius_mm * 0.5 < item.radius_mm < outer.radius_mm - tolerance
    ]
    grooves: dict[tuple[float, float, float], dict[str, float]] = {}
    for candidate in candidates:
        low, high = candidate.interval_mm
        below = any(abs(land_high - low) <= tolerance for _land_low, land_high in lands)
        above = any(abs(land_low - high) <= tolerance for land_low, _land_high in lands)
        if not (below and above):
            continue
        key = (round(low, 6), round(high, 6), round(candidate.radius_mm, 6))
        grooves.setdefault(
            key,
            {
                "start_mm": low,
                "end_mm": high,
                "diameter_mm": candidate.radius_mm * 2.0,
            },
        )
    return len(grooves), list(grooves.values())


def _through_hole_diameter(
    shape: object,
    cylinders: Sequence[_BrepCylinder],
    primary: _BrepCylinder,
) -> tuple[float, list[dict[str, Any]]]:
    """Measure the largest internal cylinder proven open at both envelope ends."""

    grouped: dict[tuple[Any, ...], list[_BrepCylinder]] = {}
    for item in cylinders:
        if not item.internal or abs(sum(item.axis[i] * primary.axis[i] for i in range(3))) > 0.1:
            continue
        key = (
            *(round(value, 4) for value in item.axis),
            *(round(value, 4) for value in item.axis_offset_mm),
            round(item.radius_mm, 4),
        )
        grouped.setdefault(key, []).append(item)
    candidates: list[tuple[float, list[_BrepCylinder]]] = []
    for group in grouped.values():
        envelope_low, envelope_high = _shape_projection_interval(shape, group[0].axis)
        tolerance = max(0.1, (envelope_high - envelope_low) * 1.0e-5)
        reaches_low = any(abs(item.interval_mm[0] - envelope_low) <= tolerance for item in group)
        reaches_high = any(abs(item.interval_mm[1] - envelope_high) <= tolerance for item in group)
        if reaches_low and reaches_high:
            candidates.append((group[0].radius_mm * 2.0, group))
    if not candidates:
        raise ValueError("BREP has no cylindrical hole open at both envelope ends")
    diameter, selected = max(candidates, key=lambda item: item[0])
    evidence = [
        {
            "start_mm": item.interval_mm[0],
            "end_mm": item.interval_mm[1],
        }
        for item in selected
    ]
    return diameter, evidence


def _face_axis(face: object) -> tuple[float, float, float] | None:
    adaptor = face._geomAdaptor()  # type: ignore[attr-defined]
    surface_type = face.geomType()  # type: ignore[attr-defined]
    surface = (
        adaptor.Cone()
        if surface_type == "CONE"
        else adaptor.Sphere()
        if surface_type == "SPHERE"
        else adaptor.Torus()
        if surface_type == "TORUS"
        else None
    )
    if surface is None:
        return None
    direction = surface.Axis().Direction()
    return _canonical_axis((direction.X(), direction.Y(), direction.Z()))


def _has_convex_axial_end_profile(shape: object, outer: _BrepCylinder) -> tuple[bool, dict[str, Any]]:
    """Recognize an analytic or faceted convex end beyond the full-OD lands."""

    from OCP.TopAbs import TopAbs_REVERSED

    full_radius_intervals = [
        item.interval_mm
        for item in _brep_cylinders(shape)
        if not item.internal
        and _coaxial(item, outer)
        and abs(item.radius_mm - outer.radius_mm) <= max(1.0e-4, outer.radius_mm * 1.0e-6)
    ]
    land_low = min(item[0] for item in full_radius_intervals)
    land_high = max(item[1] for item in full_radius_intervals)
    shape_low, shape_high = _shape_projection_interval(shape, outer.axis)
    faces = shape.Faces()  # type: ignore[attr-defined]
    for side, boundary, extreme, sign in (
        ("high", land_high, shape_high, 1.0),
        ("low", land_low, shape_low, -1.0),
    ):
        extension = sign * (extreme - boundary)
        if extension <= max(0.1, outer.radius_mm * 1.0e-4):
            continue
        profile: dict[float, float] = {}
        analytic_curved = False
        surface_types: set[str] = set()
        for face in faces:
            surface_type = face.geomType()
            if surface_type not in {"CONE", "SPHERE", "TORUS"}:
                continue
            if face.wrapped.Orientation() == TopAbs_REVERSED:
                continue
            axis = _face_axis(face)
            if axis is None or not _parallel(axis, outer.axis):
                continue
            vertices = face.Vertices()
            if not vertices:
                continue
            levels = [
                sum(
                    float(getattr(vertex.Center(), coordinate)) * outer.axis[index]
                    for index, coordinate in enumerate(("x", "y", "z"))
                )
                for vertex in vertices
            ]
            if max(sign * (level - boundary) for level in levels) < -1.0e-4:
                continue
            surface_types.add(surface_type)
            analytic_curved = analytic_curved or surface_type in {"SPHERE", "TORUS"}
            for vertex, level in zip(vertices, levels, strict=True):
                outward = sign * (level - boundary)
                if outward < -1.0e-4:
                    continue
                point = tuple(
                    float(getattr(vertex.Center(), coordinate))
                    for coordinate in ("x", "y", "z")
                )
                axial = sum(point[index] * outer.axis[index] for index in range(3))
                radial_point = tuple(
                    point[index]
                    - outer.axis_offset_mm[index]
                    - axial * outer.axis[index]
                    for index in range(3)
                )
                radius = math.sqrt(sum(value * value for value in radial_point))
                rounded = round(outward, 6)
                profile[rounded] = max(profile.get(rounded, 0.0), radius)
        levels = sorted(profile.items())
        if len(levels) < 2:
            continue
        monotone = all(
            second_radius <= first_radius + 1.0e-4
            for (_first_level, first_radius), (_second_level, second_radius) in zip(
                levels[:-1], levels[1:], strict=True
            )
        )
        reaches_tip = levels[-1][0] >= extension - 1.0e-3 and levels[-1][1] < outer.radius_mm * 0.5
        slopes = [
            (second_radius - first_radius) / (second_level - first_level)
            for (first_level, first_radius), (second_level, second_radius) in zip(
                levels[:-1], levels[1:], strict=True
            )
            if second_level - first_level > 1.0e-8
        ]
        faceted_curve = len(slopes) >= 3 and max(slopes) - min(slopes) > 1.0e-3
        if monotone and reaches_tip and (analytic_curved or faceted_curve):
            return True, {
                "side": side,
                "extension_mm": extension,
                "profile_level_count": len(levels),
                "surface_types": sorted(surface_types),
            }
    return False, {"surface_types": []}


def _piston_brep_observation(model: object) -> dict[str, Any]:
    """Derive reusable piston feature observations directly from the contained STEP BREP."""

    if not isinstance(model, Mapping):
        raise ValueError("verification model is not a mapping")
    raw_path = model.get("step_path")
    if not isinstance(raw_path, (str, os.PathLike)):
        raise ValueError("verification model has no STEP path")
    step_path = Path(raw_path)
    # Content-addressed artifact stores intentionally use extensionless or .bin
    # object names; OpenCascade, rather than a filename suffix, validates STEP.
    if not step_path.is_file():
        raise ValueError("verification STEP path is invalid")
    if step_path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("verification STEP exceeds the metrology bound")
    import cadquery as cq

    shape = cq.importers.importStep(str(step_path)).val()
    cylinders = _brep_cylinders(shape)
    outer = _largest_outer_cylinder(cylinders)
    groove_count, grooves = _count_coaxial_annular_grooves(cylinders, outer)
    wrist_pin_diameter, wrist_surfaces = _through_hole_diameter(shape, cylinders, outer)
    domed, crown_evidence = _has_convex_axial_end_profile(shape, outer)
    return {
        "piston_bore_diameter_mm": outer.radius_mm * 2.0,
        "piston_ring_groove_count": groove_count,
        "piston_wrist_pin_bore_diameter_mm": wrist_pin_diameter,
        "piston_domed_crown": domed,
        "piston_brep_evidence": {
            "outer_cylinder_interval_mm": list(outer.interval_mm),
            "ring_grooves": grooves,
            "wrist_pin_cylindrical_surfaces": wrist_surfaces,
            "crown": crown_evidence,
            "methods": dict(_PISTON_BREP_METHODS),
        },
    }


def _step_brep_shape(model: object) -> object:
    if not isinstance(model, Mapping):
        raise ValueError("verification model is not a mapping")
    raw_path = model.get("step_path")
    if not isinstance(raw_path, (str, os.PathLike)):
        raise ValueError("verification model has no STEP path")
    step_path = Path(raw_path)
    if not step_path.is_file():
        raise ValueError("verification STEP path is invalid")
    if step_path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("verification STEP exceeds the metrology bound")
    import cadquery as cq

    return cq.importers.importStep(str(step_path)).val()


def _assembly_identifier(value: object, *, label: str) -> str:
    if not isinstance(value, str) or _ASSEMBLY_ID_PATTERN.fullmatch(value) is None:
        raise VerificationContractError(f"assembly {label} is invalid")
    return value


def _assembly_digest(value: object, *, label: str) -> str:
    if not isinstance(value, str) or _SHA256_PATTERN.fullmatch(value) is None:
        raise VerificationContractError(f"assembly {label} SHA-256 is invalid")
    return value


def _assembly_size(value: object, *, maximum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= maximum:
        raise VerificationContractError(f"assembly {label} size is invalid")
    return value


def _assembly_pose(value: object) -> dict[str, list[float]]:
    if not isinstance(value, Mapping) or set(value) != _ASSEMBLY_POSE_KEYS:
        raise VerificationContractError("assembly body pose fields do not match its contract")
    translation = _finite_sequence_values(value.get("translation_mm"))
    quaternion = _finite_sequence_values(value.get("quaternion_wxyz"))
    if translation is None or len(translation) != 3:
        raise VerificationContractError("assembly body translation must contain three finite values")
    if quaternion is None or len(quaternion) != 4:
        raise VerificationContractError("assembly body quaternion must contain four finite values")
    norm = math.sqrt(sum(component * component for component in quaternion))
    if abs(norm - 1.0) > 1.0e-9:
        raise VerificationContractError("assembly body quaternion must be normalized")
    canonical = tuple(quaternion)
    for component in canonical:
        if abs(component) > 1.0e-15:
            if component < 0.0:
                raise VerificationContractError("assembly body quaternion must use canonical sign")
            break
    return {
        "translation_mm": list(translation),
        "quaternion_wxyz": list(canonical),
    }


def _assembly_body_identity(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _ASSEMBLY_BODY_KEYS:
        raise VerificationContractError("assembly body fields do not match its contract")
    return {
        "body_id": _assembly_identifier(value.get("body_id"), label="body id"),
        "construction_record_sha256": _assembly_digest(
            value.get("construction_record_sha256"), label="construction record"
        ),
        "part_id": _assembly_identifier(value.get("part_id"), label="part id"),
        "pose": _assembly_pose(value.get("pose")),
        "semantic_role": _assembly_identifier(
            value.get("semantic_role"), label="semantic role"
        ),
        "step_sha256": _assembly_digest(value.get("step_sha256"), label="body STEP"),
        "step_size_bytes": _assembly_size(
            value.get("step_size_bytes"),
            maximum=MAX_ASSEMBLY_STEP_BYTES,
            label="body STEP",
        ),
    }


def assembly_artifact_sha256(
    assembly_id: str,
    bodies: Sequence[Mapping[str, Any]],
) -> str:
    """Hash the path-independent, posed identity of every assembly body."""

    normalized_id = _assembly_identifier(assembly_id, label="id")
    if (
        not isinstance(bodies, Sequence)
        or isinstance(bodies, (str, bytes, bytearray))
        or not 2 <= len(bodies) <= MAX_ASSEMBLY_BODIES
    ):
        raise VerificationContractError("assembly must contain two to 128 identified bodies")
    identities = [_assembly_body_identity(body) for body in bodies]
    body_ids = [str(item["body_id"]) for item in identities]
    if len(body_ids) != len(set(body_ids)):
        raise VerificationContractError("assembly body ids must be unique")
    payload = {
        "assembly_id": normalized_id,
        "bodies": sorted(identities, key=lambda item: str(item["body_id"])),
        "contract_version": ASSEMBLY_ARTIFACT_CONTRACT_VERSION,
    }
    encoded = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _assembly_file_path(
    value: object,
    *,
    label: str,
    workspace_root: Path | None,
) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise VerificationContractError(f"assembly {label} path is invalid")
    try:
        encoded = os.fspath(value).encode("utf-8")
    except (TypeError, UnicodeEncodeError) as exc:
        raise VerificationContractError(f"assembly {label} path is invalid") from exc
    if not encoded or len(encoded) > 4_096 or b"\x00" in encoded:
        raise VerificationContractError(f"assembly {label} path is invalid")
    try:
        path = Path(value).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise VerificationContractError(f"assembly {label} path is unavailable") from exc
    if not path.is_file() or (workspace_root is not None and not path.is_relative_to(workspace_root)):
        raise VerificationContractError(f"assembly {label} path escapes its workspace")
    return path


def _assembly_file_digest(path: Path, *, maximum: int, label: str) -> tuple[str, int]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise VerificationContractError(f"assembly {label} is unavailable") from exc
    if not 0 < size <= maximum:
        raise VerificationContractError(f"assembly {label} exceeds its size bound")
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise VerificationContractError(f"assembly {label} is unavailable") from exc
    return digest.hexdigest(), size


def validate_assembly_artifact_model(
    model: object,
    *,
    workspace_root: str | Path | None = None,
) -> dict[str, Any]:
    """Validate a hash-bound multi-body assembly without relaxing the part contract."""

    if not isinstance(model, Mapping) or set(model) != _ASSEMBLY_MODEL_KEYS:
        raise VerificationContractError("assembly artifact fields do not match its contract")
    if model.get("contract_version") != ASSEMBLY_ARTIFACT_CONTRACT_VERSION:
        raise VerificationContractError("assembly artifact contract is unsupported")
    assembly_id = _assembly_identifier(model.get("assembly_id"), label="id")
    assembly_sha256 = _assembly_digest(model.get("assembly_sha256"), label="artifact")
    raw_bodies = model.get("bodies")
    if (
        not isinstance(raw_bodies, Sequence)
        or isinstance(raw_bodies, (str, bytes, bytearray))
        or any(not isinstance(body, Mapping) for body in raw_bodies)
    ):
        raise VerificationContractError("assembly bodies do not match their contract")
    bodies = list(raw_bodies)
    expected_sha256 = assembly_artifact_sha256(assembly_id, bodies)
    if assembly_sha256 != expected_sha256:
        raise VerificationContractError("assembly artifact identity does not match its bodies")
    if workspace_root is None:
        resolved_root = None
    else:
        try:
            resolved_root = Path(workspace_root).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise VerificationContractError("assembly workspace root is unavailable") from exc
        if not resolved_root.is_dir():
            raise VerificationContractError("assembly workspace root is not a directory")

    import cadquery as cq

    from .construction_replay import ConstructionRecordError, validate_construction_record

    normalized_bodies: list[dict[str, Any]] = []
    for raw_body in bodies:
        identity = _assembly_body_identity(raw_body)
        step_path = _assembly_file_path(
            raw_body.get("step_path"),
            label=f"body {identity['body_id']} STEP",
            workspace_root=resolved_root,
        )
        record_path = _assembly_file_path(
            raw_body.get("construction_record_path"),
            label=f"body {identity['body_id']} construction record",
            workspace_root=resolved_root,
        )
        step_digest, step_size = _assembly_file_digest(
            step_path,
            maximum=MAX_ASSEMBLY_STEP_BYTES,
            label=f"body {identity['body_id']} STEP",
        )
        record_digest, _record_size = _assembly_file_digest(
            record_path,
            maximum=MAX_ASSEMBLY_CONSTRUCTION_RECORD_BYTES,
            label=f"body {identity['body_id']} construction record",
        )
        if (step_digest, step_size) != (
            identity["step_sha256"],
            identity["step_size_bytes"],
        ):
            raise VerificationContractError(
                f"assembly body {identity['body_id']} STEP identity does not match"
            )
        if record_digest != identity["construction_record_sha256"]:
            raise VerificationContractError(
                f"assembly body {identity['body_id']} construction identity does not match"
            )
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            validate_construction_record(record)
        except (ConstructionRecordError, OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise VerificationContractError(
                f"assembly body {identity['body_id']} construction record is invalid"
            ) from exc
        artifact = record.get("artifact")
        parameters = record.get("parameters")
        if (
            not isinstance(artifact, Mapping)
            or (artifact.get("sha256"), artifact.get("size_bytes"))
            != (identity["step_sha256"], identity["step_size_bytes"])
            or not isinstance(parameters, Mapping)
            or parameters.get("body_id") != identity["body_id"]
            or parameters.get("part_id") != identity["part_id"]
        ):
            raise VerificationContractError(
                f"assembly body {identity['body_id']} is not attributable to its construction record"
            )
        try:
            imported = cq.importers.importStep(str(step_path)).val()
            solids = imported.Solids()
        except Exception as exc:
            raise VerificationContractError(
                f"assembly body {identity['body_id']} STEP could not be imported"
            ) from exc
        if len(solids) != 1 or not solids[0].isValid():
            raise VerificationContractError(
                f"assembly body {identity['body_id']} must be one valid solid"
            )
        normalized_bodies.append(
            {
                **identity,
                "construction_record_path": str(record_path),
                "step_path": str(step_path),
            }
        )
    return {
        "assembly_id": assembly_id,
        "assembly_sha256": assembly_sha256,
        "bodies": sorted(normalized_bodies, key=lambda item: str(item["body_id"])),
        "contract_version": ASSEMBLY_ARTIFACT_CONTRACT_VERSION,
    }


def assembly_bodies_by_id(
    model: object,
    *,
    workspace_root: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Expose separately addressable, posed body descriptors after full validation."""

    normalized = validate_assembly_artifact_model(model, workspace_root=workspace_root)
    return {str(body["body_id"]): dict(body) for body in normalized["bodies"]}


def assembly_step_paths_by_part(
    model: object,
    *,
    workspace_root: str | Path | None = None,
) -> dict[str, str]:
    """Expose validated body STEP paths for Phase C and Phase D consumers."""

    normalized = validate_assembly_artifact_model(model, workspace_root=workspace_root)
    result: dict[str, str] = {}
    for body in normalized["bodies"]:
        part_id = str(body["part_id"])
        if part_id in result:
            raise VerificationContractError(
                "assembly has repeated part ids; consume its bodies by body_id instead"
            )
        result[part_id] = str(body["step_path"])
    return result


def _coaxial_cylinder_groups(
    cylinders: Sequence[_BrepCylinder], *, tolerance_mm: float = 0.02
) -> list[list[_BrepCylinder]]:
    groups: list[list[_BrepCylinder]] = []
    for cylinder in cylinders:
        for group in groups:
            if _coaxial(cylinder, group[0], tolerance_mm=tolerance_mm):
                group.append(cylinder)
                break
        else:
            groups.append([cylinder])
    return groups


def _radial_distance(
    point: Sequence[float], axis_offset: Sequence[float], axis: Sequence[float]
) -> float:
    relative = tuple(float(point[index]) - float(axis_offset[index]) for index in range(3))
    axial = sum(relative[index] * float(axis[index]) for index in range(3))
    radial = tuple(relative[index] - axial * float(axis[index]) for index in range(3))
    return math.sqrt(sum(value * value for value in radial))


def _point_tuple(point: object) -> tuple[float, float, float]:
    return tuple(float(getattr(point, coordinate)) for coordinate in ("x", "y", "z"))  # type: ignore[return-value]


def _contoured_hub_brep_observation(model: object) -> dict[str, Any]:
    """Prove a varying-radius analytic hub surface coaxial with the through-bore."""

    from OCP.TopAbs import TopAbs_REVERSED

    shape = _step_brep_shape(model)
    cylinders = _brep_cylinders(shape)
    shape_vertices = shape.Vertices()  # type: ignore[attr-defined]
    if not shape_vertices:
        raise ValueError("compressor BREP has no vertices")
    bore_candidates = [item for item in cylinders if item.internal]
    if not bore_candidates:
        raise ValueError("compressor BREP has no internal cylindrical bore")
    shape_spans = {
        item.axis: _shape_projection_interval(shape, item.axis) for item in bore_candidates
    }
    through_bores = [
        item
        for item in bore_candidates
        if abs(item.interval_mm[0] - shape_spans[item.axis][0]) <= 0.1
        and abs(item.interval_mm[1] - shape_spans[item.axis][1]) <= 0.1
    ]
    if not through_bores:
        raise ValueError("compressor BREP has no axis-defining through-bore")
    bore = min(through_bores, key=lambda item: item.radius_mm)
    candidates: list[dict[str, Any]] = []
    for face in shape.Faces():  # type: ignore[attr-defined]
        if face.wrapped.Orientation() == TopAbs_REVERSED:
            continue
        surface_type = str(face.geomType())
        if surface_type in {"CONE", "SPHERE", "TORUS"}:
            face_axis = _face_axis(face)
            if face_axis is None or not _parallel(face_axis, bore.axis):
                continue
            vertices = [_point_tuple(vertex.Center()) for vertex in face.Vertices()]
            radii = [
                _radial_distance(point, bore.axis_offset_mm, bore.axis) for point in vertices
            ]
            if len(radii) >= 2 and max(radii) - min(radii) > 0.1:
                candidates.append(
                    {
                        "surface_type": surface_type,
                        "minimum_radius_mm": min(radii),
                        "maximum_radius_mm": max(radii),
                    }
                )
                continue
        if surface_type not in {"BSPLINE", "BEZIER"}:
            continue
        circles: list[tuple[tuple[float, float, float], float]] = []
        for edge in face.Edges():
            if edge.geomType() != "CIRCLE":
                continue
            circle = edge._geomAdaptor().Circle()
            direction = circle.Axis().Direction()
            circle_axis = _canonical_axis((direction.X(), direction.Y(), direction.Z()))
            if not _parallel(circle_axis, bore.axis):
                continue
            circles.append((circle_axis, float(circle.Radius())))
        radii = [radius for _axis, radius in circles]
        if len(radii) >= 2 and max(radii) - min(radii) > 0.1:
            candidates.append(
                {
                    "surface_type": surface_type,
                    "minimum_radius_mm": min(radii),
                    "maximum_radius_mm": max(radii),
                }
            )
    selected = max(
        candidates,
        key=lambda item: float(item["maximum_radius_mm"])
        - float(item["minimum_radius_mm"]),
        default=None,
    )
    return {
        "contoured_hub_profile": selected is not None,
        "acknowledged_brep_evidence": {
            "contoured_hub_profile": {
                "candidate_surfaces": candidates,
                "maximum_radial_change_mm": (
                    float(selected["maximum_radius_mm"])
                    - float(selected["minimum_radius_mm"])
                    if selected is not None
                    else 0.0
                ),
                "method": _ACKNOWLEDGED_BREP_METHODS["contoured_hub_profile"],
            }
        },
    }


def _axis_plane_basis(axis: Sequence[float]) -> tuple[
    tuple[float, float, float], tuple[float, float, float]
]:
    reference = (1.0, 0.0, 0.0) if abs(float(axis[0])) < 0.8 else (0.0, 1.0, 0.0)
    first = _canonical_axis(
        (
            float(axis[1]) * reference[2] - float(axis[2]) * reference[1],
            float(axis[2]) * reference[0] - float(axis[0]) * reference[2],
            float(axis[0]) * reference[1] - float(axis[1]) * reference[0],
        )
    )
    second = (
        float(axis[1]) * first[2] - float(axis[2]) * first[1],
        float(axis[2]) * first[0] - float(axis[0]) * first[2],
        float(axis[0]) * first[1] - float(axis[1]) * first[0],
    )
    return first, second


def _planetary_brep_observation(model: object) -> dict[str, Any]:
    """Measure planet-axis angular spacing from cylindrical BREP topology."""

    shape = _step_brep_shape(model)
    cylinders = [item for item in _brep_cylinders(shape) if not item.internal]
    parallel_families: list[list[_BrepCylinder]] = []
    for cylinder in cylinders:
        for family in parallel_families:
            if _parallel(cylinder.axis, family[0].axis):
                family.append(cylinder)
                break
        else:
            parallel_families.append([cylinder])
    if not parallel_families:
        raise ValueError("planetary BREP has no cylindrical member axes")
    family = max(parallel_families, key=len)
    axis_groups = _coaxial_cylinder_groups(family)
    central_group = max(axis_groups, key=len)
    central = max(central_group, key=lambda item: item.radius_mm)
    offset_groups = [
        group
        for group in axis_groups
        if group is not central_group
        and math.dist(group[0].axis_offset_mm, central.axis_offset_mm) > 0.02
    ]
    representatives = [max(group, key=lambda item: item.radius_mm) for group in offset_groups]
    if len(representatives) < 2:
        raise ValueError("planetary BREP has fewer than two offset member axes")
    repeated_radius = max(
        (item.radius_mm for item in representatives),
        key=lambda radius: sum(abs(item.radius_mm - radius) <= 0.05 for item in representatives),
    )
    planets = [
        item for item in representatives if abs(item.radius_mm - repeated_radius) <= 0.05
    ]
    if len(planets) < 2:
        raise ValueError("planetary BREP planet-axis family is ambiguous")
    basis_u, basis_v = _axis_plane_basis(central.axis)
    angles: list[float] = []
    center_distances: list[float] = []
    for planet in planets:
        vector = tuple(
            planet.axis_offset_mm[index] - central.axis_offset_mm[index] for index in range(3)
        )
        center_distances.append(math.sqrt(sum(value * value for value in vector)))
        angles.append(
            math.degrees(
                math.atan2(
                    sum(vector[index] * basis_v[index] for index in range(3)),
                    sum(vector[index] * basis_u[index] for index in range(3)),
                )
            )
            % 360.0
        )
    angles.sort()
    spacings = [
        (angles[(index + 1) % len(angles)] - angles[index]) % 360.0
        for index in range(len(angles))
    ]
    target_spacing = 360.0 / len(planets)
    maximum_spacing_error = max(abs(value - target_spacing) for value in spacings)
    maximum_radius_delta = max(center_distances) - min(center_distances)
    equal_spacing = maximum_spacing_error <= 0.5 and maximum_radius_delta <= 0.1
    return {
        "equal_planet_angular_spacing": equal_spacing,
        "acknowledged_brep_evidence": {
            "equal_planet_angular_spacing": {
                "planet_count": len(planets),
                "planet_axis_angles_deg": angles,
                "planet_center_distances_mm": center_distances,
                "adjacent_spacings_deg": spacings,
                "target_spacing_deg": target_spacing,
                "maximum_spacing_error_deg": maximum_spacing_error,
                "maximum_center_distance_delta_mm": maximum_radius_delta,
                "angular_tolerance_deg": 0.5,
                "radial_tolerance_mm": 0.1,
                "method": _ACKNOWLEDGED_BREP_METHODS["equal_planet_angular_spacing"],
            }
        },
    }


def _assembly_rotate_vector(
    quaternion: Sequence[float], vector: Sequence[float]
) -> tuple[float, float, float]:
    w, x, y, z = (float(value) for value in quaternion)
    vx, vy, vz = (float(value) for value in vector)
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (
        vx + w * tx + (y * tz - z * ty),
        vy + w * ty + (z * tx - x * tz),
        vz + w * tz + (x * ty - y * tx),
    )


def _assembly_position_shape(shape: object, pose: Mapping[str, Any]) -> object:
    quaternion = tuple(float(value) for value in pose["quaternion_wxyz"])
    translation = tuple(float(value) for value in pose["translation_mm"])
    w = min(1.0, max(-1.0, quaternion[0]))
    half_sine = math.sqrt(sum(value * value for value in quaternion[1:]))
    positioned = shape
    if half_sine > 1.0e-15:
        axis = tuple(value / half_sine for value in quaternion[1:])
        angle_deg = math.degrees(2.0 * math.atan2(half_sine, w))
        positioned = positioned.rotate((0.0, 0.0, 0.0), axis, angle_deg)
    return positioned.translate(translation)


def _assembly_gear_body(body: Mapping[str, Any]) -> dict[str, Any]:
    import cadquery as cq

    solid = cq.importers.importStep(str(body["step_path"])).val().Solids()[0]
    cylinders = [item for item in _brep_cylinders(solid) if not item.internal]
    if not cylinders:
        raise ValueError(f"assembly gear body {body['body_id']} has no outer cylindrical axis")
    group = max(
        _coaxial_cylinder_groups(cylinders),
        key=lambda items: (len(items), max(item.radius_mm for item in items)),
    )
    reference = max(group, key=lambda item: item.radius_mm)
    radial_levels = {
        round(
            _radial_distance(
                _point_tuple(vertex.Center()),
                reference.axis_offset_mm,
                reference.axis,
            ),
            3,
        )
        for vertex in solid.Vertices()
    }
    pose = body["pose"]
    quaternion = tuple(float(value) for value in pose["quaternion_wxyz"])
    translation = tuple(float(value) for value in pose["translation_mm"])
    rotated_offset = _assembly_rotate_vector(quaternion, reference.axis_offset_mm)
    return {
        "axis": _assembly_rotate_vector(quaternion, reference.axis),
        "axis_offset_mm": tuple(
            rotated_offset[index] + translation[index] for index in range(3)
        ),
        "body_id": body["body_id"],
        "part_id": body["part_id"],
        "positioned_shape": _assembly_position_shape(solid, pose),
        "role": body["semantic_role"],
        "toothed": len(radial_levels) >= 2 and len(solid.Faces()) >= 12,
    }


def _assembly_planetary_brep_observation(model: Mapping[str, Any]) -> dict[str, Any]:
    """Measure contact and spacing across separately hash-bound planetary bodies."""

    bodies = [_assembly_gear_body(body) for body in model["bodies"]]
    suns = [body for body in bodies if body["role"] == "sun"]
    rings = [body for body in bodies if body["role"] == "ring"]
    planets = [body for body in bodies if body["role"] == "planet"]
    if len(suns) != 1 or len(rings) != 1 or len(planets) < 2:
        raise ValueError("planetary assembly requires one sun, one ring, and at least two planets")
    if len(suns) + len(rings) + len(planets) != len(bodies):
        raise ValueError("planetary assembly contains an unsupported semantic role")
    sun = suns[0]
    ring = rings[0]
    if (
        not _parallel(sun["axis"], ring["axis"])
        or math.dist(sun["axis_offset_mm"], ring["axis_offset_mm"])
        > ASSEMBLY_CONTACT_DISTANCE_TOLERANCE_MM
    ):
        raise ValueError("planetary sun and ring axes are not coaxial")

    contact_pairs: list[dict[str, Any]] = []
    physical_contact = bool(sun["toothed"] and ring["toothed"])
    for planet in planets:
        planet_contact = bool(planet["toothed"] and _parallel(planet["axis"], sun["axis"]))
        for central in (sun, ring):
            distance = float(planet["positioned_shape"].distance(central["positioned_shape"]))
            common_volume = float(
                planet["positioned_shape"].intersect(central["positioned_shape"]).Volume()
            )
            verified = (
                distance <= ASSEMBLY_CONTACT_DISTANCE_TOLERANCE_MM
                and common_volume <= ASSEMBLY_CONTACT_COMMON_VOLUME_TOLERANCE_MM3
            )
            planet_contact = planet_contact and verified
            contact_pairs.append(
                {
                    "left_body_id": planet["body_id"],
                    "right_body_id": central["body_id"],
                    "minimum_boundary_distance_mm": distance,
                    "common_volume_mm3": common_volume,
                    "contact_verified": verified,
                }
            )
        physical_contact = physical_contact and planet_contact

    basis_u, basis_v = _axis_plane_basis(sun["axis"])
    angles: list[float] = []
    center_distances: list[float] = []
    for planet in planets:
        vector = tuple(
            float(planet["axis_offset_mm"][index])
            - float(sun["axis_offset_mm"][index])
            for index in range(3)
        )
        center_distances.append(math.sqrt(sum(value * value for value in vector)))
        angles.append(
            math.degrees(
                math.atan2(
                    sum(vector[index] * basis_v[index] for index in range(3)),
                    sum(vector[index] * basis_u[index] for index in range(3)),
                )
            )
            % 360.0
        )
    angles.sort()
    spacings = [
        (angles[(index + 1) % len(angles)] - angles[index]) % 360.0
        for index in range(len(angles))
    ]
    target_spacing = 360.0 / len(planets)
    maximum_spacing_error = max(abs(value - target_spacing) for value in spacings)
    maximum_radius_delta = max(center_distances) - min(center_distances)
    equal_spacing = maximum_spacing_error <= 0.5 and maximum_radius_delta <= 0.1
    return {
        "physical_mesh_contact": physical_contact,
        "equal_planet_angular_spacing": equal_spacing,
        "acknowledged_brep_evidence": {
            "physical_mesh_contact": {
                "assembly_sha256": model["assembly_sha256"],
                "body_count": len(bodies),
                "contact_pairs": contact_pairs,
                "distance_tolerance_mm": ASSEMBLY_CONTACT_DISTANCE_TOLERANCE_MM,
                "common_volume_tolerance_mm3": (
                    ASSEMBLY_CONTACT_COMMON_VOLUME_TOLERANCE_MM3
                ),
                "all_members_have_nonconstant_tooth_perimeters": all(
                    body["toothed"] for body in bodies
                ),
                "method": _ACKNOWLEDGED_BREP_METHODS["physical_mesh_contact"],
            },
            "equal_planet_angular_spacing": {
                "assembly_sha256": model["assembly_sha256"],
                "planet_count": len(planets),
                "planet_axis_angles_deg": angles,
                "planet_center_distances_mm": center_distances,
                "adjacent_spacings_deg": spacings,
                "target_spacing_deg": target_spacing,
                "maximum_spacing_error_deg": maximum_spacing_error,
                "maximum_center_distance_delta_mm": maximum_radius_delta,
                "angular_tolerance_deg": 0.5,
                "radial_tolerance_mm": 0.1,
                "method": _ACKNOWLEDGED_BREP_METHODS["equal_planet_angular_spacing"],
            },
        },
    }


class AssemblyArtifactMeasurementRunner:
    """Measure relationships across validated, separately attributable body artifacts."""

    def __init__(self, *, workspace_root: str | Path | None = None) -> None:
        self._workspace_root = workspace_root

    def generated_cad_cache_identity(self) -> Mapping[str, object]:
        return {
            "adapter": "assembly-artifact-measurement-runner",
            "assembly_contract": ASSEMBLY_ARTIFACT_CONTRACT_VERSION,
            "contract_version": 1,
            "workspace_root_restricted": self._workspace_root is not None,
        }

    def run(self, model: object, check_id: str) -> Mapping[str, Any]:
        if check_id != ACKNOWLEDGED_GAP_CHECK_ID:
            raise VerificationContractError(
                "assembly artifact runner does not implement the requested check"
            )
        normalized = validate_assembly_artifact_model(
            model,
            workspace_root=self._workspace_root,
        )
        try:
            observation = _assembly_planetary_brep_observation(normalized)
        except Exception as exc:
            return {
                "implementation_status": "not_attempted",
                "actual": {
                    "assembly_sha256": normalized["assembly_sha256"],
                    "reason": f"{type(exc).__name__}: {_bounded_note(str(exc))}",
                },
                "method": "opencascade_hash_bound_assembly_metrology",
                "tool_id": ACKNOWLEDGED_GAP_CHECK_ID,
            }
        return {
            "implementation_status": "implemented",
            "actual": observation,
            "method": "opencascade_hash_bound_assembly_metrology",
            "tool_id": ACKNOWLEDGED_GAP_CHECK_ID,
        }


def _counterweight_brep_observation(model: object) -> dict[str, Any]:
    """Measure opposed, radially extended mass immediately beside every rod journal."""

    shape = _step_brep_shape(model)
    cylinders = [item for item in _brep_cylinders(shape) if not item.internal]
    parallel_families: list[list[_BrepCylinder]] = []
    for cylinder in cylinders:
        for family in parallel_families:
            if _parallel(cylinder.axis, family[0].axis):
                family.append(cylinder)
                break
        else:
            parallel_families.append([cylinder])
    if not parallel_families:
        raise ValueError("crankshaft BREP has no outer journal cylinders")
    family = max(parallel_families, key=len)
    groups = _coaxial_cylinder_groups(family)
    main_group = max(groups, key=len)
    main = max(main_group, key=lambda item: item.radius_mm)
    offset_groups = [
        group
        for group in groups
        if group is not main_group
        and math.dist(group[0].axis_offset_mm, main.axis_offset_mm) > 0.02
    ]
    if not offset_groups:
        raise ValueError("crankshaft BREP has no offset rod journals")
    offset_cylinders = [item for group in offset_groups for item in group]
    repeated_radius = max(
        (item.radius_mm for item in offset_cylinders if item.radius_mm <= main.radius_mm * 1.05),
        key=lambda radius: sum(abs(item.radius_mm - radius) <= 0.05 for item in offset_cylinders),
        default=None,
    )
    if repeated_radius is None:
        raise ValueError("crankshaft rod-journal radius family was not established")
    rods_by_interval: dict[tuple[float, ...], _BrepCylinder] = {}
    for item in offset_cylinders:
        if abs(item.radius_mm - repeated_radius) > 0.05:
            continue
        key = (
            *(round(value, 4) for value in item.axis_offset_mm),
            round(item.interval_mm[0], 4),
            round(item.interval_mm[1], 4),
        )
        rods_by_interval.setdefault(key, item)
    rods = list(rods_by_interval.values())
    vertices = [_point_tuple(vertex.Center()) for vertex in shape.Vertices()]  # type: ignore[attr-defined]
    adjacency: list[dict[str, Any]] = []
    for rod in sorted(rods, key=lambda item: sum(item.interval_mm) / 2.0):
        rod_vector = tuple(
            rod.axis_offset_mm[index] - main.axis_offset_mm[index] for index in range(3)
        )
        offset = math.sqrt(sum(value * value for value in rod_vector))
        rod_direction = tuple(value / offset for value in rod_vector)
        low, high = rod.interval_mm
        width = high - low
        hits = 0
        for point in vertices:
            relative = tuple(point[index] - main.axis_offset_mm[index] for index in range(3))
            axial = sum(relative[index] * main.axis[index] for index in range(3))
            beside = low - 1.5 * width <= axial <= low + 0.05 or high - 0.05 <= axial <= high + 1.5 * width
            if not beside:
                continue
            radial = tuple(relative[index] - axial * main.axis[index] for index in range(3))
            radial_distance = math.sqrt(sum(value * value for value in radial))
            opposed = sum(radial[index] * rod_direction[index] for index in range(3))
            if radial_distance > main.radius_mm * 1.25 and opposed < -main.radius_mm * 1.1:
                hits += 1
        adjacency.append(
            {
                "rod_interval_mm": [low, high],
                "throw_offset_mm": offset,
                "opposed_adjacent_extreme_vertex_count": hits,
                "adjacent_counterweight": hits > 0,
            }
        )
    measured = bool(adjacency) and all(item["adjacent_counterweight"] for item in adjacency)
    return {
        "counterweight_adjacency": measured,
        "acknowledged_brep_evidence": {
            "counterweight_adjacency": {
                "rod_journal_count": len(rods),
                "per_throw_adjacency": adjacency,
                "method": _ACKNOWLEDGED_BREP_METHODS["counterweight_adjacency"],
            }
        },
    }


def _volute_brep_observation(model: object) -> dict[str, Any]:
    """Measure whether one contained void component joins impeller cavity to throat."""

    import cadquery as cq

    shape = _step_brep_shape(model)
    outer = _largest_outer_cylinder(_brep_cylinders(shape))
    low, high = outer.interval_mm
    start = tuple(
        outer.axis_offset_mm[index] + low * outer.axis[index] for index in range(3)
    )
    envelope = cq.Solid.makeCylinder(
        outer.radius_mm,
        high - low,
        cq.Vector(*start),
        cq.Vector(*outer.axis),
    )
    fluid = envelope.cut(shape)
    minimum_volume = math.pi * outer.radius_mm**2 * (high - low) * 1.0e-8
    components = [solid for solid in fluid.Solids() if float(solid.Volume()) > minimum_volume]
    if not components:
        raise ValueError("volute BREP has no contained fluid void")
    midpoint = tuple(
        outer.axis_offset_mm[index] + (low + high) * 0.5 * outer.axis[index]
        for index in range(3)
    )
    center_point = cq.Vector(*midpoint)
    center_components = [
        solid for solid in components if solid.isInside(center_point, 1.0e-6)
    ]
    if len(center_components) != 1:
        raise ValueError("volute impeller cavity component is ambiguous")

    def maximum_radius(solid: object) -> float:
        return max(
            _radial_distance(
                _point_tuple(vertex.Center()), outer.axis_offset_mm, outer.axis
            )
            for vertex in solid.Vertices()  # type: ignore[attr-defined]
        )

    component_radii = [maximum_radius(solid) for solid in components]
    center_radius = maximum_radius(center_components[0])
    global_radius = max(component_radii)
    tolerance = max(0.2, outer.radius_mm * 0.005)
    continuous = center_radius >= global_radius - tolerance
    return {
        "continuous_volute_flow_passage": continuous,
        "acknowledged_brep_evidence": {
            "continuous_volute_flow_passage": {
                "contained_void_component_count": len(components),
                "component_maximum_radii_mm": component_radii,
                "impeller_cavity_component_maximum_radius_mm": center_radius,
                "furthest_throat_region_radius_mm": global_radius,
                "connectivity_tolerance_mm": tolerance,
                "method": _ACKNOWLEDGED_BREP_METHODS["continuous_volute_flow_passage"],
            }
        },
    }


def _face_bbox_boundary(
    face: object,
    bounds: Sequence[tuple[float, float]],
    *,
    tolerance_mm: float,
) -> tuple[int, int] | None:
    vertices = face.Vertices()  # type: ignore[attr-defined]
    if not vertices:
        return None
    points = [_point_tuple(vertex.Center()) for vertex in vertices]
    center = _point_tuple(face.Center())  # type: ignore[attr-defined]
    for axis_index, (low, high) in enumerate(bounds):
        if abs(center[axis_index] - low) <= tolerance_mm and all(
            abs(point[axis_index] - low) <= tolerance_mm for point in points
        ):
            return axis_index, 0
        if abs(center[axis_index] - high) <= tolerance_mm and all(
            abs(point[axis_index] - high) <= tolerance_mm for point in points
        ):
            return axis_index, 1
    return None


def _manifold_brep_observation(model: object) -> dict[str, Any]:
    """Segment four runner void branches and evaluate their collector junction at G1."""

    import cadquery as cq
    from OCP.BRep import BRep_Tool

    shape = _step_brep_shape(model)
    solids = shape.Solids()  # type: ignore[attr-defined]
    if len(solids) != 1 or not solids[0].isValid():
        raise ValueError("manifold metrology requires one valid casing solid")
    bbox = shape.BoundingBox()  # type: ignore[attr-defined]
    lengths = (float(bbox.xlen), float(bbox.ylen), float(bbox.zlen))
    if any(length <= 0.0 for length in lengths):
        raise ValueError("manifold casing envelope is degenerate")
    bounds = (
        (float(bbox.xmin), float(bbox.xmax)),
        (float(bbox.ymin), float(bbox.ymax)),
        (float(bbox.zmin), float(bbox.zmax)),
    )
    diagonal = math.sqrt(sum(length * length for length in lengths))
    tolerance = max(1.0e-5, diagonal * 1.0e-7)
    boundary_area = {
        (0, 0): lengths[1] * lengths[2],
        (0, 1): lengths[1] * lengths[2],
        (1, 0): lengths[0] * lengths[2],
        (1, 1): lengths[0] * lengths[2],
        (2, 0): lengths[0] * lengths[1],
        (2, 1): lengths[0] * lengths[1],
    }
    covered_area = {key: 0.0 for key in boundary_area}
    for face in shape.Faces():  # type: ignore[attr-defined]
        if face.geomType() != "PLANE":
            continue
        boundary = _face_bbox_boundary(face, bounds, tolerance_mm=tolerance)
        if boundary is not None:
            covered_area[boundary] += float(face.Area())
    if any(
        covered_area[key] < expected_area * 0.5
        for key, expected_area in boundary_area.items()
    ):
        raise ValueError(
            "manifold outer BREP does not establish a closed rectangular containment envelope"
        )

    center = tuple((low + high) / 2.0 for low, high in bounds)
    envelope = (
        cq.Workplane("XY")
        .box(*lengths, centered=(True, True, True))
        .translate(center)
        .val()
    )
    void = envelope.cut(shape)
    minimum_volume = lengths[0] * lengths[1] * lengths[2] * 1.0e-10
    components = [
        solid for solid in void.Solids() if float(solid.Volume()) > minimum_volume
    ]
    if not components:
        raise ValueError("manifold containment envelope has no internal flow void")
    if sum(len(component.Faces()) for component in components) > 5_000:
        raise ValueError("manifold void face count exceeds the metrology bound")

    openings: list[dict[str, Any]] = []
    for component_index, component in enumerate(components):
        for face in component.Faces():
            if face.geomType() != "PLANE":
                continue
            boundary = _face_bbox_boundary(face, bounds, tolerance_mm=tolerance)
            if boundary is None:
                continue
            maximum_opening_area = boundary_area[boundary] * 0.4
            area = float(face.Area())
            if not tolerance**2 < area < maximum_opening_area:
                continue
            openings.append(
                {
                    "area_mm2": area,
                    "boundary": boundary,
                    "center_mm": list(_point_tuple(face.Center())),
                    "component_index": component_index,
                }
            )
    ordered = sorted(openings, key=lambda item: float(item["area_mm2"]))
    segmented = len(ordered) == 5
    if segmented:
        runners = ordered[:4]
        collector = ordered[4]
        runner_areas = [float(item["area_mm2"]) for item in runners]
        mean_runner_area = sum(runner_areas) / 4.0
        runner_congruent = max(
            abs(area - mean_runner_area) / mean_runner_area for area in runner_areas
        ) <= 0.05
        inlet_boundary = runners[0]["boundary"]
        opposing_openings = (
            all(item["boundary"] == inlet_boundary for item in runners)
            and collector["boundary"][0] == inlet_boundary[0]
            and collector["boundary"][1] != inlet_boundary[1]
        )
        collector_larger = float(collector["area_mm2"]) > mean_runner_area * 2.0
        segmented = runner_congruent and opposing_openings and collector_larger
    else:
        runners = []
        collector = None

    connected = segmented and len({item["component_index"] for item in ordered}) == 1
    transition_evidence: list[dict[str, Any]] = []
    if connected and collector is not None:
        merge_axis = int(collector["boundary"][0])
        merge_low, merge_high = bounds[merge_axis]
        lower_limit = merge_low + (merge_high - merge_low) * 0.25
        upper_limit = merge_low + (merge_high - merge_low) * 0.75
        component = components[int(collector["component_index"])]
        faces = component.Faces()
        edges = component.Edges()
        if len(faces) * len(edges) > 2_000_000:
            raise ValueError("manifold void adjacency work exceeds the metrology bound")
        for edge in edges:
            edge_center = _point_tuple(edge.Center())
            if not lower_limit < edge_center[merge_axis] < upper_limit:
                continue
            adjacent = [
                face
                for face in faces
                if any(edge.isSame(candidate) for candidate in face.Edges())
            ]
            if len(adjacent) != 2 or all(
                face.geomType() == "PLANE" for face in adjacent
            ):
                continue
            continuity = BRep_Tool.Continuity_s(
                edge.wrapped,
                adjacent[0].wrapped,
                adjacent[1].wrapped,
            )
            normal_samples: list[dict[str, float]] = []
            for fraction in (0.2, 0.5, 0.8):
                edge_point = edge.positionAt(fraction)
                first_normal = adjacent[0].normalAt(edge_point)
                second_normal = adjacent[1].normalAt(edge_point)
                normal_alignment = min(
                    1.0,
                    abs(float(first_normal.dot(second_normal))),
                )
                normal_samples.append(
                    {
                        "fraction": fraction,
                        "normal_alignment": normal_alignment,
                        "angular_mismatch_deg": math.degrees(
                            math.acos(normal_alignment)
                        ),
                    }
                )
            maximum_angular_mismatch = max(
                sample["angular_mismatch_deg"] for sample in normal_samples
            )
            transition_evidence.append(
                {
                    "center_mm": list(edge_center),
                    "topological_continuity": str(continuity).rsplit(".", maxsplit=1)[-1],
                    "face_types": [
                        str(adjacent[0].geomType()),
                        str(adjacent[1].geomType()),
                    ],
                    "normal_samples": normal_samples,
                    "maximum_angular_mismatch_deg": maximum_angular_mismatch,
                    "angular_tolerance_deg": MANIFOLD_G1_ANGULAR_TOLERANCE_DEG,
                    "g1_or_better": (
                        maximum_angular_mismatch <= MANIFOLD_G1_ANGULAR_TOLERANCE_DEG
                    ),
                }
            )
    smooth = (
        connected
        and len(transition_evidence) >= 4
        and all(item["g1_or_better"] for item in transition_evidence)
    )
    return {
        "smooth_manifold_merge": smooth,
        "acknowledged_brep_evidence": {
            "smooth_manifold_merge": {
                "contained_void_component_count": len(components),
                "opening_count": len(openings),
                "detected_openings": openings,
                "runner_openings": runners,
                "collector_opening": collector,
                "four_runner_one_collector_segmentation": segmented,
                "all_openings_share_one_void_component": connected,
                "junction_transition_edges": transition_evidence,
                "method": _ACKNOWLEDGED_BREP_METHODS["smooth_manifold_merge"],
            }
        },
    }


def _acknowledged_brep_observation(model: object) -> dict[str, Any]:
    if not isinstance(model, Mapping):
        raise ValueError("verification model is not a mapping")
    brief = str(model.get("original_brief", "")).casefold()
    observers: list[Callable[[object], dict[str, Any]]] = []
    if "turbocharger compressor wheel" in brief:
        observers.append(_contoured_hub_brep_observation)
    if "helical planetary gearset" in brief:
        observers.append(_planetary_brep_observation)
    if "four-into-one exhaust manifold" in brief:
        observers.append(_manifold_brep_observation)
    if "inline-four crankshaft" in brief:
        observers.append(_counterweight_brep_observation)
    if "radial-pump volute casing" in brief:
        observers.append(_volute_brep_observation)
    # A brief that names no family is evidence that no family applies. An ABSENT brief
    # is not that evidence, and the two must not be treated alike.
    #
    # This used to read `if "piston" in brief or not observers`, so the piston observer
    # ran as the fallback for every brief none of the families above claimed.
    # Reproduced offline 2026-08-01: a 40 x 40 x 200 box briefed as "a desk leg"
    # returned exactly
    #
    #     {"acknowledged_brep_metrology_errors":
    #        {"_piston_brep_observation": "ValueError: BREP has no outer cylindrical face"}}
    #
    # because `_largest_outer_cylinder` cannot find a cylinder on a rectangular leg. An
    # observer that does not apply reports a failure to MEASURE, and that reads as a
    # defect in the part rather than in the selection. It appeared on real bench
    # artifacts for parts nobody claimed were pistons.
    #
    # The fallback is kept only where the model carries no brief at all. A caller that
    # supplies geometry and says nothing about it has asserted nothing to contradict,
    # so measuring what can be measured is still the useful answer there, and the
    # artifact runner is invoked that way.
    if "piston" in brief or (not observers and not brief.strip()):
        observers.append(_piston_brep_observation)
    combined: dict[str, Any] = {}
    evidence: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for observer in observers:
        try:
            observation = observer(model)
        except Exception as exc:
            errors[observer.__name__] = f"{type(exc).__name__}: {_bounded_note(str(exc))}"
            continue
        nested = observation.pop("acknowledged_brep_evidence", None)
        if isinstance(nested, Mapping):
            evidence.update(nested)
        combined.update(observation)
    if evidence:
        combined["acknowledged_brep_evidence"] = evidence
    if errors:
        combined["acknowledged_brep_metrology_errors"] = errors
    return combined


def _safe_measurement_result(
    runner: MeasurementRunner, model: object, check_id: str
) -> Mapping[str, Any]:
    brep_observation: Mapping[str, Any] = {}
    declaration_observation: Mapping[str, Any] = {}
    if check_id == ACKNOWLEDGED_GAP_CHECK_ID:
        # Bind feature metrology and trusted declaration records before an adapter
        # performs any sandboxed replay.  The measurement adapter is deliberately
        # not an authority for declaration evidence.
        brep_observation = _acknowledged_brep_observation(model)
        if isinstance(model, Mapping) and DECLARED_MANUFACTURING_EVIDENCE_KEY in model:
            declaration_observation = {
                DECLARED_MANUFACTURING_EVIDENCE_KEY: model[
                    DECLARED_MANUFACTURING_EVIDENCE_KEY
                ]
            }
    try:
        value = runner.run(model, check_id)
    except Exception as exc:
        return {
            "implementation_status": "error",
            "message": type(exc).__name__,
        }
    if not isinstance(value, Mapping):
        return {"implementation_status": "invalid", "message": "non-object result"}
    if check_id != ACKNOWLEDGED_GAP_CHECK_ID:
        return value
    result = dict(value)
    actual = result.get("actual")
    if not isinstance(actual, Mapping):
        return result
    trusted_actual = dict(actual)
    trusted_actual.pop(DECLARED_MANUFACTURING_EVIDENCE_KEY, None)
    result["actual"] = {
        **trusted_actual,
        **declaration_observation,
        **brep_observation,
    }
    methods = set(_PISTON_BREP_METHODS).intersection(brep_observation)
    result["method"] = (
        "opencascade_piston_feature_metrology"
        if methods
        else "opencascade_acknowledged_feature_metrology"
    )
    return result


def _evaluate_check(requirement: CheckRequirement, result: Mapping[str, Any]) -> MeasuredCheck:
    check_id = requirement.check_id
    expected = dict(requirement.expected)
    implementation = result.get("implementation_status")
    if implementation in {"unimplemented", "error", "invalid", "not_attempted"}:
        actual = result.get("actual")
        typed_check = requirement.kind in {
            RADIAL_BLADE_PATTERN_CHECK_ID,
            HOLE_PATTERN_CHECK_ID,
            STEPPED_PROFILE_CHECK_ID,
            ORTHOGONAL_BRACKET_CHECK_ID,
            OPEN_TOP_ENCLOSURE_CHECK_ID,
            RADIAL_IMPELLER_CHECK_ID,
            *HARD_PART_CHECK_IDS,
        }
        return MeasuredCheck(
            check_id=check_id,
            tool_id=check_id,
            status="not_attempted" if typed_check else "not_run",
            expected=expected,
            actual=dict(actual) if typed_check and isinstance(actual, Mapping) else {},
            method=(str(result.get("method", "")) if typed_check else ""),
            message=_bounded_note(result.get("message") or str(implementation)),
        )
    tool_id = result.get("tool_id", check_id)
    if _requires_matching_tool(check_id) and tool_id != check_id:
        return MeasuredCheck(
            check_id=check_id,
            tool_id=check_id,
            status="not_run",
            expected=expected,
            actual={},
            method="",
            message="measurement used the wrong Contract III tool",
        )
    actual = result.get("actual")
    method = result.get("method")
    if not isinstance(actual, Mapping) or not isinstance(method, str) or not method:
        return MeasuredCheck(
            check_id=check_id,
            tool_id=check_id,
            status="not_run",
            expected=expected,
            actual={},
            method="",
            message="measurement omitted actual values or method",
        )
    if requirement.kind == RADIAL_BLADE_PATTERN_CHECK_ID:
        status, message, evaluated = _radial_blade_pattern_status(expected, actual)
        return MeasuredCheck(
            check_id=check_id,
            tool_id=str(tool_id),
            status=status,
            expected=expected,
            actual=evaluated,
            method=method,
            message=message,
        )
    if requirement.kind == HOLE_PATTERN_CHECK_ID:
        status, message, evaluated = _hole_pattern_status(expected, actual)
        return MeasuredCheck(
            check_id=check_id,
            tool_id=str(tool_id),
            status=status,
            expected=expected,
            actual=evaluated,
            method=method,
            message=message,
        )
    if requirement.kind == STEPPED_PROFILE_CHECK_ID:
        status, message, evaluated = _stepped_profile_status(expected, actual)
        return MeasuredCheck(
            check_id=check_id,
            tool_id=str(tool_id),
            status=status,
            expected=expected,
            actual=evaluated,
            method=method,
            message=message,
        )
    if requirement.kind == ORTHOGONAL_BRACKET_CHECK_ID:
        status, message, evaluated = _orthogonal_bracket_status(expected, actual)
        return MeasuredCheck(
            check_id=check_id,
            tool_id=str(tool_id),
            status=status,
            expected=expected,
            actual=evaluated,
            method=method,
            message=message,
        )
    if requirement.kind == OPEN_TOP_ENCLOSURE_CHECK_ID:
        status, message, evaluated = _open_top_enclosure_status(expected, actual)
        return MeasuredCheck(
            check_id=check_id,
            tool_id=str(tool_id),
            status=status,
            expected=expected,
            actual=evaluated,
            method=method,
            message=message,
        )
    if requirement.kind == RADIAL_IMPELLER_CHECK_ID:
        status, message, evaluated = _radial_impeller_status(expected, actual)
        return MeasuredCheck(
            check_id=check_id,
            tool_id=str(tool_id),
            status=status,
            expected=expected,
            actual=evaluated,
            method=method,
            message=message,
        )
    if requirement.kind in HARD_PART_CHECK_IDS:
        status, message, evaluated = _hard_part_status(requirement.kind, expected, actual)
        return MeasuredCheck(
            check_id=check_id,
            tool_id=str(tool_id),
            status=status,
            expected=expected,
            actual=evaluated,
            method=method,
            message=message,
        )
    passed, message, location = _measurement_pass(requirement, actual, method)
    return MeasuredCheck(
        check_id=check_id,
        tool_id=str(tool_id),
        status="pass" if passed else "fail",
        expected=expected,
        actual=dict(actual),
        method=method,
        message=message,
        failure_location_mm=location,
    )


_MEASURED_METHOD_CLASS = "measured_from_solid"
_CERTIFIED_METHOD_CLASS = "certified_by_replay_and_incidence"
_WITNESS_ASSERTION_IDS_BY_KIND = {
    HELICAL_GEAR_CHECK_ID: frozenset(
        {
            "sun_tooth_count",
            "planet_count",
            "planet_tooth_count",
            "ring_tooth_count",
            "pitch_diameters",
            "module_from_pitch_diameters",
            "normal_pressure_angle",
            "helix_angle",
            "mesh_helix_hands",
        }
    ),
    PLANETARY_MESH_CHECK_ID: frozenset(
        {
            "planet_count",
            "sun_planet_center_distances",
            "tooth_count_mesh_constraint",
        }
    ),
    EXHAUST_MANIFOLD_CHECK_ID: frozenset(
        {
            "distinct_runner_count",
            "runner_count",
            "primary_bore_diameters",
            "runner_centerline_lengths",
            "runner_length_equality",
            "collector_outlet_diameter",
        }
    ),
    RUNNER_TOPOLOGY_CHECK_ID: frozenset({"runner_count", "premerge_runner_intersections"}),
    PUMP_VOLUTE_CHECK_ID: frozenset(
        {
            "casing_accommodates_impeller_envelope",
            "outlet_throat_area",
            "radius_by_wrap_angle",
            "monotonic_radius_growth",
            "cutwater_presence",
            "cutwater_clearance",
        }
    ),
}


_SPELLING_VARIANTS = {
    # ORTHOGRAPHY, NOT SEMANTICS. These are two spellings of ONE element name -- the IUPAC
    # form and the American form -- so equating them decides no engineering fact. That is
    # what separates this from treating "steel" and "stainless steel" as the same material,
    # which the subset rule below deliberately refuses.
    #
    # Measured three times on live runs of briefs stating "aluminium": the model normalised
    # material_family to "aluminium", then "aluminium alloy", then "aluminum", and a cable
    # clamp declaring {"material_family": "aluminum", "alloy": "6061", "temper": "T6"} could
    # not bind its own claim. Add a pair here only on that kind of evidence.
    "aluminum": "aluminium",
}


def _material_tokens(value: str) -> set[str]:
    """Tokens of a material phrase, with element-name spellings normalised."""

    return {
        _SPELLING_VARIANTS.get(token, token)
        for token in re.findall(r"[a-z0-9]+", value.casefold())
    }


def _declaration_candidate_text(
    declaration: Mapping[str, Any], keys: Sequence[str]
) -> str:
    """Join the declaration's structured fields into one candidate.

    The per-field candidates are compared one at a time, so a claim whose tokens are spread
    across several fields cannot bind to any of them individually. `material:6061-t6-aluminium`
    is 18 of the 110 unbound assertions measured on 2026-08-05: its tokens live in
    `material_family` "aluminium", `alloy` "6061" and `temper` "T6". The declaration states the
    claim; it states it across three keys.

    Only the keys the caller already treats as candidates for this property kind are joined, so
    this widens nothing beyond what was already being compared -- a material claim still never
    reads a process field.
    """

    return " ".join(
        str(declaration.get(key)).strip()
        for key in keys
        if isinstance(declaration.get(key), str) and str(declaration.get(key)).strip()
    )


def _semantic_value_matches(value: str, candidate: object) -> bool:
    """Does this transported declaration state what the claim asserts?

    Exact slug equality was measured wrong on 2026-08-05. Across every retained part_ir.json,
    110 of 511 material assertions were unbound, and 96 of those occurred in runs that DID
    carry verified-correct declared_material_process assertions. The claim keys are slugged
    from BRIEF phrases, so "8620 alloy steel" yields the keys `8620-alloy-steel`, `alloy` and
    `steel`, while the declaration carries normalised structured fields. The two agreed only
    when the brief happened to name the family exactly and in the same word order.

    Observed live on three runs of one unchanged brief, "machined from 6061-T6 aluminium":
    the declaration's material_family came back "aluminium", then "aluminium alloy", then
    "aluminum alloy". Whether a correct part credited its own material was a coin flip on the
    model's normalisation -- and an unbound material assertion also marks the whole failure
    non-repairable, which silently disables the render-look-rewrite loop.

    A claim binds when every token it carries is covered by the tokens the declaration
    carries. SUBSET, NOT INTERSECTION, and the asymmetry is the point:

        claim "steel"           declaration "stainless steel"   binds
        claim "stainless steel" declaration "steel"             does NOT bind

    Binding the narrower claim to the broader declaration would credit a property nobody
    declared. The host still never decides what a material IS; it checks only whether the
    transported declaration mentions what the claim asserts. No synonym table and no spelling
    equivalence: "aluminum" deliberately still does not match "aluminium", because equating
    orthographic variants is a vocabulary decision this does not make, and the corpus shows
    compound phrases rather than spelling to be the dominant cause.
    """

    if not isinstance(candidate, str) or not candidate.strip():
        return False
    claimed = _material_tokens(value)
    # The empty set is a subset of everything. Without this, a claim that slugs to nothing
    # would be credited by every declaration in the run.
    if not claimed:
        return False
    return claimed <= _material_tokens(candidate)


def _bounded_text_sha256(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if len(encoded) > MAX_ARTIFACT_BRIEF_BYTES:
        return None
    return hashlib.sha256(encoded).hexdigest()


def _declaration_evidence_for_semantic_assertion(
    assertion_id: str,
    actual: Mapping[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Resolve one semantic claim only from transported declaration evidence.

    This deliberately does not inspect geometry and does not trust a measurement
    adapter to declare a material.  The caller transports the canonical
    manufacturing-evidence document in the verification model; the loop copies
    that trusted record into the independently recomputable report.
    """

    evidence: dict[str, Any] = {
        "evidence_kind": "declaration",
        "evidence_scope": DECLARED_MATERIAL_PROCESS_SCOPE,
        "measured": None,
        "method_class": DECLARED_FROM_BRIEF_METHOD,
    }
    property_kind, separator, property_value = assertion_id.partition(":")
    if (
        not separator
        or property_kind not in _SEMANTIC_PROPERTY_GAP_REASONS
        or not property_value
    ):
        return "not_verifiable", {
            **evidence,
            "reason": "semantic declaration assertion identity is invalid",
        }

    document = actual.get(DECLARED_MANUFACTURING_EVIDENCE_KEY)
    if document is None:
        return "not_attempted", {
            **evidence,
            "reason": "no hash-bound declared manufacturing evidence was transported",
        }
    if (
        not isinstance(document, Mapping)
        or document.get("schema") != _DECLARED_MANUFACTURING_EVIDENCE_SCHEMA
        or not isinstance(document.get("records"), Sequence)
        or isinstance(document.get("records"), (str, bytes))
        or len(document["records"]) > MAX_REPORT_SEQUENCE_ENTRIES
    ):
        return "not_verifiable", {
            **evidence,
            "reason": "transported declared manufacturing evidence has an invalid contract",
        }

    backing_assertion_id = (
        "material_declaration" if property_kind == "material" else "process_declaration"
    )
    matching_statuses: list[str] = []
    invalid_matching_record = False
    for record in document["records"]:
        if not isinstance(record, Mapping):
            continue
        declaration = record.get("declaration")
        provenance = record.get("provenance")
        assertions = record.get("assertions")
        if (
            not isinstance(declaration, Mapping)
            or not isinstance(provenance, Mapping)
            or not isinstance(assertions, Sequence)
            or isinstance(assertions, (str, bytes))
        ):
            continue

        matched_text = provenance.get("matched_text")
        candidates: list[object]
        if property_kind == "material":
            fields = ("material_family", "alloy", "temper")
        else:
            fields = ("source_form", "process")
        candidates = [declaration.get(key) for key in fields]
        # ...and the same fields joined, so a claim naming an alloy, a temper and a family
        # binds to a declaration that carries all three in separate keys.
        candidates.append(_declaration_candidate_text(declaration, fields))
        if isinstance(matched_text, Sequence) and not isinstance(matched_text, (str, bytes)):
            candidates.extend(matched_text)
        if not any(_semantic_value_matches(property_value, candidate) for candidate in candidates):
            continue

        source_text = provenance.get("source_text")
        source_sha256 = provenance.get("source_sha256")
        if (
            not isinstance(source_sha256, str)
            or not _SHA256_PATTERN.fullmatch(source_sha256)
            or _bounded_text_sha256(source_text) != source_sha256
            or not isinstance(provenance.get("declared_by"), str)
            or not str(provenance["declared_by"]).strip()
        ):
            invalid_matching_record = True
            continue

        backing = next(
            (
                item
                for item in assertions
                if isinstance(item, Mapping)
                and item.get("assertion_id") == backing_assertion_id
            ),
            None,
        )
        if not isinstance(backing, Mapping):
            invalid_matching_record = True
            continue
        status = backing.get("status")
        details = backing.get("details")
        if (
            status
            not in {
                "verified_correct",
                "verified_wrong",
                "not_verifiable",
                "not_attempted",
            }
            or backing.get("evidence_scope") != DECLARED_MATERIAL_PROCESS_SCOPE
            or backing.get("method_class") != DECLARED_FROM_BRIEF_METHOD
            or not isinstance(details, Mapping)
            or details.get("source_sha256") != source_sha256
        ):
            invalid_matching_record = True
            continue
        matching_statuses.append(str(status))
        if status != "verified_correct":
            continue
        return "verified_correct", {
            **evidence,
            "declaration": dict(declaration),
            "declared": True,
            "declared_value": property_value,
            "message": _bounded_note(backing.get("message")),
            "provenance": {
                "declared_by": provenance["declared_by"],
                "matched_text": list(matched_text)
                if isinstance(matched_text, Sequence)
                and not isinstance(matched_text, (str, bytes))
                else [],
                "source_kind": provenance.get("source_kind"),
                "source_sha256": source_sha256,
            },
            "reason": (
                "claim satisfied by a hash-bound declaration; no physical material "
                "measurement was performed"
            ),
        }

    if "verified_wrong" in matching_statuses:
        status = "verified_wrong"
        reason = "the matching declared manufacturing assertion is contradictory"
    elif "not_verifiable" in matching_statuses or invalid_matching_record:
        status = "not_verifiable"
        reason = "matching declaration evidence is incomplete or invalid"
    else:
        status = "not_attempted"
        reason = "no transported declaration binds the claimed semantic property"
    return status, {**evidence, "reason": reason}


def _hard_part_status(
    kind: str,
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Evaluate hard-part observations without promoting absent evidence."""

    evaluated = dict(actual)
    assertions: dict[str, dict[str, Any]] = {}
    statuses: list[str] = []

    def record(assertion_id: str, status: str, **evidence: Any) -> str:
        method_class = str(evidence.pop("method_class", _MEASURED_METHOD_CLASS))
        assertions[assertion_id] = {
            **evidence,
            "method_class": method_class,
            "status": status,
        }
        statuses.append(status)
        return status

    def exact(assertion_id: str, expected_key: str, actual_key: str | None = None) -> str:
        measured = actual.get(actual_key or expected_key)
        target = expected.get(expected_key)
        status = (
            "not_attempted"
            if measured is None or target is None
            else "verified_correct"
            if measured == target
            else "verified_wrong"
        )
        return record(assertion_id, status, expected=target, measured=measured)

    def scalar(
        assertion_id: str,
        expected_key: str,
        actual_key: str | None,
        tolerance_key: str,
    ) -> str:
        measured = _finite(actual.get(actual_key or expected_key))
        target = _finite(expected.get(expected_key))
        tolerance = _finite(expected.get(tolerance_key))
        status = _numeric_scalar_assertion_status(measured, target, tolerance)
        return record(
            assertion_id,
            status,
            expected=target,
            measured=measured,
            tolerance=tolerance,
        )

    def sequence(
        assertion_id: str,
        expected_key: str,
        actual_key: str,
        tolerance_key: str,
    ) -> str:
        measured = _finite_sequence_values(actual.get(actual_key))
        target = _finite(expected.get(expected_key))
        tolerance = _finite(expected.get(tolerance_key))
        status = _numeric_sequence_assertion_status(measured, target, tolerance)
        return record(
            assertion_id,
            status,
            expected=target,
            measured=list(measured) if measured is not None else None,
            tolerance=tolerance,
        )

    if kind == COMPRESSOR_BLADE_PATTERN_CHECK_ID:
        exact("total_blade_count", "total_blade_count")
        exact("main_blade_count", "main_blade_count")
        exact("splitter_blade_count", "splitter_blade_count")
        exact("main_splitter_alternation", "alternating_main_splitter")
        spacings = _finite_sequence_values(actual.get("angular_spacings_deg"))
        target = _finite(expected.get("angular_spacing_deg"))
        tolerance = _finite(expected.get("angular_tolerance_deg"))
        spacing_status = _numeric_sequence_assertion_status(spacings, target, tolerance)
        record(
            "angular_spacing_evenness",
            spacing_status,
            expected_deg=target,
            measured_deg=list(spacings) if spacings is not None else None,
            tolerance_deg=tolerance,
        )
    elif kind == COMPRESSOR_WHEEL_CHECK_ID:
        scalar("exducer_diameter", "exducer_diameter_mm", None, "diameter_tolerance_mm")
    elif kind == COMPRESSOR_BLADE_CHECK_ID:
        sequence(
            "tip_backsweep_angle",
            "tip_backsweep_angle_deg",
            "tip_backsweep_angles_deg",
            "angular_tolerance_deg",
        )
    elif kind == AXIAL_BORE_CHECK_ID:
        scalar("bore_diameter", "bore_diameter_mm", None, "diameter_tolerance_mm")
        exact("bore_throughness", "bore_through")
    elif kind == HELICAL_GEAR_CHECK_ID:
        exact("sun_tooth_count", "sun_teeth", "sun_teeth")
        exact("planet_count", "planet_count", "planet_count")
        exact("planet_tooth_count", "planet_teeth", "planet_teeth")
        exact("ring_tooth_count", "ring_teeth", "ring_teeth")
        pitch_component_statuses = [
            scalar(
                f"_{member}_pitch_diameter",
                f"{member}_pitch_diameter_mm",
                f"{member}_pitch_diameter_mm",
                "diameter_tolerance_mm",
            )
            for member in ("sun", "planet", "ring")
        ]
        for member in ("sun", "planet", "ring"):
            assertions.pop(f"_{member}_pitch_diameter", None)
        del statuses[-3:]
        record(
            "pitch_diameters",
            _aggregate_assertion_statuses(pitch_component_statuses),
            expected_mm={
                member: expected.get(f"{member}_pitch_diameter_mm")
                for member in ("sun", "planet", "ring")
            },
            measured_mm={
                member: actual.get(f"{member}_pitch_diameter_mm")
                for member in ("sun", "planet", "ring")
            },
            component_statuses=dict(
                zip(("sun", "planet", "ring"), pitch_component_statuses, strict=True)
            ),
        )
        modules = _finite_sequence_values(actual.get("derived_modules_mm"))
        target_module = _finite(expected.get("module_mm"))
        module_tolerance = _finite(expected.get("module_tolerance_mm"))
        record(
            "module_from_pitch_diameters",
            _numeric_sequence_assertion_status(modules, target_module, module_tolerance),
            expected_mm=target_module,
            measured_mm=list(modules) if modules is not None else None,
            tolerance_mm=module_tolerance,
        )
        sequence(
            "normal_pressure_angle",
            "normal_pressure_angle_deg",
            "normal_pressure_angles_deg",
            "angular_tolerance_deg",
        )
        sequence(
            "helix_angle",
            "helix_angle_deg",
            "helix_angles_deg",
            "angular_tolerance_deg",
        )
        exact("mesh_helix_hands", "compatible_mesh_hands")
    elif kind == PLANETARY_MESH_CHECK_ID:
        exact("planet_count", "planet_count")
        sequence(
            "sun_planet_center_distances",
            "sun_planet_center_distance_mm",
            "sun_planet_center_distances_mm",
            "distance_tolerance_mm",
        )
        sun = _finite(actual.get("sun_teeth"))
        planet = _finite(actual.get("planet_teeth"))
        ring = _finite(actual.get("ring_teeth"))
        target_ring = _finite(expected.get("ring_teeth"))
        target_sum = _finite(expected.get("sun_plus_twice_planet_teeth"))
        if None in {sun, planet, ring, target_ring, target_sum}:
            mesh_status = "not_attempted"
            measured_sum = None
        else:
            assert sun is not None and planet is not None and ring is not None
            measured_sum = sun + 2.0 * planet
            mesh_status = (
                "verified_correct"
                if measured_sum == ring == target_ring == target_sum
                else "verified_wrong"
            )
        record(
            "tooth_count_mesh_constraint",
            mesh_status,
            measured_sum=measured_sum,
            measured_ring=ring,
        )
    elif kind == EXHAUST_MANIFOLD_CHECK_ID:
        exact("distinct_runner_count", "distinct_runner_count")
        exact("runner_count", "runner_count")
        sequence(
            "primary_bore_diameters",
            "primary_bore_diameter_mm",
            "primary_bore_diameters_mm",
            "diameter_tolerance_mm",
        )
        lengths = _finite_sequence_values(actual.get("runner_centerline_lengths_mm"))
        expected_count = _finite(expected.get("runner_count"))
        count_ok = (
            lengths is not None and expected_count is not None and len(lengths) == expected_count
        )
        record(
            "runner_centerline_lengths",
            "verified_correct"
            if count_ok
            else "not_attempted"
            if lengths is None
            else "verified_wrong",
            measured_mm=list(lengths) if lengths is not None else None,
        )
        maximum_delta = _finite(expected.get("maximum_runner_length_delta_mm"))
        measurement_tolerance = _finite(expected.get("length_measurement_tolerance_mm"))
        if not count_ok or maximum_delta is None or measurement_tolerance is None:
            equality_status = "not_attempted"
            measured_delta = None
        else:
            assert lengths is not None
            measured_delta = max(lengths) - min(lengths)
            equality_status = (
                "verified_correct"
                if measured_delta <= maximum_delta + measurement_tolerance
                else "verified_wrong"
            )
        record(
            "runner_length_equality",
            equality_status,
            maximum_expected_delta_mm=maximum_delta,
            measured_delta_mm=measured_delta,
        )
        scalar(
            "collector_outlet_diameter",
            "collector_outlet_diameter_mm",
            None,
            "diameter_tolerance_mm",
        )
    elif kind == RUNNER_TOPOLOGY_CHECK_ID:
        exact("runner_count", "runner_count")
        intersections = actual.get("premerge_runner_intersections")
        if not isinstance(intersections, Sequence) or isinstance(intersections, (str, bytes)):
            intersection_status = "not_attempted"
            measured_intersections = None
        else:
            measured_intersections = list(intersections)
            intersection_status = (
                "verified_correct" if not measured_intersections else "verified_wrong"
            )
        record(
            "premerge_runner_intersections",
            intersection_status,
            measured=measured_intersections,
        )
    elif kind == CONNECTING_ROD_CHECK_ID:
        scalar("bore_center_distance", "bore_center_distance_mm", None, "distance_tolerance_mm")
        scalar("big_end_bore_diameter", "big_end_bore_diameter_mm", None, "diameter_tolerance_mm")
        scalar(
            "small_end_bore_diameter", "small_end_bore_diameter_mm", None, "diameter_tolerance_mm"
        )
        exact("shank_section_profile", "section_type")
        measured_web = _finite(actual.get("minimum_web_thickness_mm"))
        target_web = _finite(expected.get("minimum_web_thickness_mm"))
        web_tolerance = _finite(expected.get("thickness_measurement_tolerance_mm"))
        web_status = (
            "not_attempted"
            if measured_web is None or target_web is None or web_tolerance is None
            else "verified_correct"
            if measured_web + web_tolerance >= target_web
            else "verified_wrong"
        )
        record(
            "minimum_web_thickness",
            web_status,
            minimum_expected_mm=target_web,
            measured_mm=measured_web,
            tolerance_mm=web_tolerance,
        )
    elif kind == SECTION_SYMMETRY_CHECK_ID:
        measured_symmetry = actual.get("longitudinal_mirror_symmetric")
        measured_asymmetry = _finite(actual.get("maximum_asymmetry_mm"))
        target_asymmetry = _finite(expected.get("maximum_asymmetry_mm"))
        tolerance = _finite(expected.get("symmetry_measurement_tolerance_mm"))
        if (
            not isinstance(measured_symmetry, bool)
            or measured_asymmetry is None
            or target_asymmetry is None
            or tolerance is None
        ):
            status = "not_attempted"
        else:
            status = (
                "verified_correct"
                if measured_symmetry and measured_asymmetry <= target_asymmetry + tolerance
                else "verified_wrong"
            )
        record(
            "longitudinal_mirror_symmetry",
            status,
            measured_symmetric=measured_symmetry,
            maximum_asymmetry_mm=measured_asymmetry,
        )
    elif kind == PUMP_VOLUTE_CHECK_ID:
        available_radius = _finite(actual.get("minimum_available_envelope_radius_mm"))
        target_diameter = _finite(expected.get("impeller_envelope_diameter_mm"))
        diameter_tolerance = _finite(expected.get("diameter_tolerance_mm"))
        target_radius = target_diameter / 2.0 if target_diameter is not None else None
        envelope_status = (
            "not_attempted"
            if available_radius is None or target_radius is None or diameter_tolerance is None
            else "verified_correct"
            if available_radius + diameter_tolerance / 2.0 >= target_radius
            else "verified_wrong"
        )
        record(
            "casing_accommodates_impeller_envelope",
            envelope_status,
            minimum_available_radius_mm=available_radius,
            required_radius_mm=target_radius,
            tolerance_mm=(diameter_tolerance / 2.0 if diameter_tolerance is not None else None),
        )
        scalar("outlet_throat_area", "outlet_throat_area_mm2", None, "area_tolerance_mm2")
        radii = _finite_sequence_values(actual.get("radius_by_wrap_angle_mm"))
        if radii is None or len(radii) < 2:
            growth_status = "not_attempted"
        else:
            growth_status = (
                "verified_correct"
                if all(second >= first for first, second in zip(radii[:-1], radii[1:], strict=True))
                else "verified_wrong"
            )
        record(
            "radius_by_wrap_angle",
            growth_status,
            measured_mm=list(radii) if radii is not None else None,
        )
        record(
            "monotonic_radius_growth",
            growth_status,
            expected=True,
            measured=growth_status == "verified_correct"
            if growth_status != "not_attempted"
            else None,
        )
        exact("cutwater_presence", "cutwater_present")
        scalar("cutwater_clearance", "cutwater_clearance_mm", None, "clearance_tolerance_mm")
    elif kind == CRANKSHAFT_CHECK_ID:
        exact("main_journal_count", "main_journal_count")
        exact("rod_journal_count", "rod_journal_count")
        sequence(
            "main_journal_diameters",
            "main_journal_diameter_mm",
            "main_journal_diameters_mm",
            "diameter_tolerance_mm",
        )
        sequence(
            "rod_journal_diameters",
            "rod_journal_diameter_mm",
            "rod_journal_diameters_mm",
            "diameter_tolerance_mm",
        )
        sequence(
            "crank_throw_offsets",
            "crank_throw_mm",
            "crank_throw_offsets_mm",
            "throw_tolerance_mm",
        )
        measured_phases = _finite_sequence_values(actual.get("rod_journal_phase_angles_deg"))
        expected_phases = _finite_sequence_values(expected.get("rod_journal_phase_angles_deg"))
        angular_tolerance = _finite(expected.get("angular_tolerance_deg"))
        if (
            measured_phases is None
            or expected_phases is None
            or len(measured_phases) != len(expected_phases)
            or angular_tolerance is None
        ):
            phase_status = "not_attempted"
        else:
            measured_relative = tuple(
                (value - measured_phases[0]) % 360.0 for value in measured_phases
            )
            expected_relative = tuple(
                (value - expected_phases[0]) % 360.0 for value in expected_phases
            )
            phase_status = (
                "verified_correct"
                if all(
                    abs((measured - target + 180.0) % 360.0 - 180.0) <= angular_tolerance
                    for measured, target in zip(measured_relative, expected_relative, strict=True)
                )
                else "verified_wrong"
            )
        record(
            "rod_journal_phase_angles",
            phase_status,
            expected_deg=list(expected_phases) if expected_phases is not None else None,
            measured_deg=list(measured_phases) if measured_phases is not None else None,
            allow_global_rotation=expected.get("allow_global_rotation") is True,
        )
        exact("counterweight_presence", "counterweights_present")
    elif kind == ACKNOWLEDGED_GAP_CHECK_ID:
        piston_evidence = actual.get("piston_brep_evidence")
        piston_methods = (
            piston_evidence.get("methods") if isinstance(piston_evidence, Mapping) else None
        )
        for assertion_id, required in expected.items():
            if assertion_id == "one_piece_construction":
                exact(assertion_id, assertion_id)
                continue
            if assertion_id in _PISTON_BREP_METHODS:
                measured = actual.get(assertion_id)
                method = (
                    piston_methods.get(assertion_id)
                    if isinstance(piston_methods, Mapping)
                    else _PISTON_BREP_METHODS[assertion_id]
                )
                if measured is None:
                    record(
                        assertion_id,
                        "not_verifiable",
                        expected=required,
                        measured=None,
                        method_class="no_available_metrology",
                        reason="contained BREP piston metrology returned no observation",
                    )
                    continue
                tolerance = (
                    DEFAULT_DIMENSION_TOLERANCE_MM
                    if assertion_id
                    in {
                        "piston_bore_diameter_mm",
                        "piston_wrist_pin_bore_diameter_mm",
                    }
                    else 0.0
                )
                measured_number = _finite(measured)
                required_number = _finite(required)
                if assertion_id in {
                    "piston_bore_diameter_mm",
                    "piston_wrist_pin_bore_diameter_mm",
                }:
                    assertion_status = _numeric_scalar_assertion_status(
                        measured_number,
                        required_number,
                        tolerance,
                    )
                else:
                    assertion_status = (
                        "verified_correct" if measured == required else "verified_wrong"
                    )
                record(
                    assertion_id,
                    assertion_status,
                    expected=required,
                    measured=measured,
                    tolerance=tolerance,
                    method=str(method),
                )
                continue
            if assertion_id in _ACKNOWLEDGED_BREP_METHODS:
                measured = actual.get(assertion_id)
                nested_evidence = actual.get("acknowledged_brep_evidence")
                evidence = (
                    nested_evidence.get(assertion_id)
                    if isinstance(nested_evidence, Mapping)
                    else None
                )
                if not isinstance(measured, bool):
                    record(
                        assertion_id,
                        "not_verifiable",
                        expected=required,
                        measured=None,
                        method_class="no_available_metrology",
                        reason=_ACKNOWLEDGED_BREP_UNAVAILABLE_REASONS[assertion_id],
                    )
                    continue
                record(
                    assertion_id,
                    "verified_correct" if measured == required else "verified_wrong",
                    expected=required,
                    measured=measured,
                    method=(
                        str(evidence.get("method"))
                        if isinstance(evidence, Mapping)
                        else _ACKNOWLEDGED_BREP_METHODS[assertion_id]
                    ),
                    evidence=dict(evidence) if isinstance(evidence, Mapping) else {},
                )
                continue
            if ":" in assertion_id:
                property_kind, _separator, property_value = assertion_id.partition(":")
                if property_value and property_kind in _SEMANTIC_PROPERTY_GAP_REASONS:
                    declaration_status, declaration_evidence = (
                        _declaration_evidence_for_semantic_assertion(assertion_id, actual)
                    )
                    record(
                        assertion_id,
                        declaration_status,
                        expected=required,
                        **declaration_evidence,
                    )
                    continue
            reason = _ACKNOWLEDGED_GAP_REASONS.get(assertion_id)
            if reason is None:
                raise VerificationContractError(
                    f"unsupported acknowledged requirement gap {assertion_id!r}"
                )
            record(
                assertion_id,
                "not_verifiable",
                expected=required,
                measured=None,
                method_class="no_available_metrology",
                reason=reason,
            )
    else:
        raise VerificationContractError(f"unsupported hard-part metrology kind {kind!r}")

    witness_verdicts = _validated_witness_assertion_verdicts(kind, actual)
    for assertion_id, verdict in witness_verdicts.items():
        assertion = assertions.get(assertion_id)
        if assertion is None:
            raise VerificationContractError(
                f"witness verdict references unevaluated assertion {assertion_id!r}"
            )
        witness_status = verdict["status"]
        assertion["witness_reason"] = verdict["reason"]
        assertion["witness_status"] = witness_status
        if witness_status != "verified_correct" or assertion["status"] == "verified_correct":
            assertion["method_class"] = _CERTIFIED_METHOD_CLASS
            assertion["status"] = witness_status

    final_statuses = [str(assertion["status"]) for assertion in assertions.values()]
    evaluated["assertions"] = assertions
    evaluated["method_classes"] = sorted(
        {str(assertion["method_class"]) for assertion in assertions.values()}
    )
    return (
        _aggregate_assertion_statuses(final_statuses),
        "hard-part claims evaluated with explicit per-assertion evidence methods",
        evaluated,
    )


def _validated_witness_assertion_verdicts(
    kind: str,
    actual: Mapping[str, Any],
) -> dict[str, dict[str, str]]:
    """Validate the fail-closed transport contract for witness-backed claims.

    Measurement transport returns one family observation shared by grouped check
    kinds, so verdicts are nested by check ID and assertion ID.  Every leaf has
    exactly ``status``, ``reason``, and ``method_class``.  Evidence outcomes — a
    missing or mismatched witness, inadmissible replay, inadequate sampling, or
    failed incidence — must return through this mapping and must not raise a
    measurement-unavailable exception.  Only infrastructure failures such as
    cancellation, deadline expiry, or an unreadable STEP may unwind measurement.
    """

    raw_by_check = actual.get("witness_assertion_verdicts_by_check")
    if raw_by_check is None:
        return {}
    if (
        not isinstance(raw_by_check, Mapping)
        or any(not isinstance(check_id, str) for check_id in raw_by_check)
        or set(raw_by_check) - set(_WITNESS_ASSERTION_IDS_BY_KIND)
    ):
        raise VerificationContractError(
            "witness assertion verdicts exceed the verifier-owned sufficiency map"
        )
    validated_by_check: dict[str, dict[str, dict[str, str]]] = {}
    for check_id, raw in raw_by_check.items():
        allowed = _WITNESS_ASSERTION_IDS_BY_KIND[check_id]
        if not isinstance(raw, Mapping) or set(raw) - allowed:
            raise VerificationContractError(
                "witness assertion verdicts exceed the verifier-owned sufficiency map"
            )
        validated: dict[str, dict[str, str]] = {}
        for assertion_id, value in raw.items():
            if (
                not isinstance(assertion_id, str)
                or not isinstance(value, Mapping)
                or set(value) != {"method_class", "reason", "status"}
                or value.get("method_class") != _CERTIFIED_METHOD_CLASS
                or value.get("status")
                not in {"verified_correct", "verified_wrong", "not_verifiable"}
                or not isinstance(value.get("reason"), str)
                or not str(value.get("reason")).strip()
                or len(str(value.get("reason")).encode("utf-8")) > 1_000
            ):
                raise VerificationContractError(
                    "witness assertion verdict has an invalid verifier-owned shape"
                )
            validated[assertion_id] = {
                "method_class": _CERTIFIED_METHOD_CLASS,
                "reason": str(value["reason"]).strip(),
                "status": str(value["status"]),
            }
        validated_by_check[check_id] = validated
    return validated_by_check.get(kind, {})


def _radial_blade_pattern_status(
    expected: Mapping[str, Any], actual: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    evaluated = dict(actual)
    blade_count = _finite(actual.get("blade_count"))
    expected_count = _finite(expected.get("blade_count"))
    assertions: dict[str, dict[str, Any]] = {}
    count_status = (
        "verified_correct"
        if blade_count is not None and expected_count is not None and blade_count == expected_count
        else "verified_wrong"
    )
    assertions["blade_count"] = {
        "expected": int(expected_count) if expected_count is not None else None,
        "measured": int(blade_count) if blade_count is not None else None,
        "status": count_status,
    }

    required_statuses = [count_status]
    if "sweep_deg" in expected:
        sweep = _finite(actual.get("median_sweep_deg"))
        target = _finite(expected.get("sweep_deg"))
        tolerance = _finite(expected.get("sweep_tolerance_deg"))
        sweep_status = (
            "verified_correct"
            if sweep is not None
            and target is not None
            and tolerance is not None
            and tolerance >= 0.0
            and abs(abs(sweep) - target) <= tolerance
            else "verified_wrong"
        )
        assertions["sweep_magnitude"] = {
            "expected_deg": target,
            "measured_deg": sweep,
            "status": sweep_status,
            "tolerance_deg": tolerance,
        }
        required_statuses.append(sweep_status)

    if expected.get("rotation_sense") == "backward":
        direction = expected.get("rotation_direction")
        measured_sweep = _finite(actual.get("median_sweep_deg"))
        direction_sign = (
            {
                "clockwise": -1,
                "cw": -1,
                "counter-clockwise": 1,
                "counterclockwise": 1,
                "anticlockwise": 1,
                "anti-clockwise": 1,
                "ccw": 1,
            }.get(direction)
            if isinstance(direction, str)
            else None
        )
        if direction_sign is None:
            sense_status = "not_verifiable"
        elif measured_sweep is None or abs(measured_sweep) <= 1.0e-9:
            sense_status = "verified_wrong"
        else:
            sense_status = (
                "verified_correct"
                if math.copysign(1.0, measured_sweep) == -direction_sign
                else "verified_wrong"
            )
        assertions["rotation_sense"] = {
            "expected": "backward",
            "rotation_direction": direction,
            "status": sense_status,
        }
        required_statuses.append(sense_status)

    evaluated["assertions"] = assertions
    return (
        _aggregate_assertion_statuses(required_statuses),
        "radial blade count and sweep evaluated from one shared section observation",
        evaluated,
    )


def _hole_pattern_status(
    expected: Mapping[str, Any], actual: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    evaluated = dict(actual)
    assertions: dict[str, dict[str, Any]] = {}
    required_statuses: list[str] = []

    measured_count = _finite(actual.get("hole_count"))
    expected_count = _finite(expected.get("hole_count"))
    if expected_count is not None:
        if measured_count is None:
            count_status = "not_attempted"
        else:
            count_status = (
                "verified_correct" if measured_count == expected_count else "verified_wrong"
            )
        assertions["hole_count"] = {
            "expected": int(expected_count),
            "measured": int(measured_count) if measured_count is not None else None,
            "status": count_status,
        }
        required_statuses.append(count_status)
    elif expected.get("evenly_spaced") is True:
        assertions["hole_count"] = {
            "expected": None,
            "measured": int(measured_count) if measured_count is not None else None,
            "status": "not_verifiable",
        }
        required_statuses.append("not_verifiable")

    if "hole_diameter_mm" in expected:
        target = _finite(expected.get("hole_diameter_mm"))
        tolerance = _finite(expected.get("diameter_tolerance_mm"))
        raw_diameters = actual.get("diameters_mm")
        diameters = (
            tuple(_finite(value) for value in raw_diameters)
            if isinstance(raw_diameters, Sequence) and not isinstance(raw_diameters, (str, bytes))
            else ()
        )
        valid_diameters = tuple(value for value in diameters if value is not None)
        if (
            not valid_diameters
            or len(valid_diameters) != len(diameters)
            or target is None
            or tolerance is None
            or tolerance < 0.0
        ):
            diameter_status = "not_attempted"
        else:
            diameter_status = (
                "verified_correct"
                if all(abs(value - target) <= tolerance for value in valid_diameters)
                else "verified_wrong"
            )
        assertions["hole_diameter"] = {
            "expected_mm": target,
            "measured_mm": list(valid_diameters),
            "status": diameter_status,
            "tolerance_mm": tolerance,
        }
        required_statuses.append(diameter_status)

    if "rectangular_spacing_mm" in expected:
        target_spacing = expected.get("rectangular_spacing_mm")
        actual_spacing = actual.get("rectangular_spacing_mm")
        tolerance = _finite(expected.get("spacing_tolerance_mm"))
        target_values = _finite_pair(target_spacing)
        actual_values = _finite_pair(actual_spacing)
        if target_values is None or actual_values is None or tolerance is None:
            spacing_status = "not_attempted"
        else:
            spacing_status = (
                "verified_correct"
                if all(
                    abs(measured - target) <= tolerance
                    for measured, target in zip(
                        sorted(actual_values),
                        sorted(target_values),
                        strict=True,
                    )
                )
                else "verified_wrong"
            )
        assertions["rectangular_spacing"] = {
            "expected_mm": list(target_values) if target_values is not None else None,
            "measured_mm": list(actual_values) if actual_values is not None else None,
            "status": spacing_status,
            "tolerance_mm": tolerance,
        }
        required_statuses.append(spacing_status)

    if "bolt_circle_diameter_mm" in expected:
        target = _finite(expected.get("bolt_circle_diameter_mm"))
        measured = _finite(actual.get("bolt_circle_diameter_mm"))
        radial_deviation = _finite(actual.get("maximum_bolt_radius_deviation_mm"))
        tolerance = _finite(expected.get("pattern_tolerance_mm"))
        if target is None or measured is None or radial_deviation is None or tolerance is None:
            bolt_circle_status = "not_attempted"
        else:
            bolt_circle_status = (
                "verified_correct"
                if abs(measured - target) <= tolerance and radial_deviation <= tolerance
                else "verified_wrong"
            )
        assertions["bolt_circle_diameter"] = {
            "expected_mm": target,
            "measured_mm": measured,
            "maximum_radius_deviation_mm": radial_deviation,
            "status": bolt_circle_status,
            "tolerance_mm": tolerance,
        }
        required_statuses.append(bolt_circle_status)

    if expected.get("evenly_spaced") is True:
        angular_deviation = _finite(actual.get("maximum_angular_spacing_deviation_deg"))
        tolerance = _finite(expected.get("angular_tolerance_deg"))
        if expected_count is None:
            even_status = "not_verifiable"
        elif angular_deviation is None or tolerance is None:
            even_status = "not_attempted"
        else:
            even_status = "verified_correct" if angular_deviation <= tolerance else "verified_wrong"
        assertions["pattern_evenness"] = {
            "maximum_deviation_deg": angular_deviation,
            "status": even_status,
            "tolerance_deg": tolerance,
        }
        required_statuses.append(even_status)

    evaluated["assertions"] = assertions
    return (
        _aggregate_assertion_statuses(required_statuses),
        "hole count, diameter, and pattern geometry evaluated from one shared observation",
        evaluated,
    )


def _stepped_profile_status(
    expected: Mapping[str, Any], actual: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    evaluated = dict(actual)
    assertions: dict[str, dict[str, Any]] = {}
    required_statuses: list[str] = []
    expected_diameters = _finite_sequence_values(expected.get("step_diameters_mm"))
    expected_lengths = _finite_sequence_values(expected.get("step_lengths_mm"))
    actual_diameters = _finite_sequence_values(actual.get("step_diameters_mm"))
    actual_lengths = _finite_sequence_values(actual.get("step_lengths_mm"))
    diameter_tolerance = _finite(expected.get("diameter_tolerance_mm"))
    length_tolerance = _finite(expected.get("length_tolerance_mm"))

    orientation = "forward"
    if expected.get("allow_reversed_order") is True:
        forward_error = _stepped_sequence_error(
            expected_diameters,
            actual_diameters,
        ) + _stepped_sequence_error(expected_lengths, actual_lengths)
        reverse_error = _stepped_sequence_error(
            expected_diameters,
            tuple(reversed(actual_diameters)) if actual_diameters is not None else None,
        ) + _stepped_sequence_error(
            expected_lengths,
            tuple(reversed(actual_lengths)) if actual_lengths is not None else None,
        )
        if reverse_error < forward_error:
            orientation = "reversed"
    oriented_diameters = (
        tuple(reversed(actual_diameters))
        if orientation == "reversed" and actual_diameters is not None
        else actual_diameters
    )
    oriented_lengths = (
        tuple(reversed(actual_lengths))
        if orientation == "reversed" and actual_lengths is not None
        else actual_lengths
    )

    if expected_diameters is not None:
        diameter_status = _stepped_sequence_status(
            expected_diameters,
            oriented_diameters,
            diameter_tolerance,
        )
        assertions["step_diameters"] = {
            "expected_mm": list(expected_diameters),
            "measured_mm": (list(actual_diameters) if actual_diameters is not None else None),
            "matched_orientation": orientation,
            "status": diameter_status,
            "tolerance_mm": diameter_tolerance,
        }
        required_statuses.append(diameter_status)
    if expected_lengths is not None:
        length_status = _stepped_sequence_status(
            expected_lengths,
            oriented_lengths,
            length_tolerance,
        )
        assertions["step_lengths"] = {
            "expected_mm": list(expected_lengths),
            "measured_mm": list(actual_lengths) if actual_lengths is not None else None,
            "matched_orientation": orientation,
            "status": length_status,
            "tolerance_mm": length_tolerance,
        }
        required_statuses.append(length_status)
    if "total_length_mm" in expected:
        target = _finite(expected.get("total_length_mm"))
        measured = _finite(actual.get("total_length_mm"))
        if target is None or measured is None or length_tolerance is None:
            total_status = "not_attempted"
        else:
            total_status = (
                "verified_correct"
                if abs(measured - target) <= length_tolerance
                else "verified_wrong"
            )
        assertions["total_length"] = {
            "expected_mm": target,
            "measured_mm": measured,
            "status": total_status,
            "tolerance_mm": length_tolerance,
        }
        required_statuses.append(total_status)
    if "bore_diameter_mm" in expected:
        target = _finite(expected.get("bore_diameter_mm"))
        measured = _finite(actual.get("bore_diameter_mm"))
        bore_present = actual.get("bore_present")
        if bore_present is False:
            bore_status = "verified_wrong"
        elif target is None or measured is None or diameter_tolerance is None:
            bore_status = "not_attempted"
        else:
            bore_status = (
                "verified_correct"
                if abs(measured - target) <= diameter_tolerance
                else "verified_wrong"
            )
        assertions["bore_diameter"] = {
            "expected_mm": target,
            "measured_mm": measured,
            "status": bore_status,
            "tolerance_mm": diameter_tolerance,
        }
        required_statuses.append(bore_status)
    if "bore_through" in expected:
        target = expected.get("bore_through")
        measured = actual.get("bore_through")
        bore_present = actual.get("bore_present")
        if bore_present is False:
            through_status = "verified_wrong"
        elif not isinstance(target, bool) or not isinstance(measured, bool):
            through_status = "not_attempted"
        else:
            through_status = "verified_correct" if measured is target else "verified_wrong"
        assertions["bore_throughness"] = {
            "expected": target,
            "measured": measured if isinstance(measured, bool) else None,
            "status": through_status,
        }
        required_statuses.append(through_status)

    evaluated["assertions"] = assertions
    return (
        _aggregate_assertion_statuses(required_statuses),
        "stepped profile, total length, and bore evaluated from one axial observation",
        evaluated,
    )


def _orthogonal_bracket_status(
    expected: Mapping[str, Any], actual: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    evaluated = dict(actual)
    assertions: dict[str, dict[str, Any]] = {}
    required_statuses: list[str] = []
    dimension_tolerance = _finite(expected.get("dimension_tolerance_mm"))
    angle_tolerance = _finite(expected.get("angle_tolerance_deg"))

    for assertion_id, fields in (
        ("base_geometry", ("length_mm", "width_mm", "thickness_mm")),
        ("flange_geometry", ("width_mm", "height_mm", "thickness_mm")),
    ):
        expected_key = "base" if assertion_id == "base_geometry" else "flange"
        expected_values = expected.get(expected_key)
        measured_values = actual.get(expected_key)
        component_statuses: dict[str, str] = {}
        for field in fields:
            target = (
                _finite(expected_values.get(field))
                if isinstance(expected_values, Mapping)
                else None
            )
            measured = (
                _finite(measured_values.get(field))
                if isinstance(measured_values, Mapping)
                else None
            )
            if (
                target is None
                or measured is None
                or dimension_tolerance is None
                or dimension_tolerance < 0.0
            ):
                component_statuses[field] = "not_attempted"
            else:
                component_statuses[field] = (
                    "verified_correct"
                    if abs(measured - target) <= dimension_tolerance
                    else "verified_wrong"
                )
        status = _aggregate_assertion_statuses(tuple(component_statuses.values()))
        assertions[assertion_id] = {
            "expected_mm": (
                dict(expected_values) if isinstance(expected_values, Mapping) else None
            ),
            "measured_mm": (
                dict(measured_values) if isinstance(measured_values, Mapping) else None
            ),
            "component_statuses": component_statuses,
            "status": status,
            "tolerance_mm": dimension_tolerance,
        }
        required_statuses.append(status)

    expected_joint = expected.get("joint")
    measured_joint = actual.get("joint")
    expected_one_piece = (
        expected_joint.get("one_piece") if isinstance(expected_joint, Mapping) else None
    )
    measured_one_piece = (
        measured_joint.get("one_piece") if isinstance(measured_joint, Mapping) else None
    )
    if not isinstance(expected_one_piece, bool) or not isinstance(measured_one_piece, bool):
        one_piece_status = "not_attempted"
    else:
        one_piece_status = (
            "verified_correct" if measured_one_piece is expected_one_piece else "verified_wrong"
        )
    target_angle = (
        _finite(expected_joint.get("angle_deg")) if isinstance(expected_joint, Mapping) else None
    )
    measured_angle = (
        _finite(measured_joint.get("angle_deg")) if isinstance(measured_joint, Mapping) else None
    )
    if (
        target_angle is None
        or measured_angle is None
        or angle_tolerance is None
        or angle_tolerance < 0.0
    ):
        angle_status = "not_attempted"
    else:
        angle_status = (
            "verified_correct"
            if abs(measured_angle - target_angle) <= angle_tolerance
            else "verified_wrong"
        )
    joint_status = _aggregate_assertion_statuses((one_piece_status, angle_status))
    assertions["joint"] = {
        "expected": dict(expected_joint) if isinstance(expected_joint, Mapping) else None,
        "measured": dict(measured_joint) if isinstance(measured_joint, Mapping) else None,
        "component_statuses": {
            "one_piece": one_piece_status,
            "perpendicularity": angle_status,
        },
        "status": joint_status,
        "tolerance_deg": angle_tolerance,
    }
    required_statuses.append(joint_status)

    for assertion_id, expected_key in (
        ("base_hole_pattern", "base_holes"),
        ("flange_hole_pattern", "flange_holes"),
    ):
        expected_values = expected.get(expected_key)
        measured_values = actual.get(expected_key)
        target_count = (
            _finite(expected_values.get("hole_count"))
            if isinstance(expected_values, Mapping)
            else None
        )
        measured_count = (
            _finite(measured_values.get("hole_count"))
            if isinstance(measured_values, Mapping)
            else None
        )
        if target_count is None or measured_count is None:
            count_status = "not_attempted"
        else:
            count_status = (
                "verified_correct" if measured_count == target_count else "verified_wrong"
            )

        target_diameter = (
            _finite(expected_values.get("hole_diameter_mm"))
            if isinstance(expected_values, Mapping)
            else None
        )
        measured_diameters = (
            _finite_sequence_values(measured_values.get("diameters_mm"))
            if isinstance(measured_values, Mapping)
            else None
        )
        if (
            target_diameter is None
            or measured_diameters is None
            or dimension_tolerance is None
            or dimension_tolerance < 0.0
        ):
            diameter_status = "not_attempted"
        else:
            diameter_status = (
                "verified_correct"
                if all(
                    abs(value - target_diameter) <= dimension_tolerance
                    for value in measured_diameters
                )
                else "verified_wrong"
            )

        target_spacing = (
            _finite(expected_values.get("spacing_mm"))
            if isinstance(expected_values, Mapping)
            else None
        )
        measured_spacing = (
            _finite(measured_values.get("spacing_mm"))
            if isinstance(measured_values, Mapping)
            else None
        )
        if (
            target_spacing is None
            or measured_spacing is None
            or dimension_tolerance is None
            or dimension_tolerance < 0.0
        ):
            spacing_status = "not_attempted"
        else:
            spacing_status = (
                "verified_correct"
                if abs(measured_spacing - target_spacing) <= dimension_tolerance
                else "verified_wrong"
            )
        status = _aggregate_assertion_statuses((count_status, diameter_status, spacing_status))
        assertions[assertion_id] = {
            "expected": (dict(expected_values) if isinstance(expected_values, Mapping) else None),
            "measured": (dict(measured_values) if isinstance(measured_values, Mapping) else None),
            "component_statuses": {
                "hole_count": count_status,
                "hole_diameter": diameter_status,
                "linear_spacing": spacing_status,
            },
            "status": status,
            "tolerance_mm": dimension_tolerance,
        }
        required_statuses.append(status)

    evaluated["assertions"] = assertions
    return (
        _aggregate_assertion_statuses(required_statuses),
        "orthogonal plate geometry, joint topology, and plane-scoped holes evaluated from one shared observation",
        evaluated,
    )


def _open_top_enclosure_status(
    expected: Mapping[str, Any], actual: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    evaluated = dict(actual)
    assertions: dict[str, dict[str, Any]] = {}
    required_statuses: list[str] = []
    tolerance = _finite(expected.get("tolerance_mm"))

    side_thicknesses = _finite_sequence_values(actual.get("side_thicknesses_mm"))
    target_wall = _finite(expected.get("wall_thickness_mm"))
    wall_status = _numeric_sequence_assertion_status(
        side_thicknesses,
        target_wall,
        tolerance,
    )
    assertions["wall_thickness"] = {
        "expected_mm": target_wall,
        "measured_mm": (list(side_thicknesses) if side_thicknesses is not None else None),
        "status": wall_status,
        "tolerance_mm": tolerance,
    }
    required_statuses.append(wall_status)

    bottom_thickness = _finite(actual.get("bottom_thickness_mm"))
    target_bottom = _finite(expected.get("bottom_thickness_mm"))
    bottom_status = _numeric_scalar_assertion_status(
        bottom_thickness,
        target_bottom,
        tolerance,
    )
    assertions["bottom_thickness"] = {
        "expected_mm": target_bottom,
        "measured_mm": bottom_thickness,
        "status": bottom_status,
        "tolerance_mm": tolerance,
    }
    required_statuses.append(bottom_status)

    target_open = expected.get("open_top")
    measured_open = actual.get("open_top")
    if not isinstance(target_open, bool) or not isinstance(measured_open, bool):
        open_status = "not_attempted"
    else:
        open_status = "verified_correct" if measured_open is target_open else "verified_wrong"
    assertions["open_top"] = {
        "expected": target_open if isinstance(target_open, bool) else None,
        "measured": measured_open if isinstance(measured_open, bool) else None,
        "status": open_status,
        "topology_evidence": actual.get("topology_evidence"),
    }
    required_statuses.append(open_status)

    boss_count = _finite(actual.get("boss_count"))
    target_count = _finite(expected.get("boss_count"))
    if boss_count is None or target_count is None:
        count_status = "not_attempted"
    else:
        count_status = "verified_correct" if boss_count == target_count else "verified_wrong"
    assertions["boss_count"] = {
        "expected": int(target_count) if target_count is not None else None,
        "measured": int(boss_count) if boss_count is not None else None,
        "status": count_status,
    }
    required_statuses.append(count_status)

    for assertion_id, actual_key, expected_key in (
        ("boss_diameter", "boss_diameters_mm", "boss_diameter_mm"),
        ("boss_height", "boss_heights_mm", "boss_height_mm"),
        ("pilot_diameter", "pilot_diameters_mm", "pilot_diameter_mm"),
    ):
        measured_values = _finite_sequence_values(actual.get(actual_key))
        target = _finite(expected.get(expected_key))
        status = _numeric_sequence_assertion_status(
            measured_values,
            target,
            tolerance,
        )
        assertions[assertion_id] = {
            "expected_mm": target,
            "measured_mm": (list(measured_values) if measured_values is not None else None),
            "status": status,
            "tolerance_mm": tolerance,
        }
        required_statuses.append(status)

    pilot_depths = _finite_sequence_values(actual.get("pilot_depths_mm"))
    target_depth = _finite(expected.get("pilot_depth_mm"))
    depth_status = _numeric_sequence_assertion_status(
        pilot_depths,
        target_depth,
        tolerance,
    )
    raw_blind = actual.get("pilot_blind")
    blind_values = (
        tuple(raw_blind)
        if isinstance(raw_blind, Sequence)
        and not isinstance(raw_blind, (str, bytes))
        and raw_blind
        and all(isinstance(value, bool) for value in raw_blind)
        else None
    )
    target_blind = expected.get("pilot_blind")
    if blind_values is None or not isinstance(target_blind, bool):
        blind_status = "not_attempted"
    else:
        blind_status = (
            "verified_correct"
            if all(value is target_blind for value in blind_values)
            else "verified_wrong"
        )
    pilot_count = _finite(actual.get("pilot_count"))
    if pilot_count is None or target_count is None:
        pilot_count_status = "not_attempted"
    else:
        pilot_count_status = "verified_correct" if pilot_count == target_count else "verified_wrong"
    pilot_depth_status = _aggregate_assertion_statuses(
        (depth_status, blind_status, pilot_count_status)
    )
    assertions["pilot_depth"] = {
        "expected_mm": target_depth,
        "measured_mm": list(pilot_depths) if pilot_depths is not None else None,
        "expected_blind": target_blind if isinstance(target_blind, bool) else None,
        "measured_blind": list(blind_values) if blind_values is not None else None,
        "measured_pilot_count": (int(pilot_count) if pilot_count is not None else None),
        "component_statuses": {
            "depth": depth_status,
            "blind_topology": blind_status,
            "pilot_count": pilot_count_status,
        },
        "status": pilot_depth_status,
        "tolerance_mm": tolerance,
    }
    required_statuses.append(pilot_depth_status)

    evaluated["assertions"] = assertions
    return (
        _aggregate_assertion_statuses(required_statuses),
        "enclosure wall, bottom, top-opening, boss, and blind-pilot topology evaluated from one shared observation",
        evaluated,
    )


def _radial_impeller_status(
    expected: Mapping[str, Any], actual: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    evaluated = dict(actual)
    assertions: dict[str, dict[str, Any]] = {}
    required_statuses: list[str] = []
    tolerance = _finite(expected.get("tolerance_mm"))
    angular_tolerance = _finite(expected.get("angular_tolerance_deg"))

    for assertion_id, expected_key, actual_key in (
        ("outside_diameter", "outside_diameter_mm", "back_plate_outside_diameter_mm"),
        ("thickness", "back_plate_thickness_mm", "back_plate_thickness_mm"),
        ("hub_diameter", "hub_diameter_mm", "hub_diameter_mm"),
        ("hub_height", "hub_height_mm", "hub_height_mm"),
    ):
        target = _finite(expected.get(expected_key))
        measured = _finite(actual.get(actual_key))
        status = _numeric_scalar_assertion_status(measured, target, tolerance)
        assertions[assertion_id] = {
            "expected_mm": target,
            "measured_mm": measured,
            "status": status,
            "tolerance_mm": tolerance,
        }
        required_statuses.append(status)

    target_bore = _finite(expected.get("bore_diameter_mm"))
    measured_bore = _finite(actual.get("bore_diameter_mm"))
    diameter_status = _numeric_scalar_assertion_status(
        measured_bore,
        target_bore,
        tolerance,
    )
    target_through = expected.get("bore_through")
    measured_through = actual.get("bore_through")
    if not isinstance(target_through, bool) or not isinstance(measured_through, bool):
        through_status = "not_attempted"
    else:
        through_status = (
            "verified_correct" if measured_through is target_through else "verified_wrong"
        )
    bore_status = _aggregate_assertion_statuses((diameter_status, through_status))
    assertions["bore_diameter"] = {
        "expected_mm": target_bore,
        "measured_mm": measured_bore,
        "expected_through": (target_through if isinstance(target_through, bool) else None),
        "measured_through": (measured_through if isinstance(measured_through, bool) else None),
        "component_statuses": {
            "diameter": diameter_status,
            "through_topology": through_status,
        },
        "status": bore_status,
        "tolerance_mm": tolerance,
    }
    required_statuses.append(bore_status)

    target_count = _finite(expected.get("blade_count"))
    measured_count = _finite(actual.get("blade_count"))
    if target_count is None or measured_count is None:
        count_status = "not_attempted"
    else:
        count_status = "verified_correct" if measured_count == target_count else "verified_wrong"
    assertions["blade_count"] = {
        "expected": int(target_count) if target_count is not None else None,
        "measured": int(measured_count) if measured_count is not None else None,
        "status": count_status,
    }
    required_statuses.append(count_status)

    target_spacing = _finite(expected.get("angular_spacing_deg"))
    measured_spacings = _finite_sequence_values(actual.get("angular_spacings_deg"))
    spacing_status = _numeric_sequence_assertion_status(
        measured_spacings,
        target_spacing,
        angular_tolerance,
    )
    assertions["angular_spacing"] = {
        "expected_deg": target_spacing,
        "measured_deg": (list(measured_spacings) if measured_spacings is not None else None),
        "status": spacing_status,
        "tolerance_deg": angular_tolerance,
    }
    required_statuses.append(spacing_status)

    target_blade_thickness = _finite(expected.get("blade_thickness_mm"))
    blade_thicknesses = _finite_sequence_values(actual.get("blade_thicknesses_mm"))
    blade_thickness_status = _numeric_sequence_assertion_status(
        blade_thicknesses,
        target_blade_thickness,
        tolerance,
    )
    assertions["blade_thickness"] = {
        "expected_mm": target_blade_thickness,
        "measured_mm": (list(blade_thicknesses) if blade_thicknesses is not None else None),
        "status": blade_thickness_status,
        "tolerance_mm": tolerance,
    }
    required_statuses.append(blade_thickness_status)

    target_inner = _finite(expected.get("inner_radius_mm"))
    target_outer = _finite(expected.get("outer_radius_mm"))
    inner_radii = _finite_sequence_values(actual.get("inner_radii_mm"))
    outer_radii = _finite_sequence_values(actual.get("outer_radii_mm"))
    inner_status = _numeric_sequence_assertion_status(
        inner_radii,
        target_inner,
        tolerance,
    )
    outer_status = _numeric_sequence_assertion_status(
        outer_radii,
        target_outer,
        tolerance,
    )
    radial_span_status = _aggregate_assertion_statuses((inner_status, outer_status))
    assertions["radial_span"] = {
        "expected_mm": {"inner": target_inner, "outer": target_outer},
        "measured_mm": {
            "inner": list(inner_radii) if inner_radii is not None else None,
            "outer": list(outer_radii) if outer_radii is not None else None,
        },
        "component_statuses": {"inner_radius": inner_status, "outer_radius": outer_status},
        "status": radial_span_status,
        "tolerance_mm": tolerance,
    }
    required_statuses.append(radial_span_status)

    target_blade_height = _finite(expected.get("blade_height_mm"))
    measured_blade_height = _finite(actual.get("blade_height_mm"))
    height_status = _numeric_scalar_assertion_status(
        measured_blade_height,
        target_blade_height,
        tolerance,
    )
    target_composition = expected.get("blades_on_front_face")
    measured_composition = actual.get("blades_on_front_face")
    if not isinstance(target_composition, bool) or not isinstance(measured_composition, bool):
        composition_status = "not_attempted"
    else:
        composition_status = (
            "verified_correct" if measured_composition is target_composition else "verified_wrong"
        )
    blade_height_status = _aggregate_assertion_statuses((height_status, composition_status))
    assertions["blade_height"] = {
        "expected_mm": target_blade_height,
        "measured_mm": measured_blade_height,
        "expected_on_front_face": (
            target_composition if isinstance(target_composition, bool) else None
        ),
        "measured_on_front_face": (
            measured_composition if isinstance(measured_composition, bool) else None
        ),
        "component_statuses": {
            "height": height_status,
            "axial_composition": composition_status,
        },
        "status": blade_height_status,
        "tolerance_mm": tolerance,
    }
    required_statuses.append(blade_height_status)

    evaluated["assertions"] = assertions
    return (
        _aggregate_assertion_statuses(required_statuses),
        "impeller plate, hub, through-bore, and blade geometry evaluated from one axial observation",
        evaluated,
    )


def _numeric_scalar_assertion_status(
    measured: float | None,
    target: float | None,
    tolerance: float | None,
) -> str:
    if measured is None or target is None or tolerance is None or tolerance < 0.0:
        return "not_attempted"
    return "verified_correct" if abs(measured - target) <= tolerance else "verified_wrong"


def _numeric_sequence_assertion_status(
    measured: tuple[float, ...] | None,
    target: float | None,
    tolerance: float | None,
) -> str:
    if measured is None or target is None or tolerance is None or tolerance < 0.0:
        return "not_attempted"
    return (
        "verified_correct"
        if all(abs(value - target) <= tolerance for value in measured)
        else "verified_wrong"
    )


def _finite_sequence_values(value: object) -> tuple[float, ...] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        return None
    result = tuple(_finite(item) for item in value)
    if any(item is None for item in result):
        return None
    return result  # type: ignore[return-value]


def _stepped_sequence_error(
    expected: tuple[float, ...] | None,
    measured: tuple[float, ...] | None,
) -> float:
    if expected is None:
        return 0.0
    if measured is None or len(expected) != len(measured):
        return math.inf
    return sum(abs(left - right) for left, right in zip(expected, measured, strict=True))


def _stepped_sequence_status(
    expected: tuple[float, ...],
    measured: tuple[float, ...] | None,
    tolerance: float | None,
) -> str:
    if measured is None or tolerance is None or tolerance < 0.0:
        return "not_attempted"
    if len(expected) != len(measured):
        return "verified_wrong"
    return (
        "verified_correct"
        if all(
            abs(left - right) <= tolerance for left, right in zip(expected, measured, strict=True)
        )
        else "verified_wrong"
    )


def _aggregate_assertion_statuses(statuses: Sequence[str]) -> str:
    if "verified_wrong" in statuses:
        return "verified_wrong"
    if "not_attempted" in statuses:
        return "not_attempted"
    if "not_verifiable" in statuses:
        return "not_verifiable"
    return "verified_correct"


def _finite_pair(value: object) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 2:
        return None
    pair = tuple(_finite(item) for item in value)
    if any(item is None for item in pair):
        return None
    return pair  # type: ignore[return-value]


def _measurement_pass(
    requirement: CheckRequirement, actual: Mapping[str, Any], method: str
) -> tuple[bool, str, tuple[float, float, float] | None]:
    check_kind = requirement.kind
    expected = requirement.expected
    tolerance = _expected_tolerance(expected)
    if check_kind in {"bounding_box", "overall_envelope"}:
        actual_size = _first_present(actual, "size_mm", "dimensions_mm", "bbox_size_mm")
        if actual_size is None and all(key in actual for key in ("x_mm", "y_mm", "z_mm")):
            actual_size = [actual["x_mm"], actual["y_mm"], actual["z_mm"]]
        passed = _matches_numeric_expectation(actual_size, expected.get("size_mm"), tolerance)
        return passed, "overall envelope measured from the solid bounding box", None
    if check_kind == ARTIFACT_INTEGRITY_CHECK_ID:
        solid_count = _finite(actual.get("solid_count"))
        volume = _finite(actual.get("volume_mm3"))
        minimum_solid_count = _finite(expected.get("minimum_solid_count"))
        maximum_solid_count = _finite(expected.get("maximum_solid_count"))
        minimum_volume = _finite(expected.get("minimum_volume_mm3"))
        passed = (
            actual.get("is_valid") is expected.get("require_valid")
            and actual.get("watertight") is expected.get("require_watertight")
            and solid_count is not None
            and minimum_solid_count is not None
            and solid_count + 1e-9 >= minimum_solid_count
            and (maximum_solid_count is None or solid_count <= maximum_solid_count + 1e-9)
            and volume is not None
            and minimum_volume is not None
            and volume > minimum_volume
        )
        # The artifact path re-reads an independent STEP plus canonical STL; the
        # kernel path measures the executed BRep solid set directly.  Do not
        # advertise independent-STEP provenance the measurement did not perform.
        if method == "opencascade_brep_solid_integrity":
            return (
                passed,
                "executed BRep solid validity and solid-count integrity verified",
                None,
            )
        return (
            passed,
            "independent STEP validity and canonical STL watertightness verified",
            None,
        )
    if check_kind == "boss_spacing" or (
        "x_mm" in expected and "y_mm" in expected and "diameter_mm" not in expected
    ):
        passed = _near(actual.get("x_mm"), expected.get("x_mm"), tolerance) and _near(
            actual.get("y_mm"), expected.get("y_mm"), tolerance
        )
        return passed, "boss spacing measured from kernel centers", None
    if check_kind == "diameter":
        diameter = _first_present(actual, "diameter_mm", "diameters_mm")
        passed = _matches_numeric_expectation(diameter, expected.get("diameter_mm"), tolerance)
        return passed, "cutout diameter measured from cylindrical faces", None
    if check_kind == "cutout_size":
        passed = _near(actual.get("width_mm"), expected.get("width_mm"), tolerance) and _near(
            actual.get("height_mm"), expected.get("height_mm"), tolerance
        )
        return passed, "cutout width and height measured from its local void", None
    if check_kind in {"m3_hole_spacing", "hole_diameter", "hole_spacing"}:
        passed = True
        compared = False
        minimum_count = expected.get("minimum_count")
        if minimum_count is not None and check_kind != "hole_spacing":
            count = _finite(_first_present(actual, "count", "hole_count"))
            required_count = _finite(minimum_count)
            passed = (
                passed
                and count is not None
                and required_count is not None
                and count + 1e-9 >= required_count
            )
            compared = True
        if "diameter_mm" in expected and check_kind != "hole_spacing":
            diameter = _first_present(actual, "diameter_mm", "diameters_mm")
            passed = passed and _matches_numeric_expectation(
                diameter, expected.get("diameter_mm"), tolerance
            )
            compared = True
        if "spacing_mm" in expected and check_kind != "hole_diameter":
            spacing = _first_present(actual, "spacing_mm", "spacings_mm")
            passed = passed and _matches_numeric_expectation(
                spacing, expected.get("spacing_mm"), tolerance
            )
            compared = True
        if check_kind == "m3_hole_spacing":
            message = "M3 diameter and spacing measured from cylindrical faces"
        elif check_kind == "hole_diameter":
            message = (
                "hole count and diameter measured from cylindrical faces"
                if "diameter_mm" in expected
                else "hole count measured from cylindrical faces"
            )
        else:
            message = "hole spacing measured from cylindrical-face centers"
        return passed and compared, message, None
    if check_kind == "vent_open_area" or "minimum_ratio" in expected:
        ratio = _finite(actual.get("ratio"))
        minimum = _finite(expected.get("minimum_ratio"))
        passed = ratio is not None and minimum is not None and ratio + 1e-12 >= minimum
        return passed, "vent open area measured from panel and cut areas", None
    if check_kind == "wall_thickness" or "minimum_mm" in expected:
        thickness = _finite(actual.get("minimum_mm"))
        minimum = _finite(expected.get("minimum_mm"))
        passed = thickness is not None and minimum is not None and thickness + 1e-9 >= minimum
        return passed, "minimum wall thickness measured from solid boundary", None
    if check_kind == "interference_check" or "maximum_common_volume_mm3" in expected:
        return _interference_pass(expected, actual, method)
    generic = _generic_expected_matches(expected, actual, tolerance)
    if generic is not None:
        return generic, "measured values compared with request-derived expectations", None
    return False, "no dimensional policy exists for this check", None


def _interference_pass(
    expected: Mapping[str, Any], actual: Mapping[str, Any], method: str
) -> tuple[bool, str, tuple[float, float, float] | None]:
    if method != "solid_solid_brep_common_volume":
        return False, "interference did not use the solid-solid B-rep kernel", None
    if "pcb_size_mm" in expected and not _matches_numeric_expectation(
        actual.get("pcb_size_mm"), expected.get("pcb_size_mm"), 0.0
    ):
        return False, "interference check used the wrong PCB envelope", None
    pairs = actual.get("pairs")
    required_pairs = expected.get("required_pairs")
    if isinstance(required_pairs, (list, tuple)):
        if not isinstance(pairs, (list, tuple)) or len(pairs) != len(required_pairs):
            return False, "interference check omitted lid or base pair", None
        required_pair_ids = {item for item in required_pairs if isinstance(item, str) and item}
        if len(required_pair_ids) != len(required_pairs):
            return False, "interference expectation contains invalid pairs", None
    else:
        required_pair_ids = set()
        if not isinstance(pairs, (list, tuple)) or not pairs:
            return False, "interference check omitted referenced pairs", None
    maximum = _finite(expected.get("maximum_common_volume_mm3"))
    if maximum is None or maximum < 0:
        return False, "interference expectation is invalid", None

    seen: set[str] = set()
    for pair in pairs:
        if not isinstance(pair, Mapping):
            return False, "interference pair result is invalid", None
        pair_id = pair.get("pair_id")
        volume = _finite(pair.get("common_volume_mm3"))
        if not isinstance(pair_id, str) or not pair_id or volume is None or volume < 0:
            return False, "interference pair result is invalid", None
        if required_pair_ids and pair_id not in required_pair_ids:
            return False, "interference pair result is invalid", None
        seen.add(pair_id)
        if volume > maximum:
            location = _location(pair.get("collision_location_mm"))
            if location is None:
                return False, f"solid collision for {pair_id} was not located", None
            return False, f"solid collision located for {pair_id}", location
    if required_pair_ids and seen != required_pair_ids:
        return False, "interference check omitted lid or base pair", None

    return True, "solid-solid B-rep intersections are clear", None


def _validated_feature_inspections(
    values: Sequence[FeatureInspection], required: Sequence[str]
) -> tuple[FeatureInspection, ...]:
    allowed = set(required)
    result: list[FeatureInspection] = []
    for value in values:
        if value.feature_id not in allowed or value.status not in {
            "pass",
            "fail",
            "not_verifiable",
        }:
            raise VerificationContractError("vision inspection contains an invalid feature result")
        if value.passed and not value.note:
            raise VerificationContractError("passing vision inspection omitted evidence")
        if any(item.feature_id == value.feature_id for item in result):
            raise VerificationContractError("vision inspection contains duplicate features")
        result.append(value)
    return tuple(result)


def _validated_check_requirements(
    values: Sequence[CheckRequirement],
) -> tuple[CheckRequirement, ...]:
    if isinstance(values, (str, bytes)):
        raise VerificationContractError("required checks must be a sequence")
    if len(values) > 128:
        raise VerificationContractError("required checks exceed the report bound")
    result: list[CheckRequirement] = []
    for value in values:
        if not isinstance(value, CheckRequirement):
            raise VerificationContractError("required check is invalid")
        check_id = _unique_ids((value.check_id,), label="required check")[0]
        kind = _unique_ids((value.kind,), label="required check kind")[0]
        result.append(
            CheckRequirement(
                check_id,
                _validated_expected_mapping(value.expected),
                kind,
            )
        )
    _unique_ids(tuple(item.check_id for item in result), label="required check")
    return tuple(result)


def _legacy_check_requirements(
    check_ids: Sequence[str],
) -> tuple[CheckRequirement, ...]:
    ids = _unique_ids(check_ids, label="required check")
    profiles = {item.check_id: item for item in CLAMSHELL_CHECK_REQUIREMENTS}
    return _validated_check_requirements(
        tuple(profiles.get(check_id, CheckRequirement(check_id, {})) for check_id in ids)
    )


def _validated_expected_mapping(value: Mapping[str, Any], *, depth: int = 0) -> dict[str, Any]:
    if depth > 4:
        raise VerificationContractError("measured expectation is too deeply nested")
    if len(value) > 64:
        raise VerificationContractError("measured expectation is too large")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key or len(key.encode("utf-8")) > 128:
            raise VerificationContractError("measured expectation key is invalid")
        result[key] = _validated_expected_value(item, depth=depth + 1)
    return result


def _validated_expected_value(value: object, *, depth: int) -> Any:
    if depth > 4:
        raise VerificationContractError("measured expectation is too deeply nested")
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise VerificationContractError("measured expectation is not finite")
        return value
    if isinstance(value, Mapping):
        return _validated_expected_mapping(value, depth=depth)
    if isinstance(value, (list, tuple)):
        if len(value) > 128:
            raise VerificationContractError("measured expectation sequence is too large")
        return [_validated_expected_value(item, depth=depth + 1) for item in value]
    raise VerificationContractError("measured expectation value is invalid")


def _plan_sequence(build_plan: object, field: str, *, required: bool) -> Sequence[Any]:
    value = _object_field(build_plan, field)
    if value is None and not required:
        return ()
    if not isinstance(value, (list, tuple)):
        raise VerificationContractError(f"BuildPlan {field} must be a sequence")
    if len(value) > 10_000:
        raise VerificationContractError(f"BuildPlan {field} is too large")
    return value


def _object_field(value: object, field: str) -> object:
    if isinstance(value, Mapping):
        return value.get(field)
    return getattr(value, field, None)


def _requested_feature(value: object) -> _RequestedFeature:
    feature_id = _object_field(value, "id")
    description = _object_field(value, "description")
    acceptable_kinds = _object_field(value, "acceptable_kinds")
    minimum_count = _object_field(value, "minimum_count")
    if (
        not isinstance(feature_id, str)
        or not isinstance(description, str)
        or not description.strip()
        or not isinstance(acceptable_kinds, (list, tuple))
        or any(not isinstance(item, str) for item in acceptable_kinds)
        or isinstance(minimum_count, bool)
        or not isinstance(minimum_count, int)
        or not 0 <= minimum_count <= 10_000
    ):
        raise VerificationContractError("BuildPlan requested feature is invalid")
    return _RequestedFeature(
        feature_id=feature_id,
        description=description.strip(),
        acceptable_kinds=tuple(acceptable_kinds),
        minimum_count=minimum_count,
    )


def _referenced_object_ids(build_plan: object) -> tuple[str, ...]:
    values = _plan_sequence(build_plan, "referenced_objects", required=False)
    return _unique_ids(
        tuple(_referenced_object_id(item) for item in values),
        label="referenced object",
    )


def _referenced_object_id(value: object) -> str:
    object_id = _object_field(value, "id")
    if not isinstance(object_id, str):
        raise VerificationContractError("BuildPlan referenced object is invalid")
    return object_id


def _feature_matches(feature: _RequestedFeature, noun: str) -> bool:
    forms = _noun_forms(noun)
    values = (feature.feature_id, feature.description, *feature.acceptable_kinds)
    return any(forms.intersection(re.findall(r"[a-z0-9]+", value.casefold())) for value in values)


def _noun_forms(noun: str) -> set[str]:
    return {
        "boss": {"boss", "bosses"},
        "hole": {"hole", "holes"},
        "vent": {"vent", "vents", "ventilation"},
    }.get(noun.casefold(), {noun.casefold()})


def _feature_request_scope(
    request: str,
    feature: _RequestedFeature,
    *,
    noun: str | None = None,
) -> str | None:
    scopes = _request_scopes(request)
    if noun is not None:
        forms = _noun_forms(noun)
        scopes = tuple(
            scope
            for scope in scopes
            if forms.intersection(re.findall(r"[a-z0-9]+", scope.casefold()))
        )
    if not scopes:
        return None
    feature_tokens = set(
        re.findall(
            r"[a-z0-9]+",
            f"{feature.feature_id} {feature.description}".casefold(),
        )
    )
    scored = [
        (
            sum(
                3 if re.search(r"[a-z]\d|\d[a-z]", token) else 1
                for token in feature_tokens.intersection(re.findall(r"[a-z0-9]+", scope.casefold()))
            ),
            scope,
        )
        for scope in scopes
    ]
    maximum = max(score for score, _scope in scored)
    winners = tuple(scope for score, scope in scored if score == maximum)
    if maximum > 0 and len(winners) == 1:
        return winners[0]
    return scopes[0] if len(scopes) == 1 else None


def _request_scopes(request: str) -> tuple[str, ...]:
    return tuple(
        normalized
        for value in re.split(r";|(?<!\d)\.(?!\d)", request)
        if (normalized := " ".join(value.split()))
    )


def _reject_ambiguous_hole_scopes(
    features: Sequence[_RequestedFeature], scopes: Mapping[str, str | None]
) -> None:
    by_scope: dict[str, list[str]] = {}
    for feature in features:
        scope = scopes.get(feature.feature_id)
        if scope is not None:
            by_scope.setdefault(scope.casefold(), []).append(feature.feature_id)
    for normalized, feature_ids in by_scope.items():
        if len(feature_ids) < 2:
            continue
        if _hole_diameter_mm(normalized) is not None or _hole_spacing_mm(normalized) is not None:
            raise VerificationContractError(
                "request dimensions are ambiguous across multiple hole features"
            )


def _available_check_id(kind: str, feature_id: str, checks: Sequence[CheckRequirement]) -> str:
    if all(item.check_id != kind for item in checks):
        return kind
    candidate = f"{kind}:{feature_id}"
    if len(candidate.encode("utf-8")) > 128:
        suffix = hashlib.sha256(feature_id.encode("utf-8")).hexdigest()[:16]
        candidate = f"{kind}:{suffix}"
    return candidate


def _first_dimensions_mm(request: str) -> tuple[float, float, float] | None:
    matches = tuple(_OVERALL_DIMENSIONS.finditer(request))
    if not matches:
        return None
    for match in matches:
        context = _request_clause(request, match.start(), match.end()).casefold()
        if re.search(r"\b(?:overall|external\s+footprint|envelope)\b", context):
            values = _positive_dimensions(match, count=3)
            return None if values is None else (values[0], values[1], values[2])
    if len(matches) != 1 or re.search(
        r"\b(?:back\s+plate|gussets?|projecting|shelf)\b",
        request,
        re.IGNORECASE,
    ):
        return None
    values = _positive_dimensions(matches[0], count=3)
    return None if values is None else (values[0], values[1], values[2])


def _positive_dimensions(match: re.Match[str], *, count: int) -> tuple[float, ...] | None:
    values = tuple(float(match.group(index)) for index in range(1, count + 1))
    if any(not math.isfinite(value) or value <= 0 for value in values):
        return None
    return values


def _feature_pattern_mm(request: str, *, noun: str) -> tuple[float, float] | None:
    for match in _TWO_AXIS_PATTERN.finditer(request):
        context = _request_clause(request, match.start(), match.end())
        if re.search(rf"\b(?:{noun})\b", context, re.IGNORECASE) is None:
            continue
        values = (float(match.group(1)), float(match.group(2)))
        if all(math.isfinite(value) and value > 0 for value in values):
            return values
    return None


def _request_clause(request: str, start: int, end: int) -> str:
    boundaries = tuple(match.start() for match in re.finditer(r";|(?<!\d)\.(?!\d)", request))
    left = max((position for position in boundaries if position < start), default=-1)
    right_candidates = tuple(position for position in boundaries if position >= end)
    right = min(right_candidates, default=len(request))
    return request[left + 1 : right]


def _hole_diameter_mm(request: str) -> float | None:
    patterns = (
        re.compile(
            rf"(?<![\d.])({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s*"
            r"(?:(?:diameter|dia\.?|bore)\s+)?"
            r"(?:(?:through|clearance)[- ]?)?holes?\b",
            re.IGNORECASE,
        ),
        re.compile(
            rf"\bholes?\b[^.;]{{0,48}}?({_NUMBER_PATTERN})\s*"
            rf"{_MM_PATTERN}\s*(?:diameter|dia\.?|bore)\b",
            re.IGNORECASE,
        ),
    )
    return _first_positive_match(request, patterns)


def _hole_spacing_mm(request: str) -> float | tuple[float, float] | None:
    pattern = _feature_pattern_mm(request, noun=r"holes?")
    if pattern is not None:
        return pattern
    patterns = (
        re.compile(
            rf"\bholes?\b[^.;]{{0,64}}?({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s*"
            r"(?:apart|(?:bolt\s+)?spacing|on[- ]cent(?:er|re)s?)\b",
            re.IGNORECASE,
        ),
        re.compile(
            rf"\b(?:hole\s+spacing|holes?\s+spaced)\b[^.;]{{0,32}}?"
            rf"({_NUMBER_PATTERN})\s*{_MM_PATTERN}\b",
            re.IGNORECASE,
        ),
        re.compile(
            rf"\b({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+(?:bolt\s+|hole\s+)?spacing\b",
            re.IGNORECASE,
        ),
    )
    return _first_positive_match(request, patterns)


def _fan_cutout_diameter_mm(request: str) -> float | None:
    patterns = (
        re.compile(
            rf"\b({_NUMBER_PATTERN})\s*{_MM_PATTERN}\s+"
            r"(?:diameter|circular)\s+fan\s+cutout\b",
            re.IGNORECASE,
        ),
        re.compile(
            rf"\bfan\s+cutout\b[^.;]{{0,32}}?(?:diameter|bore)\s*"
            rf"({_NUMBER_PATTERN})\s*{_MM_PATTERN}\b",
            re.IGNORECASE,
        ),
    )
    return _first_positive_match(request, patterns)


def _rectangular_fan_cutout_mm(request: str) -> tuple[float, float] | None:
    match = _RECTANGULAR_FAN_CUTOUT.search(request)
    if match is None:
        return None
    values = _positive_dimensions(match, count=2)
    if values is None:
        return None
    return values[0], values[1]


def _minimum_wall_thickness_mm(request: str) -> float | None:
    return _first_positive_match(request, _WALL_THICKNESS_PATTERNS)


def _minimum_open_area_ratio(request: str) -> float | None:
    match = _OPEN_AREA_PERCENT.search(request)
    if match is None:
        return None
    percent = float(match.group(1))
    if not math.isfinite(percent) or not 0 < percent <= 100:
        return None
    return percent / 100.0


def _first_positive_match(request: str, patterns: Sequence[re.Pattern[str]]) -> float | None:
    for pattern in patterns:
        match = pattern.search(request)
        if match is None:
            continue
        value = float(match.group(1))
        if math.isfinite(value) and value > 0:
            return value
    return None


def _raise_if_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is None:
        return
    try:
        state = cancelled()
    except Exception as exc:
        raise VerificationContractError("verification cancellation probe failed") from exc
    if not isinstance(state, bool):
        raise VerificationContractError("verification cancellation probe returned non-boolean")
    if state:
        raise VerificationCancelled("verification cancelled")


def _check_kind_from_id(check_id: str) -> str:
    kind = check_id.split(":", maxsplit=1)[0]
    if kind == "overall_envelope":
        return "bounding_box"
    if kind == "cutout_diameter":
        return "diameter"
    return kind


def _requires_matching_tool(check_id: str) -> bool:
    return check_id in CLAMSHELL_CHECK_IDS or _check_kind_from_id(check_id) in {
        ARTIFACT_INTEGRITY_CHECK_ID,
        "bounding_box",
        "boss_spacing",
        "cutout_size",
        "diameter",
        "hole_diameter",
        "hole_spacing",
        "interference_check",
        HOLE_PATTERN_CHECK_ID,
        RADIAL_BLADE_PATTERN_CHECK_ID,
        STEPPED_PROFILE_CHECK_ID,
        ORTHOGONAL_BRACKET_CHECK_ID,
        OPEN_TOP_ENCLOSURE_CHECK_ID,
        RADIAL_IMPELLER_CHECK_ID,
        *HARD_PART_CHECK_IDS,
        "vent_open_area",
        "wall_thickness",
    }


def _expected_tolerance(expected: Mapping[str, Any]) -> float:
    if "tolerance_mm" not in expected:
        return 0.0
    tolerance = _finite(expected.get("tolerance_mm"))
    if tolerance is None or tolerance < 0:
        return -1.0
    return tolerance


def _first_present(value: Mapping[str, Any], *keys: str) -> object:
    for key in keys:
        if key in value:
            return value[key]
    return None


def _matches_numeric_expectation(actual: object, expected: object, tolerance: float) -> bool:
    if tolerance < 0:
        return False
    if isinstance(expected, (list, tuple)):
        if not isinstance(actual, (list, tuple)) or len(actual) != len(expected):
            return False
        return all(
            _matches_numeric_expectation(actual_item, expected_item, tolerance)
            for actual_item, expected_item in zip(actual, expected, strict=True)
        )
    if isinstance(actual, (list, tuple)):
        return bool(actual) and all(
            _matches_numeric_expectation(item, expected, tolerance) for item in actual
        )
    return _near(actual, expected, tolerance)


def _generic_expected_matches(
    expected: Mapping[str, Any], actual: Mapping[str, Any], tolerance: float
) -> bool | None:
    compared = False
    passed = True
    ignored = {"feature_id", "tolerance_mm"}
    for key, expected_value in expected.items():
        if key in ignored:
            continue
        if key == "minimum_count":
            actual_value = _first_present(actual, "count", "hole_count")
            minimum = _finite(expected_value)
            measured = _finite(actual_value)
            passed = (
                passed
                and minimum is not None
                and measured is not None
                and measured + 1e-9 >= minimum
            )
        elif key.startswith("minimum_"):
            minimum = _finite(expected_value)
            measured = _finite(actual.get(key))
            passed = (
                passed
                and minimum is not None
                and measured is not None
                and measured + 1e-9 >= minimum
            )
        elif key.startswith("maximum_"):
            maximum = _finite(expected_value)
            measured = _finite(actual.get(key))
            passed = (
                passed
                and maximum is not None
                and measured is not None
                and measured <= maximum + 1e-9
            )
        else:
            passed = passed and _matches_expected_value(actual.get(key), expected_value, tolerance)
        compared = True
    return passed if compared else None


def _matches_expected_value(actual: object, expected: object, tolerance: float) -> bool:
    if _finite(expected) is not None:
        return _matches_numeric_expectation(actual, expected, tolerance)
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping):
            return False
        return all(
            key in actual and _matches_expected_value(actual[key], item, tolerance)
            for key, item in expected.items()
        )
    if isinstance(expected, (list, tuple)):
        if not isinstance(actual, (list, tuple)) or len(actual) != len(expected):
            return False
        return all(
            _matches_expected_value(actual_item, expected_item, tolerance)
            for actual_item, expected_item in zip(actual, expected, strict=True)
        )
    return actual == expected


def _validated_usage(value: ModelUsage) -> ModelUsage:
    _usage_integer(value.input_tokens, "input_tokens")
    _usage_integer(value.output_tokens, "output_tokens")
    for rate in (value.input_usd_per_mtok, value.output_usd_per_mtok):
        if not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate < 0:
            raise VerificationContractError("model usage rate is invalid")
    if not value.provider or not value.model_id or not value.purpose:
        raise VerificationContractError("model usage identity is incomplete")
    return value


def _extend_model_usage(
    target: list[ModelUsage],
    values: Sequence[ModelUsage],
    *,
    reserve: int = 0,
) -> None:
    entries = tuple(_validated_usage(item) for item in values)
    if (
        isinstance(reserve, bool)
        or not isinstance(reserve, int)
        or reserve < 0
        or len(target) + len(entries) + reserve > MAX_REPORT_SEQUENCE_ENTRIES
    ):
        raise VerificationContractError("model usage exceeds verification report bound")
    target.extend(entries)


def _validated_reauthor_usage(
    value: ModelUsage | tuple[ModelUsage, ...],
) -> tuple[ModelUsage, ...]:
    values = (value,) if isinstance(value, ModelUsage) else value
    if (
        not isinstance(values, tuple)
        or not values
        or len(values) > MAX_REPORT_SEQUENCE_ENTRIES
        or any(not isinstance(item, ModelUsage) for item in values)
    ):
        raise VerificationContractError("CAD reauthoring usage is missing or unbounded")
    return tuple(_validated_usage(item) for item in values)


def _public_view(value: Mapping[str, Any]) -> RenderedView:
    view_id = value.get("view_id")
    media_type = value.get("media_type")
    digest = value.get("sha256")
    byte_count = value.get("byte_count")
    if (
        view_id not in CANONICAL_VIEW_IDS
        or media_type not in {"image/png", "image/jpeg"}
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
        or isinstance(byte_count, bool)
        or not isinstance(byte_count, int)
        or not 0 < byte_count <= MAX_IMAGE_BYTES
    ):
        raise VerificationContractError("rendered view metadata is invalid")
    return RenderedView(view_id, media_type, digest, byte_count)


def _public_feature(value: Mapping[str, Any]) -> FeatureInspection:
    feature_id = value.get("feature_id")
    status = value.get("status")
    if (
        not isinstance(feature_id, str)
        or not feature_id
        or status not in {"pass", "fail", "not_verifiable"}
    ):
        raise VerificationContractError("feature inspection is invalid")
    return FeatureInspection(feature_id, status, _bounded_note(value.get("note")))


def _public_measured(value: Mapping[str, Any]) -> MeasuredCheck:
    check_id = value.get("check_id")
    tool_id = value.get("tool_id")
    status = value.get("status")
    expected = value.get("expected")
    actual = value.get("actual")
    method = value.get("method")
    if (
        not isinstance(check_id, str)
        or not check_id
        or not isinstance(tool_id, str)
        or not tool_id
        or status
        not in {
            "pass",
            "fail",
            "not_run",
            "verified_correct",
            "verified_wrong",
            "not_verifiable",
            "not_attempted",
        }
        or not isinstance(expected, Mapping)
        or not isinstance(actual, Mapping)
        or not isinstance(method, str)
    ):
        raise VerificationContractError("measured check is invalid")
    validated_expected = _validated_expected_mapping(expected)
    location = _location(value.get("failure_location_mm"))
    parsed = MeasuredCheck(
        check_id=check_id,
        tool_id=tool_id,
        status=status,
        expected=validated_expected,
        actual=dict(actual),
        method=method,
        message=_bounded_note(value.get("message")),
        failure_location_mm=location,
    )
    if (
        status
        in {
            "pass",
            "fail",
            "verified_correct",
            "verified_wrong",
            "not_verifiable",
        }
        and not actual
    ):
        raise VerificationContractError("measured check omitted measured values")
    if _requires_matching_tool(check_id) and tool_id != check_id:
        raise VerificationContractError("measured check used the wrong Contract III tool")
    recomputed = _evaluate_check(
        CheckRequirement(check_id, validated_expected, _check_kind_from_id(check_id)),
        {
            "actual": actual,
            "implementation_status": (
                "not_attempted" if status == "not_attempted" else "implemented"
            ),
            "method": method,
            "tool_id": tool_id,
        },
    )
    if recomputed.status != status:
        raise VerificationContractError("measured check status contradicts kernel values")
    return parsed


def _public_usage(value: Mapping[str, Any]) -> ModelUsage:
    provider = value.get("provider")
    model_id = value.get("model_id")
    purpose = value.get("purpose")
    if not all(isinstance(item, str) and item for item in (provider, model_id, purpose)):
        raise VerificationContractError("model usage identity is invalid")
    try:
        usage = ModelUsage(
            provider=provider,
            model_id=model_id,
            purpose=purpose,
            input_tokens=_usage_integer(value["input_tokens"], "input_tokens"),
            output_tokens=_usage_integer(value["output_tokens"], "output_tokens"),
            input_usd_per_mtok=float(value["input_usd_per_mtok"]),
            output_usd_per_mtok=float(value["output_usd_per_mtok"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise VerificationContractError("model usage entry is invalid") from exc
    return _validated_usage(usage)


def _unique_ids(values: Sequence[str], *, label: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise VerificationContractError(f"{label} IDs must be a sequence")
    result: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 128:
            raise VerificationContractError(f"{label} ID is invalid")
        if value in result:
            raise VerificationContractError(f"{label} IDs contain duplicates")
        result.append(value)
    return tuple(result)


def _sequence(value: object) -> Sequence[Any]:
    if isinstance(value, (list, tuple)):
        return value
    raise VerificationContractError("verification report field must be a sequence")


def _mapping_sequence(value: object) -> tuple[Mapping[str, Any], ...]:
    sequence = _sequence(value)
    if len(sequence) > MAX_REPORT_SEQUENCE_ENTRIES or any(
        not isinstance(item, Mapping) for item in sequence
    ):
        raise VerificationContractError("verification report object sequence is invalid")
    return tuple(sequence)  # type: ignore[return-value]


def _bounded_integer(value: object, *, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise VerificationContractError(f"{label} is outside its bound")
    return value


def _usage_integer(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10**9:
        raise VerificationContractError(f"{label} is invalid")
    return value


def _bounded_note(value: object) -> str:
    if not isinstance(value, str):
        return ""
    encoded = value.strip().encode("utf-8")[:MAX_PUBLIC_NOTE_BYTES]
    return encoded.decode("utf-8", errors="ignore")


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _near(value: object, expected: object, tolerance: object) -> bool:
    actual = _finite(value)
    target = _finite(expected)
    bound = _finite(tolerance)
    return (
        actual is not None
        and target is not None
        and bound is not None
        and bound >= 0
        and abs(actual - target) <= bound
    )


def _location(value: object) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    coordinates = tuple(_finite(item) for item in value)
    if any(item is None for item in coordinates):
        return None
    return coordinates  # type: ignore[return-value]


__all__ = [
    "ACKNOWLEDGED_GAP_CHECK_ID",
    "ARTIFACT_INTEGRITY_CHECK_ID",
    "ARTIFACT_WHOLE_FEATURE_ID",
    "ASSEMBLY_ARTIFACT_CONTRACT_VERSION",
    "AssemblyArtifactMeasurementRunner",
    "CADVerificationLoop",
    "CANONICAL_VIEW_IDS",
    "CLAMSHELL_CHECK_IDS",
    "CLAMSHELL_CHECK_REQUIREMENTS",
    "CLAMSHELL_FEATURE_IDS",
    "DEFAULT_ANGULAR_PATTERN_TOLERANCE_DEG",
    "DEFAULT_DIMENSION_TOLERANCE_MM",
    "DEFAULT_PATTERN_TOLERANCE_MM",
    "DEFAULT_SWEEP_TOLERANCE_DEG",
    "AXIAL_BORE_CHECK_ID",
    "COMPRESSOR_BLADE_CHECK_ID",
    "COMPRESSOR_BLADE_PATTERN_CHECK_ID",
    "COMPRESSOR_WHEEL_CHECK_ID",
    "CONNECTING_ROD_CHECK_ID",
    "CRANKSHAFT_CHECK_ID",
    "EXHAUST_MANIFOLD_CHECK_ID",
    "HARD_PART_CHECK_IDS",
    "HELICAL_GEAR_CHECK_ID",
    "HOLE_PATTERN_CHECK_ID",
    "PLANETARY_MESH_CHECK_ID",
    "PUMP_VOLUTE_CHECK_ID",
    "RADIAL_BLADE_PATTERN_CHECK_ID",
    "RUNNER_TOPOLOGY_CHECK_ID",
    "SECTION_SYMMETRY_CHECK_ID",
    "STEPPED_PROFILE_CHECK_ID",
    "ORTHOGONAL_BRACKET_CHECK_ID",
    "OPEN_TOP_ENCLOSURE_CHECK_ID",
    "RADIAL_IMPELLER_CHECK_ID",
    "CheckRequirement",
    "FeatureInspection",
    "MeasuredCheck",
    "ModelUsage",
    "ReauthorResult",
    "RenderedView",
    "VerificationCancelled",
    "VerificationContractError",
    "VisionResponseContractError",
    "VerificationReport",
    "VerificationRequirements",
    "VisionInspection",
    "ZAIMultiviewInspector",
    "assembly_artifact_sha256",
    "assembly_bodies_by_id",
    "assembly_step_paths_by_part",
    "derive_acknowledged_gap_requirements",
    "derive_artifact_verification_requirements",
    "unverified_artifact_quantitative_requirement_fragment",
    "unverified_artifact_quantitative_requirements",
    "derive_verification_requirements",
    "route_verification_term",
    "structural_floor_covers_request",
    "truthful_completion_report",
    "validate_assembly_artifact_model",
]
