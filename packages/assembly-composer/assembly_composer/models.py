"""Public result contracts for full-assembly composition."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from design_planner import RefusalReport
from pydantic import BaseModel, ConfigDict, Field


ValidationTier = Literal["proven", "mockup"]


class PartCompositionStatus(BaseModel):
    """One planner component's generation outcome."""

    model_config = ConfigDict(extra="forbid")

    component_id: str
    brief_id: str | None = None
    status: Literal["reused", "generated", "generated_with_warnings", "failed"]
    verdict: str
    method_class: Literal[
        "generated_cad_authoring",
        "not_attempted",
        "recipe_adaptation",
    ] = "not_attempted"
    recipe_id: str | None = None
    step: str | None = None
    stl: str | None = None
    failure_reasons: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class CompositionResult:
    """Terminal projection consumed by the API job index."""

    run_id: str
    run_dir: Path
    generation: str
    tier: ValidationTier
    assumptions: tuple[str, ...]
    parts: tuple[PartCompositionStatus, ...]
    partial: bool
    passed: bool
    state: str
    refusal: RefusalReport | None = None
    package_path: Path | None = None

    def job_fields(self) -> dict[str, object]:
        return {
            "assumptions": list(self.assumptions),
            "generation": self.generation,
            "partial": self.partial,
            "parts": [part.model_dump(mode="json") for part in self.parts],
            "passed": self.passed,
            "refusal": (
                self.refusal.model_dump(mode="json") if self.refusal is not None else None
            ),
            "run_dir": str(self.run_dir),
            "state": self.state,
            "tier": self.tier,
        }
