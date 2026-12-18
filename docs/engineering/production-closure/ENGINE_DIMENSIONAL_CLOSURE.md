# Relation-derived dimensional closure

## Primary deliverable: a domain-free closure compiler

The engine is a worked regression case, not the architecture. A production system must
compile closure obligations from the assembly's declared features, mating relations,
motion relations, functional engagement roles, and obstruction declarations. It must
not dispatch to a table of engine, gearbox, or robot formulas.

Let `q` range over the admitted configuration space `Q`. Let `T_i(q)` be body `i`'s
pose, solved from the declared relation graph, and let `G(i, feature)` be a measured,
hash-bound feature region on that body. A relation-derived closure compiler needs at
least these domain-free obligation classes:

1. **Transform closure.** Every relation contributes a residual equation
   `Phi_relation(T_a, T_b, q) = 0`. The relation graph must have one consistent pose
   solution, and every closed transform loop must return to its origin within a
   declared tolerance.
2. **Motion closure.** Joint equations and limits define `Q`. Every admitted `q` must
   satisfy the joint residuals, and the declared driven coordinates must produce the
   required functional degrees of freedom. No body may receive an independent pose
   adjustment after those equations are solved.
3. **Forbidden-region clearance.** A declared forbidden pair contributes
   `distance(T_a(q)G_a, T_b(q)G_b) >= C_min` for every `q` in its required range. A
   swept body versus a static body is the same obligation as two moving robot links or
   a gearbox gear versus its housing.
4. **Positive engagement.** A relation declared to guide, support, seal, transmit, or
   otherwise engage contributes
   `engagement_metric(T_a(q)G_a, T_b(q)G_b) >= E_min` over its declared engagement
   range. `E_min`, the feature refs, metric, and required range are relation data. A
   positive clearance between two parts that are supposed to engage is not a pass when
   their engagement measure is zero.
5. **Shared interface fact.** Every parameter owned by one interface fact must resolve
   to the same nominal value on all participating selections. Current-artifact
   measurements must then lie in the zones derived from that same fact. Selection
   agreement, produced-solid metrology, and provenance are three separate checks.
6. **Coverage and stack closure.** Directed feature intervals and ordered axial or
   linear stacks must satisfy their declared containment, overlap, end-clearance, and
   retention relations at every required `q`. This is generic interval/set algebra,
   not a piston-specific rule.
7. **Provenance closure.** Every scalar in an obligation must trace to a brief fact, a
   declared recipe default, or a current-artifact measurement. A solver result without
   that source chain is `not_verifiable`, even when the geometry happens to fit.

These obligations are generated from relations, not product families. On an FRC
gearbox, the same compiler would require positive shaft/bearing axial engagement,
positive gear face-width overlap over allowed axial motion, shared shaft/bore size
facts, and swept clearance between gears, shafts, fasteners, and housing. On a robot
arm, it would require bearing engagement and continuous swept clearance between links,
the frame, and declared keep-out bodies.

There is one unavoidable semantic input. Geometry alone cannot infer that a ring pack
must remain in a bore, that gear teeth must transmit torque, or that a bearing journal
must remain supported. The assembly must declare the engaging feature refs, functional
role, required configuration range, and minimum metric. The compiler and geometric
predicates can remain domain-free; an unlabeled bag of solids cannot supply design
intent honestly.

## Engine worked example and retained evidence

Each engine equation below is labelled with the generic obligation it instantiates. It
is a regression case for the compiler above, not a formula to hardcode into the product.

## Scope and evidence

This note evaluates retained manifest
`0a23dbcde21c051278e31eaa099f00aaafa250eeaaf41b7dbeabfa268fe6fef0`.
The production report remeasured all six STEP files, reproduced that manifest exactly,
found no input race, and completed the existing 720-degree sweep. The calculations below
reuse its collision counts and volumes. They do not substitute a second sweep.

The retained geometry measures:

