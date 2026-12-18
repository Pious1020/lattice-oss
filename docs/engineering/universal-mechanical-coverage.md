# Universal mechanical engineering coverage

This matrix is a capability ledger, not a claim that Lattice is a universally
qualified engineer. The canonical taxonomy is
`contracts/mechanical-engineering-competencies.v1.json`; its 38 normative areas
are all mapped below. Taxonomy/allocator presence proves only that Lattice can
name and route a competency.

Levels use the mission scale:

- 0 — unavailable;
- 1 — can represent, plan, or explain but cannot independently execute;
- 2 — executes a bounded method or narrow fixture with explicit limits;
- 3 — independently demonstrated on representative engineering artifacts;
- 4 — independently validated to review, establish methods, and teach.

No area is awarded level 3 or 4 by this change. Provider-free tests and
self-authored fixtures are insufficient for those levels. “2” always names a
narrow executable scope and does not transfer to the whole discipline.

## Complete normative competency matrix

| Normative area | Canonical competency | Maximum demonstrated level | Demonstrated scope | Counterexample / exact gap |
| --- | --- | ---: | --- | --- |
| Engineering management | `competency-program-planning` | 2 | Dependency-aware work packages, 15 immutable checkpoints, resumable next action | No demonstrated supplier schedule, staffed program, or critical-path delivery |
| Stakeholder needs and ConOps | `competency-stakeholder-conops` | 2 | Preserves need/user language; materializes stakeholder, boundary, environment, ConOps records | Cannot authenticate missing stakeholder intent or resolve organizational conflict |
| Requirements engineering | `competency-requirements` | 2 | Singular source clauses, mandatory/preference distinction, allocation and verification references | No certification-basis negotiation or independently reviewed requirements baseline |
| System architecture and interfaces | `competency-architecture-interfaces` | 2 | Recursive system/subsystem/assembly/part graph, frames, interfaces, dependencies | Generic offline architecture is not proof of a correct aircraft, engine, or plant architecture |
| Configuration and change control | `competency-configuration-control` | 2 | Immutable ancestry, exact hashes, selective invalidation, unrelated evidence carry-forward | No live multi-organization PLM/effectivity/change-board demonstration |
| Risk, safety, and reliability | `competency-risk-safety-reliability` | 2 | Narrow independent series reliability plus durable risks/failures/release blockers | General FMEA/FMECA, fault trees, Weibull life, hazard authority, and safety validation unavailable |
| Trade studies and decision analysis | `competency-trade-decisions` | 1 | Alternatives, criteria, sensitivity/rationale fields are durable | No general Pareto/robust optimization or independently reviewed consequential selection |
| Technical research and source authority | `competency-technical-research` | 2 | Governed document intake, exact hashes/provenance, conflict retention, prompt-injection boundary | Live source quality depends on configured providers and human interpretation |
| Units, dimensions, and uncertainty | `competency-units-uncertainty` | 2 | Mixed-unit normalization, dimensional contracts, numerical uncertainty propagation, unit metamorphics | No correlated/nonlinear uncertainty, Bayesian inference, or full metrology budget |
| Statics and load paths | `competency-statics-load-paths` | 2 | Signed collinear force and planar scalar datum-moment balance | No general 3D free-body/load-path solver or independently reviewed joint load distribution |
| Dynamics, kinematics, and mechanisms | `competency-dynamics-kinematics` | 0 | Gap is represented and routed | No generally validated multibody, impact, balancing, or rotordynamics solver |
| Stress, strength, and stability | `competency-stress-strength-stability` | 2 | Linear rectangular cantilever root stress/deflection; capability-gated static solver adapter | General beams/shafts/joints, buckling, contact, nonlinear/plastic analysis unavailable |
| Fatigue, fracture, and damage tolerance | `competency-fatigue-fracture` | 0 | Gap/applicability evidence contract is represented | No validated S–N, strain-life, fracture, creep, spectrum, or damage-tolerance service |
| Vibration and acoustics | `competency-vibration-acoustics` | 0 | Gap is represented and routed | No validated modal, forced/random vibration, shock, acoustic, or correlation workflow |
| Thermal sciences | `competency-thermal-sciences` | 2 | Uniform unconstrained linear thermal expansion | No transient network, radiation, phase change, cycle, restraint-stress, or test correlation |
| Fluid mechanics | `competency-fluid-mechanics` | 2 | Darcy–Weisbach straight internal-flow loss with laminar `64/Re` limiting check | No fittings/network solve, cavitation, pumps/fans, compressibility, external aero, or two-phase flow |
| Tribology, lubrication, and wear | `competency-tribology` | 0 | Required sources/environment/duty can be represented | No validated contact/lubrication/wear-life or contamination model/database |
| Materials selection and characterization | `competency-materials` | 1 | Material/process/source/allowable records with provenance | No universal sourced allowables, compatibility, corrosion, heat-treatment, or selection engine |
| Manufacturing processes | `competency-manufacturing-process` | 2 | Existing process-aware CAD/workspace checks for bounded machining/additive/sheet-metal paths | No universal process planning, machine capability, supplier quote, casting/forging/composite qualification |
| Joining and assembly | `competency-joining-assembly` | 1 | Joints, interfaces, fastener/weld/adhesive process records are representable | No generally validated fastener, weld, adhesive, assembly-sequence, or joining-life calculation |
| Dimensional engineering, GD&T, and tolerancing | `competency-dimensional-engineering` | 2 | Three-term independent RSS and existing datum/tolerance product-definition records | No general worst-case/Monte Carlo/3D datum-shift stack or functional gauge design |
| Metrology, inspection, and test | `competency-metrology-test` | 2 | Kernel geometry inspection, evidence hashes, criteria, inspection/test-plan contracts | No authenticated CMM/scan/gauge R&R/calibration/FAI or physical acceptance |
| Parametric CAD and design intent | `competency-parametric-cad` | 2 | Contained code-first parametric source, stable IDs, real kernel artifacts, bounded repair | Breadth is not independently proven across arbitrary professional-CAD feature trees |
| Assembly CAD and interface management | `competency-assembly-cad` | 2 | Multi-module generated projects, hierarchy, interfaces, assembly obligations, selective cache reuse | No fully validated large-assembly mechanisms, routing, service/tool access, or multi-CAD release |
| Surface, solid, and mesh geometry | `competency-geometry-representation` | 2 | Existing B-rep/solid/mesh operations, exports, measurements, and exact/tessellated distinction | No demonstrated Class-A G2/G3 surfacing or general point-cloud reconstruction |
| CAD automation and geometry kernels | `competency-cad-automation-kernels` | 2 | Governed generated modules, containment, deterministic caching, STEP/STL artifact hashes | No claim that every generated variant or external CAD API is validated |
| Technical drawings, MBD, and BOM | `competency-drawings-mbd-bom` | 2 | Existing drawing/BOM/PMI/export contracts and bounded workspace operations | No independently validated semantic AP242/QIF round trip or supplier drawingless acceptance |
| Structural simulation | `competency-structural-simulation` | 1 | Capability-gated CalculiX/Gmsh static-stress adapter records solver/mesh inputs when available | Provider-free run has no external solver result; nonlinear/buckling/modal/fatigue unavailable |
| Thermal and fluid simulation | `competency-thermal-fluid-simulation` | 0 | Required solver/convergence/balance evidence is represented | No generally validated CFD/thermal solver installed |
| Multiphysics modeling | `competency-multiphysics` | 0 | Coupled work can be decomposed into a durable gap | No validated coupled thermal-fluid-structural/control workflow |
| Simulation V&V and uncertainty | `competency-simulation-vvuq` | 1 | Convergence/provenance/independent-check requirements are governed | No independently correlated general solver benchmark or model-form uncertainty workflow |
| Prototype and experiment design | `competency-prototype-experiment` | 1 | Objectives, instrumentation, calibration, fixtures, pass/fail, raw-data and anomaly contracts | No authenticated laboratory execution or correlation evidence |
| Verification, validation, and claim evidence | `competency-verification-claims` | 2 | Closed truth states, exact requirement/evidence bindings, freshness, hashes, release blockers | No physical validation or qualification without authenticated external evidence |
| Human factors and maintainability | `competency-human-maintainability` | 1 | Users, maintainers, service boundaries, misuse and access can be recorded | No representative-user study, ergonomics validation, or maintainability demonstration |
| Cost, schedule, supply, and lifecycle | `competency-cost-schedule-supply` | 1 | Budgets, work ownership, make/buy/source and lifecycle fields are durable | No live supplier quotes, tooling amortization, lead-time, schedule, or supply-risk evidence |
| Sustainability and end of life | `competency-sustainability-end-life` | 1 | Retirement/disposal checkpoint and environmental responsibility records exist | No lifecycle assessment, recycling validation, or regulatory disposal evidence |
| Regulatory codes and specialist authority | `competency-codes-specialist-authority` | 1 | Exact specialist/regulator/standard gaps and authority records are preserved | No standards pack grants jurisdictional interpretation, signature, or regulatory approval |
| Release and production readiness | `competency-program-planning` | 2 | Technical boundary, mandatory claims, stale records, generation-bound external approval gate | No software-only path to physical acceptance, supplier acceptance, regulatory approval, or final human release |

