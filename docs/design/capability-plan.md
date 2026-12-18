# Path to arbitrary parts — working plan

Written 2026-07-28, before the architect review, so the two can be compared
rather than one anchoring the other.

## The claim I no longer believe

I have been calling this a structural ceiling:

> 15 of 31 contracts are unmeasurable because fusing to a STEP solid destroys
> the topology needed to check them — no pitch surface for a gear, no runner
> centrelines for a manifold, no void regions for a volute.

That is true **of a fused solid taken alone**. It is not true of the system,
because *we control the generator*. Every time I have described a limit today it
turned out to be softer than it looked: the "white sidebar bug" was a blind
screenshot harness; the "provider problem" was a catch-all fabricating a
diagnosis; the "mutated brief" was fragmentation; the "117 seconds of boolean
work" was 98% duplicate measurement. The pattern is consistent enough that I
should treat my own ceiling claims as suspect by default.

## Idea 1 — Construction provenance as first-class evidence

A generated part should emit, alongside its STEP, a **construction manifest**
bound to the artifact SHA-256: the feature tree, swept centrelines, gear
parameters, spiral definitions, void boundaries — the parametric intent that
produced the geometry.

Verification then has **two independent obligations**, and this is the crux:

1. **Geometry ⊢ construction.** Does the produced solid actually exhibit what the
   manifest declares? Declared 11 blades → count 11 in the mesh. Declared a
   42 mm runner bore along this centreline → sample the lumen along it.
2. **Construction ⊢ brief.** Does the declared construction satisfy what was
   asked? Declared module 1.5 → is that what the brief required?

**The trap, stated explicitly so it cannot be quietly skipped:** if the generator
declares intent and we verify against that declaration, we risk checking only
that the system agrees with itself. Obligation (1) is what prevents that — the
manifest is a *hypothesis about the geometry*, and measurement either confirms it
against the actual solid or does not. A manifest that cannot be checked against
geometry earns `not_verifiable`, never a pass.

Put differently: the manifest tells metrology **where to look**, not **what it
will find**. A declared centreline is a probe path, not a result. If this
distinction blurs anywhere in implementation, the whole idea becomes
self-certification and must be rejected.

## Idea 2 — Primitives, not archetypes

Six archetypes with hand-written parsers and hand-written metrology does not
reach "anything". The corpus should be a *test set*, not the vocabulary.

Candidate generative primitives, chosen because most mechanical parts compose
from them:

| primitive | covers |
|---|---|
| swept section along a path | runners, manifolds, tubes, ducts |
| revolved profile | shafts, hubs, housings, flanges |
| patterned feature (linear/circular/helical) | blades, teeth, bolt circles, fins |
| involute flank | all gearing |
| spiral/scroll passage | volutes, scrolls, cochlear passages |
| lofted section series | blades, aerofoils, transitions, ports |
| boolean void | cavities, cooling passages, lightening |

Each primitive needs a **matched measurement**, and the pairing is the point: a
primitive we can generate but not measure is a liability, because it produces
confident-looking geometry with no way to catch it being wrong.

## Idea 3 — Assemblies

A plane engine is not one part. Minimum for a *verifiable* multi-part assembly:

- **Interfaces** as first-class objects — a bolted joint, a bearing fit, a spline
  — with declared and measurable parameters.
- **Mates** placing parts in a common frame.
- **Interference and clearance** checking (partly exists — `collision_inspector`).
- **Tolerance stack-up** across a chain, using the existing engineering-math work.
- **Kinematics** for anything that moves (partly exists — `assembly-graph`).

The honest first target is not an engine. It is **a gearbox**: three to five
parts, real interfaces, real stack-up, motion — every assembly problem present,
none of the combustion or airworthiness problems.

## Idea 4 — The permanent frontier

Some claims geometry can never establish: combustion behaviour, fatigue life,
airworthiness. The current answer is refusal, which is honest but is a
description of the gap, not a plan.

Better than permanent refusal: **make the boundary a product feature.** The
system should say precisely *which* claims are geometric (and verify them),
which are analytic and would need a solver it does not have, and which require
physical test or certification that no software can supply. A part can then be
"geometry verified, thermal unevaluated, life unevaluated" — useful and honest,
rather than refused wholesale.

Refusing an entire engine because airworthiness is unverifiable throws away the
geometry work that *is* verifiable. The four-way verdict vocabulary already has
the right shape for this; it needs extending from per-claim to per-*discipline*.

## Sequencing — my current bet

1. **Construction manifest.** Highest leverage. Turns 15 unmeasurable contracts
   into measurable ones and is a precondition for every primitive below.
2. **Run infrastructure.** Nothing above is provable while runs die on
   429/503, PatchBundle mismatch, and unattributable cost. Unglamorous, blocking.
