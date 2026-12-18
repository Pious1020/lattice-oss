from __future__ import annotations

import json

import pytest

from design_planner import UniversalPlanner
from design_planner.universal_planner import (
    _QUANTITY,
    NormalizedParameterInput,
    ProposedNode,
    ProposedTask,
    UniversalPlanProposal,
    _constraint_observations,
    _constraint_source_context,
    _materialize_revision,
)


HELD_OUT = [
    "Design an origami-inspired deployable antenna hinge.",
    "Develop a two-stage speed reducer with purchased bearings and service access.",
    "Plan a modular machine that locates random components and separates rejects.",
    "Create a removable vehicle accessory subject to road vibration and weather.",
]

RIGHT_ANGLE_BRACKET = (
    "Create a one-piece right-angle mounting bracket with uniform 6 mm thickness. "
    "The horizontal base is 80 mm long by 50 mm wide. The vertical flange rises "
    "60 mm from one 50 mm-wide end of the base and is 50 mm wide. Add two 8 mm "
    "diameter through-holes through the base on its centerline, 50 mm apart and "
    "symmetric about the base center. Add two 8 mm diameter through-holes through "
    "the vertical flange, 30 mm apart horizontally and centered 30 mm above the "
    "base top face."
)
OPEN_TOP_ENCLOSURE = (
    "Create a single-piece open-top rectangular electronics enclosure. The outside "
    "dimensions are 100 mm long, 70 mm wide, and 40 mm high. Use 3 mm wall thickness "
    "and a 3 mm bottom thickness, with a fully open top. Add four internal cylindrical "
    "mounting bosses rising from the inside floor, each 8 mm outside diameter and "
    "8 mm tall above the floor, with a 3 mm diameter blind pilot hole 6 mm deep. "
    "Place the boss axes 10 mm from their two nearest inside walls."
)
FOUR_STROKE_ENGINE = (
    "a single-cylinder four-stroke engine: 86 mm bore, 86 mm stroke, piston, "
    "connecting rod, crankshaft, two poppet valves, camshaft, cylinder head, "
    "crankcase, bearings, and flywheel."
)
TURBOJET_ENGINE = (
    "a single-spool turbojet: 8-stage axial compressor, annular combustor, "
    "2-stage turbine, 400 mm overall diameter, 1200 mm length, with shaft, "
    "bearings, and casing."
)


RADIAL_IMPELLER = (
    "Create a single 12-blade radial impeller. Use a 60 mm outside-diameter by 6 mm "
    "thick back plate, a central hub 20 mm outside diameter and 18 mm tall measured "
    "from the back plate rear face, and an 8 mm diameter through-bore on the axis. "
    "Add exactly 12 straight radial blades on the front face, equally spaced by 30 "
    "degrees. Each blade is 2 mm thick, extends radially from 12 mm to 28 mm radius, "
    "and rises 10 mm above the front face of the back plate."
)

BENCHMARK_PART_BRIEFS = [
    (
        "piston",
        "a piston for an internal combustion engine: 86 mm bore diameter, 3 ring "
        "grooves, a 22 mm wrist pin bore through the skirt, domed crown, machined "
        "from forged aluminium, overall 86 x 86 x 70 mm",
    ),
    (
        "connecting-rod",
        "a connecting rod for an internal combustion engine: 22 mm small-end pin "
        "bore, 48 mm big-end crank bore, 145 mm center-to-center length, I-beam "
        "shank, machined from forged steel, overall 170 x 48 x 22 mm",
    ),
    (
        "crankshaft-throw",
        "a single crankshaft throw: 52 mm main journal diameter, 46 mm rod journal "
        "diameter offset 38 mm from the main axis, 18 mm wide journals and 12 mm "
        "thick counterweights, machined from forged steel, overall 150 x 100 x 70 mm",
    ),
    (
        "camshaft-lobe",
        "a camshaft lobe: 30 mm base-circle diameter, 8 mm valve lift, 24 mm lobe "
        "width, 20 mm shaft bore, asymmetric opening and closing flanks, CNC machined "
        "from hardened steel, overall 46 x 46 x 24 mm",
    ),
    (
        "spur-gear",
        "a spur gear: 32 teeth, module 2 mm, 20 degree pressure angle, 20 mm face "
        "width, 20 mm keyed bore, machined from steel billet, overall 68 x 68 x 20 mm",
    ),
    (
        "bearing-cap",
        "a split main bearing cap: 52 mm semicircular bearing bore, two 12 mm bolt "
        "holes on 86 mm centers, 18 mm cap thickness, filleted outer corners, CNC "
        "machined from cast iron, overall 110 x 70 x 18 mm",
    ),
    (
        "bracket",
        "an L-shaped mounting bracket: 80 mm vertical leg, 60 mm horizontal leg, "
        "8 mm plate thickness, two 10 mm mounting holes in each leg, 8 mm inside "
        "fillet, laser-cut and bent from steel sheet, overall 80 x 60 x 80 mm",
    ),
    (
        "flanged-housing",
        "a flanged cylindrical bearing housing: 62 mm through bore, 100 mm outside "
        "flange diameter, 70 mm body diameter, four 10 mm flange bolt holes on an "
        "85 mm bolt circle, CNC machined from aluminium billet, overall 100 x 100 x 55 mm",
    ),
    (
        "impeller",
        "a closed centrifugal pump impeller: 80 mm outside diameter, 20 mm hub bore, "
        "six backward-swept blades between front and back shrouds, 18 mm axial width, "
        "CNC machined from stainless steel billet, overall 80 x 80 x 18 mm",
    ),
    (
        "intake-manifold-runner",
        "an intake manifold runner: 42 mm circular inlet, 34 mm circular outlet, "
        "smooth 70 degree bend, 3 mm wall thickness, flange pads at both ends, CNC "
        "machined from aluminium billet, overall 180 x 100 x 75 mm",
    ),
    (
        "poppet-valve",
        "an engine poppet valve: 34 mm valve head diameter, 7 mm stem diameter, "
        "105 mm stem length, 45 degree seating face, 3 keeper grooves at the stem "
        "end, CNC machined from stainless steel, overall 34 x 34 x 135 mm",
    ),
    (
        "stepped-shaft",
        "a stepped drive shaft: 25 mm diameter by 45 mm long left journal, 35 mm "
        "diameter by 70 mm long center section, 20 mm diameter by 35 mm long right "
        "journal, 6 mm keyway in the center section, turned and milled from alloy "
        "steel bar, overall 150 x 35 x 35 mm",
    ),
]


@pytest.mark.parametrize("design_request", HELD_OUT)
def test_held_out_nouns_use_same_universal_pipeline(design_request: str) -> None:
    state = UniversalPlanner().plan(design_request, use_model=False)
    assert state.spec.original_user_request == design_request
    assert {node.node_type for node in state.graph.nodes} >= {"project", "assembly", "part", "task"}
    assert state.spec.verification_criteria
    assert all(task.status == "pending" for task in state.spec.tasks)


def test_large_project_is_hierarchical_and_not_family_gated() -> None:
    state = UniversalPlanner().plan(
        "Design a six-degree-of-freedom robotic wrist with actuators, cable routing, joint limits, and serviceable bearings.",
        use_model=False,
    )
    assert {"project", "system", "subsystem", "assembly", "part"} <= {
        node.node_type for node in state.graph.nodes
    }


