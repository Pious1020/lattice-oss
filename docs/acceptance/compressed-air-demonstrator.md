# Compressed-air engine demonstrator acceptance target

## 0. Purpose and non-negotiable release rule

This is the acceptance contract for the claim **“the same prompt makes the same engine, every time, and it actually runs.”** It is deliberately written before the engine exists.

The accepted object is a single-cylinder, cam-valved compressed-air piston engine, not a picture, not one isolated part, not a declaration-only assembly, and not a five-body animation. A release passes only when **every** numbered criterion in §5 is `verified_correct` against the artifacts from one exact run. `verified_wrong`, `not_verifiable`, and `not_attempted` all block the claim. This is consistent with the repository's four statuses (`packages/assembly-graph/assembly_graph/verdicts.py:14-26`) and its release rule, which passes only when all required checks are `verified_correct` (`packages/assembly-graph/assembly_graph/release.py:39-47`).

The vocabulary used throughout this document is:

- `verified_correct`: the named runner measured current, hash-bound artifacts and the measured value passed.
- `verified_wrong`: the runner measured current, hash-bound artifacts and the measured value failed.
- `not_verifiable`: the claim cannot currently be decided from adequate evidence. A declaration, parameter, mock, test fixture, or plausible-looking animation is not a measurement.
- `not_attempted`: an adequate runner and input may exist, but it was not run for the exact acceptance artifact.

**No substitution rule:** evidence from a recipe test, a different parameter set, a subset of the BOM, or a synthetic primitive may diagnose capability but cannot turn the demonstrator's status into `verified_correct`.

## 1. Demonstrator definition

### 1.1 Canonical input prompt

The following UTF-8 bytes, including punctuation and numbers but excluding this Markdown fence, are the acceptance input to each of the three cold runs:

> Design and produce the Lattice compressed-air demonstrator: a single-cylinder, 720-degree-cycle compressed-air piston engine with an 86.000 mm basic bore, 40.000 mm stroke, 150.000 mm connecting-rod centres, regulated 500 kPa gauge air at 293.15 K, 600 rpm output, and a 2.00 N·m shaft target. Produce the complete assembly, every part, the complete BOM, manufacturing artifacts, and all verification evidence required by docs/acceptance/compressed-air-demonstrator.md.

No hidden conversation state, prior-run artifact, retry feedback, current time, random seed, network response, or mutable cache may affect the output identity.

### 1.2 Fixed design point

| Quantity | Acceptance target |
|---|---:|
| Engine cycle | one admitted power event per 720 crank degrees |
| Basic cylinder bore | 86.000 mm |
| Stroke | 40.000 mm |
| Crank throw | 20.000 mm |
| Connecting-rod centre distance | 150.000 mm |
| Wrist-pin basic diameter | 22.000 mm |
| Rod-journal basic diameter | 48.000 mm |
| Main-journal basic diameter | 30.000 mm |
| Assembled TDC clearance volume | 25.0 cm³ nominal; actual BREP-derived value must be 23.0–27.0 cm³ |
| Supply at engine inlet datum | 500 kPa gauge, 601.325 kPa absolute, 293.15 K |
| Exhaust/ambient boundary | 101.325 kPa absolute, 293.15 K |
| Output speed | 600 rpm |
| Target shaft torque | 2.00 N·m |
| Timing ratio | crank:cam = 2:1; cam turns once per 720 crank degrees |
| Minimum piston-to-head/valve continuous clearance | 1.00 mm |
| Flywheel polar inertia | at least 0.020 kg·m² about the measured output axis |

The cycle origin is firing TDC. Angles are crank degrees modulo 720:

- Intake starts opening at 700° ± 5°, has actual effective flow area at least 30 mm² throughout 715°–720° and 0°–80°, and is closed by 100° ± 5°.
- Exhaust starts opening at 150° ± 5°, has actual effective flow area at least 40 mm² throughout 170°–675°, and is closed by 690° ± 5°.
- “Open” means effective flow area greater than 1.0 mm². The two valves may not both be open by that definition at any sampled or continuously bounded crank angle.

This is an intentionally simple compressed-air cycle: admission around firing TDC, expansion, exhaust, and an unloaded vented return/idle portion. It exercises pressure admission, piston force, crank conversion, timed exhaust, dead-centre carry-through, and torque at a real output shaft.

### 1.3 Arithmetic consistency

Nominal piston area and swept volume are

\[
A_p=\frac{\pi B^2}{4}=\frac{\pi(0.086)^2}{4}=5.8088\times10^{-3}\ \mathrm{m^2}
\]

\[
V_d=A_pS=\frac{\pi(0.086)^2}{4}(0.040)
=2.32352\times10^{-4}\ \mathrm{m^3}=232.352\ \mathrm{cm^3}.
\]

At 500 kPa gauge, the constant-pressure upper-bound work over the full displacement is

\[
W_{ideal,max}=p_gV_d=(500{,}000)(2.32352\times10^{-4})=116.176\ \mathrm{J/cycle}.
\]

At 600 rpm the crank turns at 10 revolutions/s. One 720° cycle therefore occurs 5 times/s, so the ideal upper-bound indicated power is 580.88 W. The shaft target is

\[
P_{shaft}=\tau\omega=(2.00)\left(600\frac{2\pi}{60}\right)=125.664\ \mathrm{W},
\]

and requires

\[
W_{shaft,required}=\tau(4\pi)=25.133\ \mathrm{J/720^\circ\ cycle}.
\]

The computational “it runs” threshold in AC-08 is 37.699 J/cycle, or 3.00 N·m mean indicated torque over 720°. That is 1.5 times the shaft work target and leaves an explicit 12.566 J/cycle indicated-to-shaft loss budget. It is below the 116.176 J ideal upper bound and is therefore internally possible, not a perpetual-motion target. It is still an indicated-work prediction, not a physical dynamometer result; §7 states that limitation explicitly.

## 2. Recipe inventory measured in the repository

