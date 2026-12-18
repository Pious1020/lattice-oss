# Lattice Glossary

## Core Concepts

**Design State**
The complete, immutable record of a design run at a point in time—requirements, components, interfaces, mates, fasteners, geometry specs, validation results, and artifacts. Stored as a Pydantic model tree in `packages/design-state`. Every edit creates a new Version; design state is the source of truth, never CAD or generated files.

**Design Run**
A bounded, named mechanical engineering job (e.g., "camera mount assembly"). A run traces from user requirements through component resolution, assembly graph construction, CAD generation, validation, repair, and final export. Each run generates a unique state tree and is the unit of billing and iteration. Defined in `design_state.models.DesignRun`.

**Project**
A container for design runs and reusable component specifications, enabling team-level composition libraries and design standards. Projects hold templates, fastener tables, material specs, and validation rule overrides. Defined in `design_state.models.Project`.

**Generation**
An immutable `StateStore` snapshot used by a run controller for execution, checkpoints, and crash recovery. A generation is linear operational truth; it is not a Git branch or design-history commit.

**Design-History Commit**
A verified commit in a project's separate bare Git repository. Its canonical tree contains the full design snapshot plus a closed manifest binding source generation/state, authored-state hashes, and immutable artifact/input pointers. It is distinct from both a generation and a Lattice source-code commit.

**Design Branch**
A named product-history ref under `refs/heads/design/`, advanced only by compare-and-swap. Divergent branches preserve alternative authored design intent; they do not independently validate derived geometry or evidence.

## Assembly Graph

**Frame**
A named coordinate system in 3D space (translation in mm + unit quaternion) anchored to a component. The world frame is `frm-world` (Z-up, right-handed). Every component owns one canonical local frame whose datum is documented (e.g., "origin = hole-pattern center, Z = out of mounting face"). Frames compose into a tree rooted at world; pose is computed by chaining parent transforms. Defined in `assembly_graph.frames` and `design_state.models.Frame`.

**Interface**
A typed, named attachment contract—a point, axis, hole pattern, plane, slot, rail profile, or keep-out zone—declared in a component's local frame. Interfaces carry all geometry needed for mating: hole diameters, spacing, thread specs, normal vectors, offsets. They are the *only* legal targets for mates; no face references. Defined in `design_state.models.Interface`.

**Stable Key**
An immutable identifier for an interface of the form `<library-key-or-spec-id>/<interface-name>`. Stable keys never change when geometry regenerates, breaking the fragile "face F37 disappeared after rebuild" failure mode. A regenerated part must physically realize the same interfaces at the same frame coordinates or fail validation. Defined in `assembly_graph` specs.

**Mate**
A constraint joining two interfaces (A and B) with typed parameters (offset, clocking, normal orientation). Mates solve placement in the assembly graph. In v0, the graph forms a tree: each component is placed by exactly one mate chain from the root; extra mates are checked, not solved. Mates are deterministically solved by pattern alignment (e.g., `hole_pattern_align`: equate pattern frames and apply offset). Defined in `assembly_graph.mates` and `design_state.models.Mate`.

**Tree of Mates**
The assembly structure in v0: every component is placed by one mate chain from the world frame root, avoiding over-constraint. Over-constrained requests (cycles, redundant mates) fail validation rather than entering a constraint solver fight. This design choice keeps placement deterministic and fast. Verified in `assembly_graph.graph` and `assembly_graph.pairs`.

**Derived Transform**
A transform (frame pose) computed by the mate solver from interface specs and mate parameters, recomputed on every state change. Never authored by hand; deterministically derived from spec numbers (e.g., hole spacing), not from probing generated geometry, to avoid tolerance drift. Stored separately from authored transforms in `design_state.models.AssemblyNode`.

**Causal Path**
The dependency chain from a state mutation to a downstream dirty entity. If standoff changes, the causal path is `requirement → mate params → derived transform → assembly checks`. Recorded with every dirty node so repair agents understand what downstream was affected and why. Computed by `assembly_graph.depgraph`.

## Geometry & CAD

**CAD IR** (CAD Intermediate Representation)
A deterministic, machine-actionable description of a part (features, hole patterns, bosses, fillets, manufacturing intent) independent of any CAD kernel or GUI. CAD IR lives in `packages/cad-ir`; it is the bridge from design state to generated CadQuery code. One IR per part; IR is regenerated if the part spec changes, and unchanged if specs don't.

