from .codegen import generate_script, ir_hash
from .feature_kernel import (
    FEATURE_TOOL_NUMBERS,
    KERNEL_PROTOCOL_VERSION,
    FeatureDiagnostic,
    FeatureExecutionError,
    FeatureExecutionResult,
    build_feature_shape,
    canonicalize_feature_plan,
    execute_feature_plan,
    generate_feature_source,
)
from .ir_plan import generate_cad_ir_plan
from .topology import (
    ResolvedSelection,
    SelectorResolutionError,
    observe_topology,
    resolve_semantic_selector,
    snapshot_topology,
)

__all__ = [
    "FEATURE_TOOL_NUMBERS",
    "KERNEL_PROTOCOL_VERSION",
    "FeatureDiagnostic",
    "FeatureExecutionError",
    "FeatureExecutionResult",
    "ResolvedSelection",
    "SelectorResolutionError",
    "build_feature_shape",
    "canonicalize_feature_plan",
    "execute_feature_plan",
    "generate_cad_ir_plan",
    "generate_feature_source",
    "generate_script",
    "ir_hash",
    "observe_topology",
    "resolve_semantic_selector",
    "snapshot_topology",
]