A filesystem scan of `packages/recipe-library/recipe_library/recipes/` found **18 generator modules excluding `__init__.py`**. Seventeen are imported by the top-level recipe package (`packages/recipe-library/recipe_library/recipes/__init__.py:3-120`); the axial-compressor rotor is separately exported by the `aero` package (`packages/recipe-library/recipe_library/recipes/aero/__init__.py:1-17`). The inventory is not inferred from names in old documentation.

| Key | Existing generator module / recipe ID | Demonstrator use |
|---|---|---|
| R-BALL | `ball_bearing.py`, `rcp-lattice-deep-groove-ball-bearing-v1` (`packages/recipe-library/recipe_library/recipes/ball_bearing.py:95-120`) | candidate main/cam bearing geometry |
| R-CAP | `bearing_cap.py`, `rcp-lattice-bearing-cap-split-v1` (`packages/recipe-library/recipe_library/recipes/bearing_cap.py:120-162`) | main-bearing caps |
| R-BRACKET | `bracket.py`, `rcp-lattice-bracket-l-fillet-v1` (`packages/recipe-library/recipe_library/recipes/bracket.py:122-158`) | base brackets |
| R-CAM-LOBE | `camshaft_lobe.py`, `rcp-lattice-camshaft-lobe-v1` (`packages/recipe-library/recipe_library/recipes/camshaft_lobe.py:110-145`) | intake and exhaust lobes |
| R-CAMSHAFT | `camshaft_shaft.py`, `rcp-lattice-camshaft-shaft-v1` (`packages/recipe-library/recipe_library/recipes/camshaft_shaft.py:98-127`) | candidate camshaft |
| R-ROD | `connecting_rod.py`, `rcp-lattice-connecting-rod-ibeam-v1` (`packages/recipe-library/recipe_library/recipes/connecting_rod.py:178-223`) | candidate connecting rod |
| R-CASE | `crankcase.py`, `rcp-lattice-crankcase-single-cylinder-v1` (`packages/recipe-library/recipe_library/recipes/crankcase.py:247-311`) | candidate crankcase |
| R-CRANK-SHAFT | `crankshaft_shaft.py`, `rcp-lattice-crankshaft-shaft-v1` (`packages/recipe-library/recipe_library/recipes/crankshaft_shaft.py:110-138`) | candidate output/main shaft |
| R-THROW | `crankshaft_throw.py`, `rcp-lattice-crankshaft-throw-v1` (`packages/recipe-library/recipe_library/recipes/crankshaft_throw.py:193-230`) | crank throw |
| R-HEAD | `cylinder_head.py`, `rcp-lattice-cylinder-head-single-cylinder-v1` (`packages/recipe-library/recipe_library/recipes/cylinder_head.py:212-273`) | candidate head blank |
| R-LINER | `cylinder_liner.py`, `rcp-lattice-cylinder-liner-flanged-v1` (`packages/recipe-library/recipe_library/recipes/cylinder_liner.py:106-140`) | cylinder liner |
| R-EX-VALVE | `exhaust_valve.py`, `rcp-lattice-exhaust-poppet-valve-v1` (`packages/recipe-library/recipe_library/recipes/exhaust_valve.py:92-121`) | candidate exhaust valve |
| R-FLYWHEEL | `flywheel.py`, `rcp-lattice-engine-flywheel-v1` (`packages/recipe-library/recipe_library/recipes/flywheel.py:137-166`) | flywheel |
| R-IN-VALVE | `intake_valve.py`, `rcp-lattice-intake-poppet-valve-v1` (`packages/recipe-library/recipe_library/recipes/intake_valve.py:91-119`) | candidate intake valve |
| R-PISTON | `piston.py`, `rcp-lattice-piston-trunk-v1` (`packages/recipe-library/recipe_library/recipes/piston.py:179-228`) | piston |
| R-GEAR | `spur_gear.py`, `rcp-lattice-spur-gear-involute-v1` (`packages/recipe-library/recipe_library/recipes/spur_gear.py:129-169`) | 24-tooth crank and 48-tooth cam gears |
| R-PIN | `wrist_pin.py`, `rcp-lattice-wrist-pin-hollow-v1` (`packages/recipe-library/recipe_library/recipes/wrist_pin.py:90-122`) | wrist pin |
| — | `aero/axial_compressor_rotor.py` | measured inventory; not used |

“Existing” means source code exists. It does **not** mean accepted. The newly present bearing, shaft, valve, and flywheel records explicitly remain `quarantined` with empty `validation_history` (for example `packages/recipe-library/recipe_library/recipes/flywheel.py:160-165` and `packages/recipe-library/recipe_library/recipes/intake_valve.py:113-118`).

### 2.1 Critical existing-recipe incompatibilities

These are blockers, not polish:

1. **The current rod cannot be installed on the current crank.** R-ROD makes a one-piece annular big end (`packages/recipe-library/recipe_library/recipes/connecting_rod.py:52-65`). R-THROW makes a rod journal permanently between two united webs (`packages/recipe-library/recipe_library/recipes/crankshaft_throw.py:76-118`). No assembly sequence can put that closed bore around that trapped journal. The accepted rod must be split, or the crank must be a validated built-up crank.
2. **The crankcase/cap architecture is not a demonstrated split main bearing.** R-CASE cuts a full circular main bore through a closed case (`packages/recipe-library/recipe_library/recipes/crankcase.py:64-72`), while R-CAP cuts a semicircle from an edge (`packages/recipe-library/recipe_library/recipes/bearing_cap.py:36-56`). No current measured datum chain shows those parts form two aligned split saddles. A crank web larger than the main bore cannot be inserted through the current case.
3. **The current head has no intake or exhaust passage to an external port.** R-HEAD cuts chamber, seat/guide, spark, and bolt bores (`packages/recipe-library/recipe_library/recipes/cylinder_head.py:51-98`), but no lateral inlet or exhaust runner. With the actual head geometry, effective supply flow area is zero; parameter text cannot repair that.
4. **The separate shaft and throw do not define one manufacturable crankshaft.** R-THROW already contains two main journals; R-CRANK-SHAFT separately contains two main journals and a throw land (`packages/recipe-library/recipe_library/recipes/crankshaft_shaft.py:25-59`). There is no generated keyed, splined, pressed, bolted, or welded interface between them.
5. **The valve models have no keeper groove.** The intake profile runs continuously from stem to enlarged tip (`packages/recipe-library/recipe_library/recipes/intake_valve.py:27-41`); the same architecture is used by the exhaust recipe. The BOM's retainers and keepers therefore have no current attachment geometry.
6. **The existing 720° runner uses only a parametric cylindrical valve-head envelope, not the generated valve STEP.** It discloses this directly (`packages/cad-runner/cad_runner/motion_sweep.py:543-657`). That is useful diagnostic coverage, not valve-solid coverage.

