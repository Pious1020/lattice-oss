"""Compose model-planned parts into API-native assembly runs."""

from .composer import AssemblyComposer, compose_design, compose_refusal
from .generated_cad import generate_part_with_generated_cad
from .engine_bom import (
    ArtifactEvidencePath,
    EngineBOMAssessment,
    EngineBOMInstance,
    EngineBOMRequirement,
    ENGINE_REQUIRED_CRANK_CYCLE_DEG,
    MOTION_PART_IDS,
    assess_single_cylinder_engine_bom,
    default_single_cylinder_engine_bom,
    engine_motion_step_paths,
)
from .engine_verification import (
    EnginePartArtifact,
    EngineVerificationOutcome,
    EngineVerificationRequest,
    EngineVerificationRunner,
)
from .engine_mating import (
    CONNECTING_ROD,
    CRANKSHAFT_THROW,
    CYLINDER_LINER,
    PISTON,
    WRIST_PIN,
    InterfaceParameterBinding,
    MatingPlan,
    compose_verified_mating_set,
    default_reciprocating_engine_mating_plan,
    engine_feature_selectors,
)
from .models import CompositionResult, PartCompositionStatus, ValidationTier
from .tiered_controller import MOCKUP_DISCLOSURE, TieredDesignRunController
from .dfma_analysis import (
    AssemblyAnalysisResult,
    AssemblyAnalyzer,
    AssemblyFinding,
    AssemblySuitability,
    analyze_assembly,
)

__all__ = [
    "AssemblyComposer",
    "AssemblyAnalysisResult",
    "AssemblyAnalyzer",
    "AssemblyFinding",
    "AssemblySuitability",
    "ArtifactEvidencePath",
    "CONNECTING_ROD",
    "CRANKSHAFT_THROW",
    "CYLINDER_LINER",
    "CompositionResult",
    "EngineBOMAssessment",
    "EngineBOMInstance",
    "EngineBOMRequirement",
    "ENGINE_REQUIRED_CRANK_CYCLE_DEG",
    "EnginePartArtifact",
    "EngineVerificationOutcome",
    "EngineVerificationRequest",
    "EngineVerificationRunner",
    "InterfaceParameterBinding",
    "MOCKUP_DISCLOSURE",
    "MOTION_PART_IDS",
    "PISTON",
    "MatingPlan",
    "WRIST_PIN",
    "PartCompositionStatus",
    "TieredDesignRunController",
    "ValidationTier",
    "analyze_assembly",
    "assess_single_cylinder_engine_bom",
    "compose_design",
    "compose_refusal",
    "compose_verified_mating_set",
    "default_reciprocating_engine_mating_plan",
    "default_single_cylinder_engine_bom",
    "engine_feature_selectors",
    "engine_motion_step_paths",
    "generate_part_with_generated_cad",
]
