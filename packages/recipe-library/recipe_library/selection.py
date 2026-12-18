"""Fail-closed brief-to-recipe selection and host parameter derivation.

This module deliberately defines a protocol separate from source-authoring patch
bundles.  A model may select only a discovered recipe and its documented
high-level dimensions.  The host derives profile internals deterministically,
validates the complete parameter set through the recipe's own host validator,
and emits a hash-bound execution selection.

A :class:`SelectionBundle` authorizes only an attempt with immutable inputs.  It
is never evidence that the generated instance is correct.  Every instance must
still pass the normal contained execution, artifact binding, STEP-derived STL,
brief-derived checks, and four-way fail-closed runtime verdict machinery.
"""

from __future__ import annotations

import importlib
import inspect
import json
import math
import pkgutil
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from types import ModuleType
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, model_validator

from .hashing import canonical_json_bytes, model_sha256, sha256_bytes
from .schema import BoundedText, FrozenModel, RecipeId, RecipeRecord, Sha256


SELECTION_VALIDATOR_VERSION = "lattice.recipe-selection-validator.v1"
MAX_BRIEF_BYTES = 64 * 1024
MAX_MODEL_PARAMETER_CLAIMS = 32
MAX_MODEL_FEATURE_CLAIMS = 32
MAX_MISSING_KEYS = MAX_MODEL_PARAMETER_CLAIMS + MAX_MODEL_FEATURE_CLAIMS

_RUNTIME_VERIFICATION_STAGES = (
    "contained_execution",
    "hash_bound_step",
    "canonical_stl_rederived_from_step",
    "brief_derived_brep_checks",
    "brief_derived_dimensional_checks",
    "brief_derived_visual_checks",
    "artifact_integrity_checks",
)
_RUNTIME_VERDICTS = (
    "verified_correct",
    "verified_wrong",
    "not_verifiable",
    "not_attempted",
)

EvidenceText = Annotated[str, StringConstraints(min_length=1, max_length=512)]
ReasonCode: TypeAlias = Literal[
    "ambiguous_parameter",
    "covered_recipe_not_selected",
    "invalid_selection_output",
    "missing_parameter",
    "out_of_domain_parameter",
    "unknown_parameter",
    "unsupported_selection_contract",
]
CanonicalScalar: TypeAlias = float | int | bool | str
MissingKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]


class RecipeDiscoveryError(RuntimeError):
    """The dynamically discovered recipe catalog is incomplete or ambiguous."""


class HighLevelParameterClaim(FrozenModel):
    """One model-chosen design value and its exact supporting brief span."""

    key: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]
    value: CanonicalScalar
    evidence: EvidenceText


class RequestedFeatureClaim(FrozenModel):
    """A requested fixed recipe feature and its exact supporting brief span."""

    feature: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]
    evidence: EvidenceText


class SelectRecipeProposal(FrozenModel):
    """Strict model output for an attempted bounded-recipe selection."""

    schema_version: Literal["lattice.recipe-selection-proposal.v1"]
    action: Literal["select_recipe"]
    recipe_id: RecipeId
    family_evidence: EvidenceText
    parameters: tuple[HighLevelParameterClaim, ...] = Field(
        min_length=1, max_length=MAX_MODEL_PARAMETER_CLAIMS
    )
    requested_features: tuple[RequestedFeatureClaim, ...] = Field(
        min_length=1, max_length=MAX_MODEL_FEATURE_CLAIMS
    )


class NotAttemptedProposal(FrozenModel):
    """Strict model output for ambiguity, missing data, or unsupported input.

    ``recipe_id`` identifies the catalog contract the host must inspect. It may
    be omitted only for ``missing_parameter``; the host then accepts exactly one
    family match from the discovered catalog. The model deliberately cannot
    supply ``missing_keys``: only the host may compute that list from the
    discovered recipe contract.
    """

    schema_version: Literal["lattice.recipe-selection-proposal.v1"]
    action: Literal["not_attempted"]
    recipe_id: RecipeId | None = None
    reason_code: Literal[
        "ambiguous_parameter",
        "missing_parameter",
        "out_of_domain_parameter",
        "unknown_parameter",
        "unsupported_selection_contract",
    ]

    @model_validator(mode="after")
    def _recipe_id_is_omitted_only_for_missing_parameter(self) -> NotAttemptedProposal:
        if self.recipe_id is None and self.reason_code != "missing_parameter":
            raise ValueError("recipe_id is required for this not-attempted reason")
        return self


class RawAuthoringProposal(FrozenModel):
    """Strict model output when no discovered bounded generator covers the brief."""

    schema_version: Literal["lattice.recipe-selection-proposal.v1"]
    action: Literal["raw_authoring"]
    reason_code: Literal["no_covered_recipe"]


ModelSelectionProposal: TypeAlias = Annotated[
    SelectRecipeProposal | NotAttemptedProposal | RawAuthoringProposal,
    Field(discriminator="action"),
]
_PROPOSAL_ADAPTER = TypeAdapter(ModelSelectionProposal)


class CatalogParameter(FrozenModel):
    """A model-visible high-level parameter from a discovered recipe."""

    key: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]
    kind: Literal["number", "integer", "boolean", "enum"]
    unit: str | None = None
    minimum: float | int | None = None
    maximum: float | int | None = None
    enum_values: tuple[str, ...] = ()


class SelectionCatalogEntry(FrozenModel):
    """Immutable model-facing summary of one dynamically discovered recipe."""

    recipe_id: RecipeId
    recipe_source_sha256: Sha256
    display_name: BoundedText
    part_family: str
    fixed_features: tuple[str, ...]
    selectable: bool
    high_level_parameters: tuple[CatalogParameter, ...]
    host_derived_parameters: tuple[str, ...]


class SelectionTask(FrozenModel):
    """Provider-neutral task passed to a model with a separate strict output schema."""

    schema_version: Literal["lattice.recipe-selection-task.v1"] = "lattice.recipe-selection-task.v1"
    brief: Annotated[str, StringConstraints(min_length=1, max_length=MAX_BRIEF_BYTES)]
    brief_sha256: Sha256
    catalog: tuple[SelectionCatalogEntry, ...]
    instructions: tuple[str, ...]


class CanonicalParameter(FrozenModel):
    """One complete runner parameter in canonical key order."""

    key: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]
    value: CanonicalScalar


class RequirementValue(FrozenModel):
    """A brief-evidenced high-level requirement bound into runtime selection."""

    key: str
    value: CanonicalScalar
    evidence_sha256: Sha256


class RequirementFeature(FrozenModel):
    """A brief-evidenced fixed feature bound into runtime selection."""

    feature: str
    evidence_sha256: Sha256