def test_engine_briefs_no_longer_receive_a_hardcoded_bom_offline() -> None:
    """These three tests used to assert the regex BOMs.

    They asserted that "four-stroke engine" produced exactly 11 parts with 13
    typed interfaces, and that a turbojet brief produced a per-stage rotor/stator
    BOM. That behaviour was REMOVED on 2026-07-29: the regexes capped the product
    at two families and, worse, masked model failures -- when graph authoring
    failed on a four-stroke brief the regex silently substituted the 11-part BOM
    and the run looked successful, which fooled a measurement into scoring 1/4.

    Offline, an engine brief now gets the same honest single-part fallback as any
    other unrecognised request. Multi-part decomposition comes from the model, and
    is covered by the live-path tests. The retired lists survive in
    tests/retired_engine_boms.py as a coverage floor.
    """

    for brief in (FOUR_STROKE_ENGINE, TURBOJET_ENGINE):
        state = UniversalPlanner().plan(
            brief,
            use_model=False,
            created_at="2026-07-28T00:00:00Z",
        )
        parts = [node for node in state.graph.nodes if node.node_type == "part"]
        assert [part.name for part in parts] == ["Custom component"], (
            "an offline engine brief must not receive a synthesised BOM"
        )
        interfaces = [
            node for node in state.graph.nodes if node.node_type == "interface"
        ]
        # One placeholder interface, carrying no invented endpoints.
        assert len(interfaces) == 1


def test_retired_bom_remains_the_coverage_floor_for_the_model() -> None:
    """What the model must beat, kept where it cannot be mistaken for output."""

    from design_planner._retired_engine_boms import _four_stroke_bom, _turbojet_bom

    four_stroke = _four_stroke_bom()
    assert len(four_stroke.components) == 11
    assert len(four_stroke.interfaces) == 13
    # Interfaces were typed and endpoint-bound; that property is worth keeping as
    # the bar for model-authored interfaces.
    for interface in four_stroke.interfaces:
        assert interface.relationship_type
        assert interface.endpoint_a != interface.endpoint_b

    turbojet = _turbojet_bom("a two-stage axial compressor single-spool turbojet")
    stage_pairs = [
        interface
        for interface in turbojet.interfaces
        if interface.relationship_type == "rotor_stator_stage_pair"
    ]
    assert stage_pairs, "the retired turbojet floor should still stage rotor/stator"


def test_mixed_quantities_preserve_original_range_tolerance_and_si() -> None:
    state = UniversalPlanner().plan(
        "Create a fixture 8 to 12 in wide, shaft 0.5 +/- 0.01 in, load at least 2 kN.",
        use_model=False,
    )
    parameters = state.spec.parameters
    assert [parameter.original_value_text for parameter in parameters] == [
        "8 to 12 in",
        "0.5 +/- 0.01 in",
        "at least 2 kN",
    ]
    assert parameters[0].minimum == pytest.approx(0.2032)
    assert parameters[0].maximum == pytest.approx(0.3048)
    assert parameters[1].tolerance is not None
    assert parameters[1].tolerance.upper == pytest.approx(0.000254)
    assert parameters[2].minimum == pytest.approx(2000)

    revised = state.revise_parameter(
        parameters[1].id,
        canonical_value=0.013,
        original_value_text="0.512 in",
        original_units="in",
        canonical_units="m",
        new_revision_id="revision-interface-change",
        actor="user",
        reason="fit interface changed",
        created_at="2026-07-25T01:00:00Z",
    )
    stale_types = {node.name for node in revised.graph.nodes if node.stale}
    assert {"geometry_generation", "geometry_inspection", "requirement_verification"} <= stale_types
    assert "research" not in stale_types


def test_requirements_and_parameters_are_materialized_in_the_design_graph() -> None:
    state = UniversalPlanner().plan(
        "Create an unfamiliar mechanism 75 mm wide with inspectable interfaces.",
        use_model=False,
    )
    nodes_by_type = {
        node_type: [node for node in state.graph.nodes if node.node_type == node_type]
        for node_type in {"requirement", "parameter"}
    }
    assert len(nodes_by_type["requirement"]) == len(state.spec.requirements)
    assert len(nodes_by_type["parameter"]) == len(state.spec.parameters)
    assert {
        reference
        for node in nodes_by_type["requirement"] + nodes_by_type["parameter"]
        for reference in node.record_references
    } == {
        *(requirement.id for requirement in state.spec.requirements),
        *(parameter.id for parameter in state.spec.parameters),
    }
    edge_types = {edge.edge_type for edge in state.graph.edges}
    assert {"implements", "controls", "verified_by"} <= edge_types


def test_fixed_inputs_materialize_byte_identical_state_and_graph() -> None:
    parameters = {
        "overall_z": {"value_si": 0.0508, "unit": "mm", "source_value": 50.8},
        "overall_x": {"value_si": 0.1016, "unit": "mm", "source_value": 101.6},
        "overall_y": {"value_si": 0.0762, "unit": "mm", "source_value": 76.2},
    }
    first = UniversalPlanner().plan(
        "Create a bounded mechanical enclosure.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters=parameters,
    )
    second = UniversalPlanner().plan(
        "Create a bounded mechanical enclosure.",
        use_model=False,
        created_at="2026-07-25T07:34:56-05:00",
        normalized_parameters=dict(reversed(parameters.items())),
    )

    assert first.model_dump_json() == second.model_dump_json()
    assert first.graph.model_dump_json() == second.graph.model_dump_json()


def test_creation_identity_is_bound_into_revision_identity() -> None:
    first = UniversalPlanner().plan(
        "Create a deterministic linkage.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    second = UniversalPlanner().plan(
        "Create a deterministic linkage.",
        use_model=False,
        created_at="2026-07-25T12:34:57Z",
    )

    assert first.spec.revision_id != second.spec.revision_id
    assert first.graph.revision_id == first.spec.revision_id
    assert second.graph.revision_id == second.spec.revision_id


def test_offline_planning_has_truthful_non_model_provenance() -> None:
    state = UniversalPlanner().plan(
        "Create a deterministic fixture 20 mm wide.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    encoded = state.model_dump_json()

    assert state.spec.model_provider is None
    assert state.spec.model_id is None
    assert state.spec.creating_actor == "lattice-universal-planner:deterministic"
    assert "configured" not in encoded
    assert "glm-5.2" not in encoded
    assert "model_proposal" not in encoded
    assert {
        node.provenance.classification.value
        for node in state.graph.nodes
        if node.node_type not in {"requirement", "parameter"}
    } == {"derived_value"}


def test_structured_envelope_axes_preserve_source_units_and_canonical_si() -> None:
    state = UniversalPlanner().plan(
        "Create a generated enclosure from its structured envelope.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters={
            "overall_x": {
                "value_si": 0.1016,
                "unit": "mm",
                "source_value": 101.6,
            },
            "overall_y": {
                "value_si": 0.0762,
                "unit": "mm",
                "source_value": 76.2,
            },
            "overall_z": {
                "value_si": 0.0508,
                "unit": "mm",
                "source_value": 50.8,
            },
        },
    )
    by_symbol = {parameter.symbol: parameter for parameter in state.spec.parameters}

    assert set(by_symbol) == {"overall_x", "overall_y", "overall_z"}
    assert [by_symbol[axis].canonical_value for axis in sorted(by_symbol)] == pytest.approx(
        [0.1016, 0.0762, 0.0508]
    )
    assert all(parameter.canonical_units == "m" for parameter in by_symbol.values())
    assert [by_symbol[axis].original_value_text for axis in sorted(by_symbol)] == [
        "101.6 mm",
        "76.2 mm",
        "50.8 mm",
    ]
    graph_parameter_ids = {
        reference
        for node in state.graph.nodes
        if node.node_type == "parameter"
        for reference in node.record_references
    }
    assert {parameter.id for parameter in by_symbol.values()} <= graph_parameter_ids


