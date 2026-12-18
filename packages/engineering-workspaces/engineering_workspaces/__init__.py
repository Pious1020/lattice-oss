"""Public shared contracts for governed engineering workspaces."""

from .artifacts import (
    ArtifactBatchItem,
    ArtifactBatchPublisher,
    ArtifactPublisher,
    ArtifactRef,
    ArtifactResolver,
    ContentAddressedArtifactStore,
    ResolvedArtifact,
)
from .adversarial import CompositionGrammar, CompositionSpec
from .authoring_protocol import PatchBundle, PromptKind, PromptRegistry
from .contained_executor import (
    CadRunnerContainedExecutor,
    ContainedExecutionUnavailable,
    ContainedExecutor,
    ExecutionResult,
)
from .provider import (
    EngineeringCapabilityUnavailable,
    build_engineering_tools,
    engineering_descriptors,
)
from .generated_workspace import (
    GeneratedEngineeringWorkspace,
    SourceCandidateMetadata,
    WorkspaceError,
)
from .publication import PublicationGate, PublicationStatus
from .repair import DiagnosticClass, RepairStateMachine, route_diagnostic
from .tool_plugins import ToolPluginManifest, ToolPluginRegistry

__all__ = [
    "ArtifactBatchItem",
    "ArtifactBatchPublisher",
    "ArtifactRef",
    "ArtifactPublisher",
    "ArtifactResolver",
    "CadRunnerContainedExecutor",
    "ContainedExecutionUnavailable",
    "ContainedExecutor",
    "CompositionGrammar",
    "CompositionSpec",
    "ContentAddressedArtifactStore",
    "DiagnosticClass",
    "ExecutionResult",
    "EngineeringCapabilityUnavailable",
    "GeneratedEngineeringWorkspace",
    "PatchBundle",
    "PromptKind",
    "PromptRegistry",
    "PublicationGate",
    "PublicationStatus",
    "RepairStateMachine",
    "ResolvedArtifact",
    "SourceCandidateMetadata",
    "ToolPluginManifest",
    "ToolPluginRegistry",
    "WorkspaceError",
    "build_engineering_tools",
    "engineering_descriptors",
    "route_diagnostic",
]
