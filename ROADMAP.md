# Roadmap to the goal

Written 2026-08-04, synthesizing: the measured fleet run, the PCG-IR architecture answer,
the Behavior Contract Graph answer, and the two independent goal-reachability answers.

Where the two reachability answers agreed independently, that agreement is noted — it is
the strongest evidence available in this document.

---

## 0. The goal, reworded

**Old:** *Agent makes any part, or any object with N parts. Plane engine. Turbine. V8. FRC
robot. Humanoid.*

**Reworded, and true:**

> The agent attempts any finite, effectively describable multi-part object. It may
> autonomously extend its capability library through conservative definitions, kernel-checked
> proofs, proof-producing or reflected procedures, compositional models and calibrated
> external measurements — **without changing the trusted kernel**. Every published claim
> carries its exact domain, assumption, measurement, observation and policy closure. When no
> qualified derivation or evidence lane reaches the obligation, it refuses. It does not
> promise that every request, theorem or new physical law is solved in finite time.

**What changed and why.** The old wording implies a guarantee that any request yields a
working object. That is blocked by two things no amount of code fixes: synthesis of
arbitrary specifications is undecidable in general, and nobody on Earth can compute
turbulent reacting flow to a guaranteed error bound.

**What did NOT change.** The system can still design a V8, have it built, and have it run.
What it cannot do is *prove computationally, before it exists*, that it makes 400 hp — and
neither can Ford. Every engine company simulates (uncertified), builds, and dynos. The
physical-measurement lane below is exactly that workflow, made rigorous.

The boundaries are on **certification**, not **capability**.

---

## 1. Where the project actually is

Measured, live, ten designs, 2026-08-03:

```
geometry verified   81/83   (97.6%)     parts build and measure fine
published           49/83   (59%)       16 preliminary, 18 produced nothing
assemblies correct   2/10               8 fail on interference
interfering pairs    78 fleet-wide      four-stroke 32, gearbox 22, quadcopter 8,
                                        robot-arm 5, vise 5, turbine 4, enclosure 1, pump 1
cost                 $8.87, ~1 hour
largest design       16 parts
```

Re-measured live on 2026-08-05, three runs of one fixed quadcopter configuration, $3.3661:

```
run   parts  published  rate    assembly
1        11         11  1.000   verified_correct
2        10         10  1.000   verified_correct
3        12         10  0.833   verified_WRONG
```

**The `1/11 to 11/11` figure this section used to quote is retired.** Its cause was
`hole_pattern.hole_diameter_mm` nominated with no measurement produced, and `a610f402`
removed that family. The measured range is now **0.833 to 1.0**, and **0.917 to 1.0** once
`e2005cbd` is accounted for — run 3's `Rear Left Motor Mount` was refused for an
`oriented_size_max_mm` of 40.0000002 against a stated maximum of 40, an excess of 2.0e-07 mm
that the typed binder already tolerated and the publication gate did not.

Phase 1 is still justified, but by two different facts than the retired one:

- **The part count varies on a fixed brief: 11, 10, 12.** The planner decomposes the same
  request differently each run, so `10/10` and `11/11` are not the same object built twice
  and a publication rate is measured against a moving denominator. This is exactly what
  `DecisionTapeV1` and sealed replay would pin.
- **The assembly verdict flipped** — two `verified_correct`, one `verified_wrong`, with
  66/66 pairs measured. On a fixed configuration that is a larger correctness signal than
  the publication rate, and no current metric tracks it.

Structural facts:

- **63 of 83 parts carry an assumed dimension.** Only 30% of "derived" envelope values show
  real arithmetic. 49% are identity operations (`20 * 1 = 20`) and a further 21% carry no
  arithmetic at all (`3 = 3 (matches bottom plate bolt diameter)`), because the validator at
  `dimensional_allocation.py:176` accepts `=` as an operator. Counted over all 249 envelope
  dimensions, 173 are assumed or laundered — **69.5%**. See `docs/AUDIT_2026-08-04.md`.
- **Interface edges carry `"attributes": {}`.** There is nowhere to record which dimension
  of A must equal which of B.
- **`capability_acquisition.py` and `stack_up`: 0 live-path references each.** Both built,
  neither wired. Repo-wide pattern: 45 production tools with no live callers.
- Six agent-orchestrator tests red on main, pre-existing.
- 79 persisted artifacts already fail validation.

Landed this session (5 commits, unpushed): min-wall phantom fix, wall rule reads the
completed measurement, artifacts carry nominations, nominated metrology gets scheduled,
tessellation-seam weld. Fleet effect confirmed: hole-pattern refusals 21 → **0**,
non-watertight STL 14 → **0**.

---

## 2. The one thing to do first

