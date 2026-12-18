"""Typed, fail-closed capability planning for advanced CAD tools 22--36."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from design_state import InputArtifact
from pydantic import BaseModel, ConfigDict, Field, model_validator


CapabilityTier = Literal["exact", "approximate", "inspection_only"]
ModelingMethod = Literal["parametric", "freeform", "hybrid", "reference_only"]
ClarificationCategory = Literal[
    "interfaces",
    "dimensions",
    "materials",
    "process",
    "motion",
    "loads",
    "tolerances",
]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FormArgs(_Args):
    component_id: str
    cage: dict[str, Any]
    subdivision_level: int = Field(default=2, ge=0, le=6)
    symmetry: Literal["none", "x", "y", "z"] = "none"


class EditFormArgs(_Args):
    form_node_id: str
    selection_ids: list[str] = Field(min_length=1)
    operation: Literal["translate", "rotate", "scale", "crease"]
    values: list[float] = Field(min_length=1, max_length=4)
    falloff_radius: float | None = Field(default=None, gt=0)
    preserve_symmetry: bool = True


class ThickenArgs(_Args):
    surface_node_id: str
    thickness_mm: float = Field(gt=0)
    direction: Literal["inward", "outward", "two_sided"]


class PatchArgs(_Args):
    boundary_refs: list[str] = Field(min_length=1)
    continuity: Literal["position", "tangent", "curvature"] = "position"


class StitchArgs(_Args):
    surface_node_ids: list[str] = Field(min_length=2)
    tolerance_mm: float = Field(gt=0)


class JointArgs(_Args):
    component_a: str
    component_b: str
    joint_type: Literal["rigid", "revolute", "slider"]
    interface_a: str
    interface_b: str
    lower_limit: float | None = None
    upper_limit: float | None = None


class AsBuiltJointArgs(JointArgs):
    preserve_current_placement: Literal[True] = True


class DriveJointsArgs(_Args):
    joint_node_id: str
    start: float
    stop: float
    samples: int = Field(default=25, ge=2, le=1000)


class ContactSetsArgs(_Args):
    component_pairs: list[tuple[str, str]] = Field(min_length=1)
    excluded_pairs: list[tuple[str, str]] = Field(default_factory=list)


class MeasureArgs(_Args):
    measurement: Literal[
        "distance",
        "minimum_clearance",
        "angle",
        "length",
        "radius",
        "diameter",
        "area",
        "volume",
        "center_of_mass",
        "bounding_box",
    ]
    references: list[str] = Field(min_length=1)
    density_kg_m3: float | None = Field(default=None, gt=0)


class SectionArgs(_Args):
    body_refs: list[str] = Field(min_length=1)
    plane_ref: str
    wall_distances: bool = False


class InterferenceArgs(_Args):
    component_refs: list[str] = Field(min_length=2)
    include_contact_only: bool = True


class PlaneArgs(_Args):
    method: Literal["offset", "angled", "three_point", "tangent", "midplane"]
    references: list[str] = Field(min_length=1, max_length=3)
    offset_mm: float | None = None
    angle_deg: float | None = None


class AxisArgs(_Args):
    method: Literal["cylinder", "cone", "two_points", "intersection"]
    references: list[str] = Field(min_length=1, max_length=2)


class PointArgs(_Args):
    method: Literal["coordinates", "center", "intersection", "projection"]
    references: list[str] = Field(default_factory=list, max_length=3)
    coordinates_mm: tuple[float, float, float] | None = None


class CapabilityDescriptor(BaseModel):
    """Canonical registry entry; dependency IDs describe valid upstream tools."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool_id: int
    name: str
    tier: CapabilityTier
    argument_model: str
    upstream_tool_ids: tuple[int, ...] = ()
    notes: str