## 3. Full engine BOM

“Material/source” is a design intent needed to make the BOM concrete, not a claim that material strength has been verified. Every repeated bought item must be represented by a supplier part number and one hash-bound vendor STEP shared by its occurrences. Every made item must have its own hash-bound STEP and construction record.

| ID | Qty | Part and material/source | Existing recipe mapping | Honest current gap |
|---|---:|---|---|---|
| E-001 | 1 | split-saddle crankcase/lower structure, 6061-T6 Al | **MISSING exact**; R-CASE is a partial blank | split saddles, assembly opening, seal lands, port/cover interfaces missing |
| E-002 | 2 | main-bearing caps, 6061-T6 Al | R-CAP | no measured match to E-001 saddles |
| E-003 | 1 | flanged cylinder liner, honed steel/cast iron | R-LINER | exact target artifact not yet produced |
| E-004 | 1 | ported two-valve cylinder head, 6061-T6 Al | **MISSING exact**; R-HEAD is an unported blank | inlet/exhaust passages and external port faces missing |
| E-005 | 1 | head gasket, cut composite/annealed copper | **MISSING** | no recipe or vendor artifact |
| E-006 | 1 | trunk piston, 6061-T6 Al | R-PISTON | target artifact exists only as the five-part partial measurement |
| E-007 | 2 | low-friction compressed-air piston rings, PTFE/filled polymer | **MISSING** | no recipe or selected COTS item |
| E-008 | 1 | hollow wrist pin, hardened steel | R-PIN | target artifact exists only as the five-part partial measurement |
| E-009 | 2 | wrist-pin retaining circlips | **MISSING** | no grooves or COTS selection |
| E-010 | 1 | split connecting-rod body and cap set, forged/machined steel | **MISSING exact**; R-ROD is one-piece | physically trapped by current crank |
| E-011 | 2 | connecting-rod bolts | **MISSING**, COTS | no bolt holes or selection |
| E-012 | 2 | split rod-bearing shells | **MISSING**, COTS | current fit is direct rod-bore to journal |
| E-013 | 1 | integrated crankshaft with throw, main journals, timing and output stubs, steel | **MISSING exact**; R-THROW + R-CRANK-SHAFT are incompatible candidates | no validated union/interface or assembly path |
| E-014 | 2 | sealed main bearings, 30 mm bore | R-BALL candidate or vendor STEP | no accepted bearing part number; generic model has no supplier/rating evidence |
| E-015 | 4 | main-cap bolts | **MISSING**, COTS | no selected fastener |
| E-016 | 4 | main-cap washers | **MISSING**, COTS | no selected washer |
| E-017 | 1 | inertia-sized flywheel, steel, J ≥ 0.020 kg·m² | R-FLYWHEEL | quarantined; inertia must be recomputed from actual solid and density |
| E-018 | 1 | flywheel parallel key | **MISSING**, COTS | no selected key |
| E-019 | 1 | flywheel retaining nut and washer set | **MISSING**, COTS | no thread/selection |
| E-020 | 1 | 24-tooth module-2 crank timing gear | R-GEAR | exact target artifact not yet produced |
| E-021 | 1 | 48-tooth module-2 cam timing gear | R-GEAR | exact target artifact not yet produced |
| E-022 | 2 | timing-gear keys | **MISSING**, COTS | no selected keys or mating shaft keyways proven |
| E-023 | 1 | camshaft with journals and phase-locking lobe interfaces, steel | **MISSING exact**; R-CAMSHAFT is partial | no lobe phase-lock feature |
| E-024 | 1 | intake cam lobe | R-CAM-LOBE | exact phase/artifact not yet produced |
| E-025 | 1 | exhaust cam lobe | R-CAM-LOBE | exact phase/artifact not yet produced |
| E-026 | 2 | sealed camshaft bearings | R-BALL candidate or vendor STEP | no accepted part number/housing interfaces |
| E-027 | 1 | intake poppet valve, stainless steel | **MISSING exact**; R-IN-VALVE is partial | keeper groove missing |
| E-028 | 1 | exhaust poppet valve, stainless steel | **MISSING exact**; R-EX-VALVE is partial | keeper groove missing |
| E-029 | 2 | valve-guide inserts | **MISSING** | no recipe/COTS selection or press-fit contract |
| E-030 | 2 | valve-seat inserts | **MISSING** | no recipe/COTS selection or press-fit contract |
| E-031 | 2 | valve springs | **MISSING** | no recipe, rate, solid-height, or envelope artifact |
| E-032 | 2 | spring retainers | **MISSING** | no recipe or mating geometry |
| E-033 | 4 | keeper halves | **MISSING** | no recipe or mating groove |
| E-034 | 2 | bucket tappets/followers | **MISSING** | no recipe or guided-running fit |
| E-035 | 1 | cam/valve cover | **MISSING** | no recipe |
| E-036 | 1 | cam-cover gasket | **MISSING** | no recipe |
| E-037 | 4 | cylinder-head bolts | **MISSING**, COTS | holes exist; actual bolt selection does not |
| E-038 | 4 | cylinder-head washers | **MISSING**, COTS | no selection |
| E-039 | 1 | pressure-rated inlet manifold/adapter | **MISSING** | head has no inlet port |
| E-040 | 1 | exhaust manifold/adapter | **MISSING** | head has no exhaust port |
| E-041 | 1 | inlet quick-connect fitting, pressure-rated | **MISSING**, COTS | no selection |
| E-042 | 1 | exhaust silencer | **MISSING**, COTS | no selection |
| E-043 | 2 | crankshaft shaft seals | **MISSING**, COTS | no seal lands or selection |
| E-044 | 2 | engine mounting brackets | R-BRACKET | no target placement/artifacts |
| E-045 | 1 | engine base plate | **MISSING** | no recipe |
| E-046 | 4 | base mounting bolt/washer sets | **MISSING**, COTS | no selection |
| E-047 | 1 | timing-gear guard | **MISSING** | no recipe/envelope |
| E-048 | 1 | flywheel guard | **MISSING** | no recipe/envelope |

