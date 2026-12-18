# Lattice Philosophy: The Assembly-First Manifesto

## Why Shape-First Fails Engineering

Every "AI CAD" product today follows the same playbook: user writes a prompt, the model outputs a blob of geometry. This is shape-first design, and it fundamentally misses how mechanical engineering works.

Real mechanical design is assembly-first. You don't start by dreaming up a shape; you start by asking: *How do these parts fit together?* Where are the fasteners? Do the hole patterns actually line up? Can a wrench reach the bolt? What's the tolerance stack? A bracket isn't a shape; it's a set of interfaces—a hole pattern that mates to a frame, a mounting plane that clears a PCB, a thread boss that accepts an insert. The shape is the artifact, not the design.

Shape-first tools fail because they have no assembly semantics. A model can generate a geometrically valid STL, but the moment you try to bolt it to anything, reality hits: holes are misaligned, fasteners poke through the back, walls are too thin for threads, clearances don't exist. The model never knew any of this; it was optimizing for a prompt, not for engineering constraints.

Lattice inverts the stack. We start with the assembly graph: named components, typed interfaces, deterministic mates. We place parts via interface constraints, not CAD face references. We generate custom geometry to satisfy those interfaces. Only then do we validate: does the hole pattern actually exist? Can the fastener fit? This is why Lattice ships assemblies with fasteners and BOMs, not blobs with stuck-on part lists.

## State as the Source of Truth

Lattice stores everything in design state: requirements, components, interfaces, mates, fasteners, geometry specs, validation results, and artifacts. Every mutation creates a new immutable Version. Design state is the source of truth—not CAD, not generated files, not a chat log.

This is a radical departure from how CAD tools work. In Onshape or Fusion, the CAD document is the source of truth; geometry is paramount. In Lattice, the CAD is generated, ephemeral, regenerable. You edit the state; the CAD follows.

