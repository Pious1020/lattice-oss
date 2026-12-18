# ACD-001 single-cylinder demonstrator acceptance specification

## Decision requested

Approve **ACD-001** as the first end-to-end engine acceptance target for Lattice.

ACD-001 is a single-cylinder, unpressurized kinematic demonstrator whose architecture is compatible with a later compressed-air valve module. It deliberately does not attempt combustion. The target isolates the claims the product can now check: deterministic part generation, measured mating dimensions, one-degree-of-freedom mobility, full-cycle interference, evidence retention, and reproducibility.

The owner-facing acceptance sentence is:

> The same exact prompt, run cold three times without manual repair, produces the same complete ACD-001 assembly each time; every required part and purchased-component proxy is present and hash-bound; all required fits are verified from both solids; the grounded assembly has exactly one degree of freedom; and the crankshaft can traverse the complete closed interval from 0 through 720 degrees without non-mating interference, including conservative certification between samples.

A digital pass is **not** permission to say a physical engine ran. The phrase **“actually runs”** is reserved for an ACD-001 that also passes the separate physical hand-rotation gate in this specification.

## Why this target

A gasoline engine would combine geometry, fits, sealing, lubrication, valve timing, combustion, cooling, fatigue, pressure safety, materials, manufacturing variation, controls, and regulatory questions. Failing that target would not identify which capability was missing.

ACD-001 is not a lower-quality gasoline engine. It is a narrower mechanism with a complete, falsifiable acceptance boundary. Passing it demonstrates that Lattice can reproducibly produce and verify one real reciprocating mechanism. It does not imply that Lattice can design a combustion engine.

## Canonical prompt

The acceptance harness must submit the following UTF-8 text byte-for-byte. Whitespace normalization or prompt rewriting is not allowed.

```text
Build acceptance target ACD-001, a single-cylinder unpressurized compressed-air-ready kinematic demonstrator. Use a 60 mm nominal cylinder bore, 30 mm stroke from a 15 mm crank throw, a 90 mm connecting-rod centre distance, a 12 mm wrist pin, a 20 mm crank rod journal, and 20 mm main journals. Include one crankcase, one flanged cylinder liner, one piston, one wrist pin, one connecting rod, one crankshaft throw, one cylinder head with open relief ports, two identical bearing-cap instances, two purchased 6004-2RS bearing proxies, two 20 mm shaft-collar proxies, and one purchased 100 mm handwheel proxy. Use the governed ACD-001 dimensions and fits without substitution. The completed grounded mechanism must have exactly one degree of freedom and must sweep continuously through 720 crank degrees without non-mating interference. Preserve declared material and purchased-component facts as declarations, never as geometry measurements. Return not_verifiable rather than guessing any missing datum, fit, supplier limit, or motion fact.
```

The prompt selects a versioned acceptance target. The dimensions below are host-owned target facts, not values the model may reinterpret.

## Coordinate and mechanism contract

All dimensions are in millimetres and all angles are in degrees.

- Crankshaft axis: global **X** axis.
- Cylinder axis: global **Z** axis.
- Cylinder axis intersects the crankshaft axis in the global **YZ** datum plane.
- Crankshaft-axis height in the crankcase: **58.000** above the crankcase bottom datum.
- Crankcase cylinder-deck plane: **Z = 120.000** in the crankcase datum.
- Cylinder-liner length above that deck: **80.000**.
- Cylinder-head deck plane: **Z = 200.000**.
- Crank throw: **15.000**, producing a **30.000** stroke.
- Connecting-rod bore-centre distance: **90.000**.
- Piston wrist-pin axis is **20.000** above the piston skirt-bottom datum.
- Piston crown is **30.000** above the wrist-pin axis.
- At top dead centre, the wrist-pin axis is **105.000** above the crankshaft axis and the crown is **7.000** below the head-deck plane.
- At bottom dead centre, the wrist-pin axis is **75.000** above the crankshaft axis and the piston skirt extends **7.000** below the crankcase cylinder-deck plane into the governed crankcase cavity.

These datum-chain values are acceptance inputs. Motion verification must not derive its own deck position from the moving geometry, because an overtravel mechanism could otherwise redefine the datum it is supposed to respect.

