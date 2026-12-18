"""Flag-gated, telemetry-only recipe selection for design runs.

This module deliberately stops at structured retrieval metadata.  It never
loads, adapts, or executes recipe source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from design_state import Entity, PartSpec
from recipe_library import (
    RecipeFeatureConfig,
    RecipeQuery,
    RecipeRetriever,
    RetrievalCandidate,
)


class RecipeStoreReader(Protocol):
    """The read-only store surface consumed by ``RecipeRetriever``."""

    def list(self) -> tuple[object, ...]: ...


@dataclass(frozen=True)
class OrchestratorConfig:
    """Runtime feature configuration; recipe retrieval is closed by default."""

    recipe_feature: RecipeFeatureConfig = field(default_factory=RecipeFeatureConfig)
    recipe_store: RecipeStoreReader | None = None

    def build_recipe_retriever(self) -> RecipeRetriever | None:
        if not self.recipe_feature.enabled:
            return None
        if self.recipe_store is None:
            raise ValueError("enabled recipe retrieval requires an explicit recipe store")
        return RecipeRetriever(self.recipe_store, feature=self.recipe_feature)


@dataclass(frozen=True)
class RecipeSelection:
    part_spec_id: str
    query: RecipeQuery
    candidate: RetrievalCandidate


def _first_parameter(parameters: dict, *keys: str) -> object | None:
    return next((parameters[key] for key in keys if key in parameters), None)


def _query_for_part(spec: PartSpec) -> RecipeQuery | None:
    """Translate the existing deterministic part contract into retrieval terms."""

    template = spec.template or ""
    if template.startswith("enclosure_"):
        part_family = "enclosure"
        parameter_aliases = {
            "height_mm": ("height_mm", "thickness_mm"),
            "length_mm": ("length_mm", "size_x_mm", "size_mm"),
            "width_mm": ("width_mm", "size_y_mm", "size_mm"),
        }
    elif template == "plate" or template.endswith("_plate"):
        part_family = "plate"
        parameter_aliases = {
            "length_mm": ("length_mm", "size_x_mm", "size_mm"),
            "thickness_mm": ("thickness_mm",),
            "width_mm": ("width_mm", "size_y_mm", "size_mm"),
        }
    else:
        return None

    parameters = {
        target: value
        for target, aliases in parameter_aliases.items()
        if (value := _first_parameter(spec.parameters, *aliases)) is not None
    }
    if len(parameters) != len(parameter_aliases):
        return None

    processes = {
        "FDM": ("additive",),
        "SLA": ("additive",),
        "CNC": ("subtractive",),
        "sheet": ("subtractive",),
        "none": (),
    }[spec.process]
    return RecipeQuery(
        part_family=part_family,
        required_features=("rectangular_prism",),
        required_processes=processes,
        parameters=parameters,
    )


def select_recipe(
    retriever: RecipeRetriever,
    entities: list[Entity],
) -> RecipeSelection | None:
    """Choose the first compatible candidate in canonical design-state order."""

    for entity in entities:
        if not isinstance(entity, PartSpec):
            continue
        query = _query_for_part(entity)
        if query is None:
            continue
        result = retriever.retrieve(query, limit=1)
        if result.candidates:
            return RecipeSelection(
                part_spec_id=entity.id,
                query=query,
                candidate=result.candidates[0],
            )
    return None