Why does this matter? Because it makes iteration safe and fast. Change the standoff from 30mm to 40mm: the requirement mutates, dirty propagation marks downstream nodes (the mate, the transform, the assembly clearance checks), and the orchestrator recomputes only what's needed. The plate geometry doesn't change (spec didn't change); only assembly-level clearances are rechecked. No full rebuild, no wondering if you accidentally broke something in an earlier step.

It also makes design fully traceable and auditable. Every artifact in the package—the STEP file, the BOM, the validation report—was generated from a frozen state version. You can replay the entire design from state alone. You can fork a run, edit it, and regenerate without touching the original. You can publish the state and let teams review it before manufacture.

## Kernel Success ≠ Intent Success

Here's a hard-won truth: **OpenCascade will happily produce an invalid design.** It will fuse a hole that missed its boss. It will compute a boolean that leaves a 0.4mm wall where you need 2mm minimum. It will emit a watertight solid with a zero-volume flaw in the middle. The kernel succeeded; the engineering failed.

This is why Lattice validation exists. Validation is pure, deterministic code in `packages/validator`. Zero AI. It consumes design state + geometry facts (from CAD probes) and checks design intent against reality.

Every CAD operation declares postconditions: invariants that must hold after execution. "Drill hole pattern P" postconditions include:
- Solid count unchanged (no accidental face break-through)
- Volume decreased by ≈Σhole volumes ±10% (the drill actually removed material)
- Ray casts along hole axes pass through clear (holes are where they should be)
- Hole walls exist (min edge distance ≥ rule)

A silent no-op (cutter positioned wrong, missed the stock) fails the volume check and ray probe, even though the kernel said "success." A hole in the wrong place fails the ray and position checks. A thin wall fails the edge-distance check.

Assembly validation is the same: no pairwise solid intersection except declared press-fits; fasteners have clearance enough to reach and drive; minimum thread engagement ≥ 3 pitches; wall thickness meets manufacturing process minimums (FDM 1.6mm, SLA 1.0mm, CNC 1.0mm).

When validation fails, it emits a repair action: a compact, machine-actionable suggestion (e.g., "increase screw length to M3x12" or "use M4 instead of M2.5"). The repair agent tries again, up to 3 attempts per part. After that, the run fails with a human-readable report: measured facts, engineering limits, and why the design didn't work.

This validator is the core difference between "the model generated a STEP file" and "the model shipped a design that actually works."

## Deterministic > AI

The validator is deterministic. The mate solver is deterministic. The dependency graph is deterministic. The repair loop is deterministic.

We deliberately avoid full constraint solving, neural-network design synthesis, and probabilistic reasoning in the hot path. Why?

1. **Debuggability.** A deterministic repair says exactly why it failed and what it's trying. An AI-driven loop says "I tried something"; you have no idea if it's right and you can't fix it if it's wrong.

2. **Cost.** Deterministic code runs in milliseconds; calling a frontier model costs money and latency. We call the model once, at the start, to extract requirements and resolve component libraries. After that, engineering takes over.

3. **Correctness.** The solver won't fight over-constrained requests; it will fail fast with a clear error. No "the model ran for 10 minutes and produced something that looks plausible but isn't." The tree-of-mates constraint is intentional: it keeps assembly placement fast and unambiguous.

4. **Defensibility.** As models improve, Lattice gets better at extracting requirements and writing repair prompts. The validation logic and solver don't need to retrain; they get sharper inputs and steadier demand.

The place for AI in Lattice is: extracting requirements from user intent, resolving ambiguous component specs, and writing repair suggestions. Everything else is engineering.

## Iteration as the Moat

Here's where Lattice has a genuine engineering moat: **fast, safe, incremental iteration.**

When you change a state parameter (standoff, wall thickness, fastener size), the orchestrator doesn't regenerate the whole design. It:

1. Marks the changed entity and everything downstream as dirty (via causal path).
2. Processes dirty nodes in topological order, cheapest first.
3. Skips work if an upstream fix already cleared the dirt.

Change a standoff: the mate params update → the derived transform re-solves (10ms) → assembly clearance checks re-run (100ms). Done. No CAD regeneration, no waiting.

Change a wall thickness: the part spec updates → the CAD IR regenerates (deterministic, 50ms) → the part generates and probes (2s) → local checks re-run (200ms). Still fast.

This is why Lattice is iterative, not batch. Real design is iterative: "make the corner fillet tighter"; "use M3 screws instead"; "slide the camera 5mm back." Lattice makes every iteration fast and traceable. The UI shows what changed, what regenerated, what broke, and what to fix. The user never wonders: *Will this change break something else?* The validator answers within seconds.

As frontier models get better at reading repair feedback and suggesting incremental fixes, iteration speed matters more than total generation time. Lattice is built for that future.

## The Evidence: What Lattice Actually Does Today

This isn't a roadmap or a claim. Here's what the code does:

- **Design state is immutable:** every Version is a frozen snapshot; no in-place mutation (pydantic + immutable decorator).
- **Assembly graph is explicitly modeled:** frames, interfaces, mates, and transforms are first-class entities with stable IDs; no face references.
- **Mates are deterministically solved:** the solver checks the tree-of-mates constraint and fails if violated; no AI pathfinding.
- **Dirty nodes are propagated:** any state change computes affected downstream entities and marks them for recomputation; dirty nodes carry causal paths.
- **Validation is deterministic code:** the validator runs suites in order (per-part, assembly, release); every check is pure and produces a machine-actionable result.
- **Geometry facts come from probes, not hand-wavy checks:** the orchestrator runs CAD-runner to extract measurements (hole diameters, wall thickness, clearance gaps) and feeds them to the validator.
- **Repair is deterministic:** when a check fails, the validator suggests a fix (new fastener size, new parameter value) in a structured format; the agent tries it, validates, and repeats or fails.
- **Exports are regenerable:** every package contains the frozen design state; users can replay the run and modify it.

This is what defensible looks like: engineering rigor that doesn't depend on model capability, only improves when models get smarter.

## The Wedge

Lattice's first wedge is bounded mechanical jobs: mounts, enclosures, adapters, brackets. These are assembly-first, validation-tight, and high-ROI for users (hours to days of CAD work → minutes of runtime). The user gets a STEP file they can import into Onshape, iterate by hand if needed, and manufacture.

As the component library grows, as template reuse spreads across teams, and as iteration becomes truly interactive (user edits in real-time, validator responds in milliseconds), the wedge expands. But Lattice doesn't chase full-robot generation or topology optimization. It chases design velocity: how many engineering changes can a user make per minute, and how confident are they that each change is correct.

That's the moat.
