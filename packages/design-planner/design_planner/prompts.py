"""Structured planner prompt and five hand-written mechanical few-shots."""

from __future__ import annotations

import json
from typing import Any

from .models import PlannerResponse, PlanningRequest


# These are deliberately authored design decisions, not corpus retrieval.  They
# teach decomposition, interface choice, generation-brief wording, pose intent,
# and assumption disclosure without pretending dimensions came from a user.
_FEW_SHOT_DECISIONS: tuple[dict[str, str], ...] = (
    {
        "family": "enclosure",
        "brief": "Case for a 60 x 40 mm PCB, overall component height 14 mm.",
        "plan": (
            "Use two generated parts: a 66 x 46 x 18 mm tray and a 66 x 46 x 3 mm lid. "
            "Give both a perimeter plane-contact interface and fasten four M3 x 10 mm "
            "ISO 7380 button screws into heat-set inserts with 0.25 mm seam clearance. "
            "The tray brief must call out 2.4 mm walls, 3 mm PCB floor clearance, four "
            "standoffs, and connector cutouts only where artifacts prove their locations. "
            "Mate lid bottom to tray rim, zero XY offset, +18 mm Z. Assumptions: PCB edge "
            "clearance 3 mm (medium), walls 2.4 mm (high), M3 hardware (medium)."
        ),
    },
    {
        "family": "bracket assembly",
        "brief": "Two-piece right-angle shelf bracket for a 5 kg static load.",
        "plan": (
            "Use a 120 x 35 x 6 mm wall plate and a 100 x 35 x 6 mm shelf arm with a "
            "35 x 35 mm overlap. Put matching two-hole patterns on the overlap and join "
            "with two M5 x 16 mm DIN 912 cap screws, 0.3 mm hole clearance. The per-part "
            "briefs state envelopes, hole centers, 6 mm thickness, 4 mm edge fillets, FDM "
            "process, and dimensional postconditions. Mate overlap planes at 90 degrees. "
            "Assumptions: load is static and centered (low), PETG (medium), M5 (medium)."
        ),
    },
    {
        "family": "stand/holder",
        "brief": "Wall-mounted headphone stand for a 45 mm wide headband.",
        "plan": (
            "Use a 90 x 45 x 6 mm wall plate plus a 95 x 55 x 18 mm cradle arm. Join the "
            "arm root to a keyed slot in the plate using two M4 x 20 mm screws and 0.3 mm "
            "assembly clearance. The cradle brief requires a 50 mm useful saddle width, "
            "30 mm minimum projection, 6 mm root thickness, rounded contact edges, and no "
            "unsupported cosmetic dimensions. Mate arm root face to plate front face. "
            "Assumptions: 50 mm saddle width (medium), PETG walls (medium), M4 (medium)."
        ),
    },
    {
        "family": "hinged box",
        "brief": "Small hinged box with 80 x 50 x 25 mm internal space.",
        "plan": (
            "Use a 86 x 56 x 28 mm base and 86 x 56 x 4 mm lid, both with aligned three-"
            "knuckle hinge-axis interfaces. Use one M3 x 60 mm pin represented as a "
            "fastener spec with 0.25 mm radial hinge clearance; do not model a living hinge. "
            "The briefs specify 3 mm walls, hinge barrel dimensions, lid stop, seam, and "
            "positive-envelope postconditions. Pose the lid axis concentric to the base axis "
            "at the rear edge. Assumptions: internal dimensions are minimums (high), 3 mm "
            "walls (high), removable M3 pin (medium)."
        ),
    },
    {
        "family": "multi-part organizer",
        "brief": "Desk organizer with two drawers, 180 mm wide and 120 mm deep.",
        "plan": (
            "Use one 180 x 120 x 90 mm generated carcass and two identical 84 x 112 x 38 mm "
            "drawers (quantity 2 but one part brief). Define left and right slot-slide mates "
            "with 0.4 mm clearance per side and explicit insertion along -Y; use no fasteners. "
            "The carcass brief specifies shelf thickness, two bays, back stops, and rail "
            "interfaces; the drawer brief specifies internal cavity, pull, rails, and envelope. "
            "Assumptions: overall height 90 mm (low), drawer gap 4 mm (medium), 2.4 mm walls "
            "(high)."
        ),
    },
)