**Both reachability answers independently identified the same highest-risk mistaken
assumption**, and prescribed the same fix.

> **Bare-grammar CEGIS over primitive CAD operations is not a credible engine for hard
> engineering geometry.**

Evidence they cited: exact synthesis is demonstrated on small 2D CSG (40 benchmarks, 78%
solved, median 45 s). Modern systems reach richer CAD only via large datasets, known
operation families, and *approximate* geometric metrics — held-out-family generalization
remains weak. An involute discovered by combining primitives is combinatorially hopeless;
expressed as a parametric curve it is one formula plus a 20-instance pattern.

### PHASE 0 — the hard-geometry falsifier (week 1, days of work)

Five hidden cases: **bracket · involute-flank pair · helical thread · four-bar linkage ·
lofted section.**

Two treatments, identical model, budget, prompts, and proof goals:

- **A** — current primitive grammar
- **B** — primitive grammar + analytic curve/surface lane

Success = formal geometric obligations settle, on held-out parameterizations, inside a
preregistered call budget. Not visual similarity.

**Kill criterion.** If A solves the bracket but fewer than 3 of the hard classes in either
arm, freeze the first headline scope to bracket-and-linkage geometry and do not build
capability acquisition around unproven synthesis.

**Why first:** it is cheap, and its failure would invalidate more downstream work than
anything else on this list.

---

## 3. Phases

Cost estimates are **INFERRED**, reconciled between the two answers. Assume one engineer
with coding agents, ~$9 and ~1 hour per fleet run.

### PHASE 1 — Make results mean something (weeks 1–4)

Nothing downstream is interpretable while a fixed configuration decomposes into a different
number of parts each run (measured 11, 10, 12 on 2026-08-05) and the assembly verdict flips
between `verified_correct` and `verified_wrong`. The publication rate itself is now stable at
0.917–1.0; the denominator and the assembly verdict are not.

| Item | Done criterion |
|---|---|
| `DecisionTapeV1` — capture planner/allocator/author/repair responses, seeds, versions | A captured run replays to byte-identical stage artifacts; an altered response fails replay |
| Sealed-replay mode (no model calls) | 20/20 sealed replays reproduce identical BREP and evidence hashes |
| `ConsumptionManifestV1` / NoDeadBindings | Injecting an unused evidence, binding, or capability **fails the run** |
| CI gate: `production` tools must have a live caller and an integration test | Every tool without one is demoted to `experimental` or deleted |
| Wire `stack_up` | A seeded tolerance conflict blocks publication; dynamic coverage proves the path ran |
| Wire minimal `capability_acquisition` | Every typed failure is stored with prompt, artifact, checker version and terminal reason; a later run retrieves it |

**This phase is where the 45-unused-tools pattern dies.** Both answers put enforcement
first for exactly that reason.

### PHASE 1.5 — Proof-Carrying Capability Packages (weeks 3–6) — **NEW, MANDATORY**

**The registry grows; the kernel does not.** A capability installs as a content-addressed
package, never as a new trusted primitive. Without this, every envelope extension is a
trusted-computing-base change at human formal-methods speed, and "any object" is never
reached.

Pin **Lean 4** as the proof ecosystem — do not write an LCF kernel in Python. Recheck
release-critical packages with an independent checker (Lean4Lean checked all of Mathlib in
~59 min vs ~45 min standard, ~32% overhead, and found a real kernel soundness bug).

Eight core operations, and nothing else may mint authority:

```
CHECK_PROOF · DEFINE_CONSERVATIVELY · OBSERVE_FINAL_BREP
INTRODUCE_EXTERNAL_MEASUREMENT · INTRODUCE_TAGGED_ASSUMPTION
CHECK_EXACT_OR_INTERVAL_CERTIFICATE · COMPUTE_DEPENDENCY_CLOSURE · PUBLISH_OR_REFUSE
```

| Item | Done criterion |
|---|---|
| `PCCP-v1` schema + package DAG | Package installation offers no `new_axiom` / `new_rule` operation |
| Conservative-definition gate | A fresh symbol is accepted only as a closed well-typed definition; it asserts nothing |
| **Authority computed, not declared** | No roots + valid proof → `DERIVED`; assumption roots → `CONDITIONAL`; measurement roots → `MEASURED`. A package cannot lie itself upward |
| Dependency closure | Kernel-computed closure equals the published record; reject `sorryAx`, `trustCompiler`, undeclared axioms |
| `EmpiricalModelToken` | Scope is one of measured_points / trajectory / specimen_domain / sampled_population / conditional_domain — never a generic "validated" |
| **Revocation + descendant invalidation** | Revoking a model token marks every active descendant invalid-current while geometric claims survive; nothing is deleted |
| Independent recheck + live-caller activation | `QUALIFIED_NOT_ACTIVE` until a shipped entrypoint executes an export |