class SelectionRequirementSet(FrozenModel):
    """Canonical requirements and mandatory runtime verification contract."""

    schema_version: Literal["lattice.recipe-selection-requirements.v1"] = (
        "lattice.recipe-selection-requirements.v1"
    )
    brief_sha256: Sha256
    recipe_id: RecipeId
    part_family: str
    parameter_requirements: tuple[RequirementValue, ...]
    feature_requirements: tuple[RequirementFeature, ...]
    runtime_verification_stages: tuple[
        Literal[
            "contained_execution",
            "hash_bound_step",
            "canonical_stl_rederived_from_step",
            "brief_derived_brep_checks",
            "brief_derived_dimensional_checks",
            "brief_derived_visual_checks",
            "artifact_integrity_checks",
        ],
        ...,
    ]
    runtime_verdicts: tuple[
        Literal[
            "verified_correct",
            "verified_wrong",
            "not_verifiable",
            "not_attempted",
        ],
        ...,
    ]
    fail_closed_precedence: Literal[True] = True
    recipe_selection_is_not_verification: Literal[True] = True

    @model_validator(mode="after")
    def verify_runtime_contract(self) -> SelectionRequirementSet:
        if self.runtime_verification_stages != _RUNTIME_VERIFICATION_STAGES:
            raise ValueError("runtime verification stages are not the complete fixed contract")
        if self.runtime_verdicts != _RUNTIME_VERDICTS:
            raise ValueError("runtime verdicts are not the complete four-way contract")
        return self


class DeclaredOutputStructure(FrozenModel, Mapping[str, int]):
    """Immutable mapping form consumed by generated-CAD structure checks."""

    expected_solid_count: int = Field(ge=1, le=4_096)

    def __getitem__(self, key: str) -> int:
        if key != "expected_solid_count":
            raise KeyError(key)
        return self.expected_solid_count

    def __iter__(self) -> Iterator[str]:
        return iter(("expected_solid_count",))

    def __len__(self) -> int:
        return 1


class SelectionRecipeRecord(FrozenModel):
    """The narrow immutable recipe declaration bound into a selection hash."""

    declared_output_structure: DeclaredOutputStructure | None


class SelectionBundle(FrozenModel):
    """Strict, immutable, self-hashed recipe execution selection.

    This bundle carries no correctness or pass field.  Its hash binds the exact
    brief, immutable recipe source, output-structure declaration, complete
    parameters, validator version, and separately hashed requirement set.
    """

    schema_version: Literal["lattice.recipe-selection.v1"] = "lattice.recipe-selection.v1"
    recipe_id: RecipeId
    recipe_source_sha256: Sha256
    record: SelectionRecipeRecord
    brief_sha256: Sha256
    canonical_parameters: tuple[CanonicalParameter, ...]
    validator_version: Literal["lattice.recipe-selection-validator.v1"] = (
        "lattice.recipe-selection-validator.v1"
    )
    requirement_set_sha256: Sha256
    selection_sha256: Sha256

    @model_validator(mode="after")
    def verify_canonical_binding(self) -> SelectionBundle:
        keys = tuple(item.key for item in self.canonical_parameters)
        if not keys or keys != tuple(sorted(keys)) or len(keys) != len(set(keys)):
            raise ValueError("canonical parameters must have unique keys in sorted order")
        if self.selection_sha256 != _selection_payload_sha256(self):
            raise ValueError("selection_sha256 does not match the canonical bundle payload")
        return self

    def runner_parameters(self) -> dict[str, CanonicalScalar]:
        """Return a fresh complete map for the untrusted recipe runner."""

        return {item.key: item.value for item in self.canonical_parameters}


class BoundSelection(FrozenModel):
    """Selection bundle paired with the requirement set whose hash it carries."""

    bundle: SelectionBundle
    requirement_set: SelectionRequirementSet

    @model_validator(mode="after")
    def verify_requirement_binding(self) -> BoundSelection:
        if model_sha256(self.requirement_set) != self.bundle.requirement_set_sha256:
            raise ValueError("selection bundle does not bind this requirement set")
        if self.requirement_set.brief_sha256 != self.bundle.brief_sha256:
            raise ValueError("selection and requirement set bind different briefs")
        if self.requirement_set.recipe_id != self.bundle.recipe_id:
            raise ValueError("selection and requirement set bind different recipes")
        return self


class RoutingDecision(FrozenModel):
    """Fail-closed product routing result with host-derived failure details."""

    schema_version: Literal["lattice.recipe-routing.v1"] = "lattice.recipe-routing.v1"
    disposition: Literal["selected_recipe", "raw_authoring", "not_attempted"]
    selection: BoundSelection | None = None
    recipe_id: RecipeId | None = None
    missing_keys: tuple[MissingKey, ...] = Field(default=(), max_length=MAX_MISSING_KEYS)
    reason_code: ReasonCode | Literal["no_covered_recipe", "selected_recipe"]
    # WHAT was invalid, when the answer is `invalid_selection_output`.
    #
    # That reason code is raised from one `except` clause catching a recipe-discovery
    # failure, a UTF-8 decode failure, a JSON parse failure, a duplicate JSON key, a
    # non-object top level and a schema violation, and the exception was discarded.
    # Measured 2026-08-05: a bracket brief failed identically on four live runs with
    # "invalid_selection_output; recipe_id=none; missing_keys=none", nobody could tell
    # which of the six it was, and a fix built on a guess did not change the outcome.
    #
    # Carries the exception TYPE and, for a schema violation, the FIELD PATHS that failed.
    # Never the model's output body or the offending values: `calllog.py` holds the line
    # that only model identifiers, token and cost metadata, exception types and SHA-256
    # digests are persisted, and that prompt and output bodies never are. A type and a
    # field path are diagnosis; a value is content.
    #
    # Optional, and set only when a diagnosis exists. The routing payload is
    # content-addressed by `_selection_payload_sha256`, so an always-present key would
    # re-identify every stored selection.
    diagnostic: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def verify_shape(self) -> RoutingDecision:
        if tuple(sorted(set(self.missing_keys))) != self.missing_keys:
            raise ValueError("missing_keys must be unique and in canonical sorted order")
        if self.disposition == "selected_recipe":
            if self.selection is None or self.reason_code != "selected_recipe":
                raise ValueError("selected_recipe routing requires exactly one bound selection")
            if self.recipe_id != self.selection.bundle.recipe_id or self.missing_keys:
                raise ValueError("selected_recipe routing must bind one recipe and no missing keys")
        elif self.selection is not None:
            raise ValueError("non-selection routing cannot carry a selection bundle")
        if self.disposition == "raw_authoring":
            if self.reason_code != "no_covered_recipe":
                raise ValueError("raw authoring is allowed only when no recipe covers the brief")
            if self.recipe_id is not None or self.missing_keys:
                raise ValueError("raw authoring cannot claim a catalog recipe or missing keys")
        if self.disposition == "not_attempted":
            if self.reason_code in {"no_covered_recipe", "selected_recipe"}:
                raise ValueError("not_attempted requires a fail-closed reason")
            if self.reason_code == "missing_parameter":
                if self.recipe_id is None or not self.missing_keys:
                    raise ValueError(
                        "missing_parameter requires a host-validated recipe_id and missing_keys"
                    )
            elif self.missing_keys:
                raise ValueError("missing_keys are valid only for missing_parameter")
        return self