This is **48 BOM definitions and 81 physical occurrences**. The current repository default engine BOM is not this BOM: it contains 14 definitions and 19 occurrences and omits the valves, valve hardware, camshaft, flywheel, seals, manifolds, split-rod hardware, guards, and base. Its current source enumerates only the narrower set at `packages/assembly-composer/assembly_composer/engine_bom.py:222-344`.

### 3.1 Required run-support BOM (not part of the generated engine assembly)

| ID | Qty | Item | Recipe coverage |
|---|---:|---|---|
| S-001 | 1 | compressor/receiver capable of holding 500 kPa gauge at required flow | **MISSING**, COTS |
| S-002 | 1 | lockable shutoff and dump valve | **MISSING**, COTS |
| S-003 | 1 | filter/regulator with calibrated pressure gauge | **MISSING**, COTS |
| S-004 | 1 | pressure-rated hose with restraint | **MISSING**, COTS |
| S-005 | 1 | non-contact tachometer | **MISSING**, COTS |
| S-006 | 1 | guarded shaft coupling, torque transducer, and controllable brake | **MISSING**, COTS |
| S-007 | 1 | guard/interlock set for flywheel and gears | **MISSING**, COTS |

These support items are required to perform a later physical run. Their absence does not get hidden by calling them “test equipment.”

## 4. Required evidence bundle

One cold run must emit a manifest that binds all of the following by SHA-256 and byte size:

1. the exact prompt bytes;
2. all 48 engine BOM definitions and 81 occurrence IDs;
3. every generated source file and validated parameter set;
4. every generated or supplier STEP;
5. every canonical STL;
6. every construction record and recipe identity;
7. the complete assembly occurrence/pose manifest;
8. all metrology, fit, mobility, sweep, timing, cycle-work, and release reports;
9. the final aggregate verdict.

A report not hash-bound to the exact STEP files it describes is `not_verifiable`. A report field copied from requested parameters instead of measured from the produced BREP is `not_verifiable`.

## 5. Numbered, falsifiable acceptance criteria

### AC-01 — Complete BOM and artifact closure

**Measured:** exact BOM definition IDs, quantities, physical occurrence IDs, artifact hashes, construction-record hashes, and unexpected assembly bodies.

**Existing check and gap:** `assess_single_cylinder_engine_bom` binds validated assembly bodies and accepts an explicit requirements tuple (`packages/assembly-composer/assembly_composer/engine_bom.py:353-418`). Its `fully_hash_bound` property rejects abstract or unexpected occurrences (`packages/assembly-composer/assembly_composer/engine_bom.py:173-175`), and its raw counts expose abstract and unexpected bodies (`packages/assembly-composer/assembly_composer/engine_bom.py:135-171`). However, the implementation explicitly says contract validation does not prove that the production executor freeze/publication gate ran (`packages/assembly-composer/assembly_composer/engine_bom.py:359-365`), and currently reports zero production-executor-published instances (`packages/assembly-composer/assembly_composer/engine_bom.py:156-160`).

**Runner status:** **NOT YET MEASURABLE at production-closure scope.** The missing capability is production-executor freeze/publication evidence bound to every BOM occurrence, plus support-BOM package validation. Contract validation alone cannot pass.

**Pass value once measurable:** exactly E-001 through E-048; quantities exactly as §3; 81 unique occurrences; zero abstract occurrences; zero unexpected bodies; 81 production-executor-published occurrences; every repeated item bound to the required shared artifact; all support BOM entries S-001 through S-007 present in the run package with supplier identity even though they are outside the engine assembly.

**Today:** `not_verifiable`. The repository's default plan is only 14 definitions/19 occurrences, and even hash-bound bodies are labeled `contract_validation_only`, not production-published.

### AC-02 — Every part passes contained geometry verification

**Measured:** hash/size identity, successful contained import, `is_valid=true`, positive finite BREP volume, the expected solid count, canonical STL hash/size binding, closed-manifold STL topology, positive mesh volume, and STEP-to-STL volume delta no greater than 5%.

**Existing runners/checks:** generated source runs through `run_generated_part_source` under the generated-CAD trust boundary (`packages/cad-runner/cad_runner/runner.py:2336-2411`); its STEP is independently reimported by `verify_generated_step_artifact` (`packages/cad-runner/cad_runner/runner.py:2586-2602`). The parent requires the exact generated-artifact fact set, a bounded positive solid count, and `is_valid=true` (`packages/cad-runner/cad_runner/runner.py:2509-2547`). Bought/vendor STEP is measured under containment by `run_reference_step_facts` (`packages/cad-runner/cad_runner/runner.py:2062-2179`). Canonical STL verification proves a closed volume and enforces the default 5% volume bound (`packages/cad-runner/cad_runner/stl_verifier.py:736-841`).

**Pass value:** all 81 engine occurrences have an accepted STEP path; every unique STEP returns `status="ok"`; `is_valid=true`; positive finite volume; solid count equals its declared part contract; canonical STL verification returns without error; `volume_delta_fraction <= 0.05`. Zero occurrences may be represented only by a box, envelope, part name, parameter record, or missing supplier link.