**Why here and not Phase 7:** the active envelope must also be able to *shrink*. A system
that cannot retract a bad physical assumption is not honestly self-improving.

### PHASE 2 — The authoring correction (weeks 3–8)

Conditional on Phase 0. **The analytic curve/surface capability must be the first package
installed through `PCCP-v1`** — not hand-wired beside it. If it cannot install as a package,
the package mechanism is wrong and you learn it immediately.

| Item | Done criterion |
|---|---|
| `AnalyticCurveSpecV0` / `AnalyticSurfaceSpecV0` — parametric expressions, helix, spline | Exact helix and involute fixtures canonicalize and rebuild deterministically |
| Certified curve-to-BREP approximation certificate | Deleting a parameter interval, or exceeding the claimed Hausdorff bound, invalidates evidence |
| Rich generic counterexamples — signed distance, closest-point, normals, curvature, sensitivities | Every failed geometric obligation returns a bounded witness with no publication authority |

**Trust is unchanged.** The formula is an untrusted author artifact; constants stay
expression-DAG roots; the trusted checker measures the final BREP. The rule is *do not
forbid formulas, forbid trusted named product recipes.*

### PHASE 3 — Shared parameters and interfaces (weeks 4–8)

Attacks the 63/83 assumed-dimension and 78-interfering-pair numbers.

| Item | Done criterion |
|---|---|
| Scalar-relation sidecar — shared value nodes, two consumers, live-path enforced | No interface-bound construction field contains a literal instead of a reference |
| `interface_v1` schema — supports, frame, mating relation, permitted DOFs, tolerance domain | Published assembly edges cannot contain `{}` |
| Provenance as expression DAG; `derived` ceases to be a basis | `roots(x*1) = roots(x)`; identity arithmetic cannot launder an assumption |
| Two-dimensional publication status | `geometry_status` × `requirement_grounding` |

**Metric:** lower-tail **Interface Relation Proof Floor** — 5th percentile across fleet runs
of (committed interface relations mechanically proven ÷ all committed). Lower tail, because
mean performance hides a 1/11 run.

### PHASE 4 — Motion (weeks 6–10)

| Item | Done criterion |
|---|---|
| `JointBindingV0` — fixed, revolute, prismatic, bound to measured supports | Wrong-axis and missing-support mutants fail |
| `MotionDomainObserveV0` — min clearance over a bounded configuration domain | **Kinematic Contract Qualification Floor = 100%** |

KCQF = min(valid controls certified, broken controls contradicted) on a fixed set with
equal numbers of valid mechanisms and mechanisms that are collision-free at home pose but
collide mid-range. **Refusing everything scores zero.** The observer never sees the
expectation; the existing scalar sidecar is the comparator.

### PHASE 5 — Physical evidence lane (weeks 8–14)

**Validate on a purchased or hand-built mechanism first** — separates evidence-lane defects
from design-generation defects. Both answers said so independently.

| Item | Done criterion |
|---|---|
| `PhysicalTestProtocolV1` — measurand, stimulus, channels, reduction, preregistered stopping/exclusion rules | Changing any of these creates a new protocol ID |
| Specimen realization attestation — serials, as-built conformance, custody | Wrong serial, out-of-tolerance CMM result, or broken custody prevents binding |
| Signed raw observation bundle — **all** attempted runs | Omitted or reordered run data fails signature |
| Calibration + uncertainty in the expression DAG | Expired calibration or mutated correction changes the evidence |
| Physical `Observe`/`Expect` barrier | **Target swap leaves raw data, reduction and observation ID byte-identical**; only the verdict changes |

Honest limit: software cannot prove which specimen was mounted. Publish the assurance tier —
`self_attested` / `station_attested` / `independently_witnessed` / `accredited_lab`.

### PHASE 4.5 / 5.5 — Envelope-growth demonstrator — **NEW**

**FRC exercises envelope *use*, not envelope *growth*.** A successful robot could leave the
whole acquisition mechanism untested. Prove growth first, on a 10–14 part reciprocating
air/diaphragm pump mechanism.

No trusted package may contain the words `pump`, `cylinder` or `engine`. The new generic
capabilities are `closed_moving_boundary`, `enclosed_volume_trace(B,q)`,
`swept_volume_over_cycle`, `one_way_flow_junction`, and a `lumped_compressible_chamber`
conditional on explicit gas assumptions.

**Milestone claim:** the system hit an unsupported moving-chamber obligation, generated a
conservative definition and proof-producing checker, qualified and installed it **with no
kernel change**, reused it on three hidden mechanisms, then used it in a serialized physical
build.