@dataclass(frozen=True, slots=True)
class _DiscoveredRecipe:
    record: RecipeRecord
    parameterize: Callable[[Mapping[str, Any]], Any]
    module_name: str


@dataclass(frozen=True, slots=True)
class _DerivationStrategy:
    parameter_signature: frozenset[str]
    high_level_keys: tuple[str, ...]
    derive: Callable[[Mapping[str, CanonicalScalar], RecipeRecord], dict[str, CanonicalScalar]]


_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?(?:\d+(?:\.\d*)?|\.\d+)")
_WORD_RE = re.compile(r"[a-z0-9]+")
_OVERALL_ENVELOPE_RE = re.compile(
    r"\boverall\s+"
    r"([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*[x×]\s*"
    r"([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*[x×]\s*"
    r"([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*mm\b",
    re.IGNORECASE,
)


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return min(max(value, minimum), maximum)


def _bounds(record: RecipeRecord, key: str) -> tuple[float, float]:
    spec = next(item for item in record.parameters if item.key == key)
    assert spec.minimum is not None and spec.maximum is not None
    return float(spec.minimum), float(spec.maximum)


def _bounded(record: RecipeRecord, key: str, value: float) -> float:
    minimum, maximum = _bounds(record, key)
    return _clamp(value, minimum, maximum)


def _derive_ibeam_profile(
    chosen: Mapping[str, CanonicalScalar], record: RecipeRecord
) -> dict[str, CanonicalScalar]:
    big_bore = float(chosen["big_end_bore_diameter_mm"])
    small_bore = float(chosen["small_end_bore_diameter_mm"])
    end_thickness = float(chosen["end_thickness_mm"])
    boss_wall = float(
        chosen.get(
            "minimum_boss_wall_mm",
            _bounded(record, "minimum_boss_wall_mm", small_bore * 0.18),
        )
    )
    small_width = float(
        chosen.get(
            "shank_small_end_width_mm",
            _bounded(record, "shank_small_end_width_mm", boss_wall * 3.0),
        )
    )
    big_width = float(
        chosen.get(
            "shank_big_end_width_mm",
            _bounded(record, "shank_big_end_width_mm", max(small_width, boss_wall * 4.0)),
        )
    )
    minimum_web = float(
        chosen.get(
            "minimum_web_thickness_mm",
            _bounded(record, "minimum_web_thickness_mm", end_thickness * 0.10),
        )
    )
    derived: dict[str, CanonicalScalar] = {
        "big_end_outer_diameter_mm": _bounded(
            record, "big_end_outer_diameter_mm", big_bore + 2.0 * boss_wall
        ),
        "edge_flange_width_mm": _bounded(record, "edge_flange_width_mm", small_width * 0.16),
        "minimum_boss_wall_mm": boss_wall,
        "minimum_web_thickness_mm": minimum_web,
        "shank_big_end_width_mm": big_width,
        "shank_small_end_width_mm": small_width,
        "small_end_outer_diameter_mm": _bounded(
            record, "small_end_outer_diameter_mm", small_bore + 2.0 * boss_wall
        ),
        "web_thickness_mm": _bounded(
            record, "web_thickness_mm", max(minimum_web, end_thickness * 0.30)
        ),
    }
    # Brief-evidenced claims always win over a host fill for an omitted value.
    return {**derived, **chosen}


def _derive_identity(
    chosen: Mapping[str, CanonicalScalar], _record: RecipeRecord
) -> dict[str, CanonicalScalar]:
    return dict(chosen)


def _declared_default_keys(record: RecipeRecord) -> frozenset[str]:
    declared = getattr(record, "declared_defaults", ())
    keys = tuple(getattr(item, "parameter", None) for item in declared)
    if any(not isinstance(key, str) for key in keys) or len(keys) != len(set(keys)):
        raise RecipeDiscoveryError(
            f"recipe {record.recipe_id!r} has a malformed declared-default contract"
        )
    parameter_keys = {item.key for item in record.parameters}
    if not set(keys).issubset(parameter_keys):
        raise RecipeDiscoveryError(
            f"recipe {record.recipe_id!r} declares a default for an unknown parameter"
        )
    return frozenset(keys)


def _apply_declared_defaults(
    chosen: Mapping[str, CanonicalScalar], record: RecipeRecord
) -> dict[str, CanonicalScalar]:
    """Fill only defaults declared by the recipe; explicit brief claims win."""

    complete: dict[str, CanonicalScalar] = {}
    for spec in record.parameters:
        if spec.required:
            continue
        if spec.default is None:  # guarded by ParameterSpec; retain fail-closed locality
            raise ValueError(f"optional parameter {spec.key!r} has no declared default")
        complete[spec.key] = spec.default
    complete.update(chosen)
    resolver = getattr(record, "resolve_declared_defaults", None)
    if resolver is not None:
        if not callable(resolver):
            raise ValueError("declared-default resolver is not callable")
        resolved = resolver(complete)
        if not isinstance(resolved, dict):
            raise ValueError("declared-default resolver did not return a parameter map")
        complete = resolved
    # Recipe resolvers are override-safe by contract; assert that at the host seam.
    if any(complete.get(key) != value for key, value in chosen.items()):
        raise ValueError("declared-default resolution overrode a brief-stated value")
    return complete


# Strategies match complete parameter signatures rather than recipe IDs or part
# families.  Recipe modules and families are always discovered from the package.
_DERIVATION_STRATEGIES = (
    _DerivationStrategy(
        parameter_signature=frozenset(
            {
                "big_end_bore_diameter_mm",
                "big_end_outer_diameter_mm",
                "centre_to_centre_mm",
                "edge_flange_width_mm",
                "end_thickness_mm",
                "minimum_boss_wall_mm",
                "minimum_web_thickness_mm",
                "shank_big_end_width_mm",
                "shank_small_end_width_mm",
                "small_end_bore_diameter_mm",
                "small_end_outer_diameter_mm",
                "web_thickness_mm",
            }
        ),
        high_level_keys=(
            "big_end_bore_diameter_mm",
            "centre_to_centre_mm",
            "end_thickness_mm",
            "small_end_bore_diameter_mm",
        ),
        derive=_derive_ibeam_profile,
    ),
    _DerivationStrategy(
        parameter_signature=frozenset(
            {
                "base_circle_diameter_mm",
                "closing_flank_angle_deg",
                "lobe_width_mm",
                "nose_dwell_angle_deg",
                "opening_flank_angle_deg",
                "shaft_bore_diameter_mm",
                "valve_lift_mm",
            }
        ),
        high_level_keys=(
            "base_circle_diameter_mm",
            "closing_flank_angle_deg",
            "lobe_width_mm",
            "nose_dwell_angle_deg",
            "opening_flank_angle_deg",
            "shaft_bore_diameter_mm",
            "valve_lift_mm",
        ),
        derive=_derive_identity,
    ),
)