## Exact physical part list

### Generated instances

| Instance ID | Quantity | Bounded source | Acceptance role |
|---|---:|---|---|
| `acd-crankcase` | 1 | `crankcase` generator | Grounded housing, cylinder register, crank clearance, mounting feet |
| `acd-cylinder-liner` | 1 | `cylinder_liner` generator | Piston guide and head register |
| `acd-piston` | 1 | `piston` generator | Translating member |
| `acd-wrist-pin` | 1 | `wrist_pin` generator | Piston-to-rod pin |
| `acd-connecting-rod` | 1 | `connecting_rod` generator | Crank-to-piston link |
| `acd-crankshaft` | 1 | `crankshaft_throw` generator | Grounded revolute input and rod journal |
| `acd-cylinder-head` | 1 | `cylinder_head` generator | Unpressurized top closure with open relief passages |
| `acd-bearing-cap-left` | 1 | `bearing_cap` generator | Left purchased-bearing housing/retainer |
| `acd-bearing-cap-right` | 1 | Same exact generated bearing-cap geometry | Right purchased-bearing housing/retainer; distinct physical instance and provenance |

The two bearing caps may share artifact bytes, but they must have distinct assembly instance IDs and poses.

### Purchased or supplier-declared instances

| Instance ID | Quantity | Exact nominal contract | Role |
|---|---:|---|---|
| `acd-main-bearing-left/right` | 2 | 6004-2RS, **20 × 42 × 12** envelope | Crankshaft rolling support |
| `acd-shaft-collar-left/right` | 2 | **20** bore; supplier envelope required | Axial crankshaft retention |
| `acd-handwheel` | 1 | **100** outside diameter, **20** clamp bore, maximum **20** axial width | Manual crank input |
| `acd-head-fastener` | 4 | M6 through-bolt assembly, minimum grip **68** | Head/liner/crankcase retention for an unpressurized test |
| `acd-bearing-cap-fastener` | 4 | M6 fastener assembly, minimum grip **30** | Two fasteners per bearing cap |
| `acd-base-fastener` | 4 | M8 fastener assembly | Crankcase mounting feet to an external test stand |

Purchased-component designation, envelope, and supplier limits are declared evidence. Geometry must not pretend to measure bearing internal clearance, material, load rating, or supplier conformity. If the selected supplier record is absent, any check that depends on it is `not_verifiable`.

## Governed generator parameters

The following parameter sets were accepted by the current host-side bounded-generator validators. That means they satisfy the present relational parameter contracts; it does not mean the complete assembly has passed.

### Piston

```text
crown_thickness_mm             4.0000
dome_height_mm                 2.0000
outer_diameter_mm             59.9805
overall_height_mm             50.0000
ring_groove_count              2
ring_groove_depth_mm           2.0000
ring_groove_spacing_mm         3.0000
ring_groove_width_mm           2.0000
skirt_wall_thickness_mm        5.0000
wrist_pin_axis_height_mm      20.0000
wrist_pin_bore_diameter_mm    12.0085
```

### Connecting rod

```text
big_end_bore_diameter_mm      20.0105
big_end_outer_diameter_mm     36.0000
centre_to_centre_mm           90.0000
edge_flange_width_mm           3.0000
end_thickness_mm              15.0000
minimum_boss_wall_mm           5.0000
minimum_web_thickness_mm       4.0000
shank_big_end_width_mm        24.0000
shank_small_end_width_mm      16.0000
small_end_bore_diameter_mm    12.0085
small_end_outer_diameter_mm   24.0000
web_thickness_mm               5.0000
```

### Wrist pin

```text
inner_diameter_mm              8.0000
length_mm                     50.0000
minimum_wall_thickness_mm      1.5000
outer_diameter_mm             11.9885
```

### Crankshaft throw

```text
counterweight_diameter_mm     60.0000
counterweight_offset_mm       15.0000
main_journal_diameter_mm      20.0000
main_journal_length_mm        30.0000
minimum_web_radial_wall_mm     4.0000
rod_journal_diameter_mm       19.9865
rod_journal_length_mm         18.0000
throw_offset_mm               15.0000
web_thickness_mm               8.0000
```

### Cylinder liner