_TOOL_SPECS: tuple[tuple[int, str, CapabilityTier, type[_Args], tuple[int, ...], str], ...] = (
    (22, "form_sculpt", "approximate", FormArgs, (), "Subdivision cage; not Fusion T-Spline."),
    (23, "edit_form", "approximate", EditFormArgs, (22, 23), "Transactional cage edit."),
    (24, "thicken", "approximate", ThickenArgs, (22, 23, 25, 26), "Discrete offset with topology evidence."),
    (25, "patch", "approximate", PatchArgs, (22, 23, 26, 34, 35, 36), "Continuity may be downgraded with evidence."),
    (26, "stitch", "approximate", StitchArgs, (22, 23, 25), "Discrete sewing with topology evidence."),
    (27, "joint", "exact", JointArgs, (34, 35, 36), "Rigid, revolute, or slider."),
    (28, "as_built_joint", "exact", AsBuiltJointArgs, (34, 35, 36), "Preserves current placement."),
    (29, "drive_joints", "exact", DriveJointsArgs, (27, 28), "Deterministic sampled kinematics."),
    (30, "contact_sets", "approximate", ContactSetsArgs, (27, 28, 29), "Broad phase plus available exact checks."),
    (31, "measure", "inspection_only", MeasureArgs, (22, 23, 24, 25, 26, 34, 35, 36), "Reports only measured evidence."),
    (32, "section_analysis", "inspection_only", SectionArgs, (22, 23, 24, 25, 26, 34), "Reference-plane section evidence."),
    (33, "interference", "inspection_only", InterferenceArgs, (22, 23, 24, 25, 26), "Contact and penetration distinguished."),
    (34, "construct_plane", "exact", PlaneArgs, (), "Reference geometry only."),
    (35, "construct_axis", "exact", AxisArgs, (34, 36), "Reference geometry only."),
    (36, "construct_point", "exact", PointArgs, (34, 35), "Reference geometry only."),
)

CAPABILITY_REGISTRY: dict[int, CapabilityDescriptor] = {
    tool_id: CapabilityDescriptor(
        tool_id=tool_id,
        name=name,
        tier=tier,
        argument_model=args.__name__,
        upstream_tool_ids=dependencies,
        notes=notes,
    )
    for tool_id, name, tier, args, dependencies, notes in _TOOL_SPECS
}
_ARGUMENT_MODELS = {tool_id: args for tool_id, _, _, args, _, _ in _TOOL_SPECS}


def capability_descriptor(tool_id: int) -> CapabilityDescriptor:
    """Return one known descriptor or fail instead of fabricating a capability."""

    try:
        return CAPABILITY_REGISTRY[tool_id]
    except KeyError as exc:
        raise ValueError(f"unknown advanced CAD tool ID {tool_id}; expected 22 through 36") from exc