**Feature Provenance**
The record of how each feature (hole, boss, fillet) originated: authored in the CAD IR, generated by a repair action, auto-added by a manufacturing rule (draft, fillet), or fault-injected for testing. Provenance tracks traceability and is read by validators to distinguish "this hole was intentional" from "this hole appeared due to a bug." Defined in `cad_ir.model.Provenance`.

**Feature**
A named, typed modification to a part (hole, boss, cutout, fillet, chamfer, base plate, base box). Features carry their own postconditions (e.g., "drill hole pattern P" must reduce volume by ≈Σhole volumes ±10%, and ray casts must pass through clear). Defined in `cad_ir.model.Feature` and subclasses.

**Postcondition**
A named, checkable constraint that must hold after a CAD operation or part generation. Examples: "solid count = 1", "volume decreased by ~X", "ray cast along hole axis passes through clear", "min wall ≥ threshold". Postconditions bridge the validator to CAD: they capture design intent that a kernel success alone does not guarantee. Defined in `cad_ir.postconditions` and validated by `validator.checks_postconditions`.

**Geometry Facts**
Plain JSON measurements produced by `packages/cad-runner` probes: per-part (solid count, watertight, volume, bbox, per-interface probe results like hole diameter via section circles, min-wall estimate), and assembly-level (pairwise interference volumes, clearance distances). Facts are the validator's input; the validator never loads a CAD kernel itself in v0.

**Probe**
A deterministic CAD operation (ray cast, circle fit, plane flatness sample, bounding box, volume delta) run by `cad-runner` on generated geometry to extract measurements. Probes produce geometry facts consumed by postcondition and interference checks. Each probe is defined by a `Provenance` record and is rerun if the part regenerates.

**Envelope**
A bounding constraint—a box, cylinder, or plane—that a part or assembly must fit within. Used to catch designs that grow out of spec. An envelope is a requirement-level entity; exceeding it is a hard validation failure. Defined in `design_state.models.Envelope` and checked by `validator.checks_envelope`.

**Fault Injection**
A deliberate, test-only modification to CAD IR (remove a feature, move a hole, scale a dimension) used to verify that the validator catches intent failures. Example: move a hole 0.5mm off-pattern → validator should catch it in `chk-hole-pos`. Implemented in `cad_ir.faults` and `Fault.apply_fault`.

## Fasteners & Validation

**Fastener Spec**
A named record (e.g., "M2.5 clearance hole, 10mm length, socket head") that specifies fastener type, size, material, hole class (clearance, press-fit, threaded), length, and thread engagement rules. Fastener specs are authored in design state and reused across runs. Defined in `design_state.models.FastenerSpec` and validated by `validator.checks_fasteners`.

**Grip Length**
The total thickness of all parts joined by a fastener, measured along the fastener axis. Grip determines screw length: actual shank length must fit the grip range (e.g., M2.5 screw length = grip + washer + ~0.5mm clearance). Grip is the bridge from geometry facts to fastener sizing. Calculated by `validator.checks_fasteners.chk_screw_length`.

**Thread Engagement**
The number of screw thread pitches threaded into a tapped hole or insert. Minimum engagement is typically ≥ 3 pitches for M-series fasteners. Thread engagement is checked against the joint stack (material + insert specs) by `validator.checks_fasteners.chk_thread_engagement`. Insufficient engagement is a hard failure.

**Joint Stack**
The ordered list of materials and fastener interfaces a screw passes through, from tip to head. Example: [PCB (1.5mm, no thread), spacer (3mm, no thread), aluminum plate (5mm, M2.5 tapped thread), washer, screw head]. The joint stack determines grip length, thread engagement depth, and whether clearance holes are needed. Derived from assembly geometry and fastener specs by the validator.

**Clearance Fit**
A hole dimensioned to freely pass a fastener shank with a specified tolerance (e.g., M2.5 clearance = 2.7–2.9 mm). Clearance fits prevent thread stripping when a fastener passes through a non-threaded part. Defined in `bom.imperial` and `bom.mpn` fastener tables; checked by `validator.checks_fasteners.chk_hole_dia`.

**Interference Fit** (or Press-Fit)
A hole dimensioned smaller than the fastener or part it receives, creating a press or shrink fit. Interference fits are declared in design state and excluded from non-interference checks; they are intentional. Verified in `validator.checks_assembly.chk_interference`.

## Design Workflow

**Attempt**
A single, bounded try to generate and validate a part or assembly. An attempt includes code generation, geometry artifact creation, and per-part validation. If any hard check fails, the run enters the repair loop; failures are ordered by severity, and at most 3 attempts per part before escalation. Defined in `design_state.models.Attempt` and orchestrated by `packages/agent-orchestrator`.