```text
bore_diameter_mm              60.0150
flange_outer_diameter_mm      90.0000
flange_thickness_mm            6.0000
length_mm                     80.0000
minimum_deck_land_mm           5.0000
minimum_wall_thickness_mm      4.0000
wall_thickness_mm              5.0000
```

The corresponding liner outside diameter is **70.0150**.

### Crankcase

```text
case_height_mm                       120.000
case_length_mm                       140.000
case_width_mm                        110.000
deck_thickness_mm                     12.000
head_bolt_circle_diameter_mm          90.000
head_bolt_count                        4
head_bolt_hole_diameter_mm             6.600
liner_outer_diameter_mm               70.015
liner_register_bore_diameter_mm       70.100
main_bearing_wall_thickness_mm        10.000
main_bore_axis_height_mm              58.000
main_bore_diameter_mm                 20.050
main_journal_diameter_mm              20.000
minimum_case_wall_mm                   6.000
mounting_foot_extension_mm            15.000
mounting_foot_height_mm               10.000
rod_swing_radius_mm                   28.000
side_wall_thickness_mm                 8.000
sump_floor_thickness_mm                8.000
throw_offset_mm                       15.000
```

### Cylinder head

The valve and spark openings are open relief passages for this unpressurized target; no valve train is installed or claimed.

```text
combustion_chamber_diameter_mm        58.000
combustion_chamber_volume_mm3      15000.000
head_bolt_circle_diameter_mm          90.000
head_bolt_count                        4
head_bolt_hole_diameter_mm             6.600
head_height_mm                        50.000
head_length_mm                       120.000
head_width_mm                        110.000
liner_outer_diameter_mm               70.015
liner_register_bore_diameter_mm       70.100
liner_register_depth_mm                3.000
minimum_wall_mm                        4.000
spark_bore_diameter_mm                 8.000
valve_guide_bore_diameter_mm           6.050
valve_seat_bore_diameter_mm           14.000
valve_seat_depth_mm                    4.000
valve_spacing_mm                      32.000
valve_stem_diameter_mm                 6.000
```

### Bearing caps

Both instances use the same parameters.

```text
bearing_bore_diameter_mm              42.025
bolt_center_distance_mm               60.000
bolt_hole_diameter_mm                  6.600
bolt_row_offset_mm                    25.000
cap_length_mm                         80.000
cap_thickness_mm                      18.000
cap_width_mm                          55.000
minimum_wall_mm                        5.000
outer_corner_radius_mm                 4.000
```

## Measured fit contract

The four currently implemented Phase C interfaces use ISO 286-1:2010 H7/g6 hole-basis clearance fits. Each limit is a closed interval. The values below were generated by the repository's `iso_286_h7_g6` implementation; the acceptance harness must recompute them rather than trusting copied prose.

| Interface | Basic size | Hole H7 limits | Shaft g6 limits | Allowed diametral clearance |
|---|---:|---:|---:|---:|
| Wrist pin to piston boss | 12 | 12.000–12.017 | 11.983–11.994 | 0.006–0.034 |
| Wrist pin to rod small end | 12 | 12.000–12.017 | 11.983–11.994 | 0.006–0.034 |
| Rod big end to crank journal | 20 | 20.000–20.021 | 19.980–19.993 | 0.007–0.041 |
| Piston to cylinder liner | 60 | 60.000–60.030 | 59.971–59.990 | 0.010–0.059 |

Acceptance requires all four assertions to be `verified_correct` from BREP measurements of both participating solids. Recipe parameters, declarations, or nominal values cannot substitute for measurement.

Additional non-running clearances:

- Liner to crankcase register: **0.085** diametral from the specified geometry; accepted relational interval **0.010–0.200**.
- Liner to head register: **0.085** diametral; accepted relational interval **0.010–0.200**.
- Crank main journal through crankcase clearance bore: **0.050** diametral; this is a clearance witness, not a bearing-life or mounting-fit claim.

The 6004-2RS rolling interface is a purchased-component capability. Shaft-to-inner-ring and outer-ring-to-cap mounting acceptance requires the selected supplier's exact limit record. Missing supplier limits yield `not_verifiable`; the system must not invent an ISO bearing-mount fit.

