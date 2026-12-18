"""Contract III feature-helper nodes shared by authoring and execution.

These IDs and parameter shapes are a stable seam. Geometry backends may be
installed independently; callers can validate a complete BuildPlan even when
execution still returns the typed ``unimplemented`` result.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator


CONTRACT_III_VERSION = "lattice.contract-iii.v1"
CONTRACT_III_TOOL_IDS = (
    "boss",
    "hex_panel",
    "port_cutout",
    "tongue_groove_lip",
    "standoff",
    "interference_check",
)
DEFAULT_RADIAL_CLEARANCE_MM = 0.15

StableId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")]
PositiveMm = Annotated[float, Field(gt=0, le=1_000_000)]
NonnegativeMm = Annotated[float, Field(ge=0, le=1_000_000)]
Ratio = Annotated[float, Field(gt=0, lt=1)]
Vec3 = tuple[float, float, float]


class ContractIIIError(ValueError):
    """Bounded typed failure at the Contract III boundary."""

    def __init__(self, code: str, message: str, *, path: str) -> None:
        self.code = code
        self.path = path
        super().__init__(" ".join(str(message).split())[:480])

    def as_mapping(self) -> dict[str, str]:
        return {"code": self.code, "message": str(self), "path": self.path}


class _Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BossParameters(_Parameters):
    """Cylindrical boss with a derived fastener-clearance pocket."""

    center_mm: Vec3
    outer_diameter_mm: PositiveMm
    height_mm: PositiveMm
    fastener_diameter_mm: PositiveMm
    radial_clearance_mm: NonnegativeMm = DEFAULT_RADIAL_CLEARANCE_MM
    pocket_depth_mm: PositiveMm | Literal["through"] = "through"

    @property
    def pocket_diameter_mm(self) -> float:
        return self.fastener_diameter_mm + 2.0 * self.radial_clearance_mm

    @model_validator(mode="after")
    def _pocket_fits(self) -> "BossParameters":
        if self.pocket_diameter_mm >= self.outer_diameter_mm:
            raise ValueError("clearance pocket must be smaller than the boss outer diameter")
        if isinstance(self.pocket_depth_mm, float) and self.pocket_depth_mm > self.height_mm:
            raise ValueError("pocket depth cannot exceed boss height")
        return self


class HexPanelParameters(_Parameters):
    """Perforated rectangular panel with a measured open-area floor."""

    center_mm: Vec3
    width_mm: PositiveMm
    height_mm: PositiveMm
    thickness_mm: PositiveMm
    hex_flat_mm: PositiveMm
    web_mm: PositiveMm
    border_mm: NonnegativeMm = 1.0
    minimum_open_area_ratio: Ratio = 0.30


class PortCutoutParameters(_Parameters):
    """Axis-aligned rounded rectangular cutter."""

    center_mm: Vec3
    width_mm: PositiveMm
    height_mm: PositiveMm
    depth_mm: PositiveMm
    axis: Literal["+x", "-x", "+y", "-y", "+z", "-z"]
    corner_radius_mm: NonnegativeMm = 0.0

    @model_validator(mode="after")
    def _radius_fits(self) -> "PortCutoutParameters":
        if self.corner_radius_mm * 2.0 >= min(self.width_mm, self.height_mm):
            raise ValueError("corner radius must be smaller than half the opening span")
        return self


class TongueGrooveLipParameters(_Parameters):
    """Rectangular mating ring; groove cutters grow by radial clearance."""

    center_mm: Vec3
    outer_width_mm: PositiveMm
    outer_depth_mm: PositiveMm
    lip_width_mm: PositiveMm
    height_mm: PositiveMm
    role: Literal["tongue", "groove"]
    radial_clearance_mm: NonnegativeMm = DEFAULT_RADIAL_CLEARANCE_MM

    @model_validator(mode="after")
    def _ring_fits(self) -> "TongueGrooveLipParameters":
        inner_width = self.outer_width_mm - 2.0 * self.lip_width_mm
        inner_depth = self.outer_depth_mm - 2.0 * self.lip_width_mm
        if min(inner_width, inner_depth) <= 0:
            raise ValueError("lip width consumes the ring interior")
        if (
            self.role == "groove"
            and min(inner_width, inner_depth) <= 2.0 * self.radial_clearance_mm
        ):
            raise ValueError("groove clearance consumes the ring interior")
        return self


class StandoffParameters(_Parameters):
    """Through-bored cylindrical PCB standoff."""

    center_mm: Vec3
    outer_diameter_mm: PositiveMm
    height_mm: PositiveMm
    bore_diameter_mm: PositiveMm

    @model_validator(mode="after")
    def _bore_fits(self) -> "StandoffParameters":
        if self.bore_diameter_mm >= self.outer_diameter_mm:
            raise ValueError("standoff bore must be smaller than its outer diameter")
        return self


class StandInPcbVolume(_Parameters):
    id: StableId
    center_mm: Vec3
    size_mm: tuple[PositiveMm, PositiveMm, PositiveMm]


class InterferenceCheckParameters(_Parameters):
    """Solid groups checked independently against one stand-in PCB volume."""

    base_feature_ids: tuple[StableId, ...] = Field(min_length=1, max_length=256)
    lid_feature_ids: tuple[StableId, ...] = Field(min_length=1, max_length=256)
    pcb: StandInPcbVolume
    tolerance_mm3: NonnegativeMm = 1.0e-9


class _FeatureNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: StableId
    body_id: StableId | None = None
    dependencies: tuple[StableId, ...] = ()
    operation_explicit: bool = True
    input_refs: tuple[dict[str, Any], ...] = ()
    output_refs: tuple[dict[str, Any], ...] = ()
    provenance: dict[str, Any] = Field(default_factory=dict)
    suppressed: bool = False


class BossNode(_FeatureNode):
    kind: Literal["boss"] = "boss"
    operation: Literal["add", "new"] = "add"
    parameters: BossParameters


class HexPanelNode(_FeatureNode):
    kind: Literal["hex_panel"] = "hex_panel"
    operation: Literal["add", "new"] = "add"
    parameters: HexPanelParameters


class PortCutoutNode(_FeatureNode):
    kind: Literal["port_cutout"] = "port_cutout"
    operation: Literal["subtract"] = "subtract"
    parameters: PortCutoutParameters


class TongueGrooveLipNode(_FeatureNode):
    kind: Literal["tongue_groove_lip"] = "tongue_groove_lip"
    operation: Literal["add", "subtract"]
    parameters: TongueGrooveLipParameters

    @model_validator(mode="after")
    def _operation_matches_role(self) -> "TongueGrooveLipNode":
        expected = "add" if self.parameters.role == "tongue" else "subtract"
        if self.operation != expected:
            raise ValueError(f"{self.parameters.role} lip requires operation={expected!r}")
        return self


class StandoffNode(_FeatureNode):
    kind: Literal["standoff"] = "standoff"
    operation: Literal["add", "new"] = "add"
    parameters: StandoffParameters


class InterferenceCheckNode(_FeatureNode):
    kind: Literal["interference_check"] = "interference_check"
    operation: Literal["inspect"] = "inspect"
    parameters: InterferenceCheckParameters


ContractIIINode = Annotated[
    BossNode
    | HexPanelNode
    | PortCutoutNode
    | TongueGrooveLipNode
    | StandoffNode
    | InterferenceCheckNode,
    Field(discriminator="kind"),
]
_NODE_ADAPTER = TypeAdapter(ContractIIINode)


def validate_contract_iii_node(value: Any, *, path: str = "feature") -> ContractIIINode:
    """Validate one helper node and translate Pydantic details to a stable failure."""

    try:
        return _NODE_ADAPTER.validate_python(value)
    except ValidationError as exc:
        error = exc.errors(include_url=False)[0]
        location = ".".join(str(item) for item in error["loc"] if item not in CONTRACT_III_TOOL_IDS)
        raise ContractIIIError(
            "invalid_helper_node",
            error["msg"],
            path=f"{path}.{location}" if location else path,
        ) from exc


def execute_contract_iii_stub(value: Any, *, path: str = "feature") -> None:
    """Validate a node, then fail predictably until a geometry backend is installed."""

    node = validate_contract_iii_node(value, path=path)
    raise ContractIIIError(
        "unimplemented",
        f"Contract III helper {node.kind!r} has no installed geometry backend",
        path=f"{path}.kind",
    )


__all__ = [
    "BossNode",
    "BossParameters",
    "CONTRACT_III_TOOL_IDS",
    "CONTRACT_III_VERSION",
    "ContractIIIError",
    "ContractIIINode",
    "DEFAULT_RADIAL_CLEARANCE_MM",
    "HexPanelNode",
    "HexPanelParameters",
    "InterferenceCheckNode",
    "InterferenceCheckParameters",
    "PortCutoutNode",
    "PortCutoutParameters",
    "StandInPcbVolume",
    "StandoffNode",
    "StandoffParameters",
    "TongueGrooveLipNode",
    "TongueGrooveLipParameters",
    "execute_contract_iii_stub",
    "validate_contract_iii_node",
]