Done criteria: kernel version unchanged · closure accepted by two checkers · three hidden
geometries pass · seeded incomplete covers rejected · seeded target leakage rejected · no
product name, build ID or expected value in package source · ≥2 production entrypoints call
it · **a revoked chamber token invalidates dependent predictions while geometric volume
claims survive**.

~4–8 weeks, $500–2,000 evaluation, $1,000–5,000 reusable rig.

### PHASE 6 — First headline (weeks 10–16)

**Target: a 10–16 part, 3–4 DOF FRC-scale pick-and-place mechanism.** Both answers chose
this independently over V8, turbine and humanoid.

Claim shape:

> The system designed a serialized N-part mechanism that moved a 1 kg object between two
> fixtures 0.5 m apart for 100 consecutive preregistered cycles, no collision, no drop,
> endpoint error within 2 mm, current and temperature within declared limits. Geometry,
> tolerance and full-range kinematics independently replayed; function measured.

The demonstration must include **one generated mechanism, one geometric mutant, and one
defective evidence bundle** — certifying the first and rejecting the other two for the right
reasons.

### PHASE 7+ — Generalize only after that (months 4–12)

Full PCG-IR proof carrying · one-level behavior contracts · capability ratchet with tactic
promotion (2 distinct formal instances, or 3 in one assembly, plus held-out qualification) ·
selected world-model registry entries in order: verified numeric kernel → interval/Krawczyk
algebra → rigid kinematics → static equilibrium → bounded low-dimensional ODE → linear
heat/elasticity.

---

## 4. Explicitly deferred to year 2+

Recursive behavior refinement · module summaries and hierarchical composition · thousand-part
scaling · certified PDE beyond linear cases · certified ROMs · general multiphysics coupling ·
general manufacturing process registry · fatigue and wear prediction · population inference ·
plane engine · turbine · V8 · full humanoid.

**Do not build these first.** They are the 50-subsystem cathedral, and this repo's
demonstrated failure mode is exactly that.

---

## 5. Cost

| Milestone | Engineer-months | Evaluation $ | Hardware $ |
|---|---|---|---|
| Phase 0 falsifier | ~0.25 | ~$100–300 | — |
| Phases 1–4 (first defensible computational milestone) | 2–3 | $360–720 | — |
| Phases 1–6 incl. 1.5 and growth demonstrator | 6–9 | $1,500–5,000 | $6,000–25,000 |
| Full general architecture | 18–40+ | — | — |

The full architecture **does not fit one engineer in one year.** Buy: motors, bearings,
encoders, load cells, DAQ, calibration services, machining. Never build: a PDE solver, a
theorem prover, a CFD code, a metrology lab.

---

## 6. Strict ordering

```
replay  →  authoring falsifier  →  analytic construction  →  shared parameters
        →  motion proof  →  physical lane validated on a known mechanism
        →  generated + fabricated + tested mechanism  →  capability ratchet  →  hierarchy
```

Do not persist generalized capabilities before two distinct formal instances succeed.
Do not fabricate before computational evidence passes.
Do not claim a population from one specimen.

---

## 7. What "done" means

**FRC robot** — serialized specimen completes a preregistered finite task suite; geometry,
tolerance, kinematics certified computationally; task performance measured. *Reachable in
months.*

**Humanoid (bounded)** — whole-body kinematics, self-collision, static support certified;
completes a preregistered stand/walk/manipulate suite on stated terrain with stated payload.
*18–30 engineer-months after the platform; not year one.*

**V8** — two distinct states. `V8_DESIGN_CERTIFIED`: full-cycle mechanism, clearances, valve
timing, displacement, compression geometry, port/gallery topology, selected statics — with
power, efficiency, emissions, wear and life explicitly refused. `V8_WORKING_SPECIMEN`: adds a
conforming serialized specimen through a calibrated dyno protocol over a bounded operating
map. *Multi-year, hardware-dominated. Not the first proof of the architecture.*

None of these include unlimited lifetime, population reliability, or all environments. Those
are unbounded claims against finite evidence, and no engineering organization makes them
either.

---

## 8. Open repo debt to fold in

From this session's measurements, not yet addressed:

- 6 agent-orchestrator tests red on main
- 79 persisted artifacts fail validation (78 "expectation must match the original brief",
  1 unknown `material_provenance` key)
- Scheduler call site unpinned — mutating it to `()` still passes every test (task #38)
- Hardcoded product families + piston fallback in the verification path (task #10)
- gearbox publishes 2/16 on 15/16 geometry — worst design, uninvestigated
- 18 parts produced nothing; root cause not established

Phase 1's enforcement gates should surface most of these automatically.
