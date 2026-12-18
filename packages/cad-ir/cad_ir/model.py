"""CAD Intermediate Representation (lattice_ops/REALITY_CHECK.md phase 3).

The IR is data describing WHAT a part must contain — features with provenance
back to interfaces/requirements. Generators emit CadQuery FROM the IR; the
validator checks postconditions derived FROM the IR; repair edits the IR.
Nobody edits generated code or accumulated geometry.

Units mm, part-local frame, Z-up.
"""

from __future__ import annotations

from typing import Any, Literal, Union

from pydantic import BaseModel, Field, model_validator

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]


class Provenance(BaseModel):
    """Why a feature exists. Every feature must trace to intent."""

    interface: str | None = None      # stable interface id it realizes
    requirement: str | None = None    # requirement id it satisfies
    note: str = ""


class FeatureBase(BaseModel):
    id: str                           # stable within the part, e.g. "hole-ifc-x-0"
    provenance: Provenance = Field(default_factory=Provenance)


class BasePlate(FeatureBase):
    kind: Literal["base_plate"] = "base_plate"
    size_x_mm: float
    size_y_mm: float
    thickness_mm: float
    corner_fillet_mm: float = 0.0
    center: Vec2 = (0.0, 0.0)


class BaseBox(FeatureBase):
    """Open-top shelled box (enclosure base): outer walls + floor."""

    kind: Literal["base_box"] = "base_box"
    size_x_mm: float
    size_y_mm: float
    height_mm: float
    wall_mm: float
    floor_mm: float
    corner_fillet_mm: float = 0.0


class Hole(FeatureBase):
    kind: Literal["hole"] = "hole"
    position: Vec2                    # in-plane, part-local
    axis: Vec3 = (0.0, 0.0, 1.0)
    dia_mm: float
    depth: float | Literal["thru"] = "thru"
    counterbore_dia_mm: float | None = None
    counterbore_depth_mm: float | None = None
    from_face: Literal["top", "bottom"] = "top"


class Boss(FeatureBase):
    """Cylindrical boss (standoff / insert boss) on the floor or plate top."""

    kind: Literal["boss"] = "boss"
    position: Vec2
    od_mm: float
    height_mm: float
    bore_dia_mm: float | None = None
    bore_depth: float | Literal["thru"] = "thru"


class Cutout(FeatureBase):
    """Rectangular through-wall cutout on a side wall (connector openings)."""

    kind: Literal["cutout"] = "cutout"
    wall: Literal["+x", "-x", "+y", "-y"]
    center_u_mm: float                # along the wall from part center
    center_z_mm: float                # height from part bottom
    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)
    # Rectangular cutouts are the only executed geometry contract today.
    # Reject non-zero radii instead of persisting a rounded-geometry claim that
    # deterministic codegen and the geometry probes do not implement.
    corner_radius_mm: float = Field(default=0.0, ge=0, le=0)
    # Independent minimum opening required by the mating connector envelope.
    # Geometry is emitted from width/height; validation probes this requirement.
    required_width_mm: float | None = Field(default=None, gt=0)
    required_height_mm: float | None = Field(default=None, gt=0)


class VentSlot(BaseModel):
    """One deterministic rectangular opening within a :class:`VentPattern`."""

    id: str
    center_u_mm: float
    center_z_mm: float
    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)
    corner_radius_mm: float = Field(default=0.0, ge=0, le=0)


class VentProtectedZone(BaseModel):
    """Wall-local rectangle that must remain executed material."""

    id: str
    center_u_mm: float
    center_z_mm: float
    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)
    require_material: bool
    note: str = ""


class VentPattern(FeatureBase):
    """A structured row of rectangular through-wall ventilation slots.

    ``slots`` is materialized in the IR so slot identities and positions are
    immutable engineering state rather than decisions repeated by codegen.
    """

    kind: Literal["vent_pattern"] = "vent_pattern"
    wall: Literal["+x", "-x", "+y", "-y"]
    count: int = Field(gt=0)
    slot_width_mm: float = Field(gt=0)
    slot_height_mm: float = Field(gt=0)
    spacing_mm: float = Field(ge=0)
    center_u_mm: float
    center_z_mm: float
    min_ligament_mm: float = Field(gt=0)
    target_open_area_mm2: float = Field(gt=0)
    corner_radius_mm: float = Field(default=0.0, ge=0, le=0)
    slots: list[VentSlot]
    protected_zones: list[VentProtectedZone]
    keepout_evidence: dict[str, Any]