## Executable calculation and adapter matrix

| Capability | State | Evidence supplied | Declared limitation |
| --- | --- | --- | --- |
| `statics.force_moment_balance` | Installed, provider-free | Equations, SI dimensions, original units, source IDs, uncertainty, 50-digit Decimal planar-wrench reduction, hashes | Collinear forces and one planar scalar moment only |
| `mechanics.cantilever_rectangular` | Installed, provider-free | `6FL/(bh²)`, `4FL³/(Ebh³)`, `Mc/I` section-property and Gauss-integrated Castigliano energy cross-checks | Small-deflection linear prismatic rectangular beam with end load |
| `thermal.linear_expansion` | Installed, provider-free | `LαΔT`, Decimal endpoint-stretch cross-check, unit metamorphics, explicit temperature-difference semantics | Uniform, unconstrained, constant coefficient |
| `fluids.darcy_weisbach` | Installed, provider-free | Pressure-loss equation, head-loss-to-pressure cross-check, and laminar circular-pipe `64/Re` input invariant | Straight fully developed single-phase circular-pipe flow |
| `tolerance.rss_three_term` | Installed, provider-free | Direct square/sum implementation cross-checked with the scaled `math.hypot` norm | Three independent zero-mean equivalent contributors |
| `reliability.series_three_component` | Installed, provider-free | Direct product cross-checked in the log domain with explicit zero handling | Three independent components over a common interval |
| Static structural external adapter | Capability-gated | Requires solver/version, mesh/convergence, boundaries/reactions, reduced-order check | Availability depends on admitted local backend |
| Dynamics/motion | Unavailable | Exact evidence contract only | No general solver installed |
| Thermal/CFD external | Unavailable | Exact convergence/mass/energy/check contract only | No general solver installed |
| Materials/tribology | Unavailable | Source/environment/applicability contract only | No universal validated database/model |
| General uncertainty/optimization | Unavailable | Gap retained | RSS is not a general stochastic service |
| Broad safety/reliability/business | Unavailable | Gap retained | Series reliability is not FMEA, hazards, life, cost, or supplier evidence |

The installed-service checks above are distinct built-in computational
formulations authored with the services. They reject implementation-output
disagreement, but they share each service's declared model assumptions and are
not independently authored, external, human, or physical validation.

## Capability-acquisition evidence

The retained provider-free scenario starts with a missing axial-stress
calculation. A deliberately wrong `force * area` candidate fails and remains in
the candidate store. A repaired `force / area` package is admitted only after
the store verifies host-root-signed, exact-case-bound frozen metric acceptance,
independent unit-conversion metamorphic, and zero-area adversarial cases. The
store trust root cannot be replaced after creation, and reload revalidates
oracle signatures as well as package/admission hashes. A fresh process reloads
the exact package hash, resumes
the blocked graph node while reusing an unchanged sibling, and applies it to a
held-out imperial annular/net-section case. The reusable catalog then imports
the validation evidence into a different project and executes a different
hollow-section load case.

This demonstrates the declarative acquisition lane at level 2. It does not
demonstrate arbitrary source-code self-modification, external solver
integration, production deployment, or competence beyond the formula's stated
applicability.