def test_offline_requirements_are_stable_explicit_source_clauses() -> None:
    request = (
        "Design a compact linkage with a removable cover, sealed bearings, "
        "and service access; withstand 2 kN."
    )
    first = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    second = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    assert [
        (requirement.original_wording, requirement.normalized_wording)
        for requirement in first.spec.requirements
    ] == [
        ("Design a compact linkage", "Design a compact linkage"),
        ("a removable cover", "Provide a removable cover"),
        ("sealed bearings", "Provide sealed bearings"),
        ("service access", "Provide service access"),
        ("withstand 2 kN", "withstand 2 kN"),
    ]
    assert [requirement.id for requirement in first.spec.requirements] == [
        requirement.id for requirement in second.spec.requirements
    ]
    assert first.state_hash == second.state_hash
    assert first.spec.requirements[-1].quantity_references == [first.spec.parameters[0].id]


def test_offline_requirement_decomposition_preserves_decimal_quantities() -> None:
    state = UniversalPlanner().plan(
        "Create a solid with an overall envelope 101.6 x 76.2 x 50.8 mm. "
        "The wall thickness must be 2.5 mm.",
        use_model=False,
        created_at="2026-07-26T00:00:00Z",
    )

    assert [requirement.original_wording for requirement in state.spec.requirements] == [
        "Create a solid",
        "an overall envelope 101.6 x 76.2 x 50.8 mm",
        "The wall thickness must be 2.5 mm",
    ]