class Fillet(FeatureBase):
    kind: Literal["fillet"] = "fillet"
    edges: Literal["vertical", "top", "bottom"] = "vertical"
    radius_mm: float = 1.0


class ClearanceZone(FeatureBase):
    """Keep-out volume carried into validation (no geometry emitted)."""

    kind: Literal["clearance_zone"] = "clearance_zone"
    min_corner: Vec3
    max_corner: Vec3


class BaseLBracket(FeatureBase):
    """L-shaped bracket body.

    Geometry (part-local, Z-up):
      - Leg A (horizontal): box from origin along +X, XY-plane, extent leg_a_mm × width_mm × thickness_mm.
      - Leg B (vertical):   box from origin along +Z, XZ-plane, extent thickness_mm × width_mm × leg_b_mm.
        The two boxes share the origin corner and are unioned.
      - Optional triangular gusset at the inner corner (gusset=True) — currently NOT emitted by codegen;
        set gusset=False for now (noted in codegen docstring).

    Hole interfaces:
      spec key ``"leg": "a"``  → holes on Leg A top face (+Z), axis [0,0,1].
      spec key ``"leg": "b"``  → holes on Leg B outer face (+X), axis [1,0,0];
        position tuple is (u_mm, z_mm) in the vertical-leg frame.
    """

    kind: Literal["base_l_bracket"] = "base_l_bracket"
    leg_a_mm: float          # horizontal leg length along +X
    leg_b_mm: float          # vertical leg length along +Z
    width_mm: float          # bracket width along Y
    thickness_mm: float      # material thickness (both legs)
    gusset: bool = False     # triangular inner-corner gusset (not yet emitted)
    fillet_mm: float = 0.0   # inner edge fillet radius


Feature = Union[
    BasePlate,
    BaseBox,
    BaseLBracket,
    Hole,
    Boss,
    Cutout,
    VentPattern,
    Fillet,
    ClearanceZone,
]

BASE_KINDS = ("base_plate", "base_box", "base_l_bracket")


class ManufacturingIntent(BaseModel):
    process: Literal[
        "FDM", "SLA", "CNC", "sheet", "injection_molded", "none", "unknown"
    ] = "unknown"
    process_source: Literal[
        "explicit", "ambiguous", "unspecified", "legacy", "template"
    ] = (
        "unspecified"
    )
    process_evidence: list[str] = Field(default_factory=list)
    material: str | None = None
    min_wall_mm: float | None = None
    build_orientation: Vec3 = (0.0, 0.0, 1.0)

    @model_validator(mode="after")
    def _manufacturing_process_provenance(self):
        if self.process != "unknown" and self.process_source == "unspecified":
            self.process_source = "legacy"
        if self.process == "unknown" and self.process_source == "explicit":
            raise ValueError("an explicit process source must identify a process")
        if self.process != "unknown" and self.process_source == "ambiguous":
            raise ValueError("an ambiguous process source cannot identify a process")
        return self


class PartIR(BaseModel):
    part_id: str                      # component id
    spec_id: str                      # part_spec id
    name: str
    frame: str
    features: list[Feature]
    must_satisfy_interfaces: list[str] = Field(default_factory=list)
    envelope_min: Vec3 | None = None
    envelope_max: Vec3 | None = None
    manufacturing: ManufacturingIntent = Field(default_factory=ManufacturingIntent)
    ir_version: int = 1

    def base(self) -> Feature:
        bases = [f for f in self.features if f.kind in BASE_KINDS]
        if len(bases) != 1:
            raise ValueError(f"{self.part_id}: PartIR needs exactly one base feature, got {len(bases)}")
        return bases[0]

    def features_of(self, kind: str) -> list[Feature]:
        return [f for f in self.features if f.kind == kind]

    def interface_realizations(self) -> dict[str, list[str]]:
        """stable interface id -> feature ids realizing it."""
        out: dict[str, list[str]] = {}
        for f in self.features:
            if f.provenance.interface:
                out.setdefault(f.provenance.interface, []).append(f.id)
        return out

    def missing_realizations(self) -> list[str]:
        realized = self.interface_realizations()
        return [i for i in self.must_satisfy_interfaces if i not in realized]

    def canonical(self) -> "PartIR":
        """Deterministic feature ordering: base first, then by (kind, id)."""
        ordered = sorted(self.features, key=lambda f: (f.kind not in BASE_KINDS, f.kind, f.id))
        return self.model_copy(update={"features": ordered})


def part_ir_from_json(data: dict[str, Any]) -> PartIR:
    return PartIR.model_validate(data)