| Quantity | Value |
|---|---:|
| Basic cylinder bore | 86.000 mm |
| Crank throw, `r` | 20.000 mm |
| Stroke, `S = 2r` | 40.000 mm |
| Rod centres, `l` | 150.000 mm |
| Piston overall height, `H_p` | 70.000 mm |
| Pin axis above piston open end, `h_p` | 24.000 mm |
| Crown above pin axis, `c_p = H_p - h_p` | 46.000 mm |
| Measured deck above crank axis, `D` | 100.000 mm |
| Liner length, `L` | 150.000 mm |
| Liner top / bottom in the crank frame | +100.000 / -50.000 mm |
| Liner bore radius | 43.00875 mm |
| Crank solid swept radial support | 50.000 mm |
| Rod big-end outer radius | 34.000 mm |
| Conservative lower rod swing, `r + R_big` | 54.000 mm |

The manifest values are at `verified-mating-set.json:123-126`,
`:686-689`, `:723-726`, and `:760-763`. The liner's measured bore interval is
`verified-mating-set.json:531-552`. The production results are at
`phase-d-engine-verification.json:50-55`, `:161-163`, `:180-194`, and `:224-257`.

## Findings

### 1. The deck arithmetic is confirmed

**Generic obligation instantiated:** forbidden-region clearance between the moving
piston-crown feature and the static deck/head boundary over the full admitted motion.
The scalar deck equation below is an analytic reduction of that declared swept-clearance
obligation for this mechanism.

For this slider-crank, the pin axis reaches

```text
z_pin,TDC = r + l = 20 + 150 = 170 mm.
```

The piston crown is 46 mm above that pin axis, not 70 mm. Seventy millimetres is the
whole piston height from open skirt end to crown; the pin is already 24 mm above that
open end. Therefore

```text
z_crown,TDC = r + l + (H_p - h_p)
            = 20 + 150 + (70 - 24)
            = 216 mm.
```

The current deck is 100 mm. Its zero-penetration deficit is exactly 116 mm, matching
the production report. The corrected value implied by the retained throw, rod, and
piston is:

- **216.000 mm** for the report's zero-penetration diagnostic baseline;
- **217.000 mm** for the acceptance contract's brief-owned 1.00 mm minimum clearance
  (`docs/acceptance/compressed-air-demonstrator.md:46`).

This corrects one detail in the initial hypothesis: add the 46 mm pin-to-crown
compression height, not the 70 mm overall piston height.

### 2. Crankshaft versus liner skirt

**Generic obligation instantiated:** continuous forbidden-region clearance between a
moving body's swept feature set and a static obstruction. The same obligation applies
to a gearbox gear versus housing or a robot link versus frame.

The liner is 150 mm long and its top is aligned to the measured deck, so its current
bottom is `100 - 150 = -50 mm`. The produced crank's counterweight gives a 50 mm swept
radial support. The liner bore radius is only 43.00875 mm, so radial envelopes overlap
by **6.99125 mm**. The liner therefore cannot extend through the crank sweep and rely
on bore radius for clearance.

A conservative zero-clearance axial relation is:

```text
B_liner = D - L >= R_crank.
```

For the retained dimensions:

- required liner bottom: at least **+50.000 mm**;
- current liner bottom: **-50.000 mm**;
- current shortfall: **100.000 mm**;
- if the 100 mm deck were held, liner length would have to be at most **50.000 mm**;
- if the 150 mm liner were held, deck height would have to be at least **200.000 mm**.

The piston-derived 217 mm deck gives a liner bottom of 67 mm and a conservative 17 mm
axial margin over the crank support. That is a dimensional derivation, not pose tuning.
It does not by itself authorize 150 mm as a production liner length. The 150 mm value
exactly matches the fixture input, while the retained evidence carries no construction
record that binds it to the brief. It needs either brief provenance or a declared recipe
default.

### 3. Connecting rod versus liner skirt

**Generic obligation instantiated:** the same continuous moving-body/static-obstruction
clearance relation. The rod formula is only an analytic conservative bound generated
for this relation graph; the product-level obligation is swept-set non-intersection.

