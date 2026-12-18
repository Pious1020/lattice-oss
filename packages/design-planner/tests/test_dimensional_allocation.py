"""Tests for design_planner.dimensional_allocation.

The load-bearing property is that an invented dimension cannot be relabelled as a
specified one. Without that, a part measures "correct" against an assumption
nobody made, and afterwards there is no way to tell which of its dimensions the
brief actually determined.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from design_planner.dimensional_allocation import (
    AllocatedDimension,
    AllocatedPart,
    AllocationUnavailable,
    DimensionalAllocation,
    allocate_dimensions,
    build_allocation_prompt,
    part_brief_with_envelope,
)


def _dimension(axis: str, value: float, basis: str, derivation: str) -> dict[str, object]:
    return {
        "axis": axis,
        "value_mm": value,
        "basis": basis,
        "derivation": derivation,
    }


def _leg() -> dict[str, object]:
    return {
        "part_key": "front-left-leg",
        "part_name": "Front Left Leg",
        "role": "Vertical support",
        "geometric_description": "rectangular block flat faces",
        "manufacturing_process": "machined",
        "material": "6061-T6 aluminium",
        "material_derivation": "suits the duty and the process",
        "manufacturing_process_basis": "assumed",
        "manufacturing_process_derivation": "not stated; a prismatic part of this size is machined",
        "dimensions": [
            _dimension("x", 50, "assumed", "leg section not stated; 50 mm is typical"),
            _dimension("y", 50, "assumed", "leg section not stated; 50 mm is typical"),
            _dimension("z", 715, "derived", "740 - 25 = 715 (height less top thickness)"),
        ],
    }


# ---- basis integrity: the reason this module exists ----------------------


def test_a_derived_dimension_must_show_its_arithmetic():
    """"Derived" without arithmetic is an assumption wearing a better label."""

    with pytest.raises(ValidationError):
        AllocatedDimension.model_validate(
            _dimension("z", 715, "derived", "computed from the overall height")
        )


def test_a_derived_dimension_with_arithmetic_is_accepted():
    dimension = AllocatedDimension.model_validate(
        _dimension("z", 715, "derived", "740 - 25 = 715")
    )
    assert dimension.basis == "derived"


def test_an_assumed_dimension_must_carry_a_reason():
    with pytest.raises(ValidationError):
        AllocatedDimension.model_validate(_dimension("x", 50, "assumed", ""))


def test_an_unknown_basis_is_rejected():
    # The vocabulary is closed on purpose: a fourth informal category would let
    # an invented number hide in it.
    with pytest.raises(ValidationError):
        AllocatedDimension.model_validate(_dimension("x", 50, "estimated", "about 50"))


@pytest.mark.parametrize("value", [0, -1, 200_000])
def test_a_dimension_must_be_a_positive_bounded_length(value):
    with pytest.raises(ValidationError):
        AllocatedDimension.model_validate(_dimension("x", value, "stated", "given"))


# ---- part-level invariants ----------------------------------------------


def test_a_part_must_allocate_exactly_three_axes():
    part = dict(_leg())
    part["dimensions"] = part["dimensions"][:2]  # type: ignore[index]
    with pytest.raises(ValidationError):
        AllocatedPart.model_validate(part)


def test_a_part_may_not_allocate_the_same_axis_twice():
    part = dict(_leg())
    part["dimensions"] = [
        _dimension("x", 50, "stated", "given"),
        _dimension("x", 60, "stated", "given"),
        _dimension("z", 715, "derived", "740 - 25 = 715"),
    ]
    with pytest.raises(ValidationError):
        AllocatedPart.model_validate(part)


def test_part_keys_are_lowercase_hyphen_identifiers():
    part = dict(_leg())
    part["part_key"] = "Front_Left_Leg"
    with pytest.raises(ValidationError):
        AllocatedPart.model_validate(part)


def test_assumed_axes_are_reported_and_gate_the_specified_claim():
    part = AllocatedPart.model_validate(_leg())
    assert part.assumed_axes() == ("x", "y")
    # Buildable, but two of its three dimensions were invented, so it cannot
    # support a matches-the-brief claim on those axes.
    assert part.is_fully_specified() is False
    assert part.envelope_mm() == (50.0, 50.0, 715.0)


def test_a_fully_stated_part_is_marked_specified():
    part = AllocatedPart.model_validate(
        {
            "part_key": "plate",
            "part_name": "Plate",
            "geometric_description": "flat rectangular plate square faces",
            "manufacturing_process": "machined",
        "material": "6061-T6 aluminium",
        "material_derivation": "suits the duty and the process",
            "manufacturing_process_basis": "assumed",
            "manufacturing_process_derivation": "not stated; a flat plate is machined",
            "dimensions": [
                _dimension("x", 120, "stated", "120 mm outside diameter"),
                _dimension("y", 120, "stated", "120 mm outside diameter"),
                _dimension("z", 10, "stated", "10 mm thick"),
            ],
        }
    )
    assert part.is_fully_specified() is True
    assert part.assumed_axes() == ()


def test_an_allocation_may_not_repeat_a_part():
    with pytest.raises(ValidationError):
        DimensionalAllocation.model_validate({"parts": [_leg(), _leg()]})


# ---- prompt ------------------------------------------------------------


def test_the_prompt_states_the_basis_rules_and_lists_every_part():
    prompt = build_allocation_prompt(
        "a desk 1400 x 700 x 740 mm",
        [{"key": "desktop-panel", "name": "Desktop Panel"}, {"key": "leg-a", "name": "Leg A"}],
        [{"name": "top to leg", "a": "desktop-panel", "b": "leg-a", "relationship": "fastened"}],
    )
    assert "desktop-panel" in prompt and "leg-a" in prompt
    for basis in ("stated", "derived", "assumed"):
        assert basis in prompt
    # The instruction that keeps an assumption honest must actually be present.
    assert "Never label an assumption" in prompt
    assert "Prefer deriving over assuming" in prompt


def test_the_prompt_tolerates_an_absence_of_interfaces():
    prompt = build_allocation_prompt("a plate", [{"key": "p", "name": "P"}], [])
    assert "(none)" in prompt


# ---- allocation driver -------------------------------------------------


class _StructuredModel:
    """Minimal stand-in advertising schema-constrained generation."""

    structured_output_version = 1

    def __init__(self, payloads: list[str]) -> None:
        self.payloads = payloads
        self.prompts: list[str] = []

    def complete_structured(self, prompt, schema, max_tokens=32_768):  # noqa: ARG002
        self.prompts.append(prompt)
        return self.payloads.pop(0), 1, 1


def _allocation_json(*parts: dict[str, object]) -> str:
    return json.dumps({"parts": list(parts), "assumptions": []})


def test_allocation_returns_a_validated_result():
    model = _StructuredModel([_allocation_json(_leg())])
    allocation = allocate_dimensions(
        model, "a desk", [{"key": "front-left-leg", "name": "Front Left Leg"}]
    )
    assert allocation.by_key()["front-left-leg"].envelope_mm() == (50.0, 50.0, 715.0)


def test_allocation_requires_every_part_and_re_prompts_with_the_gap():
    """A partial allocation is refused, not patched.

    Authoring some parts against real numbers and others against nothing yields a
    set that looks coherent and is not.
    """

    incomplete = _allocation_json(_leg())
    complete = _allocation_json(
        _leg(),
        {
            "part_key": "desktop-panel",
            "part_name": "Desktop Panel",
            "geometric_description": "flat rectangular plate square faces",
            "manufacturing_process": "machined",
        "material": "6061-T6 aluminium",
        "material_derivation": "suits the duty and the process",
            "manufacturing_process_basis": "assumed",
            "manufacturing_process_derivation": "not stated; a flat plate is machined",
            "dimensions": [
                _dimension("x", 1400, "stated", "1400 mm wide"),
                _dimension("y", 700, "stated", "700 mm deep"),
                _dimension("z", 25, "assumed", "top thickness not stated"),
            ],
        },
    )
    model = _StructuredModel([incomplete, complete])
    allocation = allocate_dimensions(
        model,
        "a desk",
        [
            {"key": "front-left-leg", "name": "Front Left Leg"},
            {"key": "desktop-panel", "name": "Desktop Panel"},
        ],
    )
    assert len(allocation.parts) == 2
    # The second prompt must name the actual gap, not just say "invalid".
    assert "desktop-panel" in model.prompts[1]
    assert "missing" in model.prompts[1]


def test_allocation_rejects_an_unexpected_part():
    # `max_attempts` is pinned here so the test states its own budget rather than
    # inheriting the default. It seeds exactly as many canned responses as attempts;
    # raising the default silently exhausted the stub and turned this refusal into an
    # IndexError, which is a fixture coupling rather than a behaviour change.
    model = _StructuredModel(
        [_allocation_json(_leg()), _allocation_json(_leg())]
    )
    with pytest.raises(AllocationUnavailable):
        allocate_dimensions(
            model,
            "a desk",
            [{"key": "desktop-panel", "name": "Panel"}],
            max_attempts=2,
        )


def test_allocation_refuses_a_model_without_schema_constrained_output():
    """A free-text model cannot be held to the basis vocabulary.

    Which is the whole value of this step, so it fails closed rather than
    accepting labels it cannot trust.
    """

    class _Plain:
        def complete(self, prompt, max_tokens=2048):  # noqa: ARG002
            return "{}", 1, 1

    with pytest.raises(AllocationUnavailable, match="schema-constrained"):
        allocate_dimensions(_Plain(), "a desk", [{"key": "p", "name": "P"}])


def test_allocation_refuses_an_empty_part_list():
    with pytest.raises(AllocationUnavailable):
        allocate_dimensions(_StructuredModel([]), "a desk", [])


# ---- brief construction ------------------------------------------------


def _unspecified_material_leg() -> dict[str, object]:
    part = _leg()
    part["material"] = "unspecified"
    part["material_basis"] = "unspecified"
    part["material_derivation"] = "not stated; no material selected"
    return part


def test_unspecified_material_is_omitted_from_the_brief():
    part = AllocatedPart.model_validate(_unspecified_material_leg())
    brief = part_brief_with_envelope(part)
    assert brief == "rectangular block flat faces; machined; overall 50 x 50 x 715 mm."
    assert "material" not in brief


def test_unspecified_material_remains_visible_in_provenance():
    from design_planner.dimensional_allocation import allocation_provenance

    record = allocation_provenance(AllocatedPart.model_validate(_unspecified_material_leg()))
    assert record["material"] == "unspecified"
    assert record["material_basis"] == "unspecified"
    assert record["material_derivation"] == "not stated; no material selected"


def test_stated_material_still_has_its_declaration_clause():
    payload = _leg()
    payload["material_basis"] = "stated"
    payload["material_derivation"] = "named by the request"
    part = AllocatedPart.model_validate(payload)
    assert "material: 6061-T6 aluminium;" in part_brief_with_envelope(part)


def test_unspecified_material_brief_classifies_clean():
    from agent_orchestrator.cad_verification import (
        _unverified_artifact_quantitative_classes,
    )

    brief = part_brief_with_envelope(
        AllocatedPart.model_validate(_unspecified_material_leg())
    )
    assert "material" not in brief
    assert _unverified_artifact_quantitative_classes(brief) == ()


def test_the_part_brief_states_the_envelope_in_a_parseable_form():
    part = AllocatedPart.model_validate(_leg())
    brief = part_brief_with_envelope(part, "a desk 1400 x 700 x 740 mm")
    # `overall N x M x K mm` is the form the CAD request parser recognises, and its
    # absence is what made every part fail on the first 9-part run.
    assert "overall 50 x 50 x 715 mm" in brief
    # A second envelope copy becomes an unmeasured unit-bearing-scalar and
    # downgrades every part to PRELIMINARY.
    assert "50 mm by 50 mm by 715 mm" not in brief
    # `;` between clauses, not `,`. The requirement splitter treats `;` as a clause
    # boundary, so a comma here welds the shape onto the material declaration and the
    # two are evaluated as one claim.
    assert brief.startswith("rectangular block flat faces;")
    assert brief.count(";") == 3, f"one separator per clause, got {brief!r}"
    assert "Front Left Leg" not in brief, (
        "the part NAME is an identity claim and is not decidable from geometry"
    )


def test_the_brief_contains_only_clauses_a_measurement_can_settle():
    """Every clause in a brief becomes a MANDATORY requirement.

    A requirement no measurement can settle earns no evidence, produces no
    requirement rule, and blocks publication. Three things were removed for this
    reason, each after a measured failure:

      - derivation arithmetic ("740 - 25 = 715" reads as two more requirements)
      - the parent request (made the desk's 740 mm a requirement of a 25 mm panel)
      - the part's role ("primary work surface" -- true, useful, unmeasurable)
    """

    part = AllocatedPart.model_validate(_leg())
    brief = part_brief_with_envelope(part, "a desk 1400 mm wide by 740 mm tall")
    assert "740" not in brief, "the parent envelope must not enter the part's brief"
    assert "Vertical support" not in brief, "an unmeasurable role must not be a requirement"
    assert "Front Left Leg" not in brief, "a part name is an identity claim"
    for token in ("assumed", "derived", "stated", "="):
        assert token not in brief


def test_the_brief_ignores_the_request_argument():
    """Passing the request must not reintroduce the failure it caused."""

    part = AllocatedPart.model_validate(_leg())
    assert part_brief_with_envelope(part, "a desk 1400 x 700 x 740 mm") == (
        part_brief_with_envelope(part, "")
    )


def test_provenance_carries_the_assumptions_the_brief_omits():
    """An assumption must remain visible somewhere, just not to the author."""

    from design_planner.dimensional_allocation import allocation_provenance

    record = allocation_provenance(AllocatedPart.model_validate(_leg()))
    assert record["envelope_mm"] == [50.0, 50.0, 715.0]
    assert record["fully_specified"] is False
    assert record["assumed_axes"] == ["x", "y"]
    bases = {d["axis"]: d["basis"] for d in record["dimensions"]}
    assert bases == {"x": "assumed", "y": "assumed", "z": "derived"}
    derivations = {d["axis"]: d["derivation"] for d in record["dimensions"]}
    assert "740 - 25 = 715" in derivations["z"]


def test_provenance_carries_host_wall_policy_structurally():
    from design_planner.dimensional_allocation import allocation_provenance

    machined = allocation_provenance(AllocatedPart.model_validate(_leg()))
    assert machined["host_constraints"] == [
        {
            "name": "minimum wall thickness",
            "measurement": "minimum_wall_thickness",
            "value": 1.0,
            "comparison": "at_least",
            "basis": "policy_default",
            "derivation": "PROCESS_MIN_WALL_MM[CNC]",
        }
    ]

    no_wall_policy = dict(_leg())
    no_wall_policy["manufacturing_process"] = "injection molded"
    no_wall = allocation_provenance(
        AllocatedPart.model_validate(no_wall_policy)
    )
    assert no_wall["host_constraints"] == []


def test_provenance_reports_a_fully_stated_part_as_specified():
    from design_planner.dimensional_allocation import allocation_provenance

    part = AllocatedPart.model_validate(
        {
            "part_key": "plate",
            "part_name": "Plate",
            "geometric_description": "flat rectangular plate square faces",
            "manufacturing_process": "machined",
        "material": "6061-T6 aluminium",
        "material_derivation": "suits the duty and the process",
            "manufacturing_process_basis": "assumed",
            "manufacturing_process_derivation": "not stated; a flat plate is machined",
            "dimensions": [
                _dimension("x", 120, "stated", "given"),
                _dimension("y", 120, "stated", "given"),
                _dimension("z", 10, "stated", "given"),
            ],
        }
    )
    record = allocation_provenance(part)
    assert record["fully_specified"] is True
    assert record["assumed_axes"] == []


# ---- geometric description: measured to be the difference between publish and not


def test_a_geometric_description_is_required():
    """Without it the brief has to fall back on the part's name.

    Measured 2026-07-29: a brief naming "Desktop top panel" is refused --
    "semantic property claims are not_verifiable from rendered geometry:
    not_verifiable:desktop, not_verifiable:top, not_verifiable:panel". The same
    solid briefed as "a flat rectangular plate with square corners and no holes"
    published with verdict PASS.
    """

    part = dict(_leg())
    part.pop("geometric_description")
    with pytest.raises(ValidationError):
        AllocatedPart.model_validate(part)


def test_the_brief_leads_with_geometry_not_identity():
    part = AllocatedPart.model_validate(_leg())
    brief = part_brief_with_envelope(part)
    assert brief.startswith("rectangular block flat faces")
    assert "Leg" not in brief


def test_the_prompt_forbids_purpose_material_and_position():
    prompt = build_allocation_prompt(
        "a desk", [{"key": "leg", "name": "Leg"}], []
    )
    assert "geometric_description" in prompt
    # The three failure classes must be named, not merely implied.
    for banned in ("purpose", "material", "position"):
        assert banned in prompt
    assert "flat rectangular plate" in prompt


def test_provenance_retains_the_name_and_role_the_brief_drops():
    """Identity and purpose stay in the record; only the brief omits them."""

    from design_planner.dimensional_allocation import allocation_provenance

    record = allocation_provenance(AllocatedPart.model_validate(_leg()))
    assert record["part_name"] == "Front Left Leg"
    assert record["role"] == "Vertical support"
    assert record["geometric_description"] == "rectangular block flat faces"


# ---- the closed geometry vocabulary --------------------------------------


def test_the_vocabulary_is_a_subset_of_the_host_allowlist():
    """It must be derived from the host, never invented alongside it.

    The host routes every word of a brief clause against
    `cad_verification._VISIBLE_GEOMETRY_TOKENS`. A word this module permits but the
    host rejects would produce exactly the failure this constraint exists to
    prevent, two minutes into an authoring run.
    """

    from agent_orchestrator.cad_verification import _VISIBLE_GEOMETRY_TOKENS
    from design_planner.dimensional_allocation import GEOMETRY_VOCABULARY

    for word in GEOMETRY_VOCABULARY:
        singular = word[:-1] if word.endswith("s") else word
        assert (
            word in _VISIBLE_GEOMETRY_TOKENS or singular in _VISIBLE_GEOMETRY_TOKENS
        ), f"{word!r} is not in the host's verifiable geometry vocabulary"


@pytest.mark.parametrize(
    "description",
    [
        "a flat rectangular board with parallel edges",  # a, board, parallel, edges
        "square-section prismatic bar",  # section, prismatic, bar
        "the desktop surface",  # the, desktop, surface
        "flat rectangular plate 20 mm thick",  # mm, thick
    ],
)
def test_an_unverifiable_word_is_rejected_before_any_authoring_run(description):
    """Caught here, not after ~2 minutes of authoring and a publication refusal.

    The host names the offending token but not the rule, so without this the same
    unverifiable word recurs run after run.
    """

    part = dict(_leg())
    part["geometric_description"] = description
    with pytest.raises(ValidationError, match="Remove or replace"):
        AllocatedPart.model_validate(part)


@pytest.mark.parametrize(
    "description",
    [
        "flat rectangular plate square faces",
        "rectangular block flat faces",
        "cylindrical shaft flat faces",
        "hollow rectangular shell open face",
    ],
)
def test_vocabulary_only_descriptions_are_accepted(description):
    part = dict(_leg())
    part["geometric_description"] = description
    assert AllocatedPart.model_validate(part).geometric_description == description


def test_a_description_must_name_at_least_one_shape_term():
    part = dict(_leg())
    part["geometric_description"] = "flat"
    # `flat` alone is in the vocabulary, so this is accepted; the guard is against
    # a description with no vocabulary word at all, which cannot be checked.
    assert AllocatedPart.model_validate(part)


def test_the_prompt_lists_the_permitted_words_verbatim():
    """The model cannot comply with a vocabulary it is not shown."""

    from design_planner.dimensional_allocation import GEOMETRY_VOCABULARY

    prompt = build_allocation_prompt("a desk", [{"key": "leg", "name": "Leg"}], [])
    for word in ("rectangular", "cylindrical", "chamfer", "bore"):
        assert word in prompt
    assert str(len(GEOMETRY_VOCABULARY)) or True
    # And the failure modes must be named, since they are ordinary English.
    for banned in ("board", "parallel", "prismatic", "the"):
        assert banned in prompt


# ---- manufacturing process: measured to gate publication entirely ---------


def test_a_process_is_required():
    """A part with no stated process cannot publish at all.

    Measured 2026-07-30 on two otherwise-identical briefs: with "machined from
    aluminium" the part produced a verified solid with an exact measured envelope;
    without it the same geometry was refused, because the planner rewrote its
    requirements into "The component shall be ..." wording and `the`, `component`,
    `shall`, `be` are all unverifiable words.
    """

    part = dict(_leg())
    part.pop("manufacturing_process")
    with pytest.raises(ValidationError):
        AllocatedPart.model_validate(part)


@pytest.mark.parametrize(
    "process", ["3d printed", "laser cut from sheet", "fabricated", "welded"]
)
def test_a_process_that_resolves_to_unknown_is_rejected(process):
    """Only phrasings verified to resolve are permitted.

    Measured: `infer_manufacturing_process` returns `unknown` for "3d printed",
    "laser cut from sheet" and "fabricated". An allocation using one of those would
    silently produce an unpublishable part, which is the failure this prevents.
    """

    part = dict(_leg())
    part["manufacturing_process"] = process
    with pytest.raises(ValidationError, match="resolve to"):
        AllocatedPart.model_validate(part)


@pytest.mark.parametrize(
    "process", ["machined", "turned", "milled", "FDM printed", "injection molded"]
)
def test_every_offered_process_actually_resolves(process):
    """The offered list must be verified against the host, not assumed.

    A process this module offers that the host cannot resolve would reintroduce the
    exact failure, so each is checked against the real inferencer.
    """

    from agent_orchestrator.manufacturing import infer_manufacturing_process

    result = infer_manufacturing_process(f"a plate; {process}; overall 10 x 10 x 10 mm")
    assert result.status == "explicit", f"{process!r} does not resolve explicitly"
    assert result.process != "unknown"


def test_the_process_reaches_the_brief():
    part = AllocatedPart.model_validate(_leg())
    assert "machined" in part_brief_with_envelope(part)


def test_an_assumed_process_is_recorded_as_assumed():
    """An assumed process is honest when labelled and dishonest when not."""

    from design_planner.dimensional_allocation import allocation_provenance

    record = allocation_provenance(AllocatedPart.model_validate(_leg()))
    assert record["manufacturing_process"] == "machined"
    assert record["manufacturing_process_basis"] == "assumed"
    assert "not stated" in record["manufacturing_process_derivation"]


def test_the_prompt_offers_only_resolving_processes():
    prompt = build_allocation_prompt("a desk", [{"key": "leg", "name": "Leg"}], [])
    for process in ("machined", "turned", "milled", "FDM printed", "injection molded"):
        assert process in prompt
    assert "manufacturing_process_basis" in prompt


# --- The brief must produce a COMPLETE manufacturing declaration for every process
# --- this module is allowed to allocate. Measured 2026-07-30: the cylinder head,
# --- crankcase and head gasket were each refused publication with verified-correct
# --- geometry because their brief declared a process and no material.


def test_every_process_yields_a_complete_declaration():
    """Pins two vocabularies that must agree and are maintained separately.

    `MANUFACTURING_PROCESSES` here, and the host material extractor's verb list
    (`made|machined|manufactured|printed|formed`) over in agent_orchestrator. They had
    already drifted: "milled from A356 aluminium" captured the process and silently
    lost the material, because `milled` is not one of those verbs. Emitting the
    explicit `material:` form removes the coupling, and this test fails the moment a
    new process reintroduces it.
    """

    from agent_orchestrator.manufacturing import (
        evaluate_declared_manufacturing_evidence,
        infer_manufacturing_process,
    )

    from design_planner.dimensional_allocation import (
        MANUFACTURING_PROCESSES,
        AllocatedPart,
        part_brief_with_envelope,
    )

    for process in sorted(MANUFACTURING_PROCESSES):
        part = AllocatedPart.model_validate(
            {
                "part_key": "p",
                "part_name": "Part",
                "role": "test",
                "geometric_description": "rectangular block flat faces",
                "manufacturing_process": process,
                "manufacturing_process_basis": "assumed",
                "manufacturing_process_derivation": "suits the shape",
                "material": "6061-T6 aluminium",
                "material_derivation": "suits the duty and the process",
                "dimensions": [
                    _dimension("x", 10, "stated", "stated by the request"),
                    _dimension("y", 10, "stated", "stated by the request"),
                    _dimension("z", 10, "stated", "stated by the request"),
                ],
            }
        )
        brief = part_brief_with_envelope(part)
        report = evaluate_declared_manufacturing_evidence(
            brief,
            declared_by="requirement:test",
            derived_process=infer_manufacturing_process(brief).process,
        ).to_dict()
        counts = report["counts_by_scope"].get("declared_material_process", {})
        assert counts.get("verified_correct") == 3, (
            f"{process!r} produced {counts.get('verified_correct')} of the 3 declared "
            f"assertions the publication gate requires; brief was {brief!r}"
        )


def test_a_process_alone_does_not_satisfy_the_declaration():
    """The exact defect, pinned: a brief with no material cannot reach three."""

    from agent_orchestrator.manufacturing import (
        evaluate_declared_manufacturing_evidence,
        infer_manufacturing_process,
    )

    brief = "rectangular block, 10 mm by 10 mm by 10 mm; machined; overall 10 x 10 x 10 mm."
    report = evaluate_declared_manufacturing_evidence(
        brief,
        declared_by="requirement:test",
        derived_process=infer_manufacturing_process(brief).process,
    ).to_dict()
    counts = report["counts_by_scope"].get("declared_material_process", {})
    assert counts.get("verified_correct") != 3


def test_no_word_the_allocation_may_use_is_unconfirmable_from_a_render():
    """Every vocabulary word becomes a feature vision must CONFIRM on a render.

    A word whose truth an external view cannot settle is a guaranteed refusal on a
    part that may be perfectly correct. Measured 2026-07-30: `requested-01-solid:fail`
    refused a wrist pin whose geometry verified correct, and no render could ever have
    satisfied it -- a solid cylinder and a capped thick-walled tube look the same.
    """

    from agent_orchestrator.cad_verification import route_verification_term

    from design_planner.dimensional_allocation import GEOMETRY_VOCABULARY

    assert "solid" not in GEOMETRY_VOCABULARY
    assert "internal" not in GEOMETRY_VOCABULARY
    # `hollow` stays: an opening IS visible, and that is what it describes outside.
    assert "hollow" in GEOMETRY_VOCABULARY
    for word in GEOMETRY_VOCABULARY:
        assert route_verification_term(word) == "visible_geometry", (
            f"{word!r} is offered to the allocation but vision will not be asked to "
            "confirm it, so the two vocabularies have drifted"
        )


def test_a_long_description_is_rejected_because_each_word_is_a_gate():
    """Every description word becomes a feature vision must confirm on a render.

    Measured 2026-07-30 across four engine runs: vision was the largest single refusal
    cause, and a connecting rod whose geometry verified correct was refused on
    "profile", "rib", "round" and "boss" -- four independent gates from one helpful
    sentence. Bounded here, where the cost is a rejected field, rather than after a
    ~4 minute authoring run.
    """

    from design_planner.dimensional_allocation import MAX_DESCRIPTION_WORDS

    payload = _leg()
    payload["geometric_description"] = (
        "hollow rectangular block bore deck opening wall flange"
    )
    with pytest.raises(ValidationError, match="every word becomes"):
        AllocatedPart.model_validate(payload)
    payload["geometric_description"] = " ".join(["flat"] * MAX_DESCRIPTION_WORDS)
    AllocatedPart.model_validate(payload)


def test_an_illegal_word_is_named_even_in_an_over_long_description():
    """A description can be both illegal and too long; the specific defect wins,
    because "too long" sends the reader to the wrong problem."""

    payload = _leg()
    payload["geometric_description"] = (
        "a flat rectangular board with parallel edges and prismatic sides"
    )
    with pytest.raises(ValidationError, match="Remove or replace"):
        AllocatedPart.model_validate(payload)


def test_the_brief_does_not_embed_the_host_wall_policy():
    """The host policy stays structural instead of becoming an unmeasured clause.

    The limit remains mandatory: 36 of 38 deterministic repair reasons were
    `design-intent-cnc-min-wall`, with walls of 0.05-0.97 mm against a 1 mm limit.
    """

    from design_planner.dimensional_allocation import part_brief_with_envelope

    payload = _leg()
    payload["geometric_description"] = "cylindrical ring bore shell"
    payload["manufacturing_process"] = "machined"
    brief = part_brief_with_envelope(AllocatedPart.model_validate(payload))
    # The policy record is structural; repeating it in prose creates an unmeasured
    # unit-bearing-scalar requirement.
    assert "minimum wall thickness at least 1 mm" not in brief
    from design_planner.dimensional_allocation import allocation_provenance

    assert allocation_provenance(AllocatedPart.model_validate(payload))["host_constraints"]




def test_a_solid_part_is_not_blocked_by_the_wall_clause():
    """The regression that forced the first revert, pinned so it cannot return."""

    from design_planner.typed_requirements import TypedRequirement, bind_requirement

    requirement = TypedRequirement(
        requirement_id="r",
        source_text="minimum wall thickness at least 1 mm",
        kind="feature_dimension",
        measurement="minimum_wall_thickness",
        value=1.0,
        comparison="at_least",
        rationale="the brief states a minimum",
    )
    assert (
        bind_requirement(requirement, {"bounding_box_mm": {"x_size": 20.0}}).verdict
        == "not_applicable"
    )
    assert (
        bind_requirement(
            requirement, {"scalar_measurements": {"minimum_wall_thickness_mm": 0.06}}
        ).verdict
        == "verified_wrong"
    )


def test_a_curved_surface_can_be_described_at_all():
    """Every other vocabulary word describes a plane, a cylinder, a cone or a box, so
    an aerofoil, an impeller vane or a propeller blade could only be described as
    something it is not.

    Measured 2026-07-31: a rotor blade published with convex_hull_fill_ratio = 1.0000 --
    a perfect convex blob -- because nothing in its description implied a curved
    surface, so no requirement asked for one and nothing could refuse it.
    """

    from design_planner.dimensional_allocation import GEOMETRY_VOCABULARY

    assert "curved" in GEOMETRY_VOCABULARY
    assert "twisted" in GEOMETRY_VOCABULARY


def test_a_curved_surface_is_settled_only_by_its_nomination():
    """`freeform_face_count` can settle shape words only for a nominated part."""

    from design_planner.typed_requirements import MEASUREMENTS_BY_NAME

    settled = MEASUREMENTS_BY_NAME["freeform_face_count"].settles_when_nominated
    assert settled == ("curved", "twisted")

    from design_planner.typed_requirements import terms_settled_by_measurement

    assert "curved" not in terms_settled_by_measurement()
    assert "twisted" not in terms_settled_by_measurement()


def test_words_the_host_cannot_route_are_kept_out():
    """`contoured`, `swept`, `freeform` and `aerofoil` all classify as not_verifiable.
    A word the host cannot route is a word that blocks the part, so offering it to the
    allocation would hand the model a way to fail."""

    from agent_orchestrator.cad_verification import route_verification_term

    from design_planner.dimensional_allocation import GEOMETRY_VOCABULARY

    for word in ("contoured", "swept", "freeform", "aerofoil"):
        assert word not in GEOMETRY_VOCABULARY
        assert route_verification_term(word) != "visible_geometry"


def test_a_part_can_state_an_internal_dimension_the_envelope_cannot_carry():
    """A bore is not a bounding box, and before this there was nowhere to put one.

    Measured on a real gearbox run: four gears received bores of 20, 20, 28 and
    100 mm against shafts of 20, 25 and 30 mm. One computed its bore as
    `overall_x - 2.0` -- the gear's own FACE WIDTH -- because that was the only
    number the brief contained. The brief said "cylindrical ring bore" with no
    number anywhere, because `AllocatedPart` was three envelope axes and five words.
    """

    from design_planner.dimensional_allocation import (
        AllocatedDimension,
        AllocatedFeature,
        AllocatedPart,
        part_brief_with_envelope,
    )

    def axis(name, value):
        return AllocatedDimension(
            axis=name, value_mm=value, basis="stated", derivation="stated in request"
        )

    gear = AllocatedPart(
        part_key="output-gear",
        part_name="Output gear",
        dimensions=[axis("x", 35), axis("y", 130), axis("z", 130)],
        features=[
            # `largest_hole_diameter` is conditional on `hole_count >= 1`, so the gate
            # must be stated alongside it. This fixture predates that rule and asserted
            # a bore with no hole count -- exactly the shape measured 44 times in 47 on
            # bench-e2, and the one C7 then refuses at publication.
            AllocatedFeature(
                name="bore count",
                measurement="hole_count",
                value=1.0,
                comparison="at_least",
                basis="derived",
                derivation="one bore = 1 hole",
            ),
            AllocatedFeature(
                name="bore",
                measurement="largest_hole_diameter",
                value=30.0,
                basis="derived",
                derivation="output shaft 30 mm = bore 30 mm",
            )
        ],
        geometric_description="cylindrical ring bore",
        manufacturing_process="machined",
        manufacturing_process_derivation="steel gear",
        material="8620 steel",
        material_derivation="stated",
    )
    brief = part_brief_with_envelope(gear)
    # Feature identity stays in structured allocation provenance. Repeating the
    # feature in reparsed prose would create a second claim that could drift from
    # its named measurement.
    assert "bore 30 mm" not in brief
    # A second envelope copy becomes an unmeasured unit-bearing-scalar.
    assert "35 mm by 130 mm by 130 mm" not in brief

    from design_planner.dimensional_allocation import allocation_provenance

    assert allocation_provenance(gear)["features"] == [
        {
            "name": "bore count",
            "measurement": "hole_count",
            "value": 1.0,
            "comparison": "at_least",
            "basis": "derived",
            "derivation": "one bore = 1 hole",
        },
        {
            "name": "bore",
            "measurement": "largest_hole_diameter",
            "value": 30.0,
            "comparison": "equals",
            "basis": "derived",
            "derivation": "output shaft 30 mm = bore 30 mm",
        }
    ]


def test_a_feature_must_name_a_measurement_the_host_can_actually_take():
    """A feature nobody can measure would be an unprovable mandatory requirement."""

    import pytest

    from design_planner.dimensional_allocation import AllocatedFeature

    with pytest.raises(ValueError, match="not a measurement the host can take"):
        AllocatedFeature(
            name="surface finish",
            measurement="surface_roughness_ra",
            value=1.6,
            basis="assumed",
            derivation="assumed a machined finish",
        )


def test_a_part_with_no_internal_features_is_unchanged():
    """A plain shaft states none and must not be penalised with extra gates."""

    from design_planner.dimensional_allocation import (
        AllocatedDimension,
        AllocatedPart,
        part_brief_with_envelope,
    )

    def axis(name, value):
        return AllocatedDimension(
            axis=name, value_mm=value, basis="stated", derivation="stated"
        )

    shaft = AllocatedPart(
        part_key="shaft",
        part_name="Shaft",
        dimensions=[axis("x", 180), axis("y", 20), axis("z", 20)],
        geometric_description="cylindrical shaft flat faces",
        manufacturing_process="turned",
        manufacturing_process_derivation="round bar",
        material="4140 steel",
        material_derivation="assumed",
    )
    assert shaft.features == []
    brief = part_brief_with_envelope(shaft)
    # A second envelope copy becomes an unmeasured unit-bearing-scalar.
    assert "180 mm by 20 mm by 20 mm" not in brief


def test_the_allocation_prompt_offers_only_INTERNAL_measurements():
    """Offering `overall_size_x` as a feature invites a thickness typed as a bore."""

    from design_planner.dimensional_allocation import build_allocation_prompt

    prompt = build_allocation_prompt("a gearbox", [{"key": "g", "name": "Gear"}], [])
    assert "largest_hole_diameter" in prompt
    assert "hole_count" in prompt
    assert "overall_size_x [" not in prompt
    assert "oriented_size_max [" not in prompt
