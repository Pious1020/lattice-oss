"""Versioned, noun-agnostic mechanical-engineering competency taxonomy.

The taxonomy describes engineering processes, physics, and technical methods.
It intentionally does not use product or object families as admission gates.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator

COMPETENCY_TAXONOMY_ID = "lattice.mechanical-engineering-competencies"
COMPETENCY_TAXONOMY_VERSION = "1.0.0"


class OpenFrozenModel(BaseModel):
    """Forward-compatible immutable value used in durable engineering records."""

    model_config = ConfigDict(extra="allow", frozen=True)


class CompetencyDefinition(OpenFrozenModel):
    """One process-, physics-, or topic-based engineering competency."""

    id: str
    name: str
    domain: str
    description: str
    normative_areas: tuple[str, ...]
    stage_signals: tuple[str, ...] = ()
    method_signals: tuple[str, ...] = ()
    output_signals: tuple[str, ...] = ()
    risk_signals: tuple[str, ...] = ()
    prerequisite_competency_ids: tuple[str, ...] = ()
    evidence_classes: tuple[str, ...] = ()
    proficiency_scale: dict[str, str]


class CompetencyTaxonomy(OpenFrozenModel):
    """Machine-readable competency taxonomy with complete declared coverage."""

    taxonomy_id: str = COMPETENCY_TAXONOMY_ID
    version: str = COMPETENCY_TAXONOMY_VERSION
    title: str = "Mechanical Engineering and CAD Competency Taxonomy"
    basis: str = (
        "Process-, physics-, and topic-based competencies; product and object "
        "families never determine eligibility."
    )
    normative_areas: tuple[str, ...]
    competencies: tuple[CompetencyDefinition, ...]

    @model_validator(mode="after")
    def _taxonomy_integrity(self) -> "CompetencyTaxonomy":
        identifiers = [record.id for record in self.competencies]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("competency taxonomy contains duplicate IDs")
        known = set(identifiers)
        covered = {area for competency in self.competencies for area in competency.normative_areas}
        missing = set(self.normative_areas) - covered
        if missing:
            raise ValueError(f"competency taxonomy omits normative areas: {sorted(missing)}")
        for competency in self.competencies:
            unknown = set(competency.prerequisite_competency_ids) - known
            if unknown:
                raise ValueError(f"{competency.id} has unknown prerequisites: {sorted(unknown)}")
            if set(competency.proficiency_scale) != {"0", "1", "2", "3", "4"}:
                raise ValueError(f"{competency.id} must define proficiency levels 0 through 4")
        return self


NORMATIVE_ENGINEERING_AREAS: tuple[str, ...] = (
    "engineering_management",
    "stakeholder_needs_and_conops",
    "requirements_engineering",
    "system_architecture_and_interfaces",
    "configuration_and_change_control",
    "risk_safety_and_reliability",
    "trade_studies_and_decision_analysis",
    "technical_research_and_source_authority",
    "units_dimensions_and_uncertainty",
    "statics_and_load_paths",
    "dynamics_kinematics_and_mechanisms",
    "stress_strength_and_stability",
    "fatigue_fracture_and_damage_tolerance",
    "vibration_and_acoustics",
    "thermal_sciences",
    "fluid_mechanics",
    "tribology_lubrication_and_wear",
    "materials_selection_and_characterization",
    "manufacturing_processes",
    "joining_and_assembly",
    "dimensional_engineering_gdt_and_tolerancing",
    "metrology_inspection_and_test",
    "parametric_cad_and_design_intent",
    "assembly_cad_and_interface_management",
    "surface_solid_and_mesh_geometry",
    "cad_automation_and_geometry_kernels",
    "technical_drawings_mbd_and_bom",
    "structural_simulation",
    "thermal_and_fluid_simulation",
    "multiphysics_modeling",
    "simulation_verification_validation_and_uncertainty",
    "prototype_and_experiment_design",
    "verification_validation_and_claim_evidence",
    "human_factors_and_maintainability",
    "cost_schedule_supply_and_lifecycle",
    "sustainability_and_end_of_life",
    "regulatory_codes_and_specialist_authority",
    "release_and_production_readiness",
)

_LEVELS = {
    "0": "No demonstrated proficiency.",
    "1": "Can perform bounded work with detailed supervision.",
    "2": "Can perform routine work and explain assumptions and limits.",
    "3": "Can independently plan, execute, verify, and review consequential work.",
    "4": "Can set method, adjudicate novel cases, and provide independent authority.",
}


def _competency(
    identifier: str,
    name: str,
    domain: str,
    description: str,
    areas: tuple[str, ...],
    *,
    stages: tuple[str, ...] = (),
    methods: tuple[str, ...] = (),
    outputs: tuple[str, ...] = (),
    risks: tuple[str, ...] = (),
    prerequisites: tuple[str, ...] = (),
    evidence: tuple[str, ...] = (),
) -> CompetencyDefinition:
    return CompetencyDefinition(
        id=f"competency-{identifier}",
        name=name,
        domain=domain,
        description=description,
        normative_areas=areas,
        stage_signals=stages,
        method_signals=methods,
        output_signals=outputs,
        risk_signals=risks,
        prerequisite_competency_ids=prerequisites,
        evidence_classes=evidence,
        proficiency_scale=_LEVELS,
    )


DEFAULT_COMPETENCY_TAXONOMY = CompetencyTaxonomy(
    normative_areas=NORMATIVE_ENGINEERING_AREAS,
    competencies=(
        _competency(
            "program-planning",
            "Engineering program planning",
            "engineering_process",
            "Plan lifecycle work, technical reviews, ownership, schedule, and release.",
            ("engineering_management", "release_and_production_readiness"),
            stages=("planning", "release", "production"),
            methods=("program plan", "review", "release"),
            outputs=("work package", "checkpoint", "release package"),
            risks=("schedule", "coordination", "release"),
            evidence=("deterministic", "specialist_authority"),
        ),
        _competency(
            "stakeholder-conops",
            "Stakeholder needs and concept of operations",
            "systems_engineering",
            "Elicit needs, stakeholders, use scenarios, modes, boundaries, and outcomes.",
            ("stakeholder_needs_and_conops",),
            stages=("need", "stakeholder_requirements", "concept_of_operations"),
            methods=("interview", "conops", "scenario", "boundary"),
            outputs=("need statement", "conops", "stakeholder map"),
            risks=("misuse", "missing stakeholder"),
            evidence=("deterministic", "physical", "specialist_authority"),
        ),
        _competency(
            "requirements",
            "Requirements engineering",
            "systems_engineering",
            "Write, normalize, allocate, trace, and verify measurable requirements.",
            ("requirements_engineering",),
            stages=("requirements", "verification"),
            methods=("requirement", "allocation", "traceability"),
            outputs=("requirement", "verification matrix"),
            risks=("ambiguous", "unverified"),
            evidence=("deterministic", "physical"),
        ),
        _competency(
            "architecture-interfaces",
            "System architecture and interfaces",
            "systems_engineering",
            "Define decomposition, boundaries, interfaces, dependencies, and configurations.",
            ("system_architecture_and_interfaces",),
            stages=("architecture", "concept_design"),
            methods=("architecture", "interface", "decomposition"),
            outputs=("architecture", "interface control"),
            risks=("integration", "interface"),
            evidence=("deterministic", "physical"),
        ),
        _competency(
            "configuration-control",
            "Configuration and change control",
            "engineering_process",
            "Establish baselines, fingerprints, revisions, change impact, and release identity.",
            ("configuration_and_change_control",),
            stages=("detailed_design", "release", "sustainment"),
            methods=("configuration", "baseline", "change control", "invalidation"),
            outputs=("baseline", "change record", "configuration"),
            risks=("stale", "revision", "traceability"),
            evidence=("deterministic",),
        ),
        _competency(
            "risk-safety-reliability",
            "Risk, safety, and reliability engineering",
            "engineering_process",
            "Identify hazards and failure modes; assess, mitigate, and verify residual risk.",
            ("risk_safety_and_reliability",),
            stages=("concept_design", "analysis", "verification", "validation"),
            methods=("risk", "hazard", "fmea", "reliability", "fault"),
            outputs=("risk register", "hazard analysis", "failure mode"),
            risks=("safety", "hazard", "failure", "reliability"),
            evidence=("deterministic", "solver", "physical", "specialist_authority"),
        ),
        _competency(
            "trade-decisions",
            "Trade studies and decision analysis",
            "engineering_process",
            "Compare alternatives using explicit criteria, uncertainty, rationale, and authority.",
            ("trade_studies_and_decision_analysis",),
            stages=("concept_design", "preliminary_design"),
            methods=("trade study", "decision", "optimization"),
            outputs=("decision matrix", "trade report"),
            risks=("tradeoff", "selection"),
            evidence=("deterministic", "estimated"),
        ),
        _competency(
            "technical-research",
            "Technical research and source authority",
            "engineering_process",
            "Locate authoritative sources and preserve identity, provenance, limits, and citations.",
            ("technical_research_and_source_authority",),
            stages=("research", "requirements", "analysis"),
            methods=("source review", "research", "datasheet", "standard"),
            outputs=("source record", "citation", "fact record"),
            risks=("source", "obsolete", "unsupported"),
            evidence=("deterministic", "specialist_authority"),
        ),
        _competency(
            "units-uncertainty",
            "Units, dimensions, and uncertainty",
            "engineering_analysis",
            "Maintain dimensional consistency, tolerances, significant figures, and uncertainty.",
            ("units_dimensions_and_uncertainty",),
            stages=("calculation", "analysis", "verification"),
            methods=("unit-safe", "dimensional", "uncertainty", "calculation"),
            outputs=("calculation", "uncertainty budget"),
            risks=("unit", "uncertainty", "tolerance"),
            evidence=("deterministic",),
        ),
        _competency(
            "statics-load-paths",
            "Statics and load paths",
            "mechanical_sciences",
            "Resolve loads, reactions, free-body diagrams, equilibrium, and load paths.",
            ("statics_and_load_paths",),
            stages=("analysis", "preliminary_design"),
            methods=("static", "free-body", "load path", "equilibrium"),
            outputs=("load case", "reaction", "margin"),
            risks=("load", "overload", "stability"),
            evidence=("deterministic", "solver", "physical"),
        ),
        _competency(
            "dynamics-kinematics",
            "Dynamics, kinematics, and mechanisms",
            "mechanical_sciences",
            "Analyze motion, inertia, constraints, degrees of freedom, and transient response.",
            ("dynamics_kinematics_and_mechanisms",),
            stages=("analysis", "preliminary_design"),
            methods=("dynamic", "kinematic", "motion", "mechanism"),
            outputs=("motion study", "joint model", "trajectory"),
            risks=("impact", "speed", "acceleration", "motion"),
            evidence=("deterministic", "solver", "physical"),
        ),
        _competency(
            "stress-strength-stability",
            "Stress, strength, and stability",
            "mechanical_sciences",
            "Evaluate stress, deflection, yield, buckling, margins, and stability.",
            ("stress_strength_and_stability",),
            stages=("analysis", "detailed_design"),
            methods=("stress", "strength", "buckling", "deflection"),
            outputs=("stress report", "margin of safety"),
            risks=("yield", "buckling", "strength", "collapse"),
            evidence=("deterministic", "solver", "physical"),
        ),
        _competency(
            "fatigue-fracture",
            "Fatigue, fracture, and damage tolerance",
            "mechanical_sciences",
            "Assess cyclic life, cracks, fracture mechanics, damage, and inspection intervals.",
            ("fatigue_fracture_and_damage_tolerance",),
            stages=("analysis", "validation", "sustainment"),
            methods=("fatigue", "fracture", "damage tolerance", "crack"),
            outputs=("life estimate", "damage assessment"),
            risks=("fatigue", "fracture", "cycle", "crack"),
            evidence=("deterministic", "solver", "physical", "specialist_authority"),
        ),
        _competency(
            "vibration-acoustics",
            "Vibration and acoustics",
            "mechanical_sciences",
            "Analyze modal, forced, random, shock, isolation, and acoustic response.",
            ("vibration_and_acoustics",),
            stages=("analysis", "verification"),
            methods=("modal", "vibration", "acoustic", "shock"),
            outputs=("spectrum", "modal result", "noise result"),
            risks=("resonance", "vibration", "noise", "shock"),
            evidence=("solver", "physical"),
        ),
        _competency(
            "thermal-sciences",
            "Thermal sciences",
            "mechanical_sciences",
            "Analyze conduction, convection, radiation, thermal expansion, and transients.",
            ("thermal_sciences",),
            stages=("analysis", "verification"),
            methods=("thermal", "heat transfer", "temperature"),
            outputs=("thermal budget", "temperature field"),
            risks=("temperature", "overheat", "thermal"),
            evidence=("deterministic", "solver", "physical"),
        ),
        _competency(
            "fluid-mechanics",
            "Fluid mechanics",
            "mechanical_sciences",
            "Analyze internal and external flow, pressure loss, forces, leakage, and sealing.",
            ("fluid_mechanics",),
            stages=("analysis", "verification"),
            methods=("fluid", "flow", "pressure", "cfd"),
            outputs=("flow result", "pressure result"),
            risks=("pressure", "leak", "flow", "cavitation"),
            evidence=("deterministic", "solver", "physical"),
        ),
        _competency(
            "tribology",
            "Tribology, lubrication, and wear",
            "mechanical_sciences",
            "Assess friction, contact, lubrication regime, wear, life, and surface interactions.",
            ("tribology_lubrication_and_wear",),
            stages=("analysis", "detailed_design", "sustainment"),
            methods=("tribology", "friction", "wear", "lubrication", "contact"),
            outputs=("wear estimate", "lubrication specification"),
            risks=("wear", "friction", "seizure"),
            evidence=("deterministic", "solver", "physical"),
        ),
        _competency(
            "materials",
            "Materials selection and characterization",
            "materials_and_manufacturing",
            "Select and substantiate material properties, condition, compatibility, and degradation.",
            ("materials_selection_and_characterization",),
            stages=("concept_design", "detailed_design", "analysis"),
            methods=("material", "property", "compatibility", "corrosion"),
            outputs=("material specification", "property record"),
            risks=("corrosion", "creep", "degradation", "material"),
            evidence=("deterministic", "physical", "specialist_authority"),
        ),
        _competency(
            "manufacturing-process",
            "Manufacturing process engineering",
            "materials_and_manufacturing",
            "Select and constrain subtractive, additive, forming, molding, casting, and finishing.",
            ("manufacturing_processes",),
            stages=("detailed_design", "production"),
            methods=("manufacturing", "machining", "additive", "forming", "molding", "casting"),
            outputs=("process plan", "manufacturing specification"),
            risks=("manufacturability", "process capability"),
            evidence=("deterministic", "physical", "specialist_authority"),
        ),
        _competency(
            "joining-assembly",
            "Joining and assembly engineering",
            "materials_and_manufacturing",
            "Design joining, fastening, bonding, welding, assembly sequence, and access.",
            ("joining_and_assembly",),
            stages=("detailed_design", "production"),
            methods=("joining", "fastening", "bonding", "welding", "assembly"),
            outputs=("joint specification", "assembly plan"),
            risks=("joint", "assembly", "preload"),
            evidence=("deterministic", "physical", "specialist_authority"),
        ),
        _competency(
            "dimensional-engineering",
            "Dimensional engineering, GD&T, and tolerancing",
            "design_definition",
            "Define datums, dimensions, geometric tolerances, fits, and tolerance stacks.",
            ("dimensional_engineering_gdt_and_tolerancing",),
            stages=("detailed_design", "verification"),
            methods=("gdt", "gd&t", "tolerance", "datum", "fit"),
            outputs=("tolerance stack", "datum scheme", "dimension"),
            risks=("fit", "clearance", "tolerance"),
            evidence=("deterministic", "physical"),
        ),
        _competency(
            "metrology-test",
            "Metrology, inspection, and test",
            "verification",
            "Plan calibrated measurement, sampling, inspection, test fixtures, and acceptance.",
            ("metrology_inspection_and_test",),
            stages=("prototype", "verification", "production"),
            methods=("measure", "inspection", "metrology", "test"),
            outputs=("inspection plan", "test report", "measurement"),
            risks=("measurement", "detectability", "acceptance"),
            evidence=("physical",),
        ),
        _competency(
            "parametric-cad",
            "Parametric CAD and design intent",
            "cad",
            "Author stable parametric features, references, constraints, and editable design intent.",
            ("parametric_cad_and_design_intent",),
            stages=("preliminary_design", "detailed_design", "geometry_generation"),
            methods=("parametric", "feature", "constraint", "cad"),
            outputs=("solid model", "parameter set", "geometry"),
            risks=("rebuild", "design intent", "geometry"),
            evidence=("deterministic", "visual"),
        ),
        _competency(
            "assembly-cad",
            "Assembly CAD and interface management",
            "cad",
            "Manage assembly structure, frames, mates, interfaces, motion, and configurations.",
            ("assembly_cad_and_interface_management",),
            stages=("preliminary_design", "detailed_design", "geometry_generation"),
            methods=("assembly cad", "mate", "interface", "configuration"),
            outputs=("assembly model", "interface definition"),
            risks=("interference", "alignment", "interface"),
            evidence=("deterministic", "visual", "physical"),
        ),
        _competency(
            "geometry-representation",
            "Surface, solid, and mesh geometry",
            "cad",
            "Create, inspect, repair, and translate boundary, surface, solid, and mesh models.",
            ("surface_solid_and_mesh_geometry",),
            stages=("geometry_generation", "geometry_inspection"),
            methods=("surface", "solid", "mesh", "topology", "geometry repair"),
            outputs=("surface model", "solid model", "mesh"),
            risks=("non-manifold", "topology", "translation"),
            evidence=("deterministic", "visual"),
        ),
        _competency(
            "cad-automation-kernels",
            "CAD automation and geometry kernels",
            "cad",
            "Use deterministic APIs, geometry kernels, source generation, and bounded automation.",
            ("cad_automation_and_geometry_kernels",),
            stages=("geometry_generation", "geometry_inspection"),
            methods=("geometry kernel", "cad api", "automation", "executable parametric cad"),
            outputs=("cad source", "generated artifact", "inspection manifest"),
            risks=("kernel", "execution", "unsupported operation"),
            evidence=("deterministic", "visual"),
        ),
        _competency(
            "drawings-mbd-bom",
            "Technical drawings, MBD, and BOM",
            "design_definition",
            "Create released definition with views, annotations, product metadata, and item structure.",
            ("technical_drawings_mbd_and_bom",),
            stages=("detailed_design", "release"),
            methods=("drawing", "mbd", "bom", "annotation"),
            outputs=("drawing", "model-based definition", "bill of materials"),
            risks=("definition", "procurement", "release"),
            evidence=("deterministic", "visual", "specialist_authority"),
        ),
        _competency(
            "structural-simulation",
            "Structural simulation",
            "simulation",
            "Plan and execute structural finite-element models with appropriate fidelity.",
            ("structural_simulation",),
            stages=("analysis",),
            methods=("fea", "finite element", "structural simulation"),
            outputs=("stress field", "displacement field", "modal result"),
            risks=("mesh", "boundary condition", "nonlinearity"),
            evidence=("solver",),
        ),
        _competency(
            "thermal-fluid-simulation",
            "Thermal and fluid simulation",
            "simulation",
            "Plan and execute heat-transfer and computational-fluid-dynamics models.",
            ("thermal_and_fluid_simulation",),
            stages=("analysis",),
            methods=("cfd", "thermal simulation", "conjugate heat transfer"),
            outputs=("flow field", "temperature field", "pressure field"),
            risks=("turbulence", "convergence", "boundary condition"),
            evidence=("solver",),
        ),
        _competency(
            "multiphysics",
            "Multiphysics modeling",
            "simulation",
            "Couple interacting physical domains with explicit transfer and convergence controls.",
            ("multiphysics_modeling",),
            stages=("analysis",),
            methods=("multiphysics", "coupled", "co-simulation"),
            outputs=("coupled model", "transfer result"),
            risks=("coupling", "instability", "convergence"),
            evidence=("solver", "physical"),
        ),
        _competency(
            "simulation-vvuq",
            "Simulation V&V and uncertainty quantification",
            "simulation",
            "Verify numerics, validate models, assess sensitivity, convergence, and uncertainty.",
            ("simulation_verification_validation_and_uncertainty",),
            stages=("analysis", "verification", "validation"),
            methods=(
                "mesh convergence",
                "verification",
                "validation",
                "sensitivity",
                "uncertainty",
            ),
            outputs=("convergence study", "validation report", "uncertainty result"),
            risks=("model form", "convergence", "uncertainty"),
            evidence=("deterministic", "solver", "physical"),
        ),
        _competency(
            "prototype-experiment",
            "Prototype and experiment design",
            "verification",
            "Design prototypes and controlled experiments with instrumentation and repeatability.",
            ("prototype_and_experiment_design",),
            stages=("prototype", "validation"),
            methods=("prototype", "experiment", "doe", "instrumentation"),
            outputs=("prototype plan", "experiment plan", "test article"),
            risks=("repeatability", "instrumentation", "sample"),
            evidence=("physical",),
        ),
        _competency(
            "verification-claims",
            "Verification, validation, and claim evidence",
            "verification",
            "Bind claims to applicable, current evidence and enforce acceptance and authority.",
            ("verification_validation_and_claim_evidence",),
            stages=("verification", "validation", "release"),
            methods=("criterion-to-evidence", "verification", "validation", "claim"),
            outputs=("evidence record", "verification matrix", "validation report"),
            risks=("evidence", "stale", "acceptance"),
            evidence=("deterministic", "solver", "physical", "visual", "specialist_authority"),
        ),
        _competency(
            "human-maintainability",
            "Human factors and maintainability",
            "lifecycle",
            "Address human capability, access, ergonomics, misuse, service, and maintainability.",
            ("human_factors_and_maintainability",),
            stages=("concept_of_operations", "validation", "sustainment"),
            methods=("human factors", "ergonomic", "maintainability", "service"),
            outputs=("task analysis", "maintenance plan"),
            risks=("ergonomic", "misuse", "maintenance"),
            evidence=("physical", "visual", "specialist_authority"),
        ),
        _competency(
            "cost-schedule-supply",
            "Cost, schedule, supply, and lifecycle planning",
            "lifecycle",
            "Plan cost, schedule, sourcing, obsolescence, production volume, and support.",
            ("cost_schedule_supply_and_lifecycle",),
            stages=("planning", "production", "sustainment"),
            methods=("cost", "schedule", "supply", "make buy", "lifecycle"),
            outputs=("cost estimate", "schedule", "sourcing plan"),
            risks=("cost", "lead time", "supply", "obsolescence"),
            evidence=("deterministic", "estimated", "specialist_authority"),
        ),
        _competency(
            "sustainability-end-life",
            "Sustainability and end of life",
            "lifecycle",
            "Assess resource impacts, repair, reuse, recycling, disposal, and retirement.",
            ("sustainability_and_end_of_life",),
            stages=("concept_design", "sustainment", "retirement"),
            methods=("sustainability", "life cycle assessment", "recycling", "retirement"),
            outputs=("lifecycle assessment", "retirement plan"),
            risks=("environmental", "waste", "disposal"),
            evidence=("deterministic", "estimated", "specialist_authority"),
        ),
        _competency(
            "codes-specialist-authority",
            "Regulatory, codes, and specialist authority",
            "assurance",
            "Identify applicable law, code, standard, certification, and reserved specialist scope.",
            ("regulatory_codes_and_specialist_authority",),
            stages=("requirements", "verification", "release"),
            methods=("code", "standard", "regulatory", "certification", "specialist"),
            outputs=("compliance matrix", "authority approval"),
            risks=("regulatory", "compliance", "specialist"),
            evidence=("specialist_authority",),
        ),
    ),
)


def competency_taxonomy_payload() -> dict[str, Any]:
    """Return the deterministic JSON-ready v1 taxonomy."""

    return DEFAULT_COMPETENCY_TAXONOMY.model_dump(mode="json")


def competency_taxonomy_json() -> str:
    """Return canonical, stable pretty JSON used by the exported contract."""

    return (
        json.dumps(
            competency_taxonomy_payload(),
            indent=2,
            sort_keys=True,
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    )


def export_competency_taxonomy(path: str | Path) -> Path:
    """Write the canonical competency taxonomy to ``path``."""

    target = Path(path)
    target.write_text(competency_taxonomy_json(), encoding="utf-8")
    return target