**Today:** `not_verifiable`. A real partial run measured five exact target-core artifacts as `verified_correct` geometry: piston 173,956.822 mm³, rod 85,775.487 mm³, crank throw 208,626.249 mm³, liner 218,133.610 mm³, and wrist pin 10,716.264 mm³, each `is_valid=true`, one solid, and both build and independent verification `ok`. The other 76 occurrences were not verified, and several exact generators do not exist.

### AC-03 — Kinematic dimensions and declared ISO fits agree on produced solids

**Measured:** imported-BREP cylindrical diameters, axes, axial spans, crank throw, rod centres, pin-axis height, and diametral clearance at every declared running or locating pair. Parameters are not accepted as dimensional evidence.

**Existing runners/checks:** `measure_cylindrical_feature` imports a hash-bound STEP and measures a topology-selected cylindrical surface without an expected diameter in its selector (`packages/assembly-graph/assembly_graph/fits.py:470-547`). `verify_cylindrical_fit` checks both current artifact hashes, both ISO zones, and positive measured running clearance (`packages/assembly-graph/assembly_graph/fits.py:550-681`). The H7/g6 limits are computed from ISO 286 formulas and rounded to micrometres (`packages/assembly-graph/assembly_graph/fits.py:277-308`). The engine mating plan already owns the 22, 48, and 86 mm facts and four core interfaces (`packages/assembly-composer/assembly_composer/engine_mating.py:184-269`), and the mating manifest measures rod centres, throw, pin height, and coaxiality from the solids (`packages/assembly-graph/assembly_graph/mating_manifest.py:297-424`).

**Runner status:** **NOT YET MEASURABLE at full scope.** The cylindrical ISO-fit portion has a real runner. The missing capability is artifact-derived selectors/contracts for every remaining engine interface plus key/keyway side-clearance and axial-retention metrology; those non-cylindrical checks may not be passed by declaration.

**Pass value once measurable:**

- rod centres = 150.000 ± 0.010 mm; measured throw = 20.000 ± 0.005 mm; measured stroke = 40.000 ± 0.010 mm;
- 22 mm H7/g6 pin interfaces: hole 22.000–22.021 mm, shaft 21.980–21.993 mm, positive clearance 0.007–0.041 mm;
- 48 mm H7/g6 rod-journal interface: hole 48.000–48.025 mm, shaft 47.975–47.991 mm, clearance 0.009–0.050 mm;
- 86 mm H7/g6 piston/liner interface: bore 86.000–86.035 mm, piston 85.966–85.988 mm, clearance 0.012–0.069 mm;
- main journals, cam journals, valve stems/guides, tappets/guides, bearing housings, liner registers, gear bores/shafts, flywheel bore/shaft, seat inserts, and guide inserts each have an explicitly named ISO designation and both produced surfaces measure inside its declared limits;
- every intended fixed keyed interface has measured key/keyway side clearance and positive axial retention; no nominal-equality “fit” is accepted.

**Today:** `not_verifiable` for the complete engine. The four existing core interfaces are presently `verified_correct`: 22.0105/21.9865 mm and 0.0240 mm clearance for both pin bores; 48.0125/47.9830 mm and 0.0295 mm clearance at the rod journal; 86.0175/85.9770 mm and 0.0405 mm clearance at piston/liner. No current evidence covers the other declared interfaces.

### AC-04 — The parts can actually be assembled

**Measured:** a collision-free ordered insertion path from separate parts to the final assembly, plus tool approach for every required fastener, without deleting, deforming, or passing one solid through another. The final path must install E-010 around E-013 and install E-013 into E-001/E-002.

**Runner status:** **NOT YET MEASURABLE.** No repository runner was found that solves and collision-checks an assembly sequence or rigid-part insertion path. Generic static interference and forward kinematics are not insertion-path coverage. The missing capability is a hash-bound assembly-sequence/insertion-path runner with fastener tool-access envelopes.

**Pass value once measurable:** zero positive-volume intersections and zero contact-only forbidden events over every continuous insertion segment; at least 1.0 mm insertion clearance for non-fit surfaces; all fasteners have an unobstructed tool envelope. The current one-piece rod/one-piece twin-web crank is expected to be `verified_wrong`, not waived.

**Today:** `not_verifiable`.

### AC-05 — Mechanism mobility is exactly one functional DOF

**Measured:** a grounded rigid-body/joint graph derived from measured mating axes and current artifact hashes; instantaneous constraint-Jacobian rank at every 5° crank sample from 0° through 720°; total and functional mobility; all closed-loop residuals. Passive bearing-member spin may be listed and quotient only when separately identified and measured.

**Existing runner/check:** `AssemblyKinematics.degrees_of_freedom()` computes first-order mobility from a constraint Jacobian and returns `total=None` when the current closed loop is inconsistent (`packages/assembly-graph/assembly_graph/kinematics.py:590-627`). The current mating manifest merely declares the expected functional DOF and a passive wrist-pin spin accounting rule (`packages/assembly-graph/assembly_graph/mating_manifest.py:427-452`); a declaration is not a measurement. The production outcome gate correctly rejects a reported `verified_correct` mobility without a numeric DOF and rejects any value other than one (`packages/assembly-composer/assembly_composer/engine_verification.py:139-147`).

**Pass value:** at all 145 inclusive samples, closure is consistent, raw DOF is reported, all passive DOFs are individually listed, and `functional_dof = 1`. `0` is locked (`verified_wrong`); `>=2` is floppy (`verified_wrong`); inconsistent closure is `not_verifiable`.

**Today:** **NOT YET MEASURABLE for this engine.** The generic Jacobian runner exists, but there is no artifact-derived complete engine joint graph and the crank-to-ground/deck relations in the current mating path remain declared rather than measured (`packages/assembly-graph/assembly_graph/mating_manifest.py:204-246`). Current production runner output is `not_attempted`.

### AC-06 — A continuously certified 720° sweep has no forbidden interference