def test_unquantified_language_is_an_open_question_without_a_default() -> None:
    state = UniversalPlanner().plan(
        "Design a compact, lightweight fixture with easy service access.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    questions = state.spec.unresolved_questions
    assert len(state.spec.unresolved_questions) == 3
    assert set(
        question.smallest_useful_question for question in state.spec.unresolved_questions
    ) == {
        'What measurable threshold defines "compact"?',
        'What measurable threshold defines "lightweight"?',
        'What measurable threshold defines "easy"?',
    }
    assert {question.conflict_type for question in questions} == {"unquantified_requirement"}
    assert all(question.status == "open" for question in questions)
    assert all(question.resolution is None for question in questions)
    assert all(question.reversible_default_available is False for question in questions)


def test_conflicting_envelope_limits_are_preserved_and_blocked() -> None:
    state = UniversalPlanner().plan(
        "Create an enclosure at least 120 mm wide and at most 80 mm wide.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    conflict = next(
        record
        for record in state.spec.conflicts
        if record.conflict_type == "conflicting_envelope_constraints"
    )
    assert conflict.summary == "overall_x constraints have no overlapping feasible value."
    assert conflict.resolution is None
    assert conflict.reversible_default_available is False
    assert {parameter.id for parameter in state.spec.parameters} <= set(conflict.fact_ids)
    assert all(conflict.id in requirement.conflict_ids for requirement in state.spec.requirements)


@pytest.mark.parametrize(
    "design_request",
    [RIGHT_ANGLE_BRACKET, OPEN_TOP_ENCLOSURE, RADIAL_IMPELLER],
    ids=["right-angle-bracket", "open-top-enclosure", "radial-impeller"],
)
def test_dimensions_on_distinct_features_do_not_create_global_conflicts(
    design_request: str,
) -> None:
    state = UniversalPlanner().plan(
        design_request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    assert not any(
        conflict.conflict_type == "conflicting_envelope_constraints"
        for conflict in state.spec.conflicts
    )


@pytest.mark.parametrize(
    ("brief_id", "design_request"),
    BENCHMARK_PART_BRIEFS,
    ids=[brief_id for brief_id, _brief in BENCHMARK_PART_BRIEFS],
)
def test_benchmark_part_briefs_have_fully_classified_dimensions(
    brief_id: str,
    design_request: str,
) -> None:
    state = UniversalPlanner().plan(
        design_request,
        use_model=False,
        created_at="2026-07-29T00:00:00Z",
    )

    assert state.spec.conflicts == [], brief_id
    assert state.spec.unresolved_questions == [], brief_id


def test_benchmark_qualified_features_keep_distinct_scopes() -> None:
    briefs = dict(BENCHMARK_PART_BRIEFS)
    expected = {
        "connecting-rod": {
            ("22 mm", "diameter", "feature:small_end_pin_bore"),
            ("48 mm", "diameter", "feature:big_end_crank_bore"),
            (
                "145 mm",
                "center_distance",
                "relation:small_end_pin_bore.big_end_crank_bore",
            ),
        },
        "stepped-shaft": {
            ("25 mm", "diameter", "feature:left_journal"),
            ("45 mm", "length", "feature:left_journal"),
            ("35 mm", "diameter", "feature:center_section"),
            ("70 mm", "length", "feature:center_section"),
            ("20 mm", "diameter", "feature:right_journal"),
            ("35 mm", "length", "feature:right_journal"),
            ("6 mm", "width", "feature:center_section.keyway"),
        },
    }

    for brief_id, expected_observations in expected.items():
        request = briefs[brief_id]
        state = UniversalPlanner().plan(request, use_model=False)
        actual = {
            (item.source_text, item.key, item.scope)
            for item in _constraint_observations(request, state.spec.parameters, ())
        }
        assert expected_observations <= actual


def test_benchmark_missing_mechanical_roles_are_classified() -> None:
    briefs = dict(BENCHMARK_PART_BRIEFS)
    expected = {
        "camshaft-lobe": {
            ("8 mm", "lift", "feature:valve_lift"),
            ("20 mm", "diameter", "feature:shaft.bore"),
        },
        "spur-gear": {("2 mm", "module", "feature:module")},
        "bearing-cap": {("86 mm", "center_distance", "relation:bore.hole")},
        "bracket": {
            ("80 mm", "length", "feature:vertical_leg"),
            ("60 mm", "length", "feature:horizontal_leg"),
        },
        "flanged-housing": {
            ("10 mm", "diameter", "feature:flange.hole"),
            ("85 mm", "bolt_circle_diameter", "feature:bolt_circle"),
        },
        "impeller": {("20 mm", "diameter", "feature:hub.bore")},
        "intake-manifold-runner": {
            ("42 mm", "diameter", "feature:circular_inlet"),
            ("34 mm", "diameter", "feature:circular_outlet"),
        },
    }

    for brief_id, expected_observations in expected.items():
        request = briefs[brief_id]
        state = UniversalPlanner().plan(request, use_model=False)
        actual = {
            (item.source_text, item.key, item.scope)
            for item in _constraint_observations(request, state.spec.parameters, ())
        }
        assert expected_observations <= actual


def test_repeated_overall_triplet_values_map_by_position() -> None:
    briefs = dict(BENCHMARK_PART_BRIEFS)
    for brief_id, expected_terminal_value in (
        ("bracket", "80 mm"),
        ("stepped-shaft", "35 mm"),
    ):
        request = briefs[brief_id]
        state = UniversalPlanner().plan(request, use_model=False)
        observations = _constraint_observations(request, state.spec.parameters, ())

        assert (expected_terminal_value, "overall_z", "overall") in {
            (item.source_text, item.key, item.scope) for item in observations
        }


def test_distinct_unqualified_bore_mentions_do_not_imply_one_feature() -> None:
    request = "Create a plate with a 12 mm bore and a separate 20 mm bore."
    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-29T00:00:00Z",
    )
    observations = _constraint_observations(request, state.spec.parameters, ())

    assert [(item.key, item.scope) for item in observations] == [
        ("diameter", "feature:plate.bore_1"),
        ("diameter", "feature:plate.bore_2"),
    ]
    assert not any(
        item.conflict_type == "conflicting_envelope_constraints" for item in state.spec.conflicts
    )


def test_qualified_bores_keep_distinct_instance_scopes_and_center_distance() -> None:
    request = (
        "Create a connecting rod with a 52 mm diameter big-end bore, "
        "a 22 mm diameter small-end bore, and 145 mm center-to-center distance."
    )
    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(request, state.spec.parameters, ())

    assert [(item.key, item.scope) for item in observations] == [
        ("diameter", "feature:big_end_bore"),
        ("diameter", "feature:small_end_bore"),
        (
            "center_distance",
            "relation:big_end_bore.small_end_bore",
        ),
    ]
    assert not any(
        conflict.conflict_type == "conflicting_envelope_constraints"
        for conflict in state.spec.conflicts
    )


def test_hole_like_subject_implies_diameter_only_without_explicit_role() -> None:
    request = (
        "Create a piston with an 86 mm bore diameter and a 22 mm wrist pin bore "
        "through the skirt, overall 86 x 86 x 70 mm."
    )
    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(request, state.spec.parameters, ())

    wrist_pin = next(item for item in observations if item.source_text == "22 mm")
    assert (wrist_pin.key, wrist_pin.scope) == (
        "diameter",
        "feature:wrist_pin_bore",
    )
    assert not any(
        item.conflict_type == "unclassified_dimension_requirement" and "22 mm" in item.summary
        for item in state.spec.unresolved_questions
    )


def test_explicit_bore_depth_wins_over_implied_diameter() -> None:
    request = "Create a plate with a 22 mm deep bore."
    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observation = _constraint_observations(request, state.spec.parameters, ())[0]

    assert observation.key == "depth"
    assert observation.key != "diameter"


@pytest.mark.parametrize(
    ("design_request", "expected_key"),
    [
        ("Create a plate with a 30 mm counterbore.", "diameter"),
        ("Create a plate with a 30 mm fillet.", "radius"),
        ("Create a plate with a 30 mm radius fillet.", "radius"),
    ],
)
def test_implicit_standard_feature_roles_are_narrow(
    design_request: str,
    expected_key: str,
) -> None:
    state = UniversalPlanner().plan(
        design_request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observation = _constraint_observations(
        design_request,
        state.spec.parameters,
        (),
    )[0]

    assert observation.key == expected_key


def test_no_comma_connecting_rod_brief_uses_nearest_qualified_bore() -> None:
    request = (
        "Create a one-piece connecting rod with 145 mm center-to-center distance "
        "between a 52 mm diameter big-end bore and a 22 mm diameter small-end bore."
    )
    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(request, state.spec.parameters, ())

    assert [(item.source_text, item.key, item.scope) for item in observations] == [
        (
            "145 mm",
            "center_distance",
            "relation:big_end_bore.small_end_bore",
        ),
        ("52 mm", "diameter", "feature:big_end_bore"),
        ("22 mm", "diameter", "feature:small_end_bore"),
    ]
    assert not any(
        conflict.conflict_type == "conflicting_envelope_constraints"
        for conflict in state.spec.conflicts
    )


def test_conjunction_penalty_handles_subject_before_dimension_wording() -> None:
    request = (
        "Create a connecting rod whose big-end bore diameter is 52 mm and whose "
        "small-end bore diameter is 22 mm with 145 mm center-to-center distance."
    )
    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(request, state.spec.parameters, ())

    assert [(item.key, item.scope) for item in observations] == [
        ("diameter", "feature:big_end_bore"),
        ("diameter", "feature:small_end_bore"),
        (
            "center_distance",
            "relation:big_end_bore.small_end_bore",
        ),
    ]
    assert not any(
        conflict.conflict_type == "conflicting_envelope_constraints"
        for conflict in state.spec.conflicts
    )


def test_two_constraints_on_the_same_bore_still_conflict() -> None:
    state = UniversalPlanner().plan(
        "Create a bore with diameter at least 52 mm and diameter at most 22 mm.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    conflict = next(
        item
        for item in state.spec.conflicts
        if item.conflict_type == "conflicting_envelope_constraints"
    )
    assert conflict.summary == "diameter constraints have no overlapping feasible value."


def test_unclassified_dimension_surfaces_as_an_open_question() -> None:
    state = UniversalPlanner().plan(
        "Create a bracket with a 7 mm gasket allowance.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    question = next(
        item
        for item in state.spec.unresolved_questions
        if item.conflict_type == "unclassified_dimension_requirement"
    )
    assert question.summary == 'Dimensional requirement "7 mm" has no classified role.'
    assert question.smallest_useful_question == (
        'Which feature and dimension does "Create a bracket with a 7 mm gasket allowance" constrain?'
    )


def test_word_form_imperial_dimension_surfaces_instead_of_disappearing() -> None:
    state = UniversalPlanner().plan(
        "Create a shaft with a zero point five inch hex bore.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    assert state.spec.parameters == []
    question = next(
        item
        for item in state.spec.unresolved_questions
        if item.conflict_type == "unclassified_dimension_requirement"
    )
    assert question.summary == (
        'Dimensional requirement "zero point five inch" is not numerically parsed.'
    )
    assert question.smallest_useful_question == (
        'What numeric value and feature should replace "zero point five inch"?'
    )


@pytest.mark.parametrize(
    ("design_request", "source_text"),
    [
        (
            "Create a solid with overall envelope 101.6 x 76.2 x 50.8 mm.",
            "50.8 mm",
        ),
        (
            "Create a solid with overall envelope 4 x 3 x 2 in.",
            "2 in",
        ),
    ],
)
def test_overall_triplet_terminal_dimension_keeps_an_overall_role(
    design_request: str,
    source_text: str,
) -> None:
    state = UniversalPlanner().plan(
        design_request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(
        design_request,
        state.spec.parameters,
        (),
    )

    assert [(item.source_text, item.key, item.scope) for item in observations] == [
        (source_text, "overall_z", "overall")
    ]
    assert not any(
        item.conflict_type == "unclassified_dimension_requirement"
        for item in state.spec.unresolved_questions
    )


def test_ambiguous_root_sentence_keeps_feature_widths_local() -> None:
    request = "Create a bracket with a base 50 mm wide and a flange 60 mm wide."
    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(request, state.spec.parameters, ())

    assert [(item.key, item.scope) for item in observations] == [
        ("width", "feature:base"),
        ("width", "feature:flange"),
    ]
    assert not any(
        conflict.conflict_type == "conflicting_envelope_constraints"
        for conflict in state.spec.conflicts
    )


def test_bracket_rise_and_hole_planes_keep_their_feature_subjects() -> None:
    state = UniversalPlanner().plan(
        RIGHT_ANGLE_BRACKET,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(
        RIGHT_ANGLE_BRACKET,
        state.spec.parameters,
        (),
    )

    rise = next(observation for observation in observations if observation.source_text == "60 mm")
    assert (rise.key, rise.scope) == ("height", "feature:flange")
    hole_scopes = {
        observation.scope
        for observation in observations
        if observation.key == "diameter" and observation.source_text == "8 mm"
    }
    assert hole_scopes == {"feature:base.hole", "feature:flange.hole"}


def test_blind_hole_depth_stays_local_to_the_pilot_hole() -> None:
    state = UniversalPlanner().plan(
        OPEN_TOP_ENCLOSURE,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(
        OPEN_TOP_ENCLOSURE,
        state.spec.parameters,
        (),
    )

    depth = next(observation for observation in observations if observation.source_text == "6 mm")
    assert (depth.key, depth.scope, depth.lower, depth.upper) == (
        "depth",
        "feature:pilot_hole",
        pytest.approx(0.006),
        pytest.approx(0.006),
    )
    diameters = {
        observation.source_text: observation.scope
        for observation in observations
        if observation.key == "diameter"
    }
    assert diameters == {
        "8 mm": "feature:boss",
        "3 mm": "feature:pilot_hole",
    }


def test_unit_bearing_radial_span_is_one_bounded_blade_observation() -> None:
    state = UniversalPlanner().plan(
        RADIAL_IMPELLER,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    observations = _constraint_observations(
        RADIAL_IMPELLER,
        state.spec.parameters,
        (),
    )

    radial = [observation for observation in observations if observation.key == "radius"]
    assert len(radial) == 1
    assert radial[0].source_text == "12 mm to 28 mm"
    assert radial[0].scope == "feature:blade"
    assert radial[0].lower == pytest.approx(0.012)
    assert radial[0].upper == pytest.approx(0.028)
    parameter = next(
        parameter
        for parameter in state.spec.parameters
        if parameter.original_value_text == "12 mm to 28 mm"
    )
    assert parameter.minimum == pytest.approx(0.012)
    assert parameter.maximum == pytest.approx(0.028)


def test_structured_and_text_envelopes_conflict_without_overwriting_either() -> None:
    state = UniversalPlanner().plan(
        "Create an enclosure 100 mm wide.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters={
            "overall_x": {
                "value_si": 0.12,
                "unit": "mm",
                "source_value": 120,
            }
        },
    )

    assert [parameter.canonical_value for parameter in state.spec.parameters] == [
        pytest.approx(0.1),
        pytest.approx(0.12),
    ]
    conflict = next(
        record
        for record in state.spec.conflicts
        if record.conflict_type == "conflicting_envelope_constraints"
    )
    assert conflict.resolution is None
    assert {parameter.id for parameter in state.spec.parameters} <= set(conflict.fact_ids)


@pytest.mark.parametrize(
    ("design_request", "expected_summary"),
    [
        (
            "Create a panel -5 mm thick.",
            "thickness contains a non-positive physical dimension.",
        ),
        (
            "Create a plate 20 to 10 mm wide.",
            "overall_x range has a lower endpoint greater than its upper endpoint.",
        ),
    ],
)
def test_obviously_impossible_dimensions_are_durable_open_conflicts(
    design_request: str,
    expected_summary: str,
) -> None:
    state = UniversalPlanner().plan(
        design_request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    assert any(
        conflict.summary == expected_summary
        and conflict.conflict_type == "physically_impossible_constraint"
        and conflict.resolution is None
        for conflict in state.spec.conflicts
    )
    assert state.spec.parameters[0].original_value_text in design_request


_RAW_PLANNER_FAILURE_BRIEFS = {
    "bolt-circle-mounting-plate": (
        "A circular equipment mounting plate with a 120 mm outside diameter, 50 mm "
        "central through bore, six 9 mm through holes equally spaced on a 92 mm bolt "
        "circle, and 2 mm chamfers on both outside edges; machined from mild steel; "
        "overall 120 x 120 x 10 mm."
    ),
    "comb-cable-guide": (
        "A one-piece comb cable guide with an 80 x 24 x 6 mm base, four 6 mm wide "
        "vertical fingers rising 28 mm above the base, three open-top 14 mm wide cable "
        "slots between the fingers, rounded 3 mm finger tips, and two 5 mm mounting holes "
        "through the base; moulded nylon; overall 80 x 24 x 34 mm."
    ),
    "gearbox-housing": (
        "A one-piece open-top gearbox housing with 8 mm walls, a 10 mm floor, two "
        "aligned 42 mm bearing bores through the opposite end walls, four 8 mm base "
        "mounting holes, and 6 mm outer edge fillets; cast aluminium then machined; "
        "overall 140 x 100 x 85 mm."
    ),
    "keyed-stepped-shaft": (
        "A coaxial stepped drive shaft with a 25 mm diameter by 45 mm left journal, "
        "35 mm diameter by 70 mm centre section, 20 mm diameter by 35 mm right journal, "
        "and a 6 mm wide axial keyway in the centre section; turned and milled from alloy "
        "steel; overall 150 x 35 x 35 mm."
    ),
    "pillow-bearing-block": (
        "A one-piece pillow bearing block with a 120 x 50 x 12 mm base, two 10 mm base "
        "mounting holes on 90 mm centres, a central vertical bearing boss 60 mm outside "
        "diameter and 30 mm thick, and a 30 mm horizontal through bore; cast iron; "
        "overall 120 x 50 x 72 mm."
    ),
    "robot-chassis-plate": (
        "A flat robot chassis plate, 240 x 180 x 4 mm, with 15 mm corner radii, four "
        "6 mm wheel-module mounting holes near each long edge, a central 80 x 50 mm "
        "rectangular electronics access cutout with 8 mm corner radii, and six 4 mm "
        "controller mounting holes; laser-cut from aluminium sheet; overall "
        "240 x 180 x 4 mm."
    ),
    "timing-pulley": (
        "A timing-belt pulley with 36 evenly spaced axial tooth grooves around a 60 mm "
        "outside tooth diameter, a 16 mm through bore with a 5 mm keyway, 20 mm toothed "
        "face width, and two 2 mm thick retaining flanges of 64 mm diameter; machined "
        "from aluminium; overall 64 x 64 x 24 mm."
    ),
}

_RAW_FAILURE_ASSIGNMENTS = {
    ("and 2 mm chamfers on both outside edges", "2 mm"): ("outside-chamfers", "size"),
    ("A one-piece comb cable guide with an 80 x 24 x 6 mm base", "6 mm"): (
        "base",
        "thickness",
    ),
    ("four 6 mm wide vertical fingers rising 28 mm above the base", "6 mm"): (
        "vertical-fingers",
        "width",
    ),
    ("four 6 mm wide vertical fingers rising 28 mm above the base", "28 mm"): (
        "vertical-fingers",
        "height",
    ),
    ("three open-top 14 mm wide cable slots between the fingers", "14 mm"): (
        "cable-slots",
        "width",
    ),
    ("rounded 3 mm finger tips", "3 mm"): ("finger-tips", "radius"),
    ("A one-piece open-top gearbox housing with 8 mm walls", "8 mm"): (
        "housing-walls",
        "thickness",
    ),
    ("a 10 mm floor", "10 mm"): ("housing-floor", "thickness"),
    ("A coaxial stepped drive shaft with a 25 mm diameter by 45 mm left journal", "25 mm"): (
        "left-journal",
        "diameter",
    ),
    ("A coaxial stepped drive shaft with a 25 mm diameter by 45 mm left journal", "45 mm"): (
        "left-journal",
        "length",
    ),
    ("35 mm diameter by 70 mm centre section", "35 mm"): ("centre-section", "diameter"),
    ("35 mm diameter by 70 mm centre section", "70 mm"): ("centre-section", "length"),
    ("20 mm diameter by 35 mm right journal", "20 mm"): ("right-journal", "diameter"),
    ("20 mm diameter by 35 mm right journal", "35 mm"): ("right-journal", "length"),
    ("and a 6 mm wide axial keyway in the centre section", "6 mm"): (
        "centre-keyway",
        "width",
    ),
    ("A one-piece pillow bearing block with a 120 x 50 x 12 mm base", "12 mm"): (
        "base",
        "thickness",
    ),
    ("240 x 180 x 4 mm", "4 mm"): ("chassis-plate", "thickness"),
    ("with 15 mm corner radii", "15 mm"): ("chassis-corners", "radius"),
    (
        "a central 80 x 50 mm rectangular electronics access cutout with 8 mm corner radii",
        "50 mm",
    ): ("electronics-cutout", "width"),
    (
        "a central 80 x 50 mm rectangular electronics access cutout with 8 mm corner radii",
        "8 mm",
    ): ("electronics-cutout-corners", "radius"),
    ("a 16 mm through bore with a 5 mm keyway", "5 mm"): ("keyway", "width"),
    ("20 mm toothed face width", "20 mm"): ("toothed-face", "width"),
    ("and two 2 mm thick retaining flanges of 64 mm diameter", "2 mm"): (
        "retaining-flanges",
        "thickness",
    ),
    ("and two 2 mm thick retaining flanges of 64 mm diameter", "64 mm"): (
        "retaining-flanges",
        "diameter",
    ),
}


class _CitedDimensionModel:
    def __init__(self, request: str) -> None:
        assignments = []
        for index, match in enumerate(_QUANTITY.finditer(request), start=1):
            quantity_text = match.group(0).strip()
            source_context = _constraint_source_context(request, match)
            evidence_text = source_context
            if request.count(evidence_text) != 1 or evidence_text.count(quantity_text) != 1:
                quantity_start = match.start() + len(match.group(0)) - len(match.group(0).lstrip())
                evidence_text = request[
                    max(0, quantity_start - 24) : min(
                        len(request),
                        quantity_start + len(quantity_text) + 24,
                    )
                ]
            feature_id, role = _RAW_FAILURE_ASSIGNMENTS.get(
                (source_context, quantity_text),
                (f"cited-feature-{index}", "cited-dimension"),
            )
            assignments.append(
                {
                    "quantity_text": quantity_text,
                    "evidence_text": evidence_text,
                    "feature_id": feature_id,
                    "role": role,
                }
            )
        self.output = {
            "summary": "cited feature and dimension classification",
            "nodes": [
                {"key": "project", "node_type": "project", "name": "Project"},
                {
                    "key": "part",
                    "node_type": "part",
                    "name": "Part",
                    "parent_key": "project",
                },
            ],
            "requirements": [request],
            "tasks": [
                {
                    "key": "verify",
                    "task_type": "requirement_verification",
                    "target_node_keys": ["project"],
                    "method": "cited verification",
                }
            ],
            "dimension_assignments": assignments,
            "next_action": "author geometry",
        }

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        if "HOST TARGETS:" in prompt:
            targets_text = prompt.split("HOST TARGETS:\n", 1)[1]
            targets, _end = json.JSONDecoder().raw_decode(targets_text)
            assignments = self.output["dimension_assignments"]
            if len(assignments) == len(targets):
                assignments = [
                    {
                        **assignment,
                        "quantity_text": target["quantity_text"],
                        "evidence_text": target["evidence_text"],
                    }
                    for assignment, target in zip(assignments, targets, strict=True)
                ]
            return json.dumps({"dimension_assignments": assignments}), 1, 1
        return json.dumps(self.output), 1, 1


@pytest.mark.parametrize(
    ("brief_id", "design_request"),
    _RAW_PLANNER_FAILURE_BRIEFS.items(),
    ids=_RAW_PLANNER_FAILURE_BRIEFS,
)
def test_cited_model_dimension_assignments_clear_raw_planner_failures(
    brief_id: str,
    design_request: str,
) -> None:
    state = UniversalPlanner(model=_CitedDimensionModel(design_request)).plan(
        design_request,
        created_at="2026-07-29T00:00:00Z",
    )

    assert state.spec.conflicts == [], brief_id
    assert state.spec.unresolved_questions == [], brief_id
    assert state.spec.creating_actor == "lattice-universal-planner"


def test_model_dimension_assignment_requires_exact_evidence_and_completeness() -> None:
    request = "Create a rotor with a 12 mm bore and 30 mm outside diameter."
    model = _CitedDimensionModel(request)
    model.output["dimension_assignments"] = [
        {
            "quantity_text": "12 mm",
            "evidence_text": "invented 12 mm bore evidence",
            "feature_id": "bore",
            "role": "diameter",
        }
    ]

    state = UniversalPlanner(model=model).plan(request)

    assert state.spec.creating_actor == "lattice-universal-planner"
    assert len(state.spec.unresolved_questions) == 2
    assert all(
        "model assignment failed exact-evidence or completeness validation" in item.summary
        for item in state.spec.unresolved_questions
    )


def test_model_can_refuse_ambiguous_dimension_without_guessing() -> None:
    request = "Create a bracket with a 7 mm allowance."
    model = _CitedDimensionModel(request)
    model.output["dimension_assignments"] = [
        {
            "quantity_text": "7 mm",
            "evidence_text": "Create a bracket with a 7 mm allowance",
            "unresolved_reason": "the brief does not identify the affected feature or direction",
        }
    ]

    state = UniversalPlanner(model=model).plan(request)

    question = next(
        item
        for item in state.spec.unresolved_questions
        if item.conflict_type == "unclassified_dimension_requirement"
    )
    assert "does not identify the affected feature or direction" in question.summary
    assert state.spec.creating_actor == "lattice-universal-planner"


class _MalformedThenValid:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        self.calls += 1
        if self.calls == 1:
            return '{"unknown": true}', 1, 1
        return (
            json.dumps(
                {
                    "summary": "unfamiliar noun accepted",
                    "nodes": [
                        {"key": "project", "node_type": "project", "name": "Novel"},
                        {
                            "key": "assembly",
                            "node_type": "assembly",
                            "name": "Assembly",
                            "parent_key": "project",
                        },
                        {
                            "key": "part",
                            "node_type": "part",
                            "name": "Part",
                            "parent_key": "assembly",
                        },
                    ],
                    "requirements": ["Must work"],
                    "tasks": [
                        {
                            "key": "verify",
                            "task_type": "requirement_verification",
                            "target_node_keys": ["project"],
                            "method": "test",
                        }
                    ],
                    "next_action": "verify",
                }
            ),
            1,
            1,
        )


def test_structured_output_is_repaired_once_before_state_mutation() -> None:
    model = _MalformedThenValid()
    state = UniversalPlanner(model=model).plan("Design a flibbertigibbet")
    assert model.calls == 2
    assert state.spec.normalized_engineering_intent == "unfamiliar noun accepted"


# --- Refusal must rest on evidence, never on an unfamiliar word ----------------
#
# Two production refusals motivated everything below. A "Cylinder Head Gasket"
# died on "The planner identified a required user decision", and a "Crankshaft
# Main Lower Bearing Shell" on 'Dimensional requirement "50 mm" has no classified
# role' -- for a brief the HOST had written itself, from an envelope the HOST had
# derived. Both refusals were about vocabulary. Neither was about evidence.


def _host_envelope(*size_mm: float) -> dict[str, dict[str, object]]:
    """The structured parameters production actually sends.

    Spelled with the unit suffix, exactly as
    ``GeneratedCadExecutor._canonical_state_for_request`` spells them. The older
    tests in this file pass ``overall_x``, a symbol no caller ever sends, which is
    why an exact-name lookup could miss every real call and still look covered.
    """

    return {
        f"overall_{axis}_mm": {
            "source_value": float(value),
            "unit": "mm",
            "value_si": float(value) / 1_000.0,
        }
        for axis, value in zip("xyz", size_mm, strict=True)
    }


def _blocking(state) -> list:
    return [
        record
        for record in [*state.spec.conflicts, *state.spec.unresolved_questions]
        if record.blocking
    ]


@pytest.mark.parametrize(
    "subject",
    ["gasket", "bearing shell", "bracket", "shim", "flibbertigibbet"],
)
def test_unfamiliar_noun_with_plain_dimensions_plans_without_refusal(subject: str) -> None:
    request = f"a {subject}, 50 mm by 25 mm by 2 mm; machined; overall 50 x 25 x 2 mm."

    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters=_host_envelope(50, 25, 2),
    )

    assert _blocking(state) == []


def test_host_declared_envelope_classifies_through_its_unit_suffixed_symbol() -> None:
    state = UniversalPlanner().plan(
        "Create a bounded enclosure.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters=_host_envelope(101.6, 76.2, 50.8),
    )

    observations = _constraint_observations(
        "Create a bounded enclosure.",
        state.spec.parameters,
        tuple(
            (symbol, NormalizedParameterInput.model_validate(value))
            for symbol, value in sorted(_host_envelope(101.6, 76.2, 50.8).items())
        ),
    )

    assert {observation.key for observation in observations} == {
        "overall_x",
        "overall_y",
        "overall_z",
    }


def test_quantity_matching_a_host_declared_value_takes_the_hosts_role() -> None:
    request = "a bearing shell, 50 mm by 25 mm by 2 mm; turned; overall 50 x 25 x 2 mm."

    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters=_host_envelope(50, 25, 2),
    )

    # Nothing was guessed from the words "bearing shell": each magnitude in the
    # brief is one the host itself declared, so its role is read off that
    # declaration rather than off the noun beside it.
    assert not any(
        record.conflict_type == "unclassified_dimension_requirement"
        for record in state.spec.unresolved_questions
    )


def test_repeated_host_axis_values_do_not_manufacture_an_envelope_conflict() -> None:
    """A square part must not read as a contradiction.

    Two declared axes of equal magnitude both match the same quantity, and the two
    routes to SI (unit normalizer vs. the host's own division) differ in the last
    bit. Comparing those with a bare `<=` reported 86 mm as incompatible with
    86 mm.
    """

    state = UniversalPlanner().plan(
        "a rotor, 86 mm by 86 mm by 70 mm; turned; overall 86 x 86 x 70 mm.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters=_host_envelope(86, 86, 70),
    )

    assert _blocking(state) == []


def test_unclassified_dimension_is_recorded_but_does_not_refuse_the_part() -> None:
    request = "Create a bracket with a 7 mm gasket allowance."

    state = UniversalPlanner().plan(
        request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    question = next(
        item
        for item in state.spec.unresolved_questions
        if item.conflict_type == "unclassified_dimension_requirement"
    )
    assert question.summary == 'Dimensional requirement "7 mm" has no classified role.'
    # Declared, so it stays auditable...
    assert question.blocking is False
    assert question.blocked_node_ids == []
    assert _blocking(state) == []
    # ...but proven by nothing. It yields no constraint observation, so it takes
    # part in no feasibility check and can back no claim, while the clause that
    # carries it stays mandatory and must still earn measured evidence downstream.
    assert _constraint_observations(request, state.spec.parameters, ()) == []
    assert all(requirement.mandatory for requirement in state.spec.requirements)


@pytest.mark.parametrize(
    ("design_request", "conflict_type"),
    [
        (
            "Create a lightweight gasket 50 mm by 25 mm by 2 mm.",
            "unquantified_requirement",
        ),
        (
            "Create a gasket at least 120 mm wide and at most 80 mm wide.",
            "conflicting_envelope_constraints",
        ),
        (
            "Create a gasket -5 mm thick.",
            "physically_impossible_constraint",
        ),
        (
            "Create a gasket with a zero point five inch hex bore.",
            "unclassified_dimension_requirement",
        ),
        (
            "Create a gasket approximately 50 mm wide.",
            "unquantified_tolerance",
        ),
    ],
)
def test_claims_nothing_could_prove_still_refuse_the_part(
    design_request: str,
    conflict_type: str,
) -> None:
    state = UniversalPlanner().plan(
        design_request,
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    record = next(
        item
        for item in [*state.spec.conflicts, *state.spec.unresolved_questions]
        if item.conflict_type == conflict_type
    )
    assert record.blocking is True
    assert record in _blocking(state)


def test_model_refusing_to_classify_a_dimension_still_refuses_the_part() -> None:
    """The classifier declining is evidence; the host's word list failing is not."""

    request = "Create a gasket with a 7 mm allowance."
    model = _CitedDimensionModel(request)
    model.output["dimension_assignments"] = [
        {
            "quantity_text": "7 mm",
            "evidence_text": "Create a gasket with a 7 mm allowance",
            "unresolved_reason": "the brief does not identify the affected feature or direction",
        }
    ]

    state = UniversalPlanner(model=model).plan(request, created_at="2026-07-25T12:34:56Z")

    question = next(
        item
        for item in state.spec.unresolved_questions
        if item.conflict_type == "unclassified_dimension_requirement"
    )
    assert question.blocking is True


def test_planner_question_does_not_refuse_a_part_the_host_can_already_size() -> None:
    request = "a gasket, 50 mm by 25 mm by 2 mm; machined; overall 50 x 25 x 2 mm."
    model = _CitedDimensionModel(request)
    model.output["blocking_questions"] = ["Which sealing material should be used?"]

    state = UniversalPlanner(model=model).plan(
        request,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters=_host_envelope(50, 25, 2),
    )

    question = next(
        item for item in state.spec.unresolved_questions if item.conflict_type == "planner_question"
    )
    # Preserved verbatim, so the decision is never silently assumed away...
    assert question.smallest_useful_question == "Which sealing material should be used?"
    # ...but a model's opinion that a decision is needed is a proposal, not
    # evidence, and the host already holds the envelope authoring needs.
    assert question.blocking is False
    assert _blocking(state) == []


def test_planner_question_still_refuses_when_the_host_cannot_size_the_part() -> None:
    request = "Design a gasket."
    model = _CitedDimensionModel(request)
    model.output["blocking_questions"] = ["What overall size should the part be?"]

    state = UniversalPlanner(model=model).plan(request, created_at="2026-07-25T12:34:56Z")

    question = next(
        item for item in state.spec.unresolved_questions if item.conflict_type == "planner_question"
    )
    assert question.blocking is True


def test_host_declaration_answers_a_dimension_the_model_would_not_classify() -> None:
    """The model's refusal is decisive only where the host declared nothing.

    A generated part brief is composed by the host from an envelope the host
    derived, so "I cannot tell what this 50 mm is" is a question the host can
    answer from its own record rather than a reason to refuse the part.
    """

    request = "a gasket, 50 mm by 25 mm by 2 mm; machined; overall 50 x 25 x 2 mm."
    model = _CitedDimensionModel(request)
    model.output["dimension_assignments"] = [
        {
            **assignment,
            "feature_id": None,
            "role": None,
            "unresolved_reason": "the brief does not identify the affected feature",
        }
        for assignment in model.output["dimension_assignments"]
    ]

    state = UniversalPlanner(model=model).plan(
        request,
        created_at="2026-07-25T12:34:56Z",
        normalized_parameters=_host_envelope(50, 25, 2),
    )

    # The model path really ran; this is not the deterministic fallback passing.
    assert state.spec.creating_actor == "lattice-universal-planner"
    assert _blocking(state) == []


def test_nomination_carries_typed_declaration_without_measurement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from design_planner.typed_requirements import RequirementSet, TypedRequirement

    typed = RequirementSet(
        requirements=[
            TypedRequirement(
                requirement_id="w0",
                source_text="material: 6061-T6 aluminium",
                kind="material",
                declared="6061-T6 aluminium",
                rationale="the host cannot measure material from geometry",
            )
        ]
    )

    class _Model:
        structured_output_version = 1

    monkeypatch.setattr(
        "design_planner.typed_requirements.extract_for_records",
        lambda model, records: typed,
    )
    nominations = UniversalPlanner(model=_Model())._nominate_measurements(
        ["material: 6061-T6 aluminium"]
    )
    assert nominations == {
        "material: 6061-T6 aluminium": {
            "kind": "material",
            "declared": "6061-T6 aluminium",
        }
    }


def test_typed_declaration_survives_requirement_materialization() -> None:
    proposal = UniversalPlanProposal(
        summary="one part",
        nodes=[ProposedNode(key="project", node_type="project", name="Project")],
        requirements=["material: 6061-T6 aluminium"],
        tasks=[
            ProposedTask(
                key="verify-material",
                task_type="requirement_verification",
                target_node_keys=["project"],
                method="declared material review",
            )
        ],
        next_action="author part",
    )
    state = _materialize_revision(
        "Create a part; material: 6061-T6 aluminium.",
        proposal,
        created_at="2026-08-01T00:00:00Z",
        normalized_parameters=(),
        used_model=True,
        graph_authored_by_model=True,
        revision_id="revision-test",
        nominations={
            "material: 6061-T6 aluminium": {
                "kind": "material",
                "declared": "6061-T6 aluminium",
            }
        },
    )
    assert state.spec.requirements[0].declared == "6061-T6 aluminium"
    assert state.spec.requirements[0].declared_kind == "material"
    assert state.spec.requirements[0].acceptance_threshold is None
    assert state.spec.requirements[0].verification_method is None
    assert "declared" in state.spec.requirements[0].model_dump(mode="json")


class _OmissionLedgerModel(_CitedDimensionModel):
    def __init__(self, request: str) -> None:
        super().__init__(request)
        self.output["requirements"] = [
            "overall envelope 12 x 12 x 30 mm",
            "Material: 6061-T6 aluminium",
        ]


def test_incomplete_materialization_keeps_local_quantity_occurrences_auditable() -> None:
    request = (
        "Design a standoff with overall envelope 12 x 12 x 30 mm. "
        "The hex head is 12 mm across flats and 30 +/- 0.1 mm long with a 5 mm bore. "
        "Material: 6061-T6 aluminium, alloy code 303."
    )
    proposal = UniversalPlanProposal.model_validate(_OmissionLedgerModel(request).output)

    state = _materialize_revision(
        request,
        proposal,
        created_at="2026-08-05T00:00:00Z",
        normalized_parameters=(),
        used_model=True,
        graph_authored_by_model=True,
        revision_id="revision-omission-ledger",
    )

    omissions = [
        record
        for record in state.spec.unresolved_questions
        if record.conflict_type == "unmatched_requirement_quantity"
    ]
    assert len(omissions) == 3
    assert all(not record.blocking for record in omissions)
    assert all(record.blocked_node_ids == [] for record in omissions)
    omission_text = " ".join(
        f"{record.summary} {record.smallest_useful_question or ''}"
        for record in omissions
    )
    assert "12 mm across flats" in omission_text
    assert "30 +/- 0.1 mm long" in omission_text
    assert "5 mm bore" in omission_text
    assert "303" not in omission_text
    assert "overall envelope" not in omission_text

    overall = next(
        requirement
        for requirement in state.spec.requirements
        if requirement.original_wording.startswith("overall envelope")
    )
    envelope_parameter = next(
        parameter
        for parameter in state.spec.parameters
        if parameter.original_value_text == "30 mm"
    )
    assert overall.quantity_references == [envelope_parameter.id]
    assert all(
        parameter.id not in overall.quantity_references
        for parameter in state.spec.parameters
        if parameter.original_value_text != "30 mm"
    )
    across_flats = next(record for record in omissions if "across flats" in record.summary)
    assert across_flats.conflict_type == "unmatched_requirement_quantity"
    assert across_flats.blocking is False


class _RequirementOmissionRepairModel(_CitedDimensionModel):
    def __init__(self, request: str, *, repair: bool) -> None:
        super().__init__(request)
        self.request = request
        self.repair = repair
        self.graph_calls = 0
        self.graph_prompts: list[str] = []

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        if "HOST TARGETS:" not in prompt:
            self.graph_calls += 1
            self.graph_prompts.append(prompt)
            if self.graph_calls == 1 or not self.repair:
                self.output["requirements"] = [
                    "80 mm wide",
                    "6 mm thick",
                    "with three holes",
                ]
            else:
                self.output["requirements"] = [self.request]
        return super().complete(prompt, max_tokens)


_TRIANGULAR_RIGGING_PLATE = (
    "Design a triangular rigging plate, 80 mm wide and 6 mm thick, with three holes, "
    "each 10 mm diameter, with their centers on a 40 mm bolt circle."
)


def test_model_requirement_omissions_are_repaired_before_state_materialization() -> None:
    model = _RequirementOmissionRepairModel(_TRIANGULAR_RIGGING_PLATE, repair=True)

    state = UniversalPlanner(model=model).plan(
        _TRIANGULAR_RIGGING_PLATE,
        created_at="2026-08-05T00:00:00Z",
    )

    assert model.graph_calls == 2
    correction = model.graph_prompts[1]
    assert "each 10 mm diameter" in correction
    assert "with their centers on a 40 mm bolt circle" in correction
    assert not any(
        record.conflict_type == "unmatched_requirement_quantity"
        for record in state.spec.unresolved_questions
    )


def test_model_requirement_omissions_are_retried_then_recorded_not_raised() -> None:
    """A dropped clause is a claim that cannot be made, not a part that cannot exist.

    The model gets one bounded retry with the exact omitted clauses named. If it
    still omits them, the plan proceeds and the unmatched-quantity ledger carries
    the omission: publication reads that record, coverage becomes incomplete, and
    the clause is refused BY NAME.

    Raising instead destroyed the artifact. Measured on a V8 short block, the
    engine block and the cylinder wall liner both died with "model requirement
    proposal omitted source quantitative clauses" before any geometry existed. A
    part that builds with one claim refused is a success by this project's own
    standard; a part that does not exist is not.
    """

    model = _RequirementOmissionRepairModel(_TRIANGULAR_RIGGING_PLATE, repair=False)

    state = UniversalPlanner(model=model).plan(_TRIANGULAR_RIGGING_PLATE)

    # The retry happened, and it was given the exact clauses.
    assert model.graph_calls == 2
    assert "each 10 mm diameter" in model.graph_prompts[1]
    assert "with their centers on a 40 mm bolt circle" in model.graph_prompts[1]

    # And the omission survived as a record rather than an exception.
    unmatched = [
        record
        for record in state.spec.unresolved_questions
        if getattr(record, "conflict_type", None) == "unmatched_requirement_quantity"
    ]
    assert unmatched
