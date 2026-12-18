# Design note — Text-to-CadQuery-seeded part-recipe library

Status: **proposal / not built.** This is a design sketch for discussion, not a
committed roadmap. Nothing here bypasses Lattice's existing validation.

## 1. Problem

Lattice generates CAD from a small set of **hand-written templates**
(`enclosure_base`, `enclosure_lid`, a few plates/brackets in `packages/cad-ir`).
For any part outside that vocabulary there is no way to propose geometry — the
active pipeline is fully deterministic and the `model-router` is not wired into
it. To design parts we have not hand-coded, Lattice needs a way to **propose a
CAD recipe from a description**, then prove it.

## 2. Non-negotiable principle

A proposed recipe is a **hypothesis, never a fact**. The library expands what
Lattice can *attempt*; **measured geometry stays the sole judge**. Every
proposed recipe must pass the existing gate —
`generate → execute in cad-runner → measure geometry facts → validate
postconditions` — for the *specific* part, every time it is used. No recipe is
ever trusted by reputation. This preserves the product's core:
*geometry-derived, not declared.*

## 3. What we already have to build on

Per part, per run, Lattice already persists:

- the structured intent (`ir/<part>-part_ir.json`),
- the exact generated CadQuery script (`scripts/<attempt>-script.py`),
- the machine-checkable postconditions and the **measured** geometry facts.

So "save a rough idea of how it built each piece" **already exists as per-run
provenance**. What is missing is (a) making it a **reusable, indexed memory**
across runs, and (b) **seeding** it with public data so it has priors on day
one. That is what this proposal adds.

## 4. Architecture

```
 design brief
     │
     ▼
 planning (structured spec)                     ← exists
     │
     ▼
 ┌─────────────────────────────────────────┐
 │  recipe retrieval (NEW)                  │   given a part's description +
 │   → candidate recipe(s)                  │   interface/parameter needs,
 │  recipe adaptation (NEW)                 │   fit a stored recipe's params
 │   → candidate CAD-IR / CadQuery script   │   to the real requirement
 └─────────────────────────────────────────┘
     │            ▲ fallback: hand-written template (trusted default)
     ▼            │
 ┌─────────────────────────────────────────┐
 │  EXISTING GATE — unchanged               │
 │  generate → execute (cad-runner) →       │   a candidate that fails is
 │  measure geometry facts → validate       │   REJECTED; the failure is
 │  postconditions                          │   recorded against the recipe
 └─────────────────────────────────────────┘
     │
     ▼  on measured pass, write the recipe + its measured outcome back
 recipe store (learning loop, NEW)
```

**Components**

- **Recipe store** — records of `{id, intent/description, interface signature,
  parameter schema, cadquery_source (or IR template), provenance (seed dataset
  row vs self-authored), outcome stats (uses, measured-pass rate)}`.
- **Ingestion** — normalize Text-to-CadQuery pairs into recipe records. Filter
  hard: keep only snippets that **parse and execute** in our `cad-runner`.
  Expect to discard most; a small executable subset is the win.
- **Retrieval** — embed the part request and search the store for candidates.
- **Adaptation** — fit a retrieved recipe's parameters to the actual
  requirement (dimensions, hole pattern, interface positions), emitting a
  candidate CAD-IR or script.
- **Gate** — the current generate/execute/measure/validate path, **unchanged**.
- **Learning loop** — when any recipe passes measured validation for a new
  part, write it back with its measured outcome so the library grows from real
  successes, not from claims.

## 5. Where it plugs in

Strictly **between planning and CAD generation**. Today: planning →
hard-coded template selection. Proposed: planning → recipe retrieval → adapted
candidate → *the same* generate/execute/measure/validate gate. **Hand-written
templates remain the trusted default and fallback** — retrieval only earns a
part when a template does not exist or when a proposal actually passes
measurement.

## 6. Honesty & safety guardrails

- **Untrusted code is the headline risk.** Retrieved/generated CadQuery is
  foreign code. The advisor audit already flags CAD execution as running "with
  timeout-only isolation." Executing arbitrary dataset CadQuery amplifies that.
  **CAD-runner containment (filesystem/network/resource sandbox) is a hard
  prerequisite** — Phase 0 below — not an optional extra.
- **Re-validate every time.** No recipe is trusted by reputation; each use is
  re-proven against measured geometry for that specific part.
- **Stamp provenance.** Every artifact records which recipe and which seed row
  produced it, and whether it was a deterministic template or a proposal.
- **Licensing.** Text-to-CadQuery, DeepCAD, ABC, and Fusion 360 Gallery each
  carry their own license terms. Confirm redistribution/commercial terms before
  ingesting any of them into the product.

## 7. Data choice

Start with **Text-to-CadQuery only** — it is CadQuery-native, so snippets are
directly executable in our runner. Defer DeepCAD / ABC / Fusion 360 (different
representations, generic domains, large storage; a random ABC bracket does not
improve an enclosure). Only ingest snippets that parse and execute in
`cad-runner`.

## 8. Phased rollout

- **Phase 0 (prerequisite): CAD-runner containment.** Sandbox generated code
  before any foreign CadQuery runs. Significant on its own.
- **Phase 1: Recipe store + ingest.** Schema + ingest a *filtered, executable*
  subset of Text-to-CadQuery. No pipeline wiring yet — just a searchable library
  and a script proving N recipes execute cleanly in our runner.
- **Phase 2: Retrieval + adaptation behind a flag.** For a real part request,
  retrieve → adapt → run through the existing gate; measure pass rate offline.
  Templates still default.
- **Phase 3: Learning loop.** Write measured-pass recipes back; let retrieval
  propose for parts with no template, gated by validation.
- **Phase 4 (optional): fine-tune.** Train a small generation model on the
  accumulated `(spec → recipe → measured-pass)` corpus once it is large enough.

## 9. Effort & honest positioning

This is a **multi-window, multi-subsystem effort and a partial strategic pivot**
— from "deterministic templates" toward "retrieval-augmented generation kept
honest by measurement." Phase 0 (containment) alone is substantial. It is **not**
a near-term one-window task like the ventilation/height verticals.

Recommendation: land the honest core first — the ventilation and height
verticals and the product-contract eval gate — so the measured-validation
backbone is fully trustworthy. Then take this on as the next strategic bet, with
Phase 0 containment as the gate to starting.

## 10. What NOT to do

- Do not let a retrieved/generated snippet ship without measured validation.
- Do not ingest ABC/DeepCAD generic geometry expecting enclosure-quality gains.
- Do not skip the containment prerequisite before executing foreign CadQuery.