_SHOT_PARTS: tuple[tuple[dict[str, Any], ...], ...] = (
    (
        {
            "slug": "tray",
            "name": "PCB tray",
            "role": "protect and locate the PCB",
            "envelope": [66.0, 46.0, 18.0],
            "description": "Generate an FDM tray 66 x 46 x 18 mm with 2.4 mm walls, a 3 mm PCB floor clearance, four standoffs, a flat lid rim, and verified watertight positive-volume geometry.",
        },
        {
            "slug": "lid",
            "name": "Enclosure lid",
            "role": "close the tray",
            "envelope": [66.0, 46.0, 3.0],
            "description": "Generate an FDM lid 66 x 46 x 3 mm with a flat underside, four M3 clearance holes matching the tray, 0.25 mm seam clearance, and verified watertight positive-volume geometry.",
        },
    ),
    (
        {
            "slug": "wall-plate",
            "name": "Wall plate",
            "role": "transfer load to the wall",
            "envelope": [120.0, 35.0, 6.0],
            "description": "Generate a 120 x 35 x 6 mm FDM wall plate with two M5 normal-clearance overlap holes, 4 mm edge fillets, and envelope and hole-spacing postconditions.",
        },
        {
            "slug": "shelf-arm",
            "name": "Shelf arm",
            "role": "support the shelf load",
            "envelope": [100.0, 35.0, 6.0],
            "description": "Generate a 100 x 35 x 6 mm FDM shelf arm with a 35 x 35 mm root overlap, two matching M5 normal-clearance holes, 4 mm edge fillets, and dimensional postconditions.",
        },
    ),
    (
        {
            "slug": "mount-plate",
            "name": "Mount plate",
            "role": "attach the holder to a wall",
            "envelope": [90.0, 45.0, 6.0],
            "description": "Generate a 90 x 45 x 6 mm FDM wall plate with a keyed arm seat, two M4 attachment holes, rounded exposed edges, and measured interface locations.",
        },
        {
            "slug": "cradle-arm",
            "name": "Headphone cradle arm",
            "role": "support the headband",
            "envelope": [95.0, 55.0, 18.0],
            "description": "Generate a 95 x 55 x 18 mm FDM cradle arm with 50 mm useful saddle width, 30 mm minimum projection, a 6 mm root, two M4 holes, and rounded contact edges.",
        },
    ),
    (
        {
            "slug": "box-base",
            "name": "Box base",
            "role": "contain small parts",
            "envelope": [86.0, 56.0, 28.0],
            "description": "Generate an 86 x 56 x 28 mm FDM box base with minimum 80 x 50 x 25 mm internal space, 3 mm walls, rear hinge knuckles around an M3 axis, and a positive lid stop.",
        },
        {
            "slug": "box-lid",
            "name": "Box lid",
            "role": "close the box",
            "envelope": [86.0, 56.0, 4.0],
            "description": "Generate an 86 x 56 x 4 mm FDM lid with alternating rear hinge knuckles around an M3 axis, 0.25 mm radial hinge clearance, a matching stop, and envelope postconditions.",
        },
    ),
    (
        {
            "slug": "carcass",
            "name": "Organizer carcass",
            "role": "house and guide both drawers",
            "envelope": [180.0, 120.0, 90.0],
            "description": "Generate a 180 x 120 x 90 mm FDM organizer carcass with two drawer bays, 2.4 mm walls and shelf, back stops, and slot-slide rails providing 0.4 mm clearance per side.",
        },
        {
            "slug": "drawer",
            "name": "Organizer drawer",
            "role": "store desk items",
            "envelope": [84.0, 112.0, 38.0],
            "quantity": 2,
            "description": "Generate one repeatable 84 x 112 x 38 mm FDM drawer with 2.4 mm walls, an integral pull, matching slide rails, back-stop geometry, and measured envelope postconditions.",
        },
    ),
)

_SHOT_CONNECTIONS: tuple[dict[str, Any], ...] = (
    {
        "a": "tray",
        "b": "lid",
        "mate_kind": "fastened",
        "clearance": 0.25,
        "thread": "M3",
        "length": 10.0,
        "face_a": "tray rim",
        "face_b": "lid underside",
        "offset": [0.0, 0.0, 18.0],
    },
    {
        "a": "wall-plate",
        "b": "shelf-arm",
        "mate_kind": "fastened",
        "clearance": 0.3,
        "thread": "M5",
        "length": 16.0,
        "face_a": "overlap face",
        "face_b": "arm root face",
        "offset": [0.0, 0.0, 6.0],
    },
    {
        "a": "mount-plate",
        "b": "cradle-arm",
        "mate_kind": "fastened",
        "clearance": 0.3,
        "thread": "M4",
        "length": 20.0,
        "face_a": "plate front",
        "face_b": "arm root",
        "offset": [0.0, 0.0, 6.0],
    },
    {
        "a": "box-base",
        "b": "box-lid",
        "mate_kind": "concentric",
        "clearance": 0.25,
        "thread": "M3",
        "length": 60.0,
        "face_a": "base hinge axis",
        "face_b": "lid hinge axis",
        "offset": [0.0, 56.0, 28.0],
    },
    {
        "a": "carcass",
        "b": "drawer",
        "mate_kind": "slot_slide",
        "clearance": 0.4,
        "thread": None,
        "length": None,
        "face_a": "drawer bay rails",
        "face_b": "drawer side rails",
        "offset": [4.0, 4.0, 4.0],
    },
)