The produced rod has a 34 mm big-end outer radius. A conservative sufficient lower
swing bound is the throw plus that radius:

```text
B_liner = D - L >= r + R_big = 20 + 34 = 54 mm.
```

For the retained dimensions:

- required liner bottom under this sufficient bound: at least **+54.000 mm**;
- current liner bottom: **-50.000 mm**;
- current shortfall: **104.000 mm**;
- if the 100 mm deck were held, liner length would have to be at most **46.000 mm**;
- if the 150 mm liner were held, deck height would have to be at least **204.000 mm**.

The piston-derived 217 mm deck gives a liner bottom of 67 mm and a 13 mm margin over
this conservative rod bound. The production collision begins at 25 degrees, occurs at
108 of 145 samples, and reaches 5186.268594680689 mm3. The bound is deliberately a
sufficient set-level relation, not a claim that 54 mm is the optimized collision
boundary.

### 4. The reported positive piston-to-liner margin is axial non-engagement

**Generic obligation instantiated:** positive engagement for features declared to form
a running, guiding, or sealing relation. A shaft outside its bearing, gear faces with
zero axial overlap, and a piston outside its liner are the same relation failure even
when their solid-to-solid clearance is positive.

The newer report's `+5.068633498783544 mm` continuous margin is real for its posed
solids, but it does not mean the piston runs inside the liner. At BDC:

```text
z_pin,BDC       = l - r = 130 mm
z_open_end,BDC  = 130 - 24 = 106 mm
liner top       = 100 mm
axial gap       = 6 mm.
```

At TDC the piston open end is 146 mm, 46 mm above the liner top. The piston and liner
are axially disjoint for the full cycle. The 6 mm sampled gap minus the 0.9313664012 mm
between-sample bound produces the reported `+5.0686334988 mm`.

The older `-0.9111164502896939 mm` result in
`docs/acceptance/compressed-air-demonstrator.md:470-473` measured a 0.0202499509 mm
sampled radial clearance minus the same 0.9313664012 mm motion bound. The two numbers
evaluate different axial engagement states. The newer value supersedes the old report
for this manifest, but it cannot certify the intended piston/liner running interface.
The old value must not be silently reused either.

The actual ring-groove pack spans 48 to 60 mm above the piston open end, or 24 to 36 mm
above the pin. It therefore travels from 154-166 mm at BDC to 194-206 mm at TDC. A
liner top at 100 mm never covers it. With a 217 mm deck and the current geometry:

- full piston envelope from the open end at BDC to the deck requires `L >= 217 - 106`,
  or **L >= 111 mm**;
- lower rod-swing exclusion requires `L <= 217 - 54`, or **L <= 163 mm**;
- the retained 150 mm happens to lie in the derived **111-163 mm** feasible interval.

That interval uses zero extra liner-end margin. Any manufacturing, oil-control, or
ring overtravel margin must be a named brief quantity or declared recipe default and
must narrow the interval explicitly.

## Root cause and provenance

### Classification

- **Brief omission contributes, but is not the whole cause.** The acceptance input
  states bore, stroke, and rod centres and references an acceptance contract that
  states the 48 mm rod-journal basic size and 1 mm minimum head clearance. It does not
  state piston overall height, piston compression height, liner length, or crankcase
  deck height. Missing values should therefore come only from declared defaults or
  produce `not_attempted`.
- **Independent fixture/default dimensioning is the primary cause for this retained
  set.** The five-part retained geometry matches the independent values in
  `packages/assembly-composer/tests/test_real_engine_mating.py:41-91`: 70 mm piston,
  24 mm pin height, 150 mm rod, 20 mm throw, and 150 mm liner. The mating plan at
  `packages/assembly-composer/assembly_composer/engine_mating.py:120-181` derives only
  interface diameters. It does not derive deck or liner placement from the kinematic
  chain. The manifest builder at
  `packages/assembly-graph/assembly_graph/mating_manifest.py:707-788` requires four
  fits and measures placement relations, but never evaluates a whole-engine closure
  relation.