3. **Involute gears.** The hardest single primitive, and gearing is load-bearing
   for any drivetrain or engine.
4. **Swept runners** with equal-length and self-intersection checks.
5. **Spiral/volute passages** with void segmentation.
6. **Assembly composition**, targeting a gearbox rather than an engine.

**Deliberately not building yet:** thermal or combustion solvers, fatigue life,
anything certification-shaped. Those are the permanent frontier and belong in
Idea 4's honest boundary, not in the generation path.

## What would prove each stage

Every stage ships with the measurement that would catch it lying:

- **Manifest** — a part whose manifest declares 11 blades while the solid has 10
  must score `verified_wrong`, not pass. Prove the disagreement is caught.
- **Gears** — a deliberately wrong helix angle must fail; two mating gears with
  incompatible hands must fail.
- **Runners** — deliberately unequal lengths must fail; deliberately intersecting
  runners must fail.
- **Volute** — non-monotonic wrap must fail.
- **Assembly** — a deliberate interference must fail; a stack-up that violates
  its tolerance must fail.

A check that cannot fail is not a check. That rule has caught real defects today
and applies to everything above.

---

# RECONCILED PLAN (after independent architect review)

Two independent reads were produced without either seeing the other. The
architect's is stronger in four places and I am adopting it. Recorded here with
the disagreements explicit, because where I was wrong is the useful part.

## Where I was WRONG

### 1. My honesty guard was insufficient
I said: *the manifest tells metrology where to look, never what it will find.*
That holds as a first principle but **does not cover claims that are about the
probe path itself.** Runner centreline length, wrap-radius monotonicity, helix
angle — if the generator authors the centreline and metrology measures the
centreline, we have measured the declaration, not the part. My framing covers
"the passage at this location is Ø42"; it does **not** cover "this curve is
612 mm long" unless we also prove the curve is *the* centreline of *this* void.

**The guard needs four parts, mine is only the first:**
1. **Where-not-what** — witnesses locate; verifier-owned code measures.
2. **Separation of authorship** — claims are compiled from the brief
   verifier-side; the **sufficiency rules** (which incidence checks at which
   tolerances establish which claim kind) are verifier-side code the generator
   never sees or names. *The generator cannot choose what gets checked.*
   Canonical trap: one-sided containment — a helix incident to a non-involute
   flank proves nothing.
3. **Replay admissibility** — the verifier re-executes the construction record in
   its **own** sandbox and requires it to reproduce the artifact
   (`_canonical_step_digest`, `verification_adapters.py:1172`, with a tessellated
   Hausdorff fallback for kernel noise; kernel version pinned). An unreplayable
   manifest is **not evidence at all**. This converts "the generator says" into
   "replay demonstrates."
4. **Liar fixtures** — a permanent CI corpus of deliberately false declarations:
   helix declared 15° but swept at 12°; centreline declared but the passage
   wanders off it; witness incident-but-insufficient. **The gate is that these
   come back `verified_wrong`** — not that correct parts pass. Our verified-wrong
   discipline applied to the certificate layer itself.

### 2. I mis-ranked the real wall
I put metrology first. The architect is right that the scaling wall is
**brief → claims**: `_hard_part_requirements` (`cad_verification.py:625`) is six
`elif` branches of regex over prose **silently deciding what gets verified** —
"the least honest component in an honesty-obsessed system." Fixing metrology
without fixing this just moves the dishonesty.

### 3. My primitive list rebuilt the archetype problem one level down
**Cut** "involute flank" and "spiral passage" as primitives. Generalise both to
**analytic-surface feature with a named parametric family**, of which involute
and volute-spiral are the first two registered families. **Add:** extrude,
helical sweep with handedness (typed separately — gears and threads need it),
shell, fillet/chamfer (unscoreable today purely for lack of a declared feature),
analytic section families (aerofoil by named family — the turbine-blade unlock),
and **datum frames** (prerequisite for assemblies).

### 4. We already started an assembly without admitting it
The planetary contracts — centre distance, mesh compatibility,
sun + 2·planet = ring — are **assembly claims living in a single-part pipeline**.
And `packages/assembly-graph` already has `mates.py`, `frames.py`,
`tolerance.py`, `contact.py`, `separation.py`, `kinematics.py`. The assembly
stage is **overdue, not premature.**

## The evidence triple (supersedes my two-obligation model)

A run produces three artifacts with **three different authors**:
1. **Claim set** — from the brief, **verifier-side. Never the generator.**
2. **Construction record** — generator-authored: recipe source + params + kernel
   version, plus typed **witness geometry** (centrelines as explicit curves,
   involute flanks as analytic surfaces with named parameters, pitch cylinders,
   void definitions, datum frames). Hash-bound alongside the STEP.
