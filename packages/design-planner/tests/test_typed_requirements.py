"""Typed requirements: the model states the kind, the host enforces it.

This replaces string matching over brief text. The property that makes it safe is
that a KIND IS A COMMITMENT: the host must find a real measurement for the stated
kind and compare values, so a model gains nothing by mis-typing a requirement.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from design_planner.typed_requirements import (
    ExtractionUnavailable,
    RequirementSet,
    TypedRequirement,
    bind_requirement,
    evaluate,
    extract_requirements,
    facts_view,
)

FACTS = {
    "bounding_box_mm": {"x_size": 120.0, "y_size": 120.0, "z_size": 10.0},
    "solid_count": 1,
    "volume_mm3": 88154.1,
    "stl_mesh": {"zero_area_facet_count": 0, "triangle_count": 9096},
    # Feature censuses from the STEP measurement pass; always produced.
    "hole_count": 6,
    "cylindrical_surface_count": 6,
    # One bounded namespace of scalars derived from geometry the kernel already
    # loads. Mirrors `SCALAR_MEASUREMENT_NAMES` in cad_runner.step_measurements;
    # the test below fails the moment the catalogue names one this does not carry.
    "scalar_measurements": {
        "surface_area_mm2": 31234.5,
        "face_count": 20.0,
        "edge_count": 48.0,
        "vertex_count": 32.0,
        "planar_face_count": 14.0,
        "cylindrical_face_count": 6.0,
        "conical_face_count": 0.0,
        "spherical_face_count": 0.0,
        "toroidal_face_count": 0.0,
        "freeform_face_count": 0.0,
        "oriented_size_max_mm": 120.0,
        "oriented_size_mid_mm": 120.0,
        "oriented_size_min_mm": 10.0,
        "center_of_mass_x_mm": 0.0,
        "center_of_mass_y_mm": 0.0,
        "center_of_mass_z_mm": 5.0,
        "largest_hole_diameter_mm": 9.0,
        "smallest_hole_diameter_mm": 9.0,
        "deepest_hole_mm": 10.0,
        "distinct_hole_diameter_count": 1.0,
        "minimum_wall_thickness_mm": 4.0,
        "inner_boundary_count": 12.0,
        "bounding_box_fill_ratio": 0.61,
        "convex_hull_fill_ratio": 0.88,
    },
    # Produced by `opencascade_hole_pattern_metrology`.
    "hole_pattern": {
        "hole_count": 6,
        "hole_diameter_mm": 9.0,
        "bolt_circle_diameter_mm": 92.0,
    },
}


def _req(**kw) -> TypedRequirement:
    payload = {
        "requirement_id": "r-1",
        "source_text": "overall 120 x 120 x 10 mm",
        "kind": "overall_dimension",
        "measurement": "overall_size_x",
        "axis": "x",
        "value": 120.0,
        "rationale": "an outside dimension of the whole part",
    }
    payload.update(kw)
    return TypedRequirement.model_validate(payload)


# ---- the model cannot profit from mis-typing -----------------------------


def test_a_dimension_that_matches_is_proven_against_a_named_measurement():
    binding = bind_requirement(_req(), FACTS)
    assert binding.verdict == "verified_correct"
    # The path is recorded so a verdict can be re-derived by hand.
    assert binding.measurement_path == "bounding_box_mm.x_size"
    assert binding.measured_value == 120.0


def test_a_dimension_that_disagrees_is_verified_wrong():
    """Typing a claim as measurable does not make it pass.

    This is why the model cannot cheat: the host compares numbers.
    """

    binding = bind_requirement(_req(value=95.0), FACTS)
    assert binding.verdict == "verified_wrong"
    assert "measured 120 against 95" in binding.reason


def test_a_missing_measurement_is_not_verifiable_and_names_what_is_missing():
    """Fail-closed, but for a stated reason.

    The old layer refused because a word was absent from a vocabulary. This refuses
    because a measurement is absent, and says which one.
    """

    binding = bind_requirement(_req(), {"bounding_box_mm": {}})
    assert binding.verdict == "not_verifiable"
    assert "bounding_box_mm.x_size" in binding.reason


def test_tolerance_is_respected_and_recorded():
    assert bind_requirement(_req(value=120.03), FACTS).verdict == "verified_correct"
    assert bind_requirement(_req(value=120.3), FACTS).verdict == "verified_wrong"
    tight = bind_requirement(_req(value=120.03, tolerance_mm=0.01), FACTS)
    assert tight.verdict == "verified_wrong"
    assert tight.tolerance_mm == 0.01


@pytest.mark.parametrize(
    ("kind", "measurement", "value", "path"),
    [
        ("solid_count", "solid_count", 1, "solid_count"),
        ("volume", "volume", 88154.1, "volume_mm3"),
        ("feature_count", "hole_count", 6, "hole_count"),
        ("feature_count", "cylindrical_surface_count", 6, "cylindrical_surface_count"),
        ("feature_dimension", "hole_diameter", 9.0, "hole_pattern.hole_diameter_mm"),
        (
            "feature_dimension",
            "bolt_circle_diameter",
            92.0,
            "hole_pattern.bolt_circle_diameter_mm",
        ),
    ],
)
def test_a_nominated_measurement_is_reached(kind, measurement, value, path):
    """Feature metrology is reachable now.

    Kind used to imply the path, so a bore diameter was unprovable purely because no
    branch existed for it. The model nominates the measurement, so every catalogue
    entry is reachable from any requirement it genuinely settles.
    """

    binding = bind_requirement(
        _req(kind=kind, measurement=measurement, axis=None, value=value, tolerance_mm=1.0),
        FACTS,
    )
    assert binding.verdict == "verified_correct"
    assert binding.measurement_path == path


def test_watertight_binds_to_the_mesh_and_fails_on_a_bad_facet():
    good = bind_requirement(
        _req(kind="watertight", measurement="zero_area_facets", axis=None, value=None),
        FACTS,
    )
    assert good.verdict == "verified_correct"
    bad = bind_requirement(
        _req(kind="watertight", measurement="zero_area_facets", axis=None, value=None),
        {**FACTS, "stl_mesh": {"zero_area_facet_count": 3}},
    )
    assert bad.verdict == "verified_wrong"


# ---- what geometry genuinely cannot settle stays unproven ----------------


@pytest.mark.parametrize(
    "kind", ["material", "process", "treatment", "behaviour"]
)
def test_declared_kinds_are_never_counted_as_proven(kind):
    """Unchanged from before, and correct.

    Nothing here lets an unprovable claim count as proven; a rendered solid cannot
    show what a part is made of or what it withstands.
    """

    binding = bind_requirement(
        _req(kind=kind, measurement=None, axis=None, value=None, declared="mild steel"),
        FACTS,
    )
    assert binding.verdict == "not_verifiable"
    assert binding.proven is False


@pytest.mark.parametrize(
    "kind", ["feature_dimension", "feature_count", "feature_presence"]
)
def test_a_feature_with_no_nominated_measurement_stays_unproven(kind):
    """Honest when the catalogue genuinely cannot settle it.

    A single central bore and a chamfer have no catalogue entry, so the model leaves
    `measurement` null and the claim is recorded unproven rather than guessed.
    """

    binding = bind_requirement(
        _req(kind=kind, measurement=None, axis=None, value=9.0), FACTS
    )
    assert binding.verdict == "not_verifiable"
    assert "nominates no measurement" in binding.reason


# ---- schema integrity ---------------------------------------------------


def test_a_nominated_measurement_requires_a_value_to_compare():
    """Nominating a measurement with nothing to compare proves nothing."""

    with pytest.raises(ValidationError, match="requires a value"):
        _req(value=None)


def test_a_count_measurement_requires_a_whole_value():
    with pytest.raises(ValidationError, match="whole"):
        _req(kind="feature_count", measurement="hole_count", axis=None, value=6.5)


def test_an_unprovable_kind_may_not_nominate_a_measurement():
    """Mis-typing is caught in validation rather than producing a bogus pass."""

    with pytest.raises(ValidationError, match="cannot be proven by measurement"):
        _req(kind="material", measurement="overall_size_x", axis=None, value=120.0,
             declared="steel")


def test_a_declared_kind_requires_its_value():
    with pytest.raises(ValidationError):
        _req(kind="material", measurement=None, axis=None, value=None, declared="")


def test_source_text_is_required_so_a_requirement_can_be_traced():
    """A requirement with no span in the brief is one the planner invented."""

    with pytest.raises(ValidationError):
        _req(source_text="")


def test_a_rationale_is_required():
    with pytest.raises(ValidationError):
        _req(rationale="")


def test_requirement_ids_must_be_unique():
    with pytest.raises(ValidationError):
        RequirementSet.model_validate(
            {"requirements": [_req().model_dump(), _req().model_dump()]}
        )


def test_a_solid_count_must_be_whole():
    with pytest.raises(ValidationError, match="whole"):
        _req(kind="solid_count", measurement="solid_count", axis=None, value=1.5)


# ---- report semantics --------------------------------------------------


def test_one_measured_contradiction_blocks_however_many_passed():
    """A single verified_wrong is disqualifying.

    Counting passes against failures would let a mostly-right part publish, which
    is the failure mode the whole system exists to prevent.
    """

    good = _req(requirement_id="r-x")
    bad = _req(requirement_id="r-y", measurement="overall_size_y", axis="y", value=95.0)
    report = evaluate(RequirementSet(requirements=[good, bad]), FACTS)
    assert report.proven == 1
    assert report.wrong == 1
    assert report.as_json()["publishable"] is False


def test_unprovable_requirements_do_not_block_but_are_never_counted_as_passes():
    report = evaluate(
        RequirementSet(
            requirements=[
                _req(requirement_id="r-x"),
                _req(requirement_id="r-m", kind="material", measurement=None,
                     axis=None, value=None, declared="mild steel"),
            ]
        ),
        FACTS,
    )
    payload = report.as_json()
    assert payload["proven"] == 1
    assert payload["not_verifiable"] == 1
    assert payload["publishable"] is True


def test_nothing_proven_is_not_publishable():
    report = evaluate(
        RequirementSet(
            requirements=[
                _req(requirement_id="r-m", kind="material", measurement=None,
                     axis=None, value=None, declared="steel")
            ]
        ),
        FACTS,
    )
    assert report.as_json()["publishable"] is False


# ---- extraction --------------------------------------------------------


class _StructuredModel:
    structured_output_version = 1

    def __init__(self, payloads: list[str]) -> None:
        self.payloads = payloads
        self.prompts: list[str] = []

    def complete_structured(self, prompt, schema, max_tokens=32_768):  # noqa: ARG002
        self.prompts.append(prompt)
        return self.payloads.pop(0), 1, 1


def test_extraction_returns_a_validated_set():
    payload = json.dumps({"requirements": [_req().model_dump()]})
    result = extract_requirements(_StructuredModel([payload]), "overall 120 x 120 x 10 mm")
    assert len(result.requirements) == 1


def test_extraction_re_prompts_with_the_validation_error():
    bad = json.dumps({"requirements": [{**_req().model_dump(), "value": None}]})
    good = json.dumps({"requirements": [_req().model_dump()]})
    model = _StructuredModel([bad, good])
    extract_requirements(model, "overall 120 x 120 x 10 mm")
    assert "REJECTED" in model.prompts[1]


def test_extraction_refuses_a_free_text_model():
    class _Plain:
        def complete(self, prompt, max_tokens=2048):  # noqa: ARG002
            return "{}", 1, 1

    with pytest.raises(ExtractionUnavailable, match="schema-constrained"):
        extract_requirements(_Plain(), "a plate")


def test_extraction_refuses_an_empty_brief():
    with pytest.raises(ExtractionUnavailable):
        extract_requirements(_StructuredModel([]), "   ")


def test_the_prompt_warns_that_mis_typing_fails_rather_than_passes():
    """The model must know a kind is checked, or it will over-claim."""

    from design_planner.typed_requirements import (
        EXTRACTION_PROMPT,
        NOMINATION_ACCURACY,
        catalogue_for_prompt,
    )

    rendered = EXTRACTION_PROMPT.format(
        brief="b", catalogue=catalogue_for_prompt(), nomination_accuracy=NOMINATION_ACCURACY
    )
    assert "compares it to" in rendered
    assert "make it pass; it makes it fail" in rendered
    assert "nominating the wrong one produces a FAILURE" in rendered
    assert "copied from the brief" in EXTRACTION_PROMPT


def test_both_extraction_prompts_carry_the_same_nomination_rule():
    """The two prompts ask for the same judgement and MUST NOT drift apart.

    They did. `EXTRACTION_PROMPT` warned that an outside width is not a hole;
    `RECORD_EXTRACTION_PROMPT` -- the one the assembly pipeline actually calls
    through `extract_for_records` -- did not. Measured 2026-07-31 on a real gearbox
    run, a 130 x 130 x 35 mm part had its 35 mm THICKNESS typed as a bore and was
    refused with "measured 100 against 35". Rendering both here is what stops a
    future improvement from landing in only one of them.
    """

    from design_planner.typed_requirements import (
        EXTRACTION_PROMPT,
        NOMINATION_ACCURACY,
        RECORD_EXTRACTION_PROMPT,
        catalogue_for_prompt,
    )

    rendered = (
        EXTRACTION_PROMPT.format(
            brief="b",
            catalogue=catalogue_for_prompt(),
            nomination_accuracy=NOMINATION_ACCURACY,
        ),
        RECORD_EXTRACTION_PROMPT.format(
            catalogue=catalogue_for_prompt(),
            records="1. r",
            nomination_accuracy=NOMINATION_ACCURACY,
        ),
    )
    for prompt in rendered:
        assert "never interchangeable" in prompt
        assert "35 mm THICK" in prompt
        # Kept clear of the line wrap: the source text breaks between "material"
        # and "itself", so asserting the full sentence would test the wrapping.
        assert "a void in the material" in prompt


def test_no_vocabulary_or_pattern_list_is_consulted():
    """The point of the refactor: nothing here classifies words.

    The previous layer's allowlist was a hardcoded product family -- it is why
    `board` and `prismatic` failed while `impeller` and `volute` passed. This
    asserts the property rather than counting occurrences: the only set in the
    module enumerates KINDS THE HOST CAN MEASURE, which is a capability statement,
    and no geometry or material word list is reachable from here.
    """

    import inspect

    from design_planner import typed_requirements
    from design_planner.typed_requirements import _BINDABLE

    source = inspect.getsource(typed_requirements)
    assert "_VISIBLE_GEOMETRY_TOKENS" not in source
    assert "_MATERIAL_TERM_TOKENS" not in source
    assert "route_verification_term" not in source
    assert "_NON_INSPECTION_REQUIREMENT_PATTERNS" not in source

    # `_BINDABLE` names measurement capabilities, not vocabulary. Every member must
    # be a requirement kind the binder actually handles.
    assert _BINDABLE == {"overall_dimension", "solid_count", "volume", "watertight"}
    matching = {
        "overall_dimension": {"measurement": "overall_size_x", "axis": "x", "value": 120.0},
        "solid_count": {"measurement": "solid_count", "axis": None, "value": 1.0},
        "volume": {"measurement": "volume", "axis": None, "value": 88154.1,
                   "tolerance_mm": 1.0},
        "watertight": {"measurement": "zero_area_facets", "axis": None, "value": None},
    }
    for kind in _BINDABLE:
        binding = bind_requirement(_req(kind=kind, **matching[kind]), FACTS)
        assert binding.verdict != "not_verifiable", (
            f"{kind} is listed bindable but the binder produced no measurement"
        )
        assert binding.measurement_path, f"{kind} bound without naming a measurement"


def test_the_module_compiles_no_regex_over_brief_text():
    """The only regex permitted is the identifier check on requirement ids.

    A regex over brief CONTENT is the thing being removed; a regex over an id format
    is a schema constraint.
    """

    import inspect

    from design_planner import typed_requirements

    source = inspect.getsource(typed_requirements)
    assert source.count("re.compile") == 1
    assert "_IDENTIFIER = re.compile" in source


# ---- the catalogue is a capability list, not a vocabulary -----------------


def test_every_catalogue_entry_resolves_against_a_real_artifact():
    """The catalogue may not claim a capability the host does not have.

    This is what makes it different in kind from the 100-word geometry allowlist it
    replaces. An allowlist decides which LANGUAGE is acceptable and is a hidden
    product family. A catalogue states which MEASUREMENTS exist, and every entry is
    checked here against the measured-fact shape the host actually produces.
    """

    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE, _lookup

    for entry in MEASUREMENT_CATALOGUE:
        value = _lookup(FACTS, entry.path)
        assert value is not None, (
            f"catalogue entry {entry.name!r} points at {entry.path!r}, which the host "
            "does not produce"
        )
        assert isinstance(value, (int, float)) and not isinstance(value, bool)


def test_the_catalogue_names_no_part_and_no_domain():
    """No noun from any product family may appear in a measurement name.

    The replaced allowlist contained `impeller`, `volute`, `crankshaft`, `piston` --
    which is precisely why it worked on two engine families and nothing else.
    """

    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE

    forbidden = (
        "impeller", "volute", "crankshaft", "piston", "camshaft", "flywheel",
        "turbine", "compressor", "engine", "desk", "robot", "gear",
    )
    for entry in MEASUREMENT_CATALOGUE:
        text = f"{entry.name} {entry.path}".lower()
        for noun in forbidden:
            assert noun not in text, f"{entry.name!r} names a product family"


def test_the_catalogue_is_published_to_the_model():
    """A model cannot nominate from a list it is not shown."""

    from design_planner.typed_requirements import (
        MEASUREMENT_CATALOGUE,
        catalogue_for_prompt,
    )

    rendered = catalogue_for_prompt()
    for entry in MEASUREMENT_CATALOGUE:
        assert entry.name in rendered
        assert entry.description in rendered


def test_an_unknown_measurement_name_is_rejected_by_the_schema():
    """A nomination outside the catalogue cannot be smuggled through."""

    with pytest.raises(ValidationError):
        _req(measurement="vibe_check")


# ---- composing the two places measurements live -------------------------


def test_feature_metrology_is_reachable_only_when_the_report_is_composed():
    """Feature metrology is not in `measured_facts`.

    It is produced by the verification adapters and lands in the report's
    `measured_checks` as an `actual` payload. Without composing the two,
    `hole_count` is in the catalogue but unreachable in a real run -- present in a
    fixture and absent in production, which is the worst of both.
    """

    from design_planner.typed_requirements import facts_view

    bare = {"bounding_box_mm": {"x_size": 120.0}, "solid_count": 1}
    report = {
        "measured_checks": [
            {
                "check_id": "hole_pattern_metrology",
                "actual": {
                    "hole_count": 6,
                    "hole_diameter_mm": 9.0,
                    "bolt_circle_diameter_mm": 92.0,
                },
            }
        ]
    }
    unreachable = bind_requirement(
        _req(kind="feature_count", measurement="hole_count", axis=None, value=6.0), bare
    )
    assert unreachable.verdict == "not_verifiable"

    reachable = bind_requirement(
        _req(kind="feature_count", measurement="hole_count", axis=None, value=6.0),
        facts_view(bare, report),
    )
    assert reachable.verdict == "verified_correct"


def test_a_check_that_did_not_run_is_not_merged():
    """A `not_attempted` check leaves a reason, not measurements.

    Merging it would make a missing measurement look present, and the binding would
    then read a value that was never taken.
    """

    from design_planner.typed_requirements import facts_view

    view = facts_view(
        {"solid_count": 1},
        {
            "measured_checks": [
                {
                    "check_id": "hole_pattern_metrology",
                    "actual": {"reason": "fewer than two coplanar holes"},
                }
            ]
        },
    )
    assert "hole_pattern" not in view


def test_the_view_does_not_mutate_hash_bound_measured_facts():
    """`verification_sha256` is computed over `measured_facts`.

    Mutating it to add a convenience namespace would change a hash that other
    evidence is bound to, so the view is read-side only.
    """

    from design_planner.typed_requirements import facts_view

    original = {"solid_count": 1}
    snapshot = dict(original)
    facts_view(
        original,
        {"measured_checks": [{"check_id": "hole_pattern_metrology",
                              "actual": {"hole_count": 6}}]},
    )
    assert original == snapshot


def test_the_view_passes_through_when_there_is_no_report():
    from design_planner.typed_requirements import facts_view

    assert facts_view({"solid_count": 1}, None) == {"solid_count": 1}


def test_zero_is_a_valid_count_because_no_holes_is_a_real_requirement():
    """"No holes" means hole_count == 0.

    Requiring a positive value made the most common NEGATIVE requirement in
    mechanical design inexpressible, and the model was rejected for stating it
    correctly. Measured 2026-07-30 on a live extraction for "a flat rectangular plate
    with flat faces and no holes".
    """

    requirement = _req(
        kind="feature_count", measurement="hole_count", axis=None, value=0.0
    )
    assert requirement.value == 0.0
    binding = bind_requirement(requirement, {**FACTS, "hole_count": 0})
    assert binding.verdict == "verified_correct"


def test_a_plate_that_should_have_no_holes_but_does_is_verified_wrong():
    """The negative requirement has to be falsifiable, or it proves nothing."""

    binding = bind_requirement(
        _req(kind="feature_count", measurement="hole_count", axis=None, value=0.0),
        FACTS,  # this fixture has six holes
    )
    assert binding.verdict == "verified_wrong"
    assert "measured 6 against 0" in binding.reason


@pytest.mark.parametrize("measurement", ["overall_size_x", "volume"])
def test_a_zero_length_or_volume_is_still_rejected(measurement):
    """Zero is meaningful for a count and meaningless for an extent."""

    with pytest.raises(ValidationError, match="must be positive"):
        _req(measurement=measurement, axis="x", value=0.0)


def test_a_negative_count_is_rejected():
    with pytest.raises(ValidationError, match="cannot be negative"):
        _req(kind="feature_count", measurement="hole_count", axis=None, value=-1.0)


def test_a_nominated_measurement_that_never_arrived_blocks_publication():
    """The two kinds of not_verifiable are not the same kind.

    A requirement that NAMED a measurement and received none is an evidence gap: the
    model said exactly how to prove it and the host produced no number. Passing that
    would be the same false-green as the regexes, wearing a schema.
    """

    report = evaluate(
        RequirementSet(
            requirements=[
                _req(measurement="overall_size_x", axis="x", value=600.0),
                _req(
                    requirement_id="req-holes",
                    kind="feature_count",
                    measurement="hole_count",
                    axis=None,
                    value=4.0,
                ),
            ]
        ),
        # x is measurable here; no feature census was produced.
        {"bounding_box_mm": {"x_size": 600.0}},
    )
    payload = report.as_json()
    assert payload["proven"] == 1
    assert payload["verified_wrong"] == 0
    assert payload["blocked_nominations"] == ["hole_count"]
    assert payload["publishable"] is False


def test_a_declared_only_requirement_does_not_block():
    """Material and process nominate nothing and are recorded declared-not-proven.

    That was always the correct handling: the layer never claimed to prove them, so
    it must not now pretend they are gaps.
    """

    report = evaluate(
        RequirementSet(
            requirements=[
                _req(measurement="overall_size_x", axis="x", value=600.0),
                TypedRequirement(
                    requirement_id="req-material",
                    source_text="machined from aluminium",
                    kind="material",
                    declared="aluminium",
                    rationale="stated by the brief, not measurable from geometry",
                ),
            ]
        ),
        {"bounding_box_mm": {"x_size": 600.0}},
    )
    payload = report.as_json()
    assert payload["not_verifiable"] == 1
    assert payload["blocked_nominations"] == []
    assert payload["publishable"] is True


def test_no_holes_is_now_provable_end_to_end():
    """The whole point of the census: a NEGATIVE requirement earns evidence.

    Before the kernel's hole census reached the verifier, "no holes" nominated
    `hole_count`, no measurement arrived, and the part could not publish. The count
    was being taken inside containment and discarded on the way out.
    """

    report = evaluate(
        RequirementSet(
            requirements=[
                _req(measurement="overall_size_x", axis="x", value=600.0),
                _req(
                    requirement_id="req-no-holes",
                    kind="feature_count",
                    measurement="hole_count",
                    axis=None,
                    value=0.0,
                ),
            ]
        ),
        {"bounding_box_mm": {"x_size": 600.0}, "hole_count": 0},
    )
    payload = report.as_json()
    assert payload["proven"] == 2
    assert payload["blocked_nominations"] == []
    assert payload["publishable"] is True


def test_an_artifact_measured_before_the_census_still_reads_its_hole_count():
    """Fall back to pattern metrology rather than call a taken measurement missing."""

    view = facts_view(
        {"bounding_box_mm": {"x_size": 120.0}},
        {
            "measured_checks": [
                {
                    "check_id": "hole_pattern_metrology",
                    "actual": {"hole_count": 6, "hole_diameter_mm": 9.0},
                }
            ]
        },
    )
    assert view["hole_count"] == 6


def test_the_fallback_never_invents_a_count():
    """No census and no pattern means the requirement stays undecided."""

    view = facts_view({"bounding_box_mm": {"x_size": 120.0}}, None)
    assert "hole_count" not in view


def test_the_nominatable_enum_and_the_catalogue_can_never_drift():
    """The enum is what the model may nominate; the catalogue is what the host takes.

    If they drift, either the model can name a measurement nobody performs (which now
    BLOCKS publication, since an unmeasured nomination is an evidence gap), or the
    host performs one the model can never ask for. Both are silent.
    """

    import typing

    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE, MeasurementName

    assert {item.name for item in MEASUREMENT_CATALOGUE} == set(
        typing.get_args(MeasurementName)
    )


def test_every_catalogue_path_is_unique():
    """Two names for one measurement would double-count a single piece of evidence."""

    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE

    paths = [item.path for item in MEASUREMENT_CATALOGUE]
    assert len(paths) == len(set(paths))


# --- The host already knows the envelope. The model must not be able to contradict it.


def test_the_declared_envelope_overrides_a_mistyped_axis():
    """Measured three runs running: a brace allocated 1320 x 20 x 100 was typed
    `z_size = 20` and built `z = 100`. Its own allocation and its own requirement
    disagreed about which axis was which, and the part was refused for a
    contradiction that never had to exist."""

    from design_planner.universal_planner import (
        _declared_envelope_mm,
        _normalize_parameter_inputs,
    )

    envelope = _declared_envelope_mm(
        _normalize_parameter_inputs(
            {
                "overall_x_mm": {"source_value": 1320.0, "unit": "mm", "value_si": 1.32},
                "overall_y_mm": {"source_value": 20.0, "unit": "mm", "value_si": 0.02},
                "overall_z_mm": {"source_value": 100.0, "unit": "mm", "value_si": 0.1},
            }
        )
    )
    assert envelope == {
        "overall_size_x": 1320.0,
        "overall_size_y": 20.0,
        "overall_size_z": 100.0,
    }
    # The value the model typed for z (20.0) loses to the declared 100.0.
    assert envelope["overall_size_z"] == 100.0


def test_no_declared_envelope_leaves_the_model_typing_alone():
    """With nothing authoritative to check against, overriding would be inventing."""

    from design_planner.universal_planner import (
        _declared_envelope_mm,
        _normalize_parameter_inputs,
    )

    assert _declared_envelope_mm(_normalize_parameter_inputs({})) == {}


def test_a_partial_envelope_only_overrides_the_axes_it_states():
    from design_planner.universal_planner import (
        _declared_envelope_mm,
        _normalize_parameter_inputs,
    )

    envelope = _declared_envelope_mm(
        _normalize_parameter_inputs(
            {"overall_x_mm": {"source_value": 600.0, "unit": "mm", "value_si": 0.6}}
        )
    )
    assert envelope == {"overall_size_x": 600.0}


def test_only_overall_dimensions_are_host_authoritative():
    """A hole diameter is NOT knowable from the envelope; overriding one would be
    the host inventing a measurement it never took."""

    from design_planner.universal_planner import _ENVELOPE_MEASUREMENTS

    assert set(_ENVELOPE_MEASUREMENTS) == {
        "overall_size_x",
        "overall_size_y",
        "overall_size_z",
    }


# ---- a nomination must be settleable on THIS part --------------------------
#
# `hole_diameter` comes from pattern metrology, which refuses unless at least two
# coplanar parallel holes exist. So a part with ONE bore produces no `hole_pattern`
# namespace at all, and a requirement nominating `hole_diameter` for that bore can
# never be settled either way -- while the census that always runs has the bore's
# diameter in hand. Measured 2026-07-29: a real refusal on a correct part.
#
# The fix is at the nomination, not the gate. A measurement that cannot be produced
# must not read like one that can, so the precondition belongs in the DESCRIPTION
# the model is shown -- not in a comment it never sees.


def test_pattern_measurements_publish_their_precondition_to_the_model():
    from design_planner.typed_requirements import (
        MEASUREMENTS_BY_NAME,
        catalogue_for_prompt,
    )

    rendered = catalogue_for_prompt()
    for name in ("hole_diameter", "bolt_circle_diameter"):
        description = MEASUREMENTS_BY_NAME[name].description
        assert "pattern" in description
        # The model must be able to tell that this needs more than one hole.
        assert "two" in description, name
        assert description in rendered


def test_the_census_diameters_say_they_need_no_pattern():
    """The measurement a single bore should nominate must say so itself."""

    from design_planner.typed_requirements import MEASUREMENTS_BY_NAME

    for name in ("largest_hole_diameter", "smallest_hole_diameter"):
        description = MEASUREMENTS_BY_NAME[name].description
        assert "no pattern" in description, name


def test_both_extraction_prompts_warn_that_a_precondition_fails_unsafely():
    """A wrong nomination FAILS; an unproducible one is never decided at all.

    Those are different, and only the first is what the prompt already warned
    about. A model that reads "nominating the wrong one produces a FAILURE" has no
    reason to expect a nomination that produces nothing.
    """

    from design_planner.typed_requirements import (
        EXTRACTION_PROMPT,
        RECORD_EXTRACTION_PROMPT,
    )

    for prompt in (EXTRACTION_PROMPT, RECORD_EXTRACTION_PROMPT):
        flowed = " ".join(prompt.split())
        assert "PRECONDITION" in flowed
        assert "cannot fail SAFELY" in flowed
        assert "produces no number at all" in flowed
        # And it must say which way to go, or the warning is only a warning.
        assert "settled by the hole census, not by pattern metrology" in flowed


def test_a_declining_routine_reports_its_reason_for_the_paths_it_owns():
    from design_planner.typed_requirements import unproduced_measurement_reason

    reason = "fewer than two coplanar, parallel holes establish no pattern plane"
    report = {
        "measured_checks": [
            {
                "check_id": "hole_pattern_metrology",
                "implementation_status": "not_attempted",
                "actual": {"reason": reason},
            }
        ]
    }
    assert unproduced_measurement_reason("hole_pattern.hole_diameter_mm", report) == reason
    assert (
        unproduced_measurement_reason("hole_pattern.bolt_circle_diameter_mm", report)
        == reason
    )


def test_no_reason_is_invented_for_a_path_no_check_owns():
    """Reporting a gap may not become a way of filling one."""

    from design_planner.typed_requirements import unproduced_measurement_reason

    report = {
        "measured_checks": [
            {
                "check_id": "hole_pattern_metrology",
                "actual": {"reason": "no pattern plane"},
            }
        ]
    }
    # The scalar census is produced by the measurement pass, not by a report check,
    # so nothing here can explain its absence and nothing is guessed.
    assert (
        unproduced_measurement_reason(
            "scalar_measurements.largest_hole_diameter_mm", report
        )
        is None
    )
    assert unproduced_measurement_reason("hole_pattern.hole_diameter_mm", None) is None
    assert unproduced_measurement_reason("hole_pattern.hole_diameter_mm", {}) is None


def test_a_check_that_ran_leaves_no_reason_to_report():
    """A produced measurement is not a gap, so it has no explanation to give."""

    from design_planner.typed_requirements import unproduced_measurement_reason

    report = {
        "measured_checks": [
            {
                "check_id": "hole_pattern_metrology",
                "implementation_status": "implemented",
                "actual": {"hole_count": 6, "hole_diameter_mm": 8.0},
            }
        ]
    }
    assert unproduced_measurement_reason("hole_pattern.hole_diameter_mm", report) is None


# --- A BOUND IS NOT A TARGET. Measured 2026-07-30: adding a minimum-wall clause to
# --- part briefs refused SEVEN parts with "measured 2 against 1", "measured 8
# --- against 1", "measured 35 against 1" -- every one comfortably satisfying the
# --- bound it was being failed for.


def _wall(value, comparison="at_least"):
    return TypedRequirement(
        requirement_id="r-wall",
        source_text="every wall at least 1 mm thick",
        kind="feature_dimension",
        measurement="minimum_wall_thickness",
        value=1.0,
        comparison=comparison,
        rationale="the brief states a minimum",
    ), {"scalar_measurements": {"minimum_wall_thickness_mm": value}}


@pytest.mark.parametrize("measured", [1.0, 2.0, 8.0, 35.0])
def test_any_value_above_a_minimum_satisfies_it(measured):
    requirement, facts = _wall(measured)
    assert bind_requirement(requirement, facts).verdict == "verified_correct"


def test_a_value_below_a_minimum_still_fails():
    """The defect this clause exists to catch: a 0.053 mm wall on a piston ring."""

    requirement, facts = _wall(0.0533)
    binding = bind_requirement(requirement, facts)
    assert binding.verdict == "verified_wrong"
    assert "minimum of 1" in binding.reason


def test_a_bound_carries_no_tolerance():
    """Widening "at least 1 mm" by a tolerance would accept 0.95 mm -- the very value
    the bound exists to reject."""

    requirement, facts = _wall(0.95)
    assert bind_requirement(requirement, facts).verdict == "verified_wrong"


def test_at_most_is_the_mirror():
    requirement, facts = _wall(0.5, comparison="at_most")
    assert bind_requirement(requirement, facts).verdict == "verified_correct"
    requirement, facts = _wall(5.0, comparison="at_most")
    assert bind_requirement(requirement, facts).verdict == "verified_wrong"


def test_comparison_defaults_to_equals_so_nothing_typed_earlier_changes():
    requirement, facts = _wall(2.0, comparison="equals")
    assert bind_requirement(requirement, facts).verdict == "verified_wrong"
    assert TypedRequirement(
        requirement_id="r",
        source_text="600 mm wide",
        kind="overall_dimension",
        measurement="overall_size_x",
        axis="x",
        value=600.0,
        rationale="an exact dimension",
    ).comparison == "equals"


# --- THE GENERAL RULE: a measurement is either always produced or conditional on a
# --- feature, and the two kinds of absence mean opposite things. Without this, every
# --- conditional measurement is a trap. Measured 2026-07-31: a minimum-wall
# --- requirement refused a wrist pin, two valves and a connecting rod -- solid parts
# --- with no wall to measure -- and dropped publication from 6/7 to 4/10.


def test_every_catalogue_entry_declares_whether_it_is_always_produced():
    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE

    for entry in MEASUREMENT_CATALOGUE:
        assert entry.availability in {"always", "conditional"}
        if entry.availability == "conditional":
            assert entry.precondition.strip(), entry.name


def test_a_conditional_measurement_may_not_omit_its_precondition():
    """An absent value that cannot be explained is indistinguishable from a defect."""

    from design_planner.typed_requirements import Measurement

    with pytest.raises(ValidationError, match="must say what a part needs"):
        Measurement(
            name="x", path="p", unit="mm", description="d", availability="conditional"
        )


def test_an_always_measurement_may_not_claim_a_precondition():
    """A precondition that is never true is a claim nobody can act on."""

    from design_planner.typed_requirements import Measurement

    with pytest.raises(ValidationError, match="never true"):
        Measurement(
            name="x", path="p", unit="mm", description="d", precondition="something"
        )


def test_a_conditional_measurement_a_part_cannot_have_is_inapplicable_not_failed():
    requirement = _req(
        kind="feature_dimension",
        measurement="minimum_wall_thickness",
        axis=None,
        value=1.0,
    )
    binding = bind_requirement(requirement, {"bounding_box_mm": {"x_size": 10.0}})
    assert binding.verdict == "not_applicable"
    assert "does not apply" in binding.reason


def test_an_unconditional_measurement_that_is_absent_still_blocks():
    """The host owed a number here and did not produce one. That is a real gap."""

    binding = bind_requirement(
        _req(measurement="overall_size_x", axis="x", value=600.0), {}
    )
    assert binding.verdict == "not_verifiable"


def test_an_inapplicable_requirement_does_not_block_publication():
    """Blocking would refuse a correct part for lacking a feature nobody required."""

    report = evaluate(
        RequirementSet(
            requirements=[
                _req(measurement="overall_size_x", axis="x", value=600.0),
                _req(
                    requirement_id="req-wall",
                    kind="feature_dimension",
                    measurement="minimum_wall_thickness",
                    axis=None,
                    value=1.0,
                ),
            ]
        ),
        {"bounding_box_mm": {"x_size": 600.0}},
    )
    payload = report.as_json()
    assert payload["not_applicable"] == 1
    assert payload["blocked_nominations"] == []
    assert payload["publishable"] is True


def test_an_inapplicable_requirement_is_still_credited_with_nothing():
    """Not blocking is not the same as passing."""

    report = evaluate(
        RequirementSet(
            requirements=[
                _req(
                    requirement_id="req-wall",
                    kind="feature_dimension",
                    measurement="minimum_wall_thickness",
                    axis=None,
                    value=1.0,
                )
            ]
        ),
        {"bounding_box_mm": {"x_size": 600.0}},
    )
    payload = report.as_json()
    assert payload["proven"] == 0
    # Nothing was proven, so there is nothing to publish on.
    assert payload["publishable"] is False


def test_a_conditional_measurement_that_IS_present_is_checked_normally():
    """Being conditional is not an escape hatch -- when the feature exists, the
    measurement binds exactly like any other."""

    requirement = _req(
        kind="feature_dimension",
        measurement="minimum_wall_thickness",
        axis=None,
        value=1.0,
    )
    facts = {"scalar_measurements": {"minimum_wall_thickness_mm": 0.05}}
    assert bind_requirement(requirement, facts).verdict == "verified_wrong"


def test_global_settled_terms_are_empty_until_a_part_nominates_measurement():
    """No catalogue entry proves a shape claim merely by existing.

    Every former global term requires this part's qualifying nomination before its
    render gate may be removed. Claims a catalogue cannot settle remain visible.
    """

    from design_planner.typed_requirements import terms_settled_by_measurement

    assert terms_settled_by_measurement() == frozenset()


def test_settled_terms_are_declared_only_for_nominated_measurements():
    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE

    assert {
        term
        for entry in MEASUREMENT_CATALOGUE
        for term in entry.settles_when_nominated
    } == {
        "hole", "holes", "flat", "face", "faces", "circular", "cylinder",
        "cylindrical", "round", "chamfer", "taper", "tapered", "fillet",
        "rounded", "curved", "twisted", "cutout", "groove", "hollow", "opening",
        "pocket", "slot",
    }
    assert all(not entry.settles_terms for entry in MEASUREMENT_CATALOGUE)


def test_shell_and_bore_remain_render_claims_without_proving_measurement():
    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE

    nominated = {
        term
        for entry in MEASUREMENT_CATALOGUE
        for term in entry.settles_when_nominated
    }
    assert "shell" not in nominated
    assert "bore" not in nominated




def test_a_term_no_measurement_settles_still_goes_to_vision():
    """A rib and a profile ARE visible features and nothing counts them. Routing
    everything away from vision would leave real shape claims unchecked."""

    from design_planner.typed_requirements import terms_settled_by_measurement

    settled = terms_settled_by_measurement()
    for term in ("rib", "profile", "deck", "flange", "skirt", "boss"):
        assert term not in settled, term


def test_every_settled_term_is_a_word_the_allocation_may_actually_use():
    """A term settled by a measurement but absent from the vocabulary would be dead
    configuration -- it can never appear in a description, so it can never be routed."""

    from design_planner.dimensional_allocation import GEOMETRY_VOCABULARY
    from design_planner.typed_requirements import terms_settled_by_measurement

    unknown = terms_settled_by_measurement() - GEOMETRY_VOCABULARY
    assert not unknown, f"settled terms the allocation cannot produce: {sorted(unknown)}"


def test_both_extraction_prompts_teach_the_convexity_nomination():
    """A measurement the model is never told about is a measurement nobody nominates.

    Both prompts must carry it, and both must carry the CAVEAT: a plain shaft, pin, key
    or ball measures exactly 1.0 and is correct. Measured 2026-07-31 -- every part a
    render refused as shapeless measured 1.0, and so did a correct drive shaft, so
    teaching the signal without the exception would refuse correct parts.
    """

    from design_planner.typed_requirements import (
        EXTRACTION_PROMPT,
        RECORD_EXTRACTION_PROMPT,
    )

    for prompt in (EXTRACTION_PROMPT, RECORD_EXTRACTION_PROMPT):
        assert "convex_hull_fill_ratio" in prompt
        assert "legitimately" in prompt and "shaft" in prompt


def test_a_shaped_part_requirement_binds_against_convexity():
    requirement = _req(
        kind="feature_presence",
        measurement="convex_hull_fill_ratio",
        axis=None,
        value=0.95,
        comparison="at_most",
    )
    blob = {"scalar_measurements": {"convex_hull_fill_ratio": 1.0}}
    shaped = {"scalar_measurements": {"convex_hull_fill_ratio": 0.53}}
    assert bind_requirement(requirement, blob).verdict == "verified_wrong"
    assert bind_requirement(requirement, shaped).verdict == "verified_correct"


def test_conditional_measurements_name_their_gate_in_the_allocator_prompt() -> None:
    """#53. The prompt must say what establishes a precondition, not only that one exists.

    Measured on bench-e2 across 10 assemblies: 44 of 47 conditional nominations arrived
    with no sibling feature satisfying their gate. Six connecting-rod-shaped parts
    nominated `hole_diameter`, which needs `hole_count >= 2`, and allocated no hole count
    at all. Those became the dominant refusal family -- 38 clauses, twice the next.

    The old text said "only if the part HAS the feature", which names a condition without
    naming what would establish it. A model reading it nominates a bore for a part that
    conceptually has holes and never states the count that proves it.

    Asserted against the live catalogue rather than a literal string, so a new conditional
    measurement cannot be added without its gate appearing here.
    """

    from design_planner.dimensional_allocation import _feature_measurements_for_prompt
    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE

    rendered = _feature_measurements_for_prompt()
    gated = [
        entry
        for entry in MEASUREMENT_CATALOGUE
        if entry.availability == "conditional"
        and entry.precondition_measurement
        and not entry.name.startswith(("overall_size", "oriented_size", "bounding_box"))
        and entry.unit in {"mm", "count", "deg"}
    ]
    assert gated, "the catalogue must still carry gated conditional measurements"
    for entry in gated:
        # Assert the FACTS -- gate name and threshold -- not the sentence carrying them.
        # An earlier version pinned the literal phrase "state hole_count >= 2 too", which
        # made the test fail when that wording was changed for a measured reason: framing
        # the gate as a task rather than a property drove the allocator to abandon
        # conditional measurements entirely (quadcopter, 3 distinct -> 1).
        expected = (
            f"{entry.precondition_measurement} >= {entry.precondition_minimum:g}"
        )
        assert expected in rendered, (
            f"{entry.name} is conditional on {entry.precondition_measurement} and the "
            f"allocator prompt does not say so; expected {expected!r}"
        )
        # ...and the gate must be attached to its own measurement, not floating elsewhere
        # in the text.
        entry_index = rendered.index(f"{entry.name} [")
        assert expected in rendered[entry_index : entry_index + 120], (
            f"{entry.name}'s gate is stated somewhere, but not alongside the measurement"
        )

    # A conditional measurement with NO gate must not invent one.
    ungated = [
        entry
        for entry in MEASUREMENT_CATALOGUE
        if entry.availability == "conditional" and not entry.precondition_measurement
    ]
    for entry in ungated:
        assert f"{entry.name} [" in rendered
        assert f"{entry.name} [{entry.unit}] (state" not in rendered


def _gate_test_part(features):
    from design_planner.dimensional_allocation import AllocatedDimension, AllocatedPart

    def dimension(axis: str, value: float) -> AllocatedDimension:
        return AllocatedDimension(
            axis=axis, value_mm=value, basis="stated", derivation="stated"
        )

    return AllocatedPart(
        part_key="p",
        part_name="P",
        geometric_description="cylindrical ring",
        manufacturing_process="milled",
        manufacturing_process_derivation="milled per spec",
        material="4140 steel",
        material_derivation="stated",
        dimensions=[dimension("x", 130.0), dimension("y", 130.0), dimension("z", 35.0)],
        features=features,
    )


def _gate_test_feature(measurement: str, value: float):
    from design_planner.dimensional_allocation import AllocatedFeature

    return AllocatedFeature(
        name=f"{measurement} feature",
        measurement=measurement,
        value=value,
        comparison="at_least",
        basis="stated",
        derivation="stated",
    )


def test_a_conditional_feature_must_state_the_feature_that_proves_it() -> None:
    """#53's backstop. A nomination the host cannot take is rejected at allocation.

    `hole_diameter` is conditional on `hole_count >= 2`. Nominating it without allocating
    the holes yields a requirement nothing can settle: the precondition is unmet, the
    measurement is never taken, and C7 refuses the part for a feature it was never told to
    build.

    Measured on bench-e2, 77 parts: 44 of 47 conditional nominations arrived with no
    satisfying sibling, producing the dominant refusal family at 38 clauses.

    THE ORDER MATTERED. This guard was deliberately NOT shipped at 44 of 47 -- fail-closed
    there is a wall, not a backstop, turning a common mistake into a total outage. Only
    after the prompt began naming each gate, and a four-stroke re-measure moved to 3
    satisfied of 5, did a backstop become proportionate.

    The full matrix, because the middle case is where these guards go wrong:
        hole_diameter alone            -> rejected, no sibling
        hole_diameter + hole_count 1   -> rejected, sibling below the threshold
        hole_diameter + hole_count 2   -> accepted
        face_count alone               -> accepted, availability is always
        no features                    -> accepted
    """

    import pytest as _pytest

    with _pytest.raises(Exception, match="state hole_count as its own feature"):
        _gate_test_part([_gate_test_feature("hole_diameter", 8.0)])

    # A sibling that exists but does not clear the threshold is still a failure. Without
    # this case the guard could check presence only and pass a hole_count of 1.
    with _pytest.raises(Exception, match="but hole_count is stated as 1"):
        _gate_test_part(
            [
                _gate_test_feature("hole_diameter", 8.0),
                _gate_test_feature("hole_count", 1.0),
            ]
        )

    # Satisfied, and an always-available measurement needs no sibling at all.
    _gate_test_part(
        [
            _gate_test_feature("hole_diameter", 8.0),
            _gate_test_feature("hole_count", 2.0),
        ]
    )
    _gate_test_part([_gate_test_feature("face_count", 100.0)])
    _gate_test_part([])


def test_ratio_measurements_are_offered_to_the_allocator() -> None:
    """#57. A measurement the prompt never renders cannot be nominated.

    I twice recorded that `bounding_box_fill_ratio` was "offered and never chosen".
    Measured: it was never offered. `_feature_measurements_for_prompt` filtered on
    `entry.unit not in {"mm", "count", "deg"}`, which silently dropped every ratio-valued
    entry, and separately on any name starting with `bounding_box`.

    The cost was real. A brief saying "hollow rectangular block" had no measurement to
    nominate for hollowness, so the word went to vision, and vision cannot see hollowness
    from an external render -- four refusals on one bench assembly.

    Asserted against the live catalogue rather than a literal list, so a new ratio or area
    measurement cannot be added and silently dropped again.
    """

    from design_planner.dimensional_allocation import _feature_measurements_for_prompt
    from design_planner.typed_requirements import MEASUREMENT_CATALOGUE

    rendered = _feature_measurements_for_prompt()

    # The envelope entries stay out: `dimensions` already carries them, and offering them
    # here invites a part's own thickness to be typed as a bore.
    for entry in MEASUREMENT_CATALOGUE:
        if entry.name.startswith(("overall_size", "oriented_size", "bounding_box_mm")):
            assert f"{entry.name} [" not in rendered, entry.name

    # Everything else is eligible, including ratio-valued entries.
    offered = [
        entry
        for entry in MEASUREMENT_CATALOGUE
        if not entry.name.startswith(("overall_size", "oriented_size", "bounding_box_mm"))
    ]
    missing = [entry.name for entry in offered if f"{entry.name} [" not in rendered]
    assert not missing, f"catalogue entries the allocator is never shown: {missing}"

    ratios = [entry.name for entry in offered if entry.unit == "ratio"]
    assert ratios, "the catalogue must still carry ratio measurements for this to mean anything"


def test_the_feature_schema_carries_no_worked_examples() -> None:
    """The JSON schema is a SECOND prompt channel, and it was anchoring on holes.

    pydantic puts a model's `__doc__` into the generated schema description, so every word
    of `AllocatedFeature`'s docstring reached the allocator as instruction. It ran to 1,344
    characters and repeated the same bore-and-hole examples the prompt already gives.

    Measured across 77 bench parts: 8 of 25 offered measurements were ever nominated, and
    42 of 62 nominations were `hole_diameter`.

    The reasoning is preserved as a comment above the class, where a human reads it and the
    model does not.
    """

    import json

    from design_planner.dimensional_allocation import DimensionalAllocation

    schema = json.dumps(DimensionalAllocation.model_json_schema()).lower()
    for word in ("bore", "hole", "gear", "shaft", "piston"):
        assert word not in schema, f"{word!r} is a product-shaped example in the schema"

    # ...AND IT MUST STILL TEACH. Stripping the examples the first time also stripped the
    # only statement that a feature can be an internal DIMENSION rather than a count.
    # Measured on three live quadcopter runs, 11 parts each: nominations went from
    # 3 distinct (11 hole_diameter, 4 bolt_circle_diameter, 2 hole_count) to 1 distinct
    # (11 hole_count). Parts then published having promised less, which is the silent
    # weakening this project exists to prevent.
    #
    # So the description must name the KINDS of value a feature carries. Without this
    # assertion, "neutral" and "empty" are indistinguishable to the test.
    description = DimensionalAllocation.model_json_schema()["$defs"]["AllocatedFeature"][
        "description"
    ].lower()
    for kind in ("dimension", "count", "ratio"):
        assert kind in description, (
            f"the schema no longer tells the allocator a feature can be a {kind}; "
            "removing the product examples must not remove the teaching"
        )
