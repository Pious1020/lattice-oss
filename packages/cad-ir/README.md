# cad-ir

CAD Intermediate Representation (features + intent) and postconditions generation.

The package exposes two compatible schemas:

- `PartIR` v1 remains the existing family-oriented code-generation contract.
- `ParametricDocument` v2 is the general feature-DAG contract. It adds globally
  stable IDs, explicit coordinate frames, canonical mm/degrees with original-unit
  provenance, semantic selectors, deterministic JSON/migration, and immutable
  transactional generations.

## Public Modules & Functions

- **`cad_ir.builders`**: Constructs PartIR from design state specifications.
  - `build_part_ir(spec, interfaces)`.
- **`cad_ir.model`**: Pydantic schemas for features and parts.
  - `PartIR`, `BasePlate`, `BaseBox`, `Hole`, `Boss`, `Cutout`, `Fillet`, `ClearanceZone`, `ManufacturingIntent`, `Provenance`.
  - `part_ir_from_json(data)`.
- **`cad_ir.postconditions`**: Generates inspection constraints for checking physical parts.
  - `derive_postconditions(ir, interfaces)`, `probes_from_postconditions(postconditions)`.
- **`cad_ir.faults`**: Fault injection for system robustness testing.
  - `Fault`, `apply_fault(ir, fault)`.
- **`cad_ir.parametric`**: Versioned document/DAG and recompute engine.
  - Records: `UnitValue`, `CoordinateFrame`, `Body`, `FeatureNode`,
    `SemanticSelector`, `OutputRecord`, `ParametricDocument`.
  - Serialization: `ParametricDocument.to_dict()`, `.canonical_json()`,
    `.dependency_order()`, `parametric_document_from_json()`,
    `migrate_parametric_document()`.
  - Editing/execution: `DocumentEdit`, `DocumentEngine.recompute()`, and
    `DocumentEngine.rollback()`. A failed recompute records bounded per-feature
    diagnostics but never promotes over the prior valid generation.
- **`cad_ir.sketch`**: Typed, kernel-independent two-dimensional geometry.
  - Entities: `LineEntity`, `CircleEntity`, `ArcEntity`, `SplineEntity`, and `Sketch`.
  - Constructors: `create_line`, `rectangle_by_center`, `rectangle_by_corners`,
    `circle_by_radius`, `circle_by_diameter`, `arc_by_three_points`, `arc_tangent`,
    `arc_by_center_endpoints`, and `create_spline`.
  - Stable-ID operations: `offset_entities`, `mirror_entities`, `trim_entity`, and
    `extend_entity`; each returns `GeometryOperationResult` with an explicit
    bidirectional `EntityMapping`.
  - `validate_sketch()` reports zero/invalid geometry, self-intersections, and
    empty/open/closed/multiple/mixed profile state.
- **`cad_ir.constraints`**: Deterministic sketch solving and diagnostics.
  - `solve_sketch()` supports length, horizontal/vertical/point distance, angle,
    radius, diameter, horizontal, vertical, coincident, tangent, equal, parallel,
    perpendicular, concentric, and fixed records.
  - `SolveResult` distinguishes under-, fully-, over-constrained, and invalid
    sketches; includes degrees of freedom, redundant/minimal-conflict IDs, and an
    independently validated acceptance decision. Only a fully constrained,
    independently validated result has `accepted=True`.

## Usage

```python
from cad_ir.builders import build_part_ir

part_ir = build_part_ir(part_spec, interfaces)
print(part_ir.name, len(part_ir.features))
```

```python
from cad_ir import CoordinateFrame, FeatureNode, ParametricDocument, UnitValue

document = ParametricDocument(
    id="document-bracket",
    name="Bracket",
    frames=(CoordinateFrame(id="frame-world"),),
    features=(
        FeatureNode(
            id="feature-extrude",
            kind="extrude",
            parameters={"distance": UnitValue.length(0.5, "in")},
        ),
    ),
)

assert document.features[0].parameters["distance"]["value"] == 12.7
payload = document.canonical_json()
```

`FeatureNode.parameters` is canonical JSON data, so typed values placed in it are
serialized to their explicit record shape. Semantic selectors persist authored
predicates (`owner_feature_id`, topology/geometry class, frame/direction,
adjacency, dimensions, tolerance, cardinality, and disambiguation); observed
kernel ordinals may be recorded only as output evidence, never as selector
authority.

## Testing

```bash
uv run pytest packages/cad-ir/tests -q
```