def _strategy_for(record: RecipeRecord) -> _DerivationStrategy:
    signature = frozenset(item.key for item in record.parameters)
    matches = tuple(
        strategy for strategy in _DERIVATION_STRATEGIES if strategy.parameter_signature == signature
    )
    if len(matches) > 1:
        raise RecipeDiscoveryError(
            f"multiple high-level contracts match recipe {record.recipe_id!r}"
        )
    if matches:
        return matches[0]

    # Generic contracts do not infer profile semantics.  Every required recipe
    # parameter remains a brief-evidenced model claim, while the host fills only
    # explicit ParameterSpec defaults.  Family, fixed-feature, value, bounds, and
    # complete-parameter validation remain unchanged below.
    default_keys = _declared_default_keys(record)
    return _DerivationStrategy(
        parameter_signature=signature,
        high_level_keys=tuple(
            item.key for item in record.parameters if item.required and item.key not in default_keys
        ),
        derive=_apply_declared_defaults,
    )


def _module_recipe_factories(module: ModuleType) -> tuple[Callable[[], RecipeRecord], ...]:
    factories: list[Callable[[], RecipeRecord]] = []
    for name, value in vars(module).items():
        if (
            name.endswith("_recipe_record")
            and inspect.isfunction(value)
            and value.__module__ == module.__name__
            and not inspect.signature(value).parameters
        ):
            factories.append(value)
    return tuple(sorted(factories, key=lambda item: item.__name__))


def _module_parameterizer(
    module: ModuleType, record: RecipeRecord
) -> Callable[[Mapping[str, Any]], Any]:
    expected_name = f"parameterize_{record.compatibility.part_family}"
    expected = getattr(module, expected_name, None)
    if inspect.isfunction(expected) and expected.__module__ == module.__name__:
        return expected
    candidates = tuple(
        value
        for name, value in vars(module).items()
        if name.startswith("parameterize_")
        and inspect.isfunction(value)
        and value.__module__ == module.__name__
    )
    if len(candidates) != 1:
        raise RecipeDiscoveryError(
            f"recipe {record.recipe_id!r} does not expose exactly one host parameterizer"
        )
    return candidates[0]


def discover_recipes(
    package_name: str = "recipe_library.recipes",
) -> tuple[_DiscoveredRecipe, ...]:
    """Discover every recipe module and record without a family allowlist."""

    importlib.invalidate_caches()
    package = importlib.import_module(package_name)
    package_paths = getattr(package, "__path__", None)
    if package_paths is None:
        raise RecipeDiscoveryError(f"recipe package {package_name!r} has no package path")

    discovered: list[_DiscoveredRecipe] = []
    errors: list[str] = []
    module_names = sorted(
        info.name
        for info in pkgutil.iter_modules(package_paths, f"{package.__name__}.")
        if not info.name.rsplit(".", 1)[-1].startswith("_")
    )
    for module_name in module_names:
        try:
            module = importlib.import_module(module_name)
            factories = _module_recipe_factories(module)
            if not factories:
                continue
            for factory in factories:
                record = factory()
                if not isinstance(record, RecipeRecord):
                    raise RecipeDiscoveryError(
                        f"{module_name}.{factory.__name__} did not return RecipeRecord"
                    )
                discovered.append(
                    _DiscoveredRecipe(
                        record=record,
                        parameterize=_module_parameterizer(module, record),
                        module_name=module_name,
                    )
                )
        except Exception as exc:  # fail the catalog closed as one deterministic error
            errors.append(f"{module_name}: {type(exc).__name__}: {exc}")
    if errors:
        raise RecipeDiscoveryError("recipe discovery failed: " + "; ".join(errors))

    discovered.sort(key=lambda item: item.record.recipe_id)
    ids = tuple(item.record.recipe_id for item in discovered)
    if len(ids) != len(set(ids)):
        raise RecipeDiscoveryError("dynamically discovered recipe IDs are not unique")
    return tuple(discovered)


def discovered_recipe_records(
    package_name: str = "recipe_library.recipes",
) -> tuple[RecipeRecord, ...]:
    """Return the current dynamic catalog as immutable recipe records."""

    return tuple(item.record for item in discover_recipes(package_name))


def _catalog_high_level_keys(
    record: RecipeRecord, strategy: _DerivationStrategy
) -> tuple[str, ...]:
    visible = set(strategy.high_level_keys)
    if record.compatibility.part_family == "connecting_rod":
        # An overall rod envelope determines both boss outer diameters.  They
        # must be disclosed before the host can require and validate them.
        visible.update(
            {"big_end_outer_diameter_mm", "small_end_outer_diameter_mm"}
        )
    return tuple(item.key for item in record.parameters if item.key in visible)


def _contract_is_selectable(
    record: RecipeRecord,
    strategy: _DerivationStrategy,
    visible_keys: tuple[str, ...],
) -> bool:
    """Report structural route availability, never success for this brief."""

    parameter_keys = {item.key for item in record.parameters}
    if strategy.parameter_signature != parameter_keys or not visible_keys:
        return False
    declared_defaults = _declared_default_keys(record)
    optional_defaults = {item.key for item in record.parameters if not item.required}
    suspect_interface_defaults = {
        key
        for key in declared_defaults | optional_defaults
        if "register_bore" in key or key == "main_bore_diameter_mm"
    }
    return not suspect_interface_defaults


def _catalog_entry(recipe: _DiscoveredRecipe) -> SelectionCatalogEntry:
    strategy = _strategy_for(recipe.record)
    spec_by_key = {item.key: item for item in recipe.record.parameters}
    high_keys = _catalog_high_level_keys(recipe.record, strategy)
    return SelectionCatalogEntry(
        recipe_id=recipe.record.recipe_id,
        recipe_source_sha256=recipe.record.source.sha256,
        display_name=recipe.record.display_name,
        part_family=recipe.record.compatibility.part_family,
        fixed_features=recipe.record.compatibility.features,
        selectable=_contract_is_selectable(recipe.record, strategy, high_keys),
        high_level_parameters=tuple(
            CatalogParameter(
                key=key,
                kind=spec_by_key[key].kind,
                unit=spec_by_key[key].unit,
                minimum=spec_by_key[key].minimum,
                maximum=spec_by_key[key].maximum,
                enum_values=spec_by_key[key].enum_values,
            )
            for key in high_keys
        ),
        host_derived_parameters=tuple(sorted(set(spec_by_key).difference(high_keys))),
    )