def _structured_shot(
    decision: dict[str, str], parts: tuple[dict[str, Any], ...], connection: dict[str, Any]
) -> dict[str, Any]:
    """Render hand-authored decisions as a schema-exact few-shot response."""
    family_slug = decision["family"].replace("/", "-").replace(" ", "-")
    mate_id = f"mate-{connection['a']}-{connection['b']}"
    ifc_a = f"ifc-{connection['a']}-mate"
    ifc_b = f"ifc-{connection['b']}-mate"
    component_interfaces = {connection["a"]: [ifc_a], connection["b"]: [ifc_b]}
    component_ids = [f"cmp-{part['slug']}" for part in parts]
    category = {
        "enclosure": "enclosure",
        "bracket assembly": "bracket",
        "stand/holder": "bracket",
        "hinged box": "enclosure",
        "multi-part organizer": "enclosure",
    }[decision["family"]]
    job_class = "bracket" if category == "bracket" else "electronics_enclosure"
    components = []
    frames = []
    part_briefs = []
    for part in parts:
        slug = part["slug"]
        extent = part["envelope"]
        envelope = {"min": [0.0, 0.0, 0.0], "max": extent}
        frames.append(
            {
                "id": f"frm-{slug}",
                "name": f"{part['name']} datum",
            }
        )
        components.append(
            {
                "id": f"cmp-{slug}",
                "name": part["name"],
                "kind": "generated",
                "interfaces": component_interfaces.get(slug, []),
                "frame": f"frm-{slug}",
                "role": part["role"],
                "approximate_envelope": envelope,
                "quantity": part.get("quantity", 1),
                "generation_brief_id": slug,
            }
        )
        part_briefs.append(
            {
                "brief_id": slug,
                "title": part["name"],
                "category": category,
                "description": part["description"],
                "parameters": {
                    "width_mm": extent[0],
                    "depth_mm": extent[1],
                    "height_mm": extent[2],
                },
                "assertions": [
                    {
                        "fact": f"bbox_size_{axis}_mm",
                        "operator": "within",
                        "expected": dimension,
                        "tolerance": 0.5,
                    }
                    for axis, dimension in zip("xyz", extent, strict=True)
                ],
                "fasteners": [],
                "process": "FDM",
            }
        )
    fastener = None
    if connection["thread"] is not None:
        fastener = {
            "standard": "DIN 912",
            "thread": connection["thread"],
            "length_mm": connection["length"],
            "head": "cap",
            "qty": 1,
            "joins": [f"cmp-{connection['a']}", f"cmp-{connection['b']}"],
            "through_interfaces": [ifc_a, ifc_b],
        }
    interface_kind = "axis" if connection["mate_kind"] == "concentric" else "plane_contact"
    if connection["mate_kind"] == "slot_slide":
        interface_kind = "slot"
    relationship = {
        "a": {
            "id": ifc_a,
            "component": f"cmp-{connection['a']}",
            "kind": interface_kind,
            "frame": f"frm-{connection['a']}",
            "stable_key": f"{connection['a']}/mate",
        },
        "b": {
            "id": ifc_b,
            "component": f"cmp-{connection['b']}",
            "kind": interface_kind,
            "frame": f"frm-{connection['b']}",
            "stable_key": f"{connection['b']}/mate",
        },
        "mate": {
            "id": mate_id,
            "kind": connection["mate_kind"],
            "a": {"component": f"cmp-{connection['a']}", "interface": ifc_a},
            "b": {"component": f"cmp-{connection['b']}", "interface": ifc_b},
            "params": {"clearance_mm": connection["clearance"]},
        },
        "fastener": fastener,
        "clearance_mm": connection["clearance"],
    }
    assumptions = [
        {
            "id": f"asu-{family_slug}-clearance",
            "text": f"Assembly clearance is {connection['clearance']} mm.",
            "reason": "The brief did not specify a manufacturing fit.",
            "confidence": "medium",
            "affects": [mate_id],
        },
        {
            "id": f"asu-{family_slug}-wall",
            "text": "Nominal printed wall thickness follows the part brief.",
            "reason": "The brief did not specify wall construction.",
            "confidence": "high",
            "affects": [f"spec-{parts[0]['slug']}"],
        },
    ]
    if connection["thread"] is not None:
        assumptions.append(
            {
                "id": f"asu-{family_slug}-fastener",
                "text": f"Use {connection['thread']} hardware.",
                "reason": "The brief did not name attachment hardware.",
                "confidence": "medium",
                "affects": [mate_id],
            }
        )
    return {
        "result_type": "plan",
        "plan": {
            "project": {
                "id": f"prj-{family_slug}",
                "title": decision["family"].title(),
                "created_at": "1970-01-01T00:00:00Z",
                "job_class": job_class,
                "components": component_ids,
            },
            "brief": {
                "id": f"brf-{family_slug}",
                "project": f"prj-{family_slug}",
                "text": decision["brief"],
                "product_family": (
                    "electronics_enclosure" if category == "enclosure" else "adapter_plate"
                ),
            },
            "frames": frames,
            "components": components,
            "interfaces": [relationship],
            "part_briefs": part_briefs,
            "assembly_pose_plan": [
                {
                    "mate_id": mate_id,
                    "a_face": connection["face_a"],
                    "b_face": connection["face_b"],
                    "transform": {
                        "id": f"xf-{connection['a']}-{connection['b']}",
                        "translation_mm": connection["offset"],
                        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
                    },
                    "insertion_direction": "-Y"
                    if connection["mate_kind"] == "slot_slide"
                    else "+Z",
                }
            ],
            "assumptions": assumptions,
        },
    }