3. **Fused solid** — as today.

**What a witness actually does:** converts an unmeasurable *global* property into
measurable *local incidence* checks. It is the certificate pattern — hard to
find, easy to check — and it is how physical gear metrology already works.
Nobody measures "involute-ness" in the abstract; a gear checker rolls the part
against a master profile. **The analytic witness is the master profile.**

Incidence requires **two-sided** containment: sampled witness points lie on the
solid boundary AND the boundary in that region lies within tolerance of the
analytic surface.

**Ledger consequence:** verdicts gain a **method class** —
`measured_from_solid` vs `certified_by_replay_and_incidence`. Both are solid
glyphs (both witnessed), but they are different sentences about the world and the
inspector must say which was uttered.

## The three tiers, by truth-maker (supersedes my per-discipline idea)

- **Tier G — geometry-decidable.** Truth-maker is the artifact.
- **Tier P — model-decidable.** Stress, deflection, modal, thermal, incompressible
  flow. Geometry can never establish these; simulation under stated assumptions
  can. New evidence class **`verified_under_model`** — solid fill with a distinct
  mark, model + assumptions + mesh-convergence named. Explicitly weaker than
  measurement, never conflated. Kept honest by **calibration blocks in CI**
  (cantilever deflection, plate-with-hole stress concentration, shaft critical
  speed) that the solver must reproduce forever. *A solver is an instrument;
  instruments get calibrated.*
- **Tier E — empirically/institutionally decidable.** Fatigue life, combustion
  stability, airworthiness — which is a **legal status, not a physical
  property**; no computation can confer it.

**The sharp line:** a claim is permanently out of scope **iff its truth-maker is
not a property of the artifact description at all** — future physical events,
material statistics outside any supplied model, institutional judgement.

**Tier E gets claim transfer, not refusal.** Emit the claim as an *obligation*: a
test-plan / compliance-matrix row stating exactly what would witness it, which
class of institution can, bound to the artifact hash. The ledger row stays hollow
forever with a **named external owner**. Refusal produces nothing; an obligation
is a deliverable, distinguishes *unknowable-to-me* from *unknowable*, and
composes — a certification basis is literally a document of this shape.
`DecompositionEngine._functional_core_refusals` (`decomposition/engine.py:210`)
becomes this three-tier router. **The taxonomy already written IS the router; it
just only knows how to say no.**

## Sequencing (adopted)

| stage | when | exit criterion |
|---|---|---|
| **0 — replay binding** | days | mutation fixtures: flip one byte of params or artifact → flagged; a nondeterministic recipe → caught by replay divergence |
| **1 — witness contract + incidence** | wks 1–2 | **31/31 contracts measurable AND every liar fixture `verified_wrong`** |
| **2 — claim IR + compilers** | wks 2–4 | differential parity: compiler reproduces all 31 contracts from the six briefs **before** any regex is deleted |
| **3 — assemblies** | month 2 | seeded-defect assemblies verified-wrong *at assembly level* with violating pair and location |
| **4 — Tier P** | months 2–3 | calibration blocks reproduce textbook analytics within stated tolerance |
| **5 — model-scale turbojet** | month 3+ | every geometric claim witnessed, every model claim `verified_under_model`, complete Tier-E obligation ledger |

Stage 1 first witnesses: swept centreline (manifold, 3 contracts), analytic gear
flank + pitch cylinder (gear, 4), spiral centreline + throat section (volute, 4).

**The turbojet is reachable because it decomposes into what we have:** compressor
wheel (done), turbine wheel (Stage 2), shaft (nearly done), **combustor liner =
existing thin-walled-enclosure + hole-pattern archetypes**, scroll/volute
(Stage 1), flanged casing (existing), fuel manifold (Stage 1 sweeps), bearings as
bought parts with interface claims only.

**Deliberately NOT built:** a constraint-solver CAD kernel (OCCT via CadQuery is
fine); general CFD/combustion (obligation ledger, possibly forever); GD&T drawing
generation; photorealistic rendering; and **any "one model designs the whole
engine in a single run" — the engine is a program of verifiable assemblies, not a
prompt.**

## The one-line version

> Refusal is not the terminal virtue. The brand is **never claim what you cannot
> witness**. The obligation ledger keeps that brand while replacing "no" with
> "here is exactly what would make it a yes, and it isn't me."

---

# UI REDESIGN SPEC — Xcode structure, ChatGPT chat, measured colour

Owner feedback 2026-07-28, with the HIG rules that settle each point.

## Colour — measured, not chosen by eye