def build_selection_task(
    brief: str, *, package_name: str = "recipe_library.recipes"
) -> SelectionTask:
    """Build the dynamic model task; no provider call is performed here."""

    if not isinstance(brief, str) or not brief.strip():
        raise ValueError("brief must be a non-empty string")
    encoded = brief.encode("utf-8")
    if len(encoded) > MAX_BRIEF_BYTES:
        raise ValueError("brief exceeds the bounded selection input size")
    catalog = tuple(_catalog_entry(item) for item in discover_recipes(package_name))
    return SelectionTask(
        brief=brief,
        brief_sha256=sha256_bytes(encoded),
        catalog=catalog,
        instructions=(
            "Select only a catalog entry whose fixed geometry covers every stated requirement.",
            "Emit every listed high-level parameter that has exact brief evidence. If a required "
            "listed quantity lacks evidence, use not_attempted; an explicit claim overrides a "
            "declared host fill.",
            "For a connecting rod with an overall envelope, emit both boss outer diameters; "
            "the host validates them against centre distance and the complete envelope.",
            "For select_recipe, include every catalog fixed_features entry exactly once in "
            "requested_features; if any fixed feature lacks exact brief evidence, use "
            "not_attempted with missing_parameter.",
            "Each parameter and requested feature must cite an exact non-empty span from the brief.",
            "One exact plural span may support multiple parameters only when it explicitly applies "
            "the same dimension to every named feature.",
            "An overall X x Y x Z span may evidence a part length, width, or thickness only when "
            "that axis mapping is unambiguous; when the unit appears only after Z, cite the complete "
            "exact overall span for every mapped axis and never invent an abbreviated X-unit span.",
            "Use not_attempted for ambiguity, missing values, unknown values, or values outside bounds.",
            "Use raw_authoring only when no discovered selectable recipe covers the part family.",
            "A selection is an execution attempt, never a correctness or verification verdict.",
        ),
    )


def selection_output_schema() -> dict[str, Any]:
    """Return the separate strict JSON schema for model selection output."""

    return _PROPOSAL_ADAPTER.json_schema()


# A LEADING ```json FENCE IS NOT A BAD ANSWER.
#
# Measured 2026-08-06 against the live selection path, after the JSON diagnostic began
# reporting its offset:
#
#     first 70 repr: '```json\n{\n  "action": "raw_authoring",\n  "reason_code": "no_cove'
#     DIAGNOSTIC: JSONDecodeError: Expecting value at char 0
#
# Character 0, so not truncation -- three backticks came before the object. And the object
# inside was CORRECT: `raw_authoring` / `no_covered_recipe` is the selector reporting that
# no catalogued family covers a tri-metal journal bearing. Three consecutive V8 runs
# discarded that answer as `invalid_selection_output` -- 16 parts of the first 25, then 13
# of 28, then 7 of 11 -- a phrase that blames the model for punctuation the host would not
# tolerate.
#
# Fencing began when every router tier moved to thinking=high. This call cannot be
# schema-constrained the way `complete_structured` calls are: it travels through
# `call_with_usage_bounded`, which carries no `response_schema` down the bounded transport.
#
# `generation_loop.prompting.normalize_model_output` already strips this wrapper off
# authored CAD source for the same reason. It is not imported here because recipe-library
# sits BELOW generation-loop and must not depend upward.
#
# ONLY THE WRAPPER. Prose around the object is still a failure and still says so: a model
# that explains itself instead of answering has not answered, and digging an object out of
# a paragraph would hide that.
_FENCED = re.compile(r"\A```[A-Za-z0-9_+-]*[ \t]*\r?\n(?P<body>.*?)\r?\n?```\s*\Z", re.DOTALL)


def _unfenced(text: str) -> str:
    """Return *text* with one surrounding markdown fence removed, if it has one."""

    match = _FENCED.match(text.strip())
    return match.group("body") if match else text


def _decode_proposal(value: Mapping[str, Any] | str | bytes) -> ModelSelectionProposal:
    if isinstance(value, bytes):
        text = value.decode("utf-8")
        decoded = json.loads(_unfenced(text), object_pairs_hook=_reject_duplicate_pairs)
    elif isinstance(value, str):
        decoded = json.loads(_unfenced(value), object_pairs_hook=_reject_duplicate_pairs)
    elif isinstance(value, Mapping):
        decoded = dict(value)
    else:
        raise ValueError("selection output must be a JSON object")
    if not isinstance(decoded, dict):
        raise ValueError("selection output must be a JSON object")
    # JSON-mode validation preserves strict wire types while accepting JSON arrays
    # for immutable tuple fields.
    return _PROPOSAL_ADAPTER.validate_json(canonical_json_bytes(decoded))


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _normalized_words(value: str) -> tuple[str, ...]:
    return tuple(_WORD_RE.findall(value.casefold().replace("_", " ")))


def _exact_evidence(brief: str, evidence: str) -> bool:
    return evidence in brief and bool(evidence.strip())


def _family_evidence_matches(brief: str, evidence: str, record: RecipeRecord) -> bool:
    if not _exact_evidence(brief, evidence):
        return False
    expected = _normalized_words(record.compatibility.part_family)
    observed = set(_normalized_words(evidence))
    return bool(expected) and all(word in observed for word in expected)


def _unit_evidence_matches(unit: str, evidence: str) -> bool:
    words = set(_normalized_words(evidence))
    normalized_unit = unit.casefold()
    if normalized_unit == "deg":
        return bool({"deg", "degree", "degrees"} & words) or "°" in evidence
    return normalized_unit in words


def _value_evidence_matches(value: CanonicalScalar, evidence: str, unit: str | None) -> bool:
    if isinstance(value, bool):
        return str(value).casefold() in evidence.casefold()
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return False
        numbers = tuple(float(match.group(0)) for match in _NUMBER_RE.finditer(evidence))
        if not any(math.isclose(float(value), item, rel_tol=0.0, abs_tol=1e-9) for item in numbers):
            return False
        if unit is not None and not _unit_evidence_matches(unit, evidence):
            return False
        return True
    return value.casefold() in evidence.casefold()


def _overall_envelope(value: str) -> tuple[float, float, float] | None:
    match = _OVERALL_ENVELOPE_RE.search(value)
    if match is None:
        return None
    return tuple(float(item) for item in match.groups())  # type: ignore[return-value]