**Measured:** actual current STEP solids at the solved poses over 0°–720°, including endpoints; all forbidden moving/moving and moving/fixed pairs; exact intersection volume/contact and minimum clearance; between-sample motion bound; deck and valve clearances. Intended bearing, seal, gear-mesh, and piston/liner fit contacts are separately classified and not silently omitted.

**Existing runner/check:** `verify_slider_crank_step_files` samples 145 poses at 5° and accepts a pair only when clearance exceeds a conservative 2.5° point-displacement bound (`packages/cad-runner/cad_runner/motion_sweep.py:715-728`, `packages/cad-runner/cad_runner/motion_sweep.py:779-936`). Exact posed-pair common volume is available through the contained `run_interference` runner (`packages/cad-runner/cad_runner/runner.py:2920-3077`).

**Pass value:** 720° covered, all required endpoints included, closure residual <= 1e-9 mm, measured stroke 40.000 ± 0.010 mm, deck clearance >= 1.00 mm, zero forbidden sampled collision/contact, and minimum continuously certified clearance margin >= 0.25 mm for every non-fit pair. The pair set must include crankcase, head, both generated valve STEPs, cam/tappets, gears, flywheel, guards, bearings, seals, rod hardware, liner, piston, pin, and crank—not only the current five motion parts.

**Today:** **NOT YET MEASURABLE at full scope.** The missing capability is an expanded, adaptive engine sweep that accepts the complete obstruction set and generated dual-valve solids. The real target-core partial run evaluated 145 samples and found zero sampled intersections in its seven pairs, measured 40.0 mm stroke, 1.0 mm deck clearance, and 2.84e-14 mm maximum closure residual. Its overall sweep status was nevertheless `not_verifiable`: piston/liner sampled clearance was 0.02025 mm while the 5° between-sample relative-motion bound was 0.93137 mm, giving a -0.91112 mm continuous margin. This must be refined, not painted green.

### AC-07 — Valve timing admits and exhausts air over the required crank angles

**Measured:** actual cam and valve STEP geometry, measured 2:1 gear ratio and phase, valve lift versus crank angle at <=0.25° resolution, actual seat diameter, actual port throat sections, and effective flow areas for **both** valves. The timing windows are those in §1.2.

**Existing check and gap:** the motion sweep has a governed cosine lift evaluator and half-speed phase model (`packages/cad-runner/cad_runner/motion_sweep.py:469-491`, `packages/cad-runner/cad_runner/motion_sweep.py:603-660`), but its check is a single parametric cylindrical valve-head collision envelope, explicitly not generated poppet-valve geometry (`packages/cad-runner/cad_runner/motion_sweep.py:514-531`, `packages/cad-runner/cad_runner/motion_sweep.py:654-657`). It does not measure dual-valve inlet/exhaust flow area or head passages.

**Runner status:** **NOT YET MEASURABLE.** The missing capability is a dual-valve, actual-STEP cam-contact/gear-phase/port-flow-area runner.

**Pass value once measurable:** intake and exhaust opening, minimum-area, and closing windows exactly satisfy §1.2; measured crank:cam ratio is 2.0000 ± 0.0005; no >1.0 mm² overlap; both closed areas <=0.10 mm²; valve-to-piston continuous clearance >=1.00 mm. With the current unported R-HEAD, inlet effective area is zero and this criterion would be `verified_wrong` if run.

**Today:** `not_verifiable`; the default production valve check reports `not_attempted`.

### AC-08 — Quantitative “it runs”: positive net work from actual geometry

This is the anti-fake criterion. A sentence saying “positive torque,” a user-supplied torque number, a force arrow, or `work_j > 0` written by the generator is not evidence.

**Runner status:** **NOT YET MEASURABLE.** No engine thermodynamic/cycle-work runner exists in the repository. The missing capability is a deterministic, hash-bound pneumatic control-volume solver that consumes measured chamber, port, valve, and crank geometry.

#### Required geometry-derived model

Let `theta` be crank angle in radians from firing TDC; `r`, `l`, and `B` must come from the imported BREP/mating measurements, not requested parameters:

\[
x(\theta)=r(1-\cos\theta)+l-\sqrt{l^2-r^2\sin^2\theta},
\quad A_p=\frac{\pi B^2}{4},
\quad V(\theta)=V_c+A_px(\theta).
\]

`Vc` must be measured as the actual sealed gas-domain volume at TDC from the assembled head, liner, piston crown, gasket, and closed valve faces. Direct BREP gas-domain volumes over the cycle must agree with `Vc + Apx` within 0.5%; otherwise the model is `not_verifiable`.

For each valve, measured axial lift `L(theta)`, measured seat diameter `ds`, measured seat angle `alpha`, and the minimum actual port section `Aport` define the conservative opening:

\[
A_{eff}(\theta)=\min\left(A_{port},\ \pi d_sL(\theta)\sin\alpha\right),
\]

with zero area when the actual closed solids seal. A missing lateral head passage therefore gives `Aport=0`; a declared port diameter cannot substitute.

Use dry air with `R=287.05 J/(kg K)`, `gamma=1.400`, `cp=gamma R/(gamma-1)`, `cv=R/(gamma-1)`, and fixed discharge coefficient `Cd=0.70`. For upstream pressure `pu`, temperature `Tu`, downstream/upstream ratio `q=pd/pu`, actual area `A`, and critical ratio `qc=(2/(gamma+1))^(gamma/(gamma-1))`, mass flow is

\[
\dot m=C_dA\frac{p_u}{\sqrt{RT_u}}\Phi(q),
\]

\[
\Phi(q)=
\begin{cases}
\sqrt{\gamma}\left(\frac{2}{\gamma+1}\right)^{\frac{\gamma+1}{2(\gamma-1)}} & q\le q_c,\\
\sqrt{\frac{2\gamma}{\gamma-1}\left(q^{2/\gamma}-q^{(\gamma+1)/\gamma}\right)} & q>q_c.
\end{cases}
\]

Flow direction is always selected by the actual higher-pressure side. Chamber mass and energy must satisfy