| | old | new | why |
|---|---|---|---|
| accent (dark) | `#B5651D` | **`#F2913F`** | old scored **4.48:1** on near-black — *below WCAG AA* — at chroma 0.60 vs Xcode blue's 0.96. Simultaneously too dark to signal and too dull to read as copper. New: **8.23:1**, chroma 0.70. |
| recessed | `#1B1B1B` | **`#0D0D0D`** | old read as grey, not as a dark tool |
| panel | `#232323` | **`#161616`** | |
| raised | `#2F2F2F` | **`#232323`** | |
| elevated | — | **`#2A2A2A`** | composer, popovers, floating clusters |

⚠️ **HIG rule that constrains this:** *"Respect the system accent color the
person selected for sidebar icons; do not hard-code an app color over that
choice."* Copper is our **default** accent, not an override. Where the system
accent applies (sidebar icons, selection), let it win.

## Navigator — a real Xcode filesystem tree

- **Outline tree** with disclosure triangles and small type-coloured glyphs
  (folder, file-kind), not flat sections.
- ⚠️ **HIG: "Let the system's small, medium, or large sidebar setting determine
  row height, text size, and glyph size; do not hard-code a single sidebar
  density."** — my `rowHeight = 24` is a violation. Use `.listStyle(.sidebar)`
  and let the system size it.
- **Category strip** at the top (Xcode's folder / issues / bookmarks / search /
  warnings row) — small monochrome glyphs, hairline beneath.
- **Filter bar** at the bottom: `+`, filter field, trailing toggles.
  ⚠️ HIG: *"Keep critical information and actions away from the bottom edge of a
  sidebar."* — filter is not critical, so this is allowed. Do not put destructive
  or primary actions there.
- ⚠️ **HIG: "Put a search field in the toolbar for a lengthy outline view."** —
  "Search design map" currently sits in the sidebar. Move it to the toolbar.

## Window chrome

- **Jump bar** under the toolbar: grid icon, back/forward chevrons, breadcrumb,
  trailing `+`.
- **Toolbar centre = activity area**, exactly like Xcode's `Ready | Today at
  1:33 PM`. This is where honest progress lives (see interface-concept.md:
  budgets not bars).
- **Status bar** at the bottom. ⚠️ HIG: *"If a bottom bar is unavoidable, limit
  it to a small amount of information directly related to the window contents or
  current selection."* Keep it to one line.
- ⚠️ HIG: *"Expose every toolbar command in the menu bar"* and *"Provide Show
  Sidebar and Hide Sidebar commands in the View menu."*
- ⚠️ HIG: *"Use a separate window or full-screen mode instead of a sheet for a
  complex or prolonged flow."* — **Design History must stop being a sheet.**

## Chat — as close to ChatGPT as possible

From the supplied reference screenshots:

- **User turn**: rounded pill, right-aligned, `surfaceRaised`, generous padding.
- **Assistant turn**: plain flowing text, **no bubble**, ~15–16 pt with generous
  leading. Current 13 pt tight-leading body text is the "disgusting" complaint.
- **Response actions** under an assistant turn: copy, thumbs up, thumbs down,
  branch — small monochrome glyphs.
- **Composer** is an elevated rounded container (`surfaceElevated`, ~16 pt
  radius) holding: placeholder, then a bottom row of `+` · settings gear ·
  spinner · model chip (`⚡ 5.6 Sol Medium ⌄`) · mic · **filled circular send**.
- **The `+` opens a real menu** — ChatGPT's shape: *Files and folders · Attach
  Finder · Work in a project · Goal · Plan mode · Record a skill*, then a
  **Plugins** section. Ours is a bare paperclip and list icon; replace it.
- **Upload preview**: thumbnail card inside the composer with a dismiss `X`,
  filename beneath. Currently there is no preview at all.
- **Model/effort popover**: `Model / Effort / Speed` rows with values and
  disclosure chevrons, plus `Advanced`.

## Status and failure presentation

- The failure card currently reads `Failed · The integrated assistant could not
  complete this turn · Status: intake_recorded · $—`. Three defects in one card:
  1. **`$—` is the fabricated-cost defect** (Tier 1, §9ss). Show nothing, or show
     what is actually known.
  2. **"could not complete this turn" tells the user nothing.** Surface the real
     reason — we now have truthful errors (`provider_rate_limited`,
     `CerebrasRateLimitError: HTTP 429`, contract errors). Use them.
  3. `intake_recorded` is a raw machine status.
- Replace with the **three outcome documents** from interface-concept.md:
  **Report / Declined / Aborted**, one page style, no red banner.

## Remaining owner items
- **Translucency / Liquid Glass** — `latticeGlass` exists but is barely used.
  Apply to the genuinely floating control layer only (HIG: never the content
  layer, use sparingly).
- **Search reliability** — the design-map search must work predictably.