def _required_claim_keys(
    strategy: _DerivationStrategy, record: RecipeRecord, brief: str
) -> set[str]:
    required = set(strategy.high_level_keys)
    if (
        record.compatibility.part_family == "connecting_rod"
        and _overall_envelope(brief) is not None
    ):
        required.update(
            {"big_end_outer_diameter_mm", "small_end_outer_diameter_mm"}
        )
    return required


def _connecting_rod_envelope_evidence_matches(
    *,
    key: str,
    value: CanonicalScalar,
    evidence: str,
    proposal_values: Mapping[str, CanonicalScalar],
) -> bool:
    if key not in {"big_end_outer_diameter_mm", "small_end_outer_diameter_mm"}:
        return False
    envelope = _overall_envelope(evidence)
    if envelope is None or not _unit_evidence_matches("mm", evidence):
        return False
    try:
        length, width, thickness = envelope
        centre = float(proposal_values["centre_to_centre_mm"])
        big_outer = float(proposal_values["big_end_outer_diameter_mm"])
        small_outer = float(proposal_values["small_end_outer_diameter_mm"])
        end_thickness = float(proposal_values["end_thickness_mm"])
    except (KeyError, TypeError, ValueError):
        return False
    expected_length = centre + big_outer / 2.0 + small_outer / 2.0
    return (
        math.isclose(float(value), float(proposal_values[key]), rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(length, expected_length, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(width, big_outer, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(thickness, end_thickness, rel_tol=0.0, abs_tol=1e-9)
    )


def _claim_evidence_matches(
    *,
    record: RecipeRecord,
    key: str,
    value: CanonicalScalar,
    evidence: str,
    unit: str | None,
    proposal_values: Mapping[str, CanonicalScalar],
) -> bool:
    if _value_evidence_matches(value, evidence, unit):
        return True
    return (
        record.compatibility.part_family == "connecting_rod"
        and _connecting_rod_envelope_evidence_matches(
            key=key,
            value=value,
            evidence=evidence,
            proposal_values=proposal_values,
        )
    )


def _normalize_claim_value(kind: str, value: CanonicalScalar) -> CanonicalScalar:
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("integer high-level parameter has a non-integer value")
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("numeric high-level parameter has a non-numeric value")
        normalized = float(value)
        if not math.isfinite(normalized):
            raise ValueError("numeric high-level parameter is non-finite")
        return normalized
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError("boolean high-level parameter has a non-boolean value")
        return value
    if not isinstance(value, str):
        raise ValueError("enum high-level parameter has a non-string value")
    return value


def _obvious_family_matches(
    brief: str, recipes: tuple[_DiscoveredRecipe, ...]
) -> tuple[_DiscoveredRecipe, ...]:
    """Recipes that can actually build this brief, not merely share a noun with it.

    A SHARED FAMILY WORD IS NOT COVERAGE. Measured 2026-08-06: a V8 run built 0 parts of 15
    attempted, 8 refused as `covered_recipe_not_selected`. The flywheel is the clearest --

        brief   "Flywheel disc with a shrunk-on ring gear and a 6-bolt crankshaft flange"
        recipe  rcp-lattice-engine-flywheel-v1
                features ("annular_rim", "inertia_sized_web", "keyed_hub")
                parameters including required_inertia_kg_m2, keyway_width_mm

    -- matched on the single word "flywheel". The recipe builds a keyed-hub, inertia-sized
    flywheel; the brief describes a ring-gear-and-bolt-flange one. Nothing in the brief
    claims a keyed hub and nothing supplies an inertia. The recipe could never build that
    part, and refusing it produced no source, no solid and no measurement.

    Only reachable since descriptions began naming the part. The same flywheel briefed
    "circular plate" matched nothing, raw authoring stood, and that run published 182 of
    311. The description change is working as designed; this predicate is what it exposed.

    So a recipe covers a brief when its family is named AND every feature it declares
    itself to need is evidenced there. Both existing fences stand untouched -- raw
    authoring still requires `no_covered_recipe`, and that reason code is now TRUE when it
    is given rather than being routed around.
    """

    brief_words = _normalized_words(brief)
    padded = " " + " ".join(brief_words) + " "

    def named(phrase: str) -> bool:
        normalized = " ".join(_normalized_words(phrase))
        return bool(normalized) and f" {normalized} " in padded

    return tuple(
        recipe for recipe in recipes if named(recipe.record.compatibility.part_family)
    )


def _covering_matches(
    brief: str, recipes: tuple[_DiscoveredRecipe, ...]
) -> tuple[_DiscoveredRecipe, ...]:
    """Recipes that can actually BUILD this brief, not merely share a noun with it.

    SEPARATE FROM `_obvious_family_matches` BECAUSE THEY ANSWER DIFFERENT QUESTIONS, and
    for a while one function answered both. "Which recipe did the model probably mean when
    it omitted the id" is a guess, and a loose name match is the right basis for it.
    "Does a recipe cover this brief, such that declining it is a refusable offence" is a
    claim, and a name match is not enough basis for that. Tightening the shared predicate
    fixed the second and broke the first: a bracket brief stopped resolving to the bracket
    recipe and a `missing_parameter` decline was reported as malformed output.
    """

    brief_words = _normalized_words(brief)
    padded = " " + " ".join(brief_words) + " "

    def named(phrase: str) -> bool:
        normalized = " ".join(_normalized_words(phrase))
        return bool(normalized) and f" {normalized} " in padded

    return tuple(
        recipe
        for recipe in _obvious_family_matches(brief, recipes)
        if all(named(feature) for feature in recipe.record.compatibility.features)
    )


def _obvious_family_coverage(brief: str, recipes: tuple[_DiscoveredRecipe, ...]) -> bool:
    """Whether declining every recipe is a refusable offence for this brief."""

    return bool(_covering_matches(brief, recipes))


def _not_attempted(
    reason: ReasonCode,
    *,
    recipe_id: str | None = None,
    missing_keys: tuple[str, ...] = (),
    diagnostic: str | None = None,
) -> RoutingDecision:
    return RoutingDecision(
        disposition="not_attempted",
        recipe_id=recipe_id,
        missing_keys=tuple(sorted(set(missing_keys))),
        reason_code=reason,
        diagnostic=diagnostic,
    )


def _decode_diagnostic(error: Exception) -> str:
    """Name the failure without quoting the model's output.

    A pydantic ValidationError renders the offending INPUT VALUE in its message, so the
    message is never used. Only the exception type and, for a schema violation, the dotted
    field paths are taken. Bounded, because the routing payload is content-addressed.
    """

    kind = type(error).__name__
    if isinstance(error, ValidationError):
        paths = []
        for item in error.errors():
            location = ".".join(str(part) for part in item.get("loc", ()))
            if location and location not in paths:
                paths.append(location)
        if paths:
            return f"{kind}: {', '.join(paths)}"[:300]
    # A JSON failure needs its OFFSET, or the type is not a diagnosis. Measured 2026-08-06:
    # three runs of this defect resolved to the single word "JSONDecodeError", which rules
    # out a token budget and rules in nothing. At character 0 the answer never started as
    # JSON -- a markdown fence, or prose in front of it -- and the remedy is to strip or to
    # constrain the decoding. A thousand characters in, the answer started as JSON and
    # stopped, which is truncation wearing a different exception and wants the opposite
    # fix. Guessing between the two is what produced the wrong fix the first time.
    #
    # `.pos` is an integer and `.msg` is one of a fixed set of parser strings. Neither is
    # model output; `.doc`, which holds the whole answer, is never read.
    if isinstance(error, json.JSONDecodeError):
        return f"{kind}: {error.msg} at char {error.pos}"[:300]
    return kind[:300]


def _selection_payload_sha256(bundle: SelectionBundle) -> str:
    payload = bundle.model_dump(mode="json", exclude={"selection_sha256"})
    return sha256_bytes(canonical_json_bytes(payload))


def _make_bundle(
    *,
    record: RecipeRecord,
    brief_sha256: str,
    complete: Mapping[str, CanonicalScalar],
    requirements: SelectionRequirementSet,
) -> SelectionBundle:
    parameters = tuple(CanonicalParameter(key=key, value=complete[key]) for key in sorted(complete))
    structure = record.declared_output_structure
    record_binding = SelectionRecipeRecord(
        declared_output_structure=(
            None if structure is None else DeclaredOutputStructure(**structure)
        )
    )
    fields: dict[str, Any] = {
        "recipe_id": record.recipe_id,
        "recipe_source_sha256": record.source.sha256,
        "record": record_binding,
        "brief_sha256": brief_sha256,
        "canonical_parameters": parameters,
        "requirement_set_sha256": model_sha256(requirements),
    }
    provisional_payload = {
        "schema_version": "lattice.recipe-selection.v1",
        **fields,
        "record": record_binding.model_dump(mode="json"),
        "canonical_parameters": [item.model_dump(mode="json") for item in parameters],
        "validator_version": SELECTION_VALIDATOR_VERSION,
    }
    fields["selection_sha256"] = sha256_bytes(canonical_json_bytes(provisional_payload))
    return SelectionBundle(**fields)


def route_brief_selection(
    brief: str,
    model_output: Mapping[str, Any] | str | bytes,
    *,
    package_name: str = "recipe_library.recipes",
) -> RoutingDecision:
    """Validate a model proposal and return a selected, fallback, or fail-closed route.

    Invalid model output never falls through to raw authoring.  Only an explicit
    and host-checked ``raw_authoring`` proposal for an uncovered family does.
    """

    try:
        task = build_selection_task(brief, package_name=package_name)
        recipes = discover_recipes(package_name)
        proposal = _decode_proposal(model_output)
    except (
        RecipeDiscoveryError,
        UnicodeError,
        ValueError,
        ValidationError,
        json.JSONDecodeError,
    ) as error:
        return _not_attempted(
            "invalid_selection_output", diagnostic=_decode_diagnostic(error)
        )

    recipe_by_id = {item.record.recipe_id: item for item in recipes}
    if isinstance(proposal, NotAttemptedProposal):
        recipe = recipe_by_id.get(proposal.recipe_id) if proposal.recipe_id is not None else None
        if recipe is None and proposal.recipe_id is None:
            family_matches = _obvious_family_matches(brief, recipes)
            if len(family_matches) == 1:
                recipe = family_matches[0]
        if proposal.reason_code == "missing_parameter":
            if recipe is None:
                return _not_attempted("invalid_selection_output")
            strategy = _strategy_for(recipe.record)
            missing = _required_claim_keys(strategy, recipe.record, brief)
            missing.update(recipe.record.compatibility.features)
            return _not_attempted(
                "missing_parameter",
                recipe_id=recipe.record.recipe_id,
                missing_keys=tuple(missing),
            )
        return _not_attempted(
            proposal.reason_code,
            recipe_id=recipe.record.recipe_id if recipe is not None else None,
        )
    if isinstance(proposal, RawAuthoringProposal):
        if _obvious_family_coverage(brief, recipes):
            return _not_attempted("covered_recipe_not_selected")
        return RoutingDecision(disposition="raw_authoring", reason_code="no_covered_recipe")

    recipe = recipe_by_id.get(proposal.recipe_id)
    if recipe is None:
        return _not_attempted("unknown_parameter")
    strategy = _strategy_for(recipe.record)
    if not _family_evidence_matches(brief, proposal.family_evidence, recipe.record):
        return _not_attempted(
            "ambiguous_parameter", recipe_id=recipe.record.recipe_id
        )

    expected_keys = _required_claim_keys(strategy, recipe.record, brief)
    allowed_keys = {item.key for item in recipe.record.parameters}
    observed_keys = [claim.key for claim in proposal.parameters]
    if len(observed_keys) != len(set(observed_keys)):
        return _not_attempted(
            "ambiguous_parameter", recipe_id=recipe.record.recipe_id
        )
    unknown_keys = set(observed_keys) - allowed_keys
    if unknown_keys:
        return _not_attempted("unknown_parameter", recipe_id=recipe.record.recipe_id)
    missing_keys = expected_keys.difference(observed_keys)
    if missing_keys:
        return _not_attempted(
            "missing_parameter",
            recipe_id=recipe.record.recipe_id,
            missing_keys=tuple(missing_keys),
        )

    spec_by_key = {item.key: item for item in recipe.record.parameters}
    proposal_values = {claim.key: claim.value for claim in proposal.parameters}
    chosen: dict[str, CanonicalScalar] = {}
    requirements: list[RequirementValue] = []
    try:
        for claim in proposal.parameters:
            spec = spec_by_key[claim.key]
            if not _exact_evidence(brief, claim.evidence):
                return _not_attempted(
                    "ambiguous_parameter", recipe_id=recipe.record.recipe_id
                )
            value = _normalize_claim_value(spec.kind, claim.value)
            if not _claim_evidence_matches(
                record=recipe.record,
                key=claim.key,
                value=value,
                evidence=claim.evidence,
                unit=spec.unit,
                proposal_values=proposal_values,
            ):
                return _not_attempted(
                    "ambiguous_parameter", recipe_id=recipe.record.recipe_id
                )
            spec.validate_value(value)
            chosen[claim.key] = value
            requirements.append(
                RequirementValue(
                    key=claim.key,
                    value=value,
                    evidence_sha256=sha256_bytes(claim.evidence.encode("utf-8")),
                )
            )
    except (KeyError, TypeError, ValueError):
        return _not_attempted(
            "out_of_domain_parameter", recipe_id=recipe.record.recipe_id
        )

    supported_features = set(recipe.record.compatibility.features)
    feature_names = [claim.feature for claim in proposal.requested_features]
    if len(feature_names) != len(set(feature_names)):
        return _not_attempted(
            "ambiguous_parameter", recipe_id=recipe.record.recipe_id
        )
    observed_features = set(feature_names)
    if not observed_features.issubset(supported_features):
        return _not_attempted("unknown_parameter", recipe_id=recipe.record.recipe_id)
    missing_features = supported_features.difference(observed_features)
    if missing_features:
        return _not_attempted(
            "missing_parameter",
            recipe_id=recipe.record.recipe_id,
            missing_keys=tuple(missing_features),
        )
    feature_requirements: list[RequirementFeature] = []
    for claim in proposal.requested_features:
        if not _exact_evidence(brief, claim.evidence):
            return _not_attempted(
                "ambiguous_parameter", recipe_id=recipe.record.recipe_id
            )
        feature_requirements.append(
            RequirementFeature(
                feature=claim.feature,
                evidence_sha256=sha256_bytes(claim.evidence.encode("utf-8")),
            )
        )

    try:
        derived = strategy.derive(chosen, recipe.record)
        expected_complete_keys = {item.key for item in recipe.record.parameters}
        unresolved_keys = expected_complete_keys.difference(derived)
        if unresolved_keys:
            return _not_attempted(
                "missing_parameter",
                recipe_id=recipe.record.recipe_id,
                missing_keys=tuple(unresolved_keys),
            )
        if set(derived) != expected_complete_keys:
            return _not_attempted(
                "unsupported_selection_contract", recipe_id=recipe.record.recipe_id
            )
        independently_validated = recipe.record.validate_parameters(dict(derived))
        parameterized = recipe.parameterize(independently_validated)
        complete = parameterized.runner_parameters()
        if complete != independently_validated:
            return _not_attempted(
                "unsupported_selection_contract", recipe_id=recipe.record.recipe_id
            )
    except (AttributeError, TypeError, ValueError, ValidationError):
        return _not_attempted(
            "out_of_domain_parameter", recipe_id=recipe.record.recipe_id
        )

    requirement_set = SelectionRequirementSet(
        brief_sha256=task.brief_sha256,
        recipe_id=recipe.record.recipe_id,
        part_family=recipe.record.compatibility.part_family,
        parameter_requirements=tuple(sorted(requirements, key=lambda item: item.key)),
        feature_requirements=tuple(sorted(feature_requirements, key=lambda item: item.feature)),
        runtime_verification_stages=_RUNTIME_VERIFICATION_STAGES,
        runtime_verdicts=_RUNTIME_VERDICTS,
    )
    bundle = _make_bundle(
        record=recipe.record,
        brief_sha256=task.brief_sha256,
        complete=complete,
        requirements=requirement_set,
    )
    return RoutingDecision(
        disposition="selected_recipe",
        selection=BoundSelection(bundle=bundle, requirement_set=requirement_set),
        recipe_id=recipe.record.recipe_id,
        reason_code="selected_recipe",
    )


def verify_bound_selection(
    selection: BoundSelection,
    brief: str,
    *,
    package_name: str = "recipe_library.recipes",
) -> None:
    """Re-verify all immutable selection bindings before recipe execution.

    This function verifies selection integrity only.  It intentionally returns
    no correctness verdict and performs no geometry verification.
    """

    brief_sha256 = sha256_bytes(brief.encode("utf-8"))
    if brief_sha256 != selection.bundle.brief_sha256:
        raise ValueError("selection brief hash does not match the supplied brief")
    recipes = {item.record.recipe_id: item for item in discover_recipes(package_name)}
    recipe = recipes.get(selection.bundle.recipe_id)
    if recipe is None:
        raise ValueError("selected recipe is not present in the dynamic catalog")
    if recipe.record.source.sha256 != selection.bundle.recipe_source_sha256:
        raise ValueError("selected recipe source hash no longer matches the catalog")
    current_structure = recipe.record.declared_output_structure
    bound_structure = selection.bundle.record.declared_output_structure
    serialized_bound_structure = (
        None if bound_structure is None else dict(bound_structure)
    )
    if serialized_bound_structure != current_structure:
        raise ValueError("selected recipe output structure no longer matches the catalog")
    complete = selection.bundle.runner_parameters()
    expected_keys = {item.key for item in recipe.record.parameters}
    if set(complete) != expected_keys:
        raise ValueError("selection no longer carries the complete parameter set")
    strategy = _strategy_for(recipe.record)
    requirements = selection.requirement_set
    if requirements.part_family != recipe.record.compatibility.part_family:
        raise ValueError("selection requirement family does not match the recipe")
    requirement_values = {item.key: item.value for item in requirements.parameter_requirements}
    required_claims = _required_claim_keys(strategy, recipe.record, brief)
    if not required_claims.issubset(requirement_values):
        raise ValueError("selection requirements omit a required brief parameter")
    if not set(requirement_values).issubset(expected_keys):
        raise ValueError("selection requirements contain an unknown recipe parameter")
    if any(complete[key] != value for key, value in requirement_values.items()):
        raise ValueError("selection requirements disagree with complete parameters")
    if {item.feature for item in requirements.feature_requirements} != set(
        recipe.record.compatibility.features
    ):
        raise ValueError("selection requirements do not contain every fixed recipe feature")
    validated = recipe.record.validate_parameters(complete)
    parameterized = recipe.parameterize(validated)
    if parameterized.runner_parameters() != complete:
        raise ValueError("selected parameters are not canonical under the host validator")
    if model_sha256(requirements) != selection.bundle.requirement_set_sha256:
        raise ValueError("selection requirement-set hash mismatch")
    if _selection_payload_sha256(selection.bundle) != selection.bundle.selection_sha256:
        raise ValueError("selection bundle hash mismatch")


def canonical_selection_bytes(selection: BoundSelection) -> bytes:
    """Serialize a bound selection to the one canonical UTF-8 JSON encoding."""

    return canonical_json_bytes(selection)


__all__ = [
    "BoundSelection",
    "CanonicalParameter",
    "CatalogParameter",
    "DeclaredOutputStructure",
    "HighLevelParameterClaim",
    "ModelSelectionProposal",
    "NotAttemptedProposal",
    "RawAuthoringProposal",
    "RecipeDiscoveryError",
    "RequestedFeatureClaim",
    "RoutingDecision",
    "SELECTION_VALIDATOR_VERSION",
    "SelectRecipeProposal",
    "SelectionBundle",
    "SelectionCatalogEntry",
    "SelectionRecipeRecord",
    "SelectionRequirementSet",
    "SelectionTask",
    "build_selection_task",
    "canonical_selection_bytes",
    "discover_recipes",
    "discovered_recipe_records",
    "route_brief_selection",
    "selection_output_schema",
    "verify_bound_selection",
]