FEW_SHOT_PLANS: tuple[dict[str, Any], ...] = tuple(
    {
        **decision,
        "response": _structured_shot(decision, parts, connection),
    }
    for decision, parts, connection in zip(
        _FEW_SHOT_DECISIONS, _SHOT_PARTS, _SHOT_CONNECTIONS, strict=True
    )
)


SYSTEM_INSTRUCTIONS = """You are Lattice's mechanical design planner.
Return exactly one JSON object matching the supplied PlannerResponse schema. Never return CAD source.

The plan is a graph of EXISTING design_state entities, not a new state format:
- project is a Project entity and brief.project must reference it;
- frames contains every component/interface Frame entity;
- components are Component subclasses with role, approximate_envelope, and quantity metadata;
- every interface relationship contains two Interface entities and one Mate entity;
- part_briefs are exact generation_loop.PartBrief values accepted directly by generate_part;
- assembly poses reference Mate IDs and carry canonical Transform entities;
- assumptions are Assumption entities and every guessed size, wall thickness, material, clearance,
  load, and fastener choice must be explicit with low/medium/high confidence.

Use millimetres, right-handed Z-up, and quaternion [w,x,y,z]. IDs must be lowercase dash slugs with
canonical prefixes: prj-, brf-, frm-, cmp-, ifc-, mate-, xf-, asu-. Every generated component needs
exactly one generation_brief_id referring to one PartBrief (quantity may exceed one). PartBrief fields
are brief_id, title, category, description, parameters, assertions, fasteners, and process. Omit the
runtime-only output_root and recipe_db_path fields. The description must be a standalone generation
brief: state primitive geometry, exact dimensions, named interfaces, material/process, and measurable
postconditions. Parameters must be scalar JSON values. Include `within` assertions for all three
bbox_size_x_mm/bbox_size_y_mm/bbox_size_z_mm extents, matching the component envelope. Do not ask the
generator to decide product architecture.

Only use hardware-table threads M2, M2.5, M3, M4, or M5. Use a fastener only when mechanically useful.
Every interface must reference a listed component, and every envelope must have finite coordinates and
strictly positive X/Y/Z extents. A PartBrief's assertions must agree with its component envelope.

If critical geometry or feasibility cannot be bounded, return result_type=refusal with an actionable
RefusalReport. For building-scale, regulated, load-critical, or physically impossible requests, either
refuse or explicitly reduce scope to a small non-structural prototype/model and set bounded_scope=true.
Do not emit a plausible-looking geometry plan for an impossible request.
"""


def build_prompt(request: PlanningRequest, correction: str | None = None) -> str:
    """Build one self-contained structured-output prompt."""
    schema: dict[str, Any] = PlannerResponse.model_json_schema()
    examples = "\n\n".join(
        f"FEW SHOT — {shot['family']}\nInput: {shot['brief']}\n"
        f"Output: {json.dumps(shot['response'], separators=(',', ':'))}"
        for shot in FEW_SHOT_PLANS
    )
    payload = request.model_dump(mode="json")
    prompt = (
        f"{SYSTEM_INSTRUCTIONS}\n\n{examples}\n\n"
        f"JSON SCHEMA:\n{json.dumps(schema, separators=(',', ':'))}\n\n"
        f"REQUEST:\n{json.dumps(payload, separators=(',', ':'))}"
    )
    if correction:
        prompt += (
            "\n\nVALIDATION RETRY: Your previous JSON was rejected for these exact reasons:\n"
            f"{correction}\nReturn one corrected JSON object only."
        )
    return prompt