- **Assembly pose error is refuted.** The crankcase BREP measures its bearing axis and
  deck at `mating_manifest.py:345-546`. The production poser aligns the liner top to
  that measured deck at `packages/cad-runner/cad_runner/motion_sweep.py:277-305` and
  uses the measured throw, rod length, and pin height at `:309-359`. The Phase D
  harness supplies those measured relations at `scripts/verify_engine_phase_d.py:359-388`.
  Recomposition exactly matched the retained manifest. The poser is exposing the
  100 mm datum; it did not invent it.

The local validators explain how individually correct parts escaped. The piston checks
only internal piston relations (`piston.py:315-344`), the liner checks only wall/flange
relations (`cylinder_liner.py:59-74`), and the crankcase checks local walls plus a
`throw_offset + rod_swing_radius` cavity envelope (`crankcase.py:235-304`). None binds
`D`, `r`, `l`, `H_p`, `h_p`, and `L` into one assembly equation.

## The 40 mm versus 48 mm rod-journal report

**Generic obligation instantiated:** all selections participating in an interface share
one provenance-bound nominal fact, and each produced feature is measured against the
zones derived from that fact. This applies unchanged to a gearbox shaft/bearing pair.

### Authoritative value

For the compressed-air demonstrator, **48.000 mm is authoritative**. It is the fixed
rod-journal basic diameter in
`docs/acceptance/compressed-air-demonstrator.md:38`. The retained solids agree:

```text
rod big-end bore = 48.0125 mm
crank journal    = 47.9830 mm
clearance        =  0.0295 mm
```

These values are inside the 48 mm H7/g6 zones, 48.000-48.025 mm for the hole and
47.975-47.991 mm for the shaft.

The 40 mm value at `packages/recipe-library/tests/test_selection.py:464-479` belongs
to a separate, isolated crank-recipe selection test. The 48 mm rod brief is the prior,
separate parameterized case at `test_selection.py:441-460`. The test does not claim
those two briefs form one assembly. It therefore is not evidence that the demonstrator
selected a 40 mm journal.

At a 40 mm basic size, H7/g6 is correctly 40.000-40.025 mm for the hole and
39.975-39.991 mm for the shaft. Its zone-midpoint clearance is also 0.0295 mm. Pairing
a 48.0125 mm hole with a 39.983 mm shaft would instead create **8.0295 mm diametral
clearance**. Pairing the isolated nominal 48 and 40 values directly gives 8.000 mm.

### Can the 48 mm host default mask real 40/48 geometry?

Not in the current measured fit verifier. The strong masking claim is refuted:

1. `engine_mating.py:156-181` rejects a component that independently supplies an
   interface parameter before host overrides are applied.
2. `packages/assembly-graph/assembly_graph/fits.py:787-815` checks the measured hole
   and measured shaft independently against the host ISO zones, then checks positive
   actual clearance. A real 40 mm shaft checked against a 48 mm host requirement is
   outside the 47.975-47.991 mm shaft zone and returns `verified_wrong`. A 48 mm hole
   checked against a 40 mm requirement is likewise outside its hole zone.

There is still a provenance defect. `default_reciprocating_engine_mating_plan` defaults
the basic size to 48 mm at `engine_mating.py:184-189`, and Phase D calls that function
without an explicit brief-derived journal size at `scripts/verify_engine_phase_d.py:141-143`.
The retained fit result proves the two produced solids satisfy a 48 mm H7/g6 contract.
It does not prove why 48 mm was selected. A production acceptance path must bind the
host fact to the brief/design-state fact and fail if they differ.

## Worked engine instantiations for regression coverage

These formulas are expected outputs of the domain-free obligations for this declared
relation graph. They are regression oracles for a general compiler, not production
branches keyed on an engine family. Every symbol must carry provenance from a
brief-stated quantity, measured current solid, or declared recipe default.