**Repair Action**
A compact, machine-actionable fix proposed by the validator when a check fails. Example: if `chk-screw-length` fails with "grip 10mm exceeds M2.5 spec max 8mm," suggested_fix = "M3x10" (use a longer fastener family). Repair actions are deterministic, traced, and feed back into the agent. Defined in `design_state.models.RepairAction` and generated by `validator.checks`.

**Dirty Node**
A state entity (geometry artifact, validation result, derived transform, BOM item) marked for recomputation because an upstream entity changed. Dirty nodes are labeled with a causal path and processed in topological order (cheapest first: transforms before CAD regen). No dirty entity is exported; iteration is safe. Defined in `design_state.models.DirtyNode` and propagated by `assembly_graph.depgraph.dirty_propagation`.

**User Iteration**
A user-initiated state edit (e.g., "change wall thickness 2→3mm", "use M4 instead of M2.5"). User iterations trigger dirty propagation and re-solve downstream dependencies. Unlike AI repair loops, user iterations are authored directly by the user and may require full validation. Defined in `design_state.models.UserIteration`.

## Manufacturing & Export

**Package**
A bundled, exportable design run containing STEP (parts + assembly), STL, DXF, BOM (with MPNs), validation report, run log, and the full design state. Packages are Onshape-ready and regenerable from state. Built by `packages/package-builder` and exported by the exporter. One package per design run.

**BOM** (Bill of Materials)
A line-by-line list of all parts (generated and reference components) and fasteners in the assembly, including quantities, part numbers, sources, and unit costs. BOM is derived from design state (part specs + fastener usage) and validated for completeness and source availability. Checked by `validator.checks_release.chk_bom_complete` and built by `bom` package.

**MPN** (Manufacturer Part Number)
A unique identifier for a commercial fastener or component (e.g., "DIN 912 M2.5x10-A2"). MPNs are looked up in vendor tables and included in BOM exports. Lattice validates that called-out fasteners actually exist and are in stock. Defined in `bom.mpn`.

## Quality & Optimization

**KPI** (Key Performance Indicator)
A quantitative measure of design quality or run efficiency: part count, BOM cost, mass, iteration count, wall thickness, thread engagement margin, clearance margin, generation time, validation time. KPIs are tracked across runs to measure improvement. Defined in `evals.kpi`.

**Postcondition**
See under *Geometry & CAD*.

## Template & Reuse

**Template**
A design pattern or parametrized assembly stub stored in a project library. Templates are incomplete designs (e.g., "camera mount: requires camera interface + mounting frame interface") that agents instantiate with project-specific components. Templates reduce boilerplate and enforce design standards. Defined in `design_state.models` and instantiated by `design_state.library.instantiate`.

**Component** (Library Component)
A named, typed reference to a real hardware item (camera module, sensor, extrusion rail, PCB) with stable geometry (outline, hole patterns, connectors, keep-outs) and known interfaces. Components are resolved from a library (built-in or project-specific) and included in the assembly. Defined in `design_state.models.Component` and loaded by `design_state.library`.

**PartSpec** (Part Specification)
A declarative description of a generated part (not a library component): base geometry, feature list, fastener usage, interface requirements, material, and process (FDM, SLA, CNC). PartSpec is input to CAD IR generation. When a PartSpec changes, its generated artifact is marked dirty and regenerated. Defined in `design_state.models.PartSpec`.

## Validation Framework

**ValidationResult**
A structured record emitted by a validator check: check name, pass/fail status, measured values, engineering limits (if applicable), severity (hard/soft), and machine-actionable suggested_fix. Validation results are accumulated in a run and reported in markdown and JSON. Defined in `design_state.models.ValidationResult` and generated by `validator.checks`.

**Hard Check / Soft Check**
Hard checks (e.g., `chk-screw-clearance`, `chk-interference`) must pass; any failure blocks the run. Soft checks (e.g., `chk-printability`, `chk-cable-clearance`) warn and may suggest repairs but do not block. Run success requires all hard checks to pass. Defined in `validator.checks.ASSEMBLY_SUITE`, `validator.checks.PER_PART_SUITE`, and `validator.checks.RELEASE_SUITE`.

**Orchestrator**
The control loop that drives a design run from state through attempts, validation, repair, and export. The orchestrator spawns CAD generation, probe collection, validation suite runs, and repair suggestions in topological order, managing dirty nodes and retry counts. Implemented in `packages/agent-orchestrator`.