def validate_tool_arguments(tool_id: int, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize arguments using the tool's exact Pydantic schema."""

    capability_descriptor(tool_id)
    return _ARGUMENT_MODELS[tool_id].model_validate(arguments).model_dump(
        mode="json", exclude_none=True
    )


class ReferenceGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^ref-[a-z0-9]+(?:-[a-z0-9]+)*$")
    artifact_id: str
    selector: str = Field(min_length=1)
    intended_use: str = Field(min_length=1)


class CapabilityFeature(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^feat-[a-z0-9]+(?:-[a-z0-9]+)*$")
    component_id: str
    description: str = Field(min_length=1)
    method: ModelingMethod
    tool_node_ids: list[str] = Field(min_length=1)
    reference_ids: list[str] = Field(default_factory=list)


class CapabilityComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^cmp-[a-z0-9]+(?:-[a-z0-9]+)*$")
    name: str = Field(min_length=1)
    function: str = Field(min_length=1)
    feature_ids: list[str] = Field(min_length=1)


class ToolPlanNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^tool-[a-z0-9]+(?:-[a-z0-9]+)*$")
    tool_id: int
    depends_on: list[str] = Field(default_factory=list)
    arguments: dict[str, Any]
    expected_evidence: list[str] = Field(min_length=1)
    capability_tier: CapabilityTier

    @model_validator(mode="after")
    def _known_tool_and_valid_args(self) -> ToolPlanNode:
        descriptor = capability_descriptor(self.tool_id)
        if self.capability_tier != descriptor.tier:
            raise ValueError(
                f"tool {self.tool_id} capability tier must be {descriptor.tier!r}"
            )
        self.arguments = validate_tool_arguments(self.tool_id, self.arguments)
        return self


class ClarificationNeed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: ClarificationCategory
    question: str = Field(min_length=1)
    blocks_node_ids: list[str] = Field(default_factory=list)
    required: bool = True


class CapabilityPlan(BaseModel):
    """A validated feature decomposition and acyclic executable tool graph."""

    model_config = ConfigDict(extra="forbid")

    brief: str = Field(min_length=1)
    components: list[CapabilityComponent] = Field(min_length=1)
    features: list[CapabilityFeature] = Field(min_length=1)
    tool_nodes: list[ToolPlanNode] = Field(min_length=1)
    attachments: list[InputArtifact] = Field(default_factory=list)
    references: list[ReferenceGeometry] = Field(default_factory=list)
    clarification_needs: list[ClarificationNeed] = Field(default_factory=list)
    readiness: Literal["ready", "needs_clarification"]

    @model_validator(mode="after")
    def _validate_graph(self) -> CapabilityPlan:
        component_ids = _unique([item.id for item in self.components], "component")
        feature_ids = _unique([item.id for item in self.features], "feature")
        node_ids = _unique([item.id for item in self.tool_nodes], "tool node")
        artifact_ids = _unique([item.id for item in self.attachments], "attachment")
        reference_ids = _unique([item.id for item in self.references], "reference")
        for component in self.components:
            unknown = set(component.feature_ids) - feature_ids
            if unknown:
                raise ValueError(f"component {component.id} references unknown features {sorted(unknown)}")
        for feature in self.features:
            if feature.component_id not in component_ids:
                raise ValueError(f"feature {feature.id} references unknown component")
            if set(feature.tool_node_ids) - node_ids:
                raise ValueError(f"feature {feature.id} references unknown tool nodes")
            if set(feature.reference_ids) - reference_ids:
                raise ValueError(f"feature {feature.id} references unknown geometry")
        for reference in self.references:
            if reference.artifact_id not in artifact_ids:
                raise ValueError(f"reference {reference.id} references unknown attachment")
        graph = {node.id: set(node.depends_on) for node in self.tool_nodes}
        nodes_by_id = {node.id: node for node in self.tool_nodes}
        for node_id, dependencies in graph.items():
            unknown = dependencies - node_ids
            if unknown:
                raise ValueError(f"tool node {node_id} has unknown dependencies {sorted(unknown)}")
            if node_id in dependencies:
                raise ValueError(f"tool node {node_id} depends on itself")
        _assert_acyclic(graph)
        for node_id, dependencies in graph.items():
            descriptor = capability_descriptor(nodes_by_id[node_id].tool_id)
            if descriptor.upstream_tool_ids:
                invalid = {
                    nodes_by_id[dependency].tool_id
                    for dependency in dependencies
                    if nodes_by_id[dependency].tool_id not in descriptor.upstream_tool_ids
                }
                if invalid:
                    raise ValueError(
                        f"tool node {node_id} has incompatible upstream tool IDs "
                        f"{sorted(invalid)}"
                    )
            _validate_argument_node_references(nodes_by_id[node_id], dependencies)
        if self.readiness == "ready" and any(item.required for item in self.clarification_needs):
            raise ValueError("a ready plan cannot contain required clarification needs")
        if self.readiness == "needs_clarification" and not any(
            item.required for item in self.clarification_needs
        ):
            raise ValueError("needs_clarification requires at least one required question")
        for need in self.clarification_needs:
            if set(need.blocks_node_ids) - node_ids:
                raise ValueError("clarification need references unknown tool nodes")
        return self


class UnsupportedOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    closest_supported_tools: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def _known_alternatives(self) -> UnsupportedOperation:
        for tool_id in self.closest_supported_tools:
            capability_descriptor(tool_id)
        return self


class CapabilityPlanningResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_type: Literal["plan", "refusal"]
    plan: CapabilityPlan | None = None
    unsupported: list[UnsupportedOperation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _one_result(self) -> CapabilityPlanningResponse:
        if self.result_type == "plan" and (self.plan is None or self.unsupported):
            raise ValueError("plan result requires only a plan")
        if self.result_type == "refusal" and (self.plan is not None or not self.unsupported):
            raise ValueError("refusal requires one or more genuinely unsupported operations")
        return self


def _unique(values: list[str], label: str) -> set[str]:
    result = set(values)
    if len(result) != len(values):
        raise ValueError(f"{label} IDs must be unique")
    return result


def _assert_acyclic(graph: dict[str, set[str]]) -> None:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visiting:
            raise ValueError("tool dependency graph contains a cycle")
        if node in visited:
            return
        visiting.add(node)
        for dependency in graph[node]:
            visit(dependency)
        visiting.remove(node)
        visited.add(node)

    for node in graph:
        visit(node)


def _validate_argument_node_references(node: ToolPlanNode, dependencies: set[str]) -> None:
    """Bind explicit tool-node argument references to declared DAG edges."""

    references = _tool_node_references(node.arguments)
    missing = references - dependencies
    if missing:
        raise ValueError(
            f"tool node {node.id} arguments reference undeclared dependencies {sorted(missing)}"
        )


def _tool_node_references(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value} if value.startswith("tool-") else set()
    if isinstance(value, Mapping):
        return set().union(*(_tool_node_references(item) for item in value.values()), set())
    if isinstance(value, (list, tuple)):
        return set().union(*(_tool_node_references(item) for item in value), set())
    return set()