### Slider-crank and deck

**General source:** compile the piston-crown/deck forbidden relation over `Q`; where the
motion model admits an analytic extremum, reduce the continuous clearance predicate to
that extremum. Otherwise retain the generic certified swept-distance predicate.

```text
r = S / 2
l > r
z_pin(theta) = r cos(theta) + sqrt(l^2 - r^2 sin^2(theta))
z_pin,TDC = l + r
z_pin,BDC = l - r
c_p = H_p - h_p
D >= l + r + c_p + C_deck,min
```

`C_deck,min` must be brief-owned. Zero may diagnose penetration but may not establish
a production pass when a positive requirement is absent.

### Liner axial coverage

**General source:** compile the declared guiding/sealing engagement relation into an
engagement metric over its required configuration range. For coaxial prismatic
features, directed interval overlap is the valid domain-free reduction.

Let `q_low` and `q_high` be the lowest and highest required guided/sealing features
relative to the pin axis, and let `B = D - L` be the liner bottom.

```text
liner top U = D
liner bottom B = D - L
U >= (l + r) + q_high + C_top
B <= (l - r) + q_low - C_bottom
L >= D - [(l - r) + q_low - C_bottom]
```

For full piston-envelope coverage, choose `q_low = -h_p` at BDC. For ring-pack-only
coverage, derive `q_low` and `q_high` from the produced groove faces. The selected
coverage policy and both end margins must be explicit.

### Liner exclusion from crank and rod sweep

**General source:** compile the declared forbidden pairs into continuous swept-distance
obligations. Cylindrical radial and axial bounds are optional analytic reductions, not
archetype dispatch.

If the crank or rod swept radial support exceeds the liner bore radius, radial
clearance is impossible in the overlapping axial region. Require axial separation:

```text
R_crank + C_radial <= R_liner,bore
or
B >= Z_crank,swept-at-liner-annulus + C_axial

R_rod,swept + C_radial <= R_liner,bore
or
B >= Z_rod,swept-at-liner-annulus + C_axial
```

A conservative sufficient lower-end rule for this recipe family is:

```text
B >= max(R_crank, r + R_rod,big-end) + C_lower
```

A tighter value may come from a certified swept BREP, but not from changing poses until
a collision disappears.

### Interface nominal-size closure

**General source:** compile every shared interface fact into selection-equality,
provenance, and produced-feature zone obligations before evaluating fit clearance.

```text
selected hole nominal
= selected shaft nominal
= assembly host basic size
= brief/design-state basic size

measured hole diameter in host-derived hole zone
measured shaft diameter in host-derived shaft zone
measured clearance in the required fit class
```

A default may fill an omitted basic size only when it is declared and its provenance is
retained. It may never override a conflicting selected-part claim. Artifact metrology
and design-intent traceability are separate required checks.

### Additional set-level relations

At minimum, a complete single-cylinder closure contract must also require:

- piston and liner axes coaxial, with enough axial overlap to provide the declared
  guide and sealing function throughout the full stroke;
- rod big-end axial width inside the crankpin cheek spacing with declared side
  clearance;
- wrist-pin length, piston boss spacing, and rod small-end width forming one axial
  stack with declared end clearances and retention geometry;
- crank webs, counterweights, rod, and piston skirt clear of crankcase, liner, and all
  retained static obstructions over the certified full cycle;
- crank main journals and crankcase bearing seats sharing nominal size, fit class,
  axial span, and grounded axis;
- deck, gasket, head chamber, and piston crown producing the brief-owned TDC clearance
  and clearance volume;
- liner register diameter, flange seat, flange thickness, and deck stack agreeing with
  crankcase and head datums;
- every derived quantity recording its formula, source quantities, units, artifact
  bindings where measured, and whether each source is brief-stated or a declared
  default.

A manifest should not become `verified_correct` merely because each local relation is
positive or each interface fit passes. It must evaluate this closure graph as one set
before motion verification or release promotion.