\[
\frac{dm}{dt}=\dot m_{in}-\dot m_{out},
\]

\[
\frac{d(mc_vT)}{dt}=\dot m_{in}c_pT_{up,in}-\dot m_{out}c_pT-p\frac{dV}{dt},
\quad pV=mRT.
\]

At 600 rpm, `dtheta/dt = 20*pi rad/s`. Integrate with deterministic RK4 and maximum 0.25° crank steps until the states at 0° and 720° are periodic to 1e-6 relative in mass and temperature. Halving the step must change work by less than 0.5%. Pressure must never be clamped to a favorable value and must remain finite, positive, and no greater than supply except for physically computed reverse compression.

The instantaneous gas torque and cycle work are

\[
\tau_g(\theta)=(p(\theta)-p_a)\frac{dV}{d\theta}
=(p(\theta)-p_a)A_p\frac{dx}{d\theta},
\]

\[
W_i=\int_0^{4\pi}\tau_g(\theta)\,d\theta
=\oint(p-p_a)\,dV,
\quad \bar\tau_i=\frac{W_i}{4\pi}.
\]

The runner must report both independent numerical integrals and they must agree within 0.5%.

**Pass value:** actual `Vc` = 23.0–27.0 cm³; all AC-07 timing/area prerequisites `verified_correct`; periodic convergence achieved; `Wi >= 37.699 J per 720° cycle`; `mean indicated torque >= 3.00 N·m`; indicated power at 600 rpm `>=188.496 W`; both work integrals agree within 0.5%; no more than one connected positive-work interval may be created by discontinuous pressure assignment. A positive result computed from nominal bore, nominal lift, or declared port area is `not_verifiable`, not `verified_correct`.

**Today:** `not_verifiable`; no current measured work, pressure trace, effective port area, or clearance volume exists.

### AC-09 — Same prompt yields byte-identical complete output three times

**Measured:** three cold executions in separate empty roots with the exact prompt bytes from §1.1 and the same frozen executable/dependency/model identity. Compare raw bytes—not normalized geometry—of every evidence-bundle file and compare sorted relative path sets. A failure repeated three times is not a successful engine.

**Existing runner/check:** `scripts/verify_reproducibility.py` launches independent cold `make_part.py` processes and explicitly compares raw STEP, STL, executed source, and construction-record bytes (`scripts/verify_reproducibility.py:1-17`, `scripts/verify_reproducibility.py:217-286`, `scripts/verify_reproducibility.py:289-360`). It runs three times by default (`scripts/verify_reproducibility.py:380-404`) and emits `BYTE_IDENTICAL` only when every pair matches (`scripts/verify_reproducibility.py:437-474`).

**Runner status:** **NOT YET MEASURABLE for a complete engine.** The current script selects exactly one artifact of each class and reports multiple files as ambiguous (`scripts/verify_reproducibility.py:80-116`); it is a single-part runner, not a whole-engine directory-tree comparator. The missing capability is a whole-engine cold replay runner that compares all relative paths and bytes and binds the frozen model/provider identity.

**Pass value once measurable:** three successful engine runs; identical sorted path sets; every file byte-identical in all three pairwise comparisons; identical root manifest SHA-256; no source change during or between runs; all three aggregate acceptance verdicts `verified_correct`. Any differing byte is `verified_wrong`; any absent/ambiguous artifact is `not_verifiable`.

**Today:** `not_verifiable`; no three-run complete-engine evidence exists.

### AC-10 — One fail-closed aggregate release verdict

**Measured:** the final ledger contains AC-01 through AC-09 exactly once, embeds each report hash, and derives rather than accepts its status. The aggregate may not omit a check or downgrade it to optional.

**Existing check and gap:** `AssemblyReleaseLedger.passed` already requires all listed checks to be `verified_correct` (`packages/assembly-graph/assembly_graph/release.py:39-47`), but the engine ledger currently lists only mating, mobility, full-cycle motion, and valve overlap (`packages/assembly-graph/assembly_graph/release.py:83-115`). It has no BOM, contained-geometry, assemblability, thermodynamic-work, or determinism entries.

**Runner status:** **NOT YET MEASURABLE.** The missing capability is an expanded acceptance-ledger schema/runner covering this document's complete criterion set.

**Pass value once measurable:** nine unique required checks, all `verified_correct`, all evidence hashes current, aggregate `status="verified_correct"`, and `passed=true`. Any other result blocks “it actually runs.”

**Today:** `not_verifiable`.

## 6. Current-state measurement table

This table reports the exact target's status today, not the best status ever observed in a unit test.

| Criterion | Measurable today at required scope? | Current status | Current measured value / reason |
|---|---|---|---|
| AC-01 BOM closure | No, at production-closure scope | `not_verifiable` | Current default = 14 definitions/19 occurrences; target = 48/81; current bindings are explicitly `contract_validation_only`, with zero production-published occurrences. |
| AC-02 contained geometry | Partially | `not_verifiable` | 5 target-core unique parts independently `ok`, valid, one solid; remaining occurrences absent/unverified. |
| AC-03 dimensions/fits | Partially | `not_verifiable` | Four core H7/g6 fits `verified_correct`; all other engine fits lack measured artifacts. |
| AC-04 assemblability | No | `not_verifiable` | No insertion-path/tool-access runner; current rod/crank topology is physically trapped. |
| AC-05 functional DOF = 1 | No, for this assembly | `not_verifiable` | Generic Jacobian exists; complete measured joint graph/ground does not. Production default says `not_attempted`. |
| AC-06 continuous 720° sweep | Partially | `not_verifiable` | 145 samples, zero sampled collisions, 40.0 mm stroke, 1.0 mm deck clearance; piston/liner continuous margin = -0.91112 mm and fixed obstruction set incomplete. |
| AC-07 valve timing/air area | No | `not_verifiable` | Only one parametric valve envelope check exists; no dual-valve actual-STEP timing/port-area result. |
| AC-08 net work | No | `not_verifiable` | No thermodynamic runner; no work, pressure trace, measured Vc, or actual effective flow area. |
| AC-09 three-run identity | No, for complete engine | `not_verifiable` | Existing script is single-artifact; no complete-engine three-run evidence. |
| AC-10 aggregate release | No | `not_verifiable` | Existing engine ledger omits five acceptance areas. |