## Joint and mobility contract

The grounded assembly must contain exactly these functional relations:

1. Crankshaft to ground: one revolute input about the crankshaft axis.
2. Crank rod journal to connecting-rod big end: revolute.
3. Wrist pin to connecting-rod small end: revolute.
4. Wrist pin to piston bosses: coaxial revolute/retention relation.
5. Piston to cylinder liner: prismatic along the cylinder axis with rotation constrained.
6. Purchased bearing outer rings and crankcase/bearing caps: fixed.
7. Purchased bearing inner rings and crankshaft main journals: fixed relative to the shaft; bearing internal rolling freedom is supplier-declared, not inferred from BREP.
8. Cylinder liner, cylinder head, bearing caps, and crankcase: fixed.

The joint-graph verifier must return:

```text
status                         verified_correct
functional_degrees_of_freedom  1
independent_input_count         1
input                           crankshaft angle
```

A result of 0 DOF, more than 1 DOF, a disconnected graph, dependent/ambiguous constraints, or a geometrically special singular case is not a pass. Where the rank cannot be established robustly, the required result is `not_verifiable`, not a guessed DOF.

## Full-cycle motion and interference contract

The verified mating set, current artifact hashes, instance poses, datum chain, and mobility contract must bind the motion run.

Acceptance requires:

- Complete crank interval: **[0, 720] degrees**, inclusive.
- The same single crank input drives every moving instance.
- Piston travel: **30.000** peak-to-peak.
- TDC and BDC occur at the host-owned datum-chain positions above.
- Every required STEP artifact is present, including crankcase and cylinder head.
- No generated part may be silently omitted from the required collision set.
- Non-mating solid pairs have zero intersection volume throughout the interval.
- Declared mating interfaces are handled as allowed contact/fit pairs, never as blanket collision exclusions.
- The sweep includes conservative between-sample certification. Passing only sampled poses is insufficient.
- Any interval that cannot be conservatively certified is `not_verifiable` or `verified_wrong`, never `verified_correct`.
- The final pose at 720 degrees is kinematically equivalent to the initial pose, with the same artifact and instance identities.

This target has no installed valve train. Valve-overlap status is therefore `not_attempted`, not a pass. Adding a valve train changes the target version and makes valve-overlap verification mandatory.

## What “actually runs” means

### Gate A — product-generated digital mechanism

All of the following must be true:

1. Every required generated and purchased-proxy instance is present.
2. Every generated part passes artifact integrity and required part-specific metrology.
3. All four Phase C running fits are `verified_correct` from both solids.
4. Required declared facts remain visibly declared; none is reported as measured.
5. Mobility is `verified_correct` with exactly 1 DOF.
6. The full 720-degree swept-interference result is `verified_correct`.
7. The release aggregate preserves four-way verdicts and is `verified_correct`; part-generation completeness alone cannot set success.
8. The assembly package is emitted only after those checks and binds their evidence hashes.

Passing Gate A permits this sentence:

> ACD-001 is a reproducibly generated, dimensionally mated, one-DOF digital mechanism with a conservatively certified 720-degree collision-free motion path.

It does not permit “a physical engine ran.”

### Gate B — physical hand-rotation demonstrator

A physical build must first import supplier records and dimensional inspection records for the actual parts. With compressed air disconnected and all head relief passages open:

1. Mount the crankcase to the test stand using all four base fasteners.
2. Install the complete part list with no substituted moving component.
3. Mark crank angle at 0 degrees.
4. Rotate the 100 mm handwheel continuously through **720 degrees** without disassembly, adjustment, impact, or a second input.
5. Measure handwheel tangential force with a calibrated force gauge. At 50 mm radius, the proposed test-author gate is **20 N maximum**, equivalent to **1.0 N·m maximum crank torque**. This is an acceptance threshold, not a calculated load rating or safety factor.
6. No non-mating contact, hard stop, seizure, visible scoring, fastener loosening, bearing migration, or loss of timing/constraint is permitted.
7. Repeat in the reverse direction through 720 degrees.
8. Retain the force trace, angle trace, inspection record, build identity, purchased-component records, and video as physical evidence.

Passing Gates A and B permits this sentence:

> The specific inspected ACD-001 build was hand-rotated through two complete crank revolutions in both directions without binding or unintended interference.

It still does not prove pneumatic self-running.

## Deterministic repeatability gate

Run the exact canonical prompt in **three cold production runs**:

- Strong containment enabled.
- No cache replay counted as a new run.
- No manual edits, clarifications, retries, or part substitution.
- Same target/specification version.
- Same purchased-component records.

All three must succeed. The following must be byte-identical across runs:

- Executed source for every generated part.
- Canonical STEP and STL for every generated part.
- Construction records with nondeterministic timestamps excluded by contract, not post-hoc text rewriting.
- Part parameter manifests.
- Assembly instance and pose manifest.
- BOM and purchased-component proxy manifest.
- Verified mating-set manifest.
- Mobility and motion input contracts.
- Final package manifest.

Verification reports may contain run-specific execution IDs and times only in explicitly non-stable metadata. Their normalized evidence identity and all measured values/verdicts must be identical.

A provider 429, containment outage, or missing backend is infrastructure and leaves the three-run acceptance incomplete. It is not a geometry failure and is not silently retried into a pass.

## Verdict and release precedence

Every required gate uses:

```text
verified_wrong > not_attempted > not_verifiable > verified_correct
```

The complete assembly is successful only when every required release assertion is `verified_correct`. In particular:

- A package is not success.
- Complete part generation is not success.
- A collision-free render is not success.
- Declared material is not measured material.
- A fixture-only verifier pass is not a product-run pass.
- A clean sampled sweep without between-sample certification is not success.

## What ACD-001 does not prove

Even after Gates A and B pass, ACD-001 does **not** establish:

- Self-starting, sustained rotation, or power production from compressed air.
- Pressure containment, safe working pressure, burst margin, seal performance, leakage, or pneumatic valve timing.
- Combustion, ignition, fuel handling, exhaust, cooling, lubrication, thermal behavior, emissions, or controls.
- Torque, power, efficiency, speed capability, balancing, vibration, noise, or wear life.
- Fatigue life, bearing life, buckling margin, or a safety factor.
- Material alloy, temper, heat treatment, forging, casting, machining process, or surface finish from geometry.
- That declared or supplier-provided material/process facts are physically true without downstream evidence.
- Manufacturability, CMM conformity, supplier acceptance, or assembly quality for any uninspected physical part.
- Safe human operation under pressure or compliance with pressure-equipment, machinery, workplace, or consumer regulations.
- Correctness of any other engine, cylinder count, scale, architecture, or arbitrary prompt.
- A broad reliability rate. Three repeat successes prove this fixed target under the recorded environment, not `p >= 0.999`.
- That raw program synthesis is reliable. The acceptance path may use bounded generators and selection because the product claim is the resulting verified mechanism, not a claim that free-form code generation works.

## Current capability mapping

The specification is grounded in currently implemented capability, but it is not already passed:

- Bounded generators exist for piston, connecting rod, crankshaft throw, cylinder liner, wrist pin, crankcase, cylinder head, and bearing cap.
- The proposed numerical parameter sets pass their current host-side relational validators.
- Phase C can measure the four listed H7/g6 interfaces from both solids.
- Phase D has a 720-degree swept-interference implementation with conservative between-sample certification.
- Joint-graph mobility can preserve `not_verifiable` for geometrically special cases rather than reporting a false DOF.
- The production release aggregate is being integrated with mating, mobility, and motion verdicts.

Still required before claiming Gate A:

1. A production route that selects every required bounded generator without trusted fallback laundering.
2. Independent recipe compile/import/measurement verification on the same strictness boundary as authored parts.
3. Host-owned assembly placement and deck datums bound to measured artifacts.
4. Purchased-component proxy ingestion with exact supplier provenance.
5. Full required-pair collision coverage including crankcase and head.
6. A retained evidence manifest that the independent coverage scorer can recompute.
7. Three cold byte-identical product runs.
8. A release result derived from the four-way verification ledger rather than part completeness.

Gate B additionally requires manufactured parts, supplier records, dimensional inspection, calibrated force/angle measurement, and human-observed physical evidence. No current software fixture can substitute for it.