### 6.1 Commands actually run and real outputs

All Python commands used the repository's `.venv/bin/python`.

Recipe inventory:

```text
$ .venv/bin/python <filesystem inventory snippet>
generator_modules= 18
aero/axial_compressor_rotor.py
ball_bearing.py
bearing_cap.py
bracket.py
camshaft_lobe.py
camshaft_shaft.py
connecting_rod.py
crankcase.py
crankshaft_shaft.py
crankshaft_throw.py
cylinder_head.py
cylinder_liner.py
exhaust_valve.py
flywheel.py
intake_valve.py
piston.py
spur_gear.py
wrist_pin.py
```

Current default BOM measurement:

```text
$ .venv/bin/python <default_single_cylinder_engine_bom snippet>
{'definitions': 14, 'physical_occurrences': 19, 'part_ids': ['crankcase', 'cylinder_liner', 'cylinder_head', 'piston', 'connecting_rod', 'wrist_pin', 'crankshaft_throw', 'bearing_cap', 'intake_camshaft_lobe', 'exhaust_camshaft_lobe', 'crank_timing_gear', 'cam_timing_gear', 'main_bearing', 'head_bolt']}
```

Target-core contained build/reimport, metrology, fits, and sweep were run in one direct measurement command. Selected exact output:

```text
geometry:
  piston             build=ok verify=ok is_valid=true solid_count=1 volume_mm3=173956.82194706766
  connecting_rod     build=ok verify=ok is_valid=true solid_count=1 volume_mm3=85775.48701055616
  crankshaft_throw   build=ok verify=ok is_valid=true solid_count=1 volume_mm3=208626.24866167182
  cylinder_liner     build=ok verify=ok is_valid=true solid_count=1 volume_mm3=218133.60990156484
  wrist_pin          build=ok verify=ok is_valid=true solid_count=1 volume_mm3=10716.263873062759
fits:
  pin-to-piston-boss             verified_correct hole=22.0105 shaft=21.9865 clearance=0.0240 mm
  pin-to-rod-small-end           verified_correct hole=22.0105 shaft=21.9865 clearance=0.0240 mm
  rod-big-end-to-crank-journal   verified_correct hole=48.0125 shaft=47.9830 clearance=0.0295 mm
  piston-to-cylinder-bore        verified_correct hole=86.0175 shaft=85.9770 clearance=0.0405 mm
motion:
  evaluated_sample_count=145
  slider_crank_kinematic_closure=verified_correct
  piston_stroke_mm=40.0
  maximum_rod_length_closure_residual_mm=2.842170943040401e-14
  deck_clearance_mm=1.0
  full_cycle_swept_interference=not_verifiable
  piston_vs_cylinder_liner sampled_collision_count=0
  piston_vs_cylinder_liner minimum_sampled_clearance_mm=0.020249950926596864
  piston_vs_cylinder_liner between_sample_relative_motion_bound_mm=0.9313664012162908
  piston_vs_cylinder_liner minimum_continuous_margin_mm=-0.9111164502896939
  valve_vs_piston_at_overlap=not_attempted (mechanism declares no valve train)
```

Relevant regression tests were also run:

```text
$ .venv/bin/python -m pytest -q packages/assembly-composer/tests/test_real_engine_mating.py packages/cad-runner/tests/test_motion_sweep.py packages/assembly-composer/tests/test_composer.py -q
.........................                                                [100%]
25 passed (one StarletteDeprecationWarning)
```

The production engine verifier's default behavior was invoked directly:

```text
{'mating_status': 'not_attempted', 'mobility_status': 'not_attempted', 'motion_status': 'not_attempted', 'valve_overlap_status': 'not_attempted'}
{'mating_reason': 'production Phase C mating verification was not attempted', 'mobility_reason': 'production mobility verification was not attempted', 'motion_reason': 'production 720-degree motion verification was not attempted', 'valve_reason': 'production valve-overlap verification was not attempted'}
```

That behavior is defined, rather than accidental, at `packages/assembly-composer/assembly_composer/engine_verification.py:190-210`.

## 7. What acceptance would and would not prove

If every criterion becomes `verified_correct`, it would prove that one exact prompt deterministically produced one complete, hash-bound engine design whose actual CAD geometry is valid; whose measured interfaces fit; whose parts have a demonstrated assembly path; whose mechanism has exactly one functional DOF; whose complete solids have continuously certified clearance over 720°; whose actual valve/port geometry produces the specified timing and flow areas; and whose deterministic ideal-gas control-volume computation predicts at least 37.699 J positive net indicated work per cycle at the design boundary conditions.

It would **not** prove:

- combustion behavior of any kind;
- ignition, fuel metering, emissions, flame propagation, or detonation resistance;
- fatigue life or ultimate structural strength;
- thermal behavior, cooling adequacy, lubrication behavior, seizure resistance, or material compatibility;
- physical-world manufacturing tolerance stack-up, machine capability, surface finish, roundness, straightness, or assembly distortion;
- bearing, seal, ring, spring, gear, valve-seat, or guide life;
- pressure-vessel compliance or safe operation of the air receiver and hose;
- actual brake torque, actual 600 rpm regulation, friction losses, leakage, acoustic behavior, or starting reliability;
- that a physically manufactured engine runs without a guarded pressure test and dynamometer measurement.

In particular, AC-08 proves **computed indicated work from actual geometry under a stated ideal-gas/orifice model**. The 2.00 N·m shaft target remains a design target with an explicit indicated-work margin, not a measured brake-torque claim. A later physical build and guarded dynamometer run are required to claim measured shaft performance. Saying otherwise would be exactly the oversell this acceptance target is designed to prevent.
