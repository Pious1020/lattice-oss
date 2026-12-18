from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest

from agent_orchestrator import cad_verification
from engineering_workspaces.generated_workspace import GeneratedEngineeringWorkspace
from engineering_workspaces.publication import CheckStatus

import agent_orchestrator.generated_cad as generated_cad
from agent_orchestrator.generated_cad import (
    GeneratedCadExecutionError,
    GeneratedCadExecutor,
    GeneratedCadRequest,
)


def test_host_constraint_reaches_canonical_state_with_typed_threshold() -> None:
    request = GeneratedCadRequest.from_text("Create a rectangular solid.")
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[cnc]",
                    }
                ]
            },
        ),
    )
    requirement = next(
        item
        for item in state.spec.requirements
        if item.original_wording == "minimum wall thickness"
    )
    assert requirement.id.startswith("host-constraint-")
    assert requirement.requirement_type == "host_constraint"
    assert requirement.acceptance_threshold == {
        "kind": "feature_dimension",
        "measurement": "minimum_wall_thickness",
        "path": "scalar_measurements.minimum_wall_thickness_mm",
        "unit": "mm",
        "value": 1.0,
        "comparison": "at_least",
    }


@pytest.mark.parametrize(
    "overrides",
    (
        {"measurement": "not_a_measurement"},
        {"value": float("inf")},
        {"comparison": "strictly_greater"},
        # An unrecognised BASIS belongs with the other three. Measured 2026-08-02,
        # "policy_default", "assumed" and the literal "total nonsense" all produced
        # a byte-identical requirement record, because the field was read and
        # discarded. The allocator sets it deliberately and documents that a policy
        # default may gate publication where an assumption may not, so an
        # unrecognised value means the allocator and this reader have drifted.
        {"basis": "total nonsense"},
    ),
)
def test_host_constraint_rejects_invalid_typed_nomination(overrides: dict[str, object]) -> None:
    constraint = {
        "name": "minimum wall thickness",
        "measurement": "minimum_wall_thickness",
        "value": 1.0,
        "comparison": "at_least",
        "basis": "policy_default",
    }
    constraint.update(overrides)
    request = GeneratedCadRequest.from_text("Create a rectangular solid.")
    with pytest.raises(GeneratedCadExecutionError, match="host constraint"):
        GeneratedCadExecutor._canonical_state_for_request(
            request, ({"host_constraints": [constraint]},)
        )


def test_proven_measurement_fact_masks_only_matching_number_in_context() -> None:
    coverage = generated_cad._QuantitativeClaimCoverage(
        proven_measurement_facts=(
            (
                frozenset({"bore", "diameter"}),
                (10.0,),
                None,
            ),
        )
    )
    assert coverage.unverified_requirements(
        "Create a bore diameter of 10 mm and an outer diameter of 20 mm."
    ) == ("unit-bearing-scalar",)
    assert coverage.unverified_requirements(
        "Create a bore diameter of 10 mm."
    ) == ()


def test_publication_checks_return_canonical_coverage_classes() -> None:
    request = GeneratedCadRequest.from_text(
        "Create a rectangular solid with a bore diameter of 10 mm."
    )
    checks, limitations, verifications, incomplete, coverage_classes, _proven = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts={"solid_count": 1}),
            canonical_state=GeneratedCadExecutor._canonical_state_for_request(request),
            verification_report=None,
        )
    )
    assert checks
    assert limitations
    assert verifications
    assert incomplete is True
    assert coverage_classes == ("unit-bearing-scalar",)


def test_publication_checks_use_proven_threshold_to_clear_exact_claim() -> None:
    request = GeneratedCadRequest.from_text(
        "Create a rectangular solid with a minimum wall thickness of 1 mm."
    )
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                    }
                ]
            },
        ),
    )
    _checks, _limitations, _verifications, incomplete, coverage_classes, _proven = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(
                measured_facts={
                    "solid_count": 1,
                    "scalar_measurements": {"minimum_wall_thickness_mm": 1.0},
                }
            ),
            canonical_state=state,
            verification_report=None,
        )
    )
    assert incomplete is False
    assert coverage_classes == ()


def test_a_proven_measurement_clears_one_span_not_every_equal_number() -> None:
    """One measurement settles ONE claim. Anything else is a false green.

    Found by adversarial review 2026-08-02 against the first version of the proven-
    threshold path, which masked every equal number whose context shared any one
    semantic token. Measured on that code:

        proven {bore, diameter} = 10
        "Create first bore diameter 10 mm and second bore diameter 10 mm."  -> ()
        "Create bore diameter 10 mm and plate thickness 10 mm."             -> ()

    A single measured bore cleared a second stated bore, and cleared an unrelated
    thickness that merely happened to share the number. Both directions are asserted
    here because the two guards are independent: requiring all semantic tokens alone
    still clears two identical bores, and masking a single span alone still clears the
    equal thickness.
    """

    coverage = generated_cad._QuantitativeClaimCoverage(
        proven_measurement_facts=((frozenset({"bore", "diameter"}), (10.0,), None),)
    )

    # One proven bore does not settle a second stated bore.
    assert coverage.unverified_requirements(
        "Create first bore diameter 10 mm and second bore diameter 10 mm."
    ) == ("unit-bearing-scalar",)

    # A proven bore does not settle an unrelated quantity of equal magnitude.
    assert coverage.unverified_requirements(
        "Create bore diameter 10 mm and plate thickness 10 mm."
    ) == ("unit-bearing-scalar",)

    # The claim it genuinely proved still clears, or the mechanism is useless.
    assert coverage.unverified_requirements("Create bore diameter 10 mm.") == ()

    # RESIDUAL, ASSERTED SO IT IS VISIBLE RATHER THAN FORGOTTEN.
    #
    # A span sharing only SOME of the fact's tokens still clears, so a proven
    # "bore diameter 10" clears a bare "a diameter 10 mm". Requiring every token was
    # tried and rejected: the token set is built from the requirement wording, the
    # measurement name, its kind and its dotted path, so it carries structural noise
    # ("scalar", "measurements") that no brief contains, and the rule rejected
    # legitimate clears.
    #
    # This is weaker than the two cases above but is not the same defect: the value
    # matches exactly AND a measurement term is shared. Tightening it needs the
    # semantic tokens to come from a curated field rather than a path string, which is
    # the scoped-claim work in PLAN_2026-08-02 P1.5. Recorded here so that change has
    # a test to flip.
    assert coverage.unverified_requirements("Create a diameter 10 mm.") == ()


def _published_part_ir(executor) -> dict:
    """The part_ir manifest as a reader would find it, via the artifact store.

    `_RecordingBatchStore` keeps every published batch, and the manifest is the
    `part_ir` item's `content`. Going through the store rather than the filesystem
    is the only way to see it: artifacts are content-addressed, so nothing named
    `part_ir.json` is ever written.
    """

    for batch in executor.artifact_store.batches:
        for item in batch:
            if item.kind == "part_ir":
                return json.loads(item.content.decode("utf-8"))
    raise AssertionError("no part_ir artifact was published")


def test_an_allocator_shaped_brief_reaches_full_publication(tmp_path) -> None:
    """P0.5 POSITIVE CONTROL. The brief shape production actually emits must publish.

    WHY THIS EXISTS
    This system published zero parts for its entire history. The one end-to-end test
    that reached `verified_for_stated_requirements` used

        "make a twisted three-lobed sculptural solid with overall envelope
         101.6 x 76.2 x 50.8 mm"

    which states its envelope ONCE and carries no wall clause -- a shape
    `part_brief_with_envelope` could not produce. Measured 2026-08-02, every allocated
    brief stated the envelope twice and added a host-written minimum wall, and each of
    those independently raised `unit-bearing-scalar`, forcing PRELIMINARY.

    So the suite was green on a brief shape production never emits, and nothing
    asserted that the shape it DOES emit can publish. This test is that assertion. If
    it fails, no part can publish however correct its geometry, and every other
    measurement in this repo is uninterpretable.

    Deliberately NOT a live model run: the fixture executor is deterministic, so this
    belongs in the per-change lane. Whether a real model can author feature-bearing
    geometry is a separate question this test does not touch.
    """

    from agent_orchestrator.generated_cad import GeneratedCadExecutor, GeneratedCadRequest

    test_module = importlib.import_module("tests.test_generated_cad")

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=test_module._RecordingBatchStore(artifact_root),
        router=test_module._Router(),
        generation_loop_factory=test_module._LoopFactory(),
        artifact_verifier=test_module._artifact_verifier,
        reproducibility_runner=test_module._reproducibility_runner,
        **test_module._verification_kwargs(),
    )

    # Verbatim the shape `part_brief_with_envelope` emits: subject, material, process,
    # envelope stated exactly ONCE, `;` between every clause. Kept as a literal rather
    # than imported so a regression in the allocator shows up as a mismatch here rather
    # than being silently absorbed.
    brief = (
        "Experimental generated CAD: rectangular block flat faces; "
        "material: 6061-T6 aluminium; machined; "
        "overall 101.6 x 76.2 x 50.8 mm."
    )
    request = GeneratedCadRequest.from_text(brief)

    # The gate cannot pass if the claim compiler already objects to the brief.
    assert cad_verification._unverified_artifact_quantitative_classes(request.brief) == ()

    result = executor.execute(
        request.to_payload(),
        generation="gen-allocator-shaped",
        execution_id="p05-positive-control",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    # READ THE MANIFEST THROUGH THE STORE, NOT THE FILESYSTEM.
    #
    # This used to be `executor.root.rglob("part_ir.json")` guarded by
    # `if manifest is not None`. The artifact is content-addressed, so no file of
    # that name exists anywhere -- measured, the glob returns zero on every run --
    # and the guard made both assertions below skip silently. They had never
    # executed. The positive control that certifies the first publication in
    # project history was checking two fewer things than it appeared to.
    manifest = _published_part_ir(executor)

    workspace_roots = list((executor.root / "workspaces").iterdir())
    assert len(workspace_roots) == 1
    workspace = GeneratedEngineeringWorkspace.open(workspace_roots[0])

    assert workspace.manifest.publication_status == "verified_for_stated_requirements", (
        "an allocator-shaped brief did not reach full publication; with this failing, "
        "no part can publish however correct its geometry"
    )
    assert result["output"]["verification_report"]["status"] == "pass"
    # NOTHING WENT UNMEASURED. That is the property this control exists to assert,
    # and it is what `coverage_classes` records.
    assert manifest["coverage_classes"] == []

    # `publication_limitations` is NOT empty, and asserting that it was is what the
    # old dead guard let stand. A part can be verified for its stated requirements
    # and still carry caveats -- here, that some residual wording is not
    # conservatively classifiable from static geometry, and that a material claim is
    # not verifiable from a render. Those are honest notes about what a render
    # cannot settle, not unmet obligations.
    #
    # What must NOT appear is a coverage gap: a measurement that could not be taken.
    # That is the marker C11 writes when it downgrades, and its presence alongside
    # `verified_for_stated_requirements` would be a contradiction.
    assert manifest["publication_limitations"]
    assert not [
        item for item in manifest["publication_limitations"] if "cannot have" in item
    ]


_ALLOCATION_WITH_FEATURES = (
    {
        "features": [
            {
                "name": "pinion bore",
                "measurement": "hole_count",
                "value": 1.0,
                "comparison": "at_least",
                "basis": "stated",
                "derivation": "shaft diameter",
            }
        ],
        "host_constraints": [
            {
                "name": "minimum wall thickness",
                "measurement": "minimum_wall_thickness",
                "value": 1.0,
                "comparison": "at_least",
                "basis": "policy_default",
                "derivation": "PROCESS_MIN_WALL_MM[CNC]",
            }
        ],
    },
)


def test_the_author_is_told_the_features_it_is_judged_on() -> None:
    """E1. The host required a bore it never asked for.

    Allocated features became mandatory RequirementRecords with measurement
    thresholds, and `host_input` carried only `host_generation_prompt` and
    `overall_envelope_constraint` -- `preserve_requirements` carries requirement IDs,
    not their content. So the verifier knew the bore and the author did not.

    Measured on a real gearbox run: four gears received bores of 20, 20, 28 and 100 mm
    against shafts of 20, 25 and 30 mm, one computing its bore from the gear's own face
    width because that was the only number in the brief.
    """

    context = generated_cad._host_design_context(_ALLOCATION_WITH_FEATURES)

    assert context is not None
    assert context["contract_version"] == generated_cad.HOST_DESIGN_CONTEXT_CONTRACT_VERSION
    assert context["internal_features"] == [
        {
            "comparison": "at_least",
            "measurement": "hole_count",
            "name": "pinion bore",
            "unit": "count",
            "value": 1.0,
        }
    ]
    assert context["manufacturing_constraints"][0]["measurement"] == "minimum_wall_thickness"

    # Provenance is for the record, not for the author. Telling it a value was
    # "assumed" invites substituting its own.
    for entry in (*context["internal_features"], *context["manufacturing_constraints"]):
        assert "basis" not in entry
        assert "derivation" not in entry


def test_an_envelope_only_allocation_adds_no_authoring_input() -> None:
    """No features, no extra channel. A part with only an envelope sees nothing new."""

    assert generated_cad._host_design_context(({"material": "6061-T6 aluminium"},)) is None
    assert generated_cad._host_design_context(()) is None


def test_a_richer_authoring_prompt_does_not_move_the_requirement_set() -> None:
    """THE E1 INVARIANT, machine-checked in both directions.

    The failure this guards against is the one that produced the 49-word vocabulary:
    one string served as BOTH the authoring prompt and the claim source, so every
    attempt to tell the author more created new mandatory requirements, and the only
    way to keep a part publishable was to say less. Design context travels on the
    authoring channel and never enters `request.brief`, so the requirement set must be
    byte-identical whether or not it is populated.

    If this ever fails, the two channels have been re-merged and the vocabulary
    collapse will follow.
    """

    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: rectangular block flat faces; "
        "material: 6061-T6 aluminium; machined; overall 50 x 50 x 715 mm."
    )

    bare = GeneratedCadExecutor._requirement_set_sha256(request)

    state_with_features = GeneratedCadExecutor._canonical_state_for_request(
        request, _ALLOCATION_WITH_FEATURES
    )
    with_context = GeneratedCadExecutor._requirement_set_sha256(
        request, state_with_features
    )

    # The features DO become obligations -- that half must keep working.
    assert len(state_with_features.spec.requirements) > len(
        GeneratedCadExecutor._canonical_state_for_request(request).spec.requirements
    )

    # ...and the AUTHORING context is what must not move the identity. Recompute the
    # bare hash after building the context to prove the call is free of side effects.
    assert generated_cad._host_design_context(_ALLOCATION_WITH_FEATURES) is not None
    assert GeneratedCadExecutor._requirement_set_sha256(request) == bare
    assert bare != with_context, (
        "structured features must still change the requirement set; if this passes, "
        "the features are not becoming obligations at all"
    )


def _plain_block_request():
    return GeneratedCadRequest.from_text(
        "Experimental generated CAD: rectangular block flat faces; "
        "material: 6061-T6 aluminium; machined; overall 50 x 50 x 50 mm."
    )


_NO_HOLE_FACTS = {"solid_count": 1, "hole_count": 0, "scalar_measurements": {}}


def test_a_requested_feature_cannot_excuse_itself_by_being_absent() -> None:
    """C7. The requirement proved itself by not being built.

    `largest_hole_diameter` is conditional on `hole_count >= 1`, so omitting the bore
    made the bore's own check inapplicable and the part published without it.

    Measured 2026-08-02 before the fix, on exactly this input: coverage_incomplete
    False, coverage_classes (), measurements "pass", and no limitation naming the bore.
    The authoring prompt already promised the opposite -- "A feature absent from your
    geometry fails its measurement even when the overall envelope is correct" -- so the
    gate was contradicting its own instructions to the author.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    {
                        "name": "pinion bore",
                        "measurement": "largest_hole_diameter",
                        "value": 20.0,
                        "comparison": "equals",
                        "basis": "stated",
                        "derivation": "stated shaft diameter",
                    }
                ]
            },
        ),
    )
    checks, limitations, _v, _incomplete, _classes, _proven = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts=_NO_HOLE_FACTS),
            canonical_state=state,
            verification_report=None,
        )
    )

    assert checks.get("measurements") == CheckStatus.UNSUPPORTED
    named = [item for item in limitations if "feature is absent" in item]
    assert named, f"the absent feature must be named; got {limitations!r}"
    assert "largest_hole_diameter" in named[0]


def test_a_host_constraint_on_a_solid_part_still_does_not_block() -> None:
    """The regression guard. Removing this once dropped publication 6/7 -> 4/10.

    A solid part genuinely has no wall, so a minimum-wall nomination is inapplicable
    and must NOT be treated as an absent feature. Only an `allocated_feature` -- a
    thing the allocator asked for -- earns the stricter reading.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[CNC]",
                    }
                ]
            },
        ),
    )
    checks, limitations, _v, _incomplete, _classes, _proven = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts=_NO_HOLE_FACTS),
            canonical_state=state,
            verification_report=None,
        )
    )

    assert checks.get("measurements") != CheckStatus.UNSUPPORTED
    assert not [item for item in limitations if "feature is absent" in item]


def test_an_unrun_measurement_is_supported_but_not_proven() -> None:
    """C9. "Not blocking is not the same as passing."

    Those are the typed layer's own words, pinned at
    `test_typed_requirements.py:1130`, where an inapplicable requirement earns
    `proven == 0` and alone is `publishable False`. The generated path collapsed the
    two: `supported` is returned True on the mere EXISTENCE of a nomination, before
    anything is measured, and publication persisted PASS evidence off that flag.

    Separating them is the whole fix. This asserts the separation directly.

    WHAT THIS TEST DOES NOT PROVE, stated plainly because the omission is easy to miss.
    It pins the INPUTS the evidence-loop guard reads, not the guard. Mutating the guard
    to `and False` leaves this test passing -- measured, not assumed. Reaching the guard
    needs a part that both publishes AND carries an unproven measurement requirement,
    and no such input exists today: measured 2026-08-02, the fixture executor publishes
    only with EMPTY allocation provenance, and every non-empty shape refuses earlier.
    That gap is C8's subject, and the guard stays unproven until C8 supplies the input.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[CNC]",
                    }
                ]
            },
        ),
    )
    _c, _l, verifications, _i, _cl, measurement_proven = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts=_NO_HOLE_FACTS),
            canonical_state=state,
            verification_report=None,
        )
    )

    wall = [
        item
        for item in verifications
        if "minimum_wall" in str(item.evidence_type)
    ]
    assert wall, "the host constraint must still produce a verification record"
    # An evidence METHOD exists...
    assert wall[0].supported is True
    # ...but nothing was measured, so it earns no credit and no PASS evidence.
    assert wall[0].requirement_id not in measurement_proven
    assert dict(measurement_proven) == {}


def test_a_part_that_HAS_the_feature_still_compares_normally() -> None:
    """Being conditional is not an escape hatch in either direction.

    When the feature exists the measurement binds exactly like any other, so a wall
    thinner than the policy floor must still fail. Without this, "absent fails" could
    be satisfied by a fix that simply never compares.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[CNC]",
                    }
                ]
            },
        ),
    )
    thin = {
        "solid_count": 1,
        "hole_count": 0,
        "scalar_measurements": {"minimum_wall_thickness_mm": 0.06},
    }
    checks, limitations, _v, _i, _cl, _proven = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts=thin),
            canonical_state=state,
            verification_report=None,
        )
    )

    assert checks.get("measurements") == CheckStatus.UNSUPPORTED
    assert [item for item in limitations if "minimum_wall_thickness" in item]


def test_the_verdict_path_reports_which_requirements_were_inapplicable() -> None:
    """The inapplicable set is returned, not just logged.

    `_nominated_measurement_verdicts` has always computed inapplicability correctly --
    `_requirement_is_inapplicable` decides it, and the result was appended to a list
    that only ever reached `_TYPED_PROOF_LOGGER`. The function returned
    `(proven, failures)` and threw the third fact away.

    Three lanes downstream need it and none could see it, so each substituted a guess:
    the manufacturing check tested `record.id in measurement_proven` as a stand-in for
    "was this inapplicable", the evidence loop skipped the requirement entirely, and
    allocation-minted requirements never got a verification criterion. That is one fact
    derived separately in three places, which is the failure this repo keeps hitting.

    Carrying it is the whole change. This test is what makes the return value real: a
    set nobody asserts on is the same as a set nobody returns.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[CNC]",
                    }
                ]
            },
        ),
    )
    host_constraint_ids = [
        record.id
        for record in state.spec.requirements
        if getattr(record, "requirement_type", "") == "host_constraint"
    ]
    assert len(host_constraint_ids) == 1

    # A solid block has no wall, so the nomination's precondition cannot hold.
    proven, failures, inapplicable = (
        GeneratedCadExecutor._nominated_measurement_verdicts(
            state,
            measured_facts=_NO_HOLE_FACTS,
            verification_report=None,
        )
    )
    assert inapplicable == frozenset(host_constraint_ids)
    assert host_constraint_ids[0] not in proven
    # Inapplicable is not failure: nobody erred and nothing was proven.
    assert not [item for item in failures if host_constraint_ids[0] in item]

    # The same requirement against a part that HAS a wall is applicable, and compares.
    _proven, wall_failures, wall_inapplicable = (
        GeneratedCadExecutor._nominated_measurement_verdicts(
            state,
            measured_facts={
                "solid_count": 1,
                "hole_count": 0,
                "scalar_measurements": {"minimum_wall_thickness_mm": 0.06},
            },
            verification_report=None,
        )
    )
    assert wall_inapplicable == frozenset()
    assert [item for item in wall_failures if host_constraint_ids[0] in item]


def test_an_inapplicable_non_declaration_is_not_judged_as_a_manufacturing_declaration() -> None:
    """C12. The first gate refusing every allocator-shaped brief.

    `minimum wall thickness` enters the manufacturing cohort because the wording
    pattern matches `wall thickness`, not because it declares anything -- measured,
    `_declares_material_or_process` returns False for it and True for `machined`.
    `settled_without_declaring` exempts such a requirement, but only once a
    MEASUREMENT has proved it. A solid block has no wall, so the nomination can never
    be taken, so the exemption could never be earned, so the requirement stayed in the
    declaration cohort and the part was refused for "manufacturing declarations are
    absent, contradictory, or require evidence beyond declared material/process
    provenance" -- naming a requirement that declares nothing.

    Measured 2026-08-02, same brief, varying only allocation provenance: with no
    provenance the part published; with a host wall constraint it refused here, and
    this was the FIRST of four stacked gates.

    Inapplicable now earns the same exemption as proven. Both mean the verdict path
    handled the requirement, which requires a nomination -- so a manufacturing-scoped
    requirement with NO nomination is in neither set and is still judged here.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[CNC]",
                    }
                ]
            },
        ),
    )
    host_constraint_id = next(
        record.id
        for record in state.spec.requirements
        if getattr(record, "requirement_type", "") == "host_constraint"
    )

    checks, limitations, _v, _i, _c, _proven = GeneratedCadExecutor._publication_checks(
        request,
        SimpleNamespace(measured_facts=_NO_HOLE_FACTS),
        canonical_state=state,
        verification_report=None,
    )

    # Specifically a MANUFACTURING limitation. The requirement is legitimately named
    # by the coverage-gap notice -- its measurement could not be taken, and saying so
    # is the point of that notice. What must not happen is being refused for absent
    # manufacturing declarations while declaring nothing.
    named = [
        item
        for item in limitations
        if host_constraint_id in item and "manufacturing declarations" in item
    ]
    assert not named, (
        "a requirement that declares no material or process must not be refused for "
        f"absent manufacturing declarations; got {named!r}"
    )
    assert checks.get("manufacturing") != CheckStatus.UNSUPPORTED
    # ...and it IS named as a coverage gap, so the downgrade is readable.
    assert [
        item
        for item in limitations
        if host_constraint_id in item and "cannot have" in item
    ]

    # The genuine declaration in the same brief still carries its obligation, or the
    # exemption above would be a hole rather than a correction.
    machined_id = next(
        record.id
        for record in state.spec.requirements
        if record.original_wording == "machined"
    )
    assert generated_cad._declares_material_or_process(
        next(r for r in state.spec.requirements if r.id == machined_id)
    )


_WALL_ONLY_ALLOCATION = (
    {
        "host_constraints": [
            {
                "name": "minimum wall thickness",
                "measurement": "minimum_wall_thickness",
                "value": 1.0,
                "comparison": "at_least",
                "basis": "policy_default",
                "derivation": "PROCESS_MIN_WALL_MM[CNC]",
            }
        ]
    },
)


def test_an_inapplicable_measurement_makes_coverage_incomplete() -> None:
    """C11 part 1. A nomination that could not be taken is a coverage gap.

    The doctrine is already written at the computation site: "A claim with no
    targeted observation is a COVERAGE GAP, not a defect: nothing was measured and
    found wrong ... downgraded to PRELIMINARY, never asserted as verified."

    An inapplicable measurement is exactly that, and it was not counted. So a part
    carrying a requirement that PROVABLY cannot be measured requested
    VERIFIED_FOR_STATED_REQUIREMENTS, which turns on `strict_bindings` in the
    publication gate and refuses the part outright.

    A measurement that RAN AND FAILED must NOT land here. It cannot: failures set
    `checks["measurements"] = UNSUPPORTED` and refuse at
    `_refuses_before_publication` before the status is consulted. The second half of
    this test pins that separation, because part 1 would otherwise be a way to
    launder real failures into downgrades.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request, _WALL_ONLY_ALLOCATION
    )

    _c, limitations, _v, coverage_incomplete, _cl, _p = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts=_NO_HOLE_FACTS),
            canonical_state=state,
            verification_report=None,
        )
    )
    assert coverage_incomplete is True
    named = [item for item in limitations if "cannot have" in item]
    assert named
    # THE CLAUSE, NOT ONLY ITS ID. Measured on bench-e2: eight preliminary manifests
    # each named the unsettled obligation by an opaque digest, so a reader opening the
    # artifact to learn why it was downgraded got a hash. P1.3 asked for the clause.
    assert "(minimum wall thickness)" in named[0], named[0]

    # A wall that WAS measured and came in under the floor is a failure, not a gap.
    checks, _l, _v2, _incomplete, _cl2, _p2 = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(
                measured_facts={
                    "solid_count": 1,
                    "hole_count": 0,
                    "scalar_measurements": {"minimum_wall_thickness_mm": 0.06},
                }
            ),
            canonical_state=state,
            verification_report=None,
        )
    )
    assert checks.get("measurements") == CheckStatus.UNSUPPORTED


def test_unmatched_source_quantity_names_exact_clause_in_publication_limitations() -> None:
    request = GeneratedCadRequest.from_text(
        "Create a standoff with a 12 mm across-flats head and overall 12 x 12 x 30 mm."
    )
    state = SimpleNamespace(
        spec=SimpleNamespace(
            requirements=(),
            unresolved_questions=(
                SimpleNamespace(
                    conflict_type="unmatched_requirement_quantity",
                    summary=(
                        'Quantitative brief clause "12 mm across flats" has no '
                        "model-authored requirement record."
                    ),
                ),
            ),
        )
    )

    _checks, limitations, _verifications, incomplete, _classes, _proven = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts={"solid_count": 1}),
            canonical_state=state,
            verification_report=None,
        )
    )

    assert incomplete is True
    assert any("12 mm across flats" in limitation for limitation in limitations)
    assert any("no model-authored requirement record" in item for item in limitations)


def test_a_part_whose_host_constraint_cannot_be_measured_publishes_preliminary(
    tmp_path,
) -> None:
    """C11 end to end. The allocator-shaped brief production actually emits.

    P0.5 above proves an allocator-SHAPED brief publishes, but it passes EMPTY
    allocation provenance. Production never emits empty provenance: the allocator
    always attaches a host minimum-wall constraint. Measured 2026-08-02, the same
    brief with that constraint refused at four stacked gates in turn --
    manufacturing declarations, then the requirement-set equality, then a missing
    verification criterion, then requirement-unverified.

    So this is the case the positive control was supposed to cover and did not.
    A solid block has no wall, the nomination cannot be taken, and the honest
    outcome is PRELIMINARY with the gap named -- not a refusal, and not a claim of
    verification.
    """

    test_module = importlib.import_module("tests.test_generated_cad")
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=test_module._RecordingBatchStore(artifact_root),
        router=test_module._Router(),
        generation_loop_factory=test_module._LoopFactory(),
        artifact_verifier=test_module._artifact_verifier,
        reproducibility_runner=test_module._reproducibility_runner,
        material_provenance=_WALL_ONLY_ALLOCATION,
        **test_module._verification_kwargs(),
    )
    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: rectangular block flat faces; "
        "material: 6061-T6 aluminium; machined; "
        "overall 101.6 x 76.2 x 50.8 mm."
    )

    executor.execute(
        request.to_payload(),
        generation="gen-wall-constraint",
        execution_id="c11-preliminary",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    workspace_roots = list((executor.root / "workspaces").iterdir())
    assert len(workspace_roots) == 1
    workspace = GeneratedEngineeringWorkspace.open(workspace_roots[0])
    assert workspace.manifest.publication_status == "preliminary", (
        "a host constraint whose measurement cannot be taken must downgrade the "
        "part, not refuse it and not claim verification"
    )

    # AND THE READER IS TOLD WHY. A downgrade with no reason sends whoever opens
    # the artifact hunting for a defect that is not there. This is the non-empty
    # case: until the manifest was read through the artifact store, every
    # assertion on `publication_limitations` checked only the empty list.
    manifest = _published_part_ir(executor)
    named = [
        item
        for item in manifest["publication_limitations"]
        if "cannot have" in item
    ]
    assert named, (
        "the downgrade must name the measurement that could not be taken; got "
        f"{manifest['publication_limitations']!r}"
    )


def _plain_block_request_with_envelope():
    return GeneratedCadRequest.from_text(
        "Experimental generated CAD: rectangular block flat faces; "
        "material: 6061-T6 aluminium; machined; "
        "overall 101.6 x 76.2 x 50.8 mm."
    )


def _envelope_facts():
    return {
        "is_valid": True,
        "solid_count": 1,
        "volume_mm3": 1.0,
        "bounding_box_mm": {"x_size": 101.6, "y_size": 76.2, "z_size": 50.8},
    }


def _axis_feature(name: str, measurement: str, value: float) -> dict[str, object]:
    return {
        "name": name,
        "measurement": measurement,
        "value": value,
        "comparison": "equals",
        "basis": "stated",
        "derivation": "stated envelope",
    }


def test_proving_one_axis_of_an_envelope_does_not_uncover_the_others() -> None:
    """#48. Measuring MORE must never make the reported coverage WORSE.

    Masking is character-based and the residual classifier is phrase-based, so
    masking one number out of a recognised multi-number phrase destroys the phrase.
    Measured on the classifier directly, 2026-08-02:

        "overall 101.6 x 76.2 x 50.8 mm"  -> ()
        "overall       x 76.2 x 50.8 mm"  -> ('unit-bearing-scalar',)
        "overall       x      x 50.8 mm"  -> ('unit-bearing-scalar',)
        "overall       x      x      mm"  -> ()

    So an allocator nominating ONE axis, and PROVING it, downgraded the part to
    PRELIMINARY, while nominating none of them -- or all three -- published it.
    Production always sends provenance and partial nomination is the normal case,
    so this silently degraded the majority of real parts.

    The fix is an intersection, not a smarter mask. Making the mask or the
    classifier tolerate a holed phrase would treat the two unmeasured axes as
    covered, which is a false green and a worse defect than this one.
    """

    request = _plain_block_request_with_envelope()
    facts = SimpleNamespace(measured_facts=_envelope_facts())

    def coverage_for(allocation):
        state = GeneratedCadExecutor._canonical_state_for_request(request, allocation)
        _c, _l, _v, incomplete, classes, _p = (
            GeneratedCadExecutor._publication_checks(
                request,
                facts,
                canonical_state=state,
                verification_report=None,
            )
        )
        return incomplete, classes

    # Baseline: no allocation at all. The envelope is credited from structured
    # parameters, not from this text scan, so it raises no class.
    assert coverage_for(()) == (False, ())

    # One axis nominated and PROVEN. Before the fix this returned
    # (True, ('unit-bearing-scalar',)).
    one_axis = ({"features": [_axis_feature("overall x span", "overall_size_x", 101.6)]},)
    assert coverage_for(one_axis) == (False, ())

    # All three nominated stays clean, as it always did.
    all_axes = (
        {
            "features": [
                _axis_feature("overall x span", "overall_size_x", 101.6),
                _axis_feature("overall y span", "overall_size_y", 76.2),
                _axis_feature("overall z span", "overall_size_z", 50.8),
            ]
        },
    )
    assert coverage_for(all_axes) == (False, ())


def test_a_proven_measurement_still_clears_a_class_the_baseline_flagged() -> None:
    """The intersection must not become a way of ignoring proofs entirely.

    If it only ever kept baseline classes, a proven measurement could never clear
    anything and the whole proven-facts path would be dead. This pins the clearing
    direction: a brief stating a bore the baseline flags, proven by measurement,
    comes back clean.
    """

    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: rectangular block flat faces; "
        "material: 6061-T6 aluminium; machined; "
        "overall 101.6 x 76.2 x 50.8 mm; with a minimum wall thickness of 1 mm."
    )
    baseline_state = GeneratedCadExecutor._canonical_state_for_request(request)
    _c, _l, _v, baseline_incomplete, baseline_classes, _p = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts=_envelope_facts()),
            canonical_state=baseline_state,
            verification_report=None,
        )
    )
    assert baseline_incomplete is True
    assert baseline_classes == ("unit-bearing-scalar",)

    proven_state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "stated",
                        "derivation": "stated wall",
                    }
                ]
            },
        ),
    )
    measured = _envelope_facts()
    measured["scalar_measurements"] = {"minimum_wall_thickness_mm": 1.0}
    _c2, _l2, _v2, incomplete, classes, _p2 = (
        GeneratedCadExecutor._publication_checks(
            request,
            SimpleNamespace(measured_facts=measured),
            canonical_state=proven_state,
            verification_report=None,
        )
    )
    assert incomplete is False
    assert classes == ()


def test_every_mandatory_requirement_carries_a_verification_criterion() -> None:
    """#43. A requirement with no criterion can never be credited.

    Measured 2026-08-02 before the fix, one brief carrying both allocation origins:

        user_intent        criteria=1  x4
        allocated_feature  criteria=0
        host_constraint    criteria=0

    The minting block appended to `spec.requirements` and never to
    `spec.verification_criteria`. Publication raises "publishable requirement lacks
    a canonical verification criterion" (generated_cad.py) and the workspace reports
    `requirement-binding-incomplete:<id>:criterion-ids` (publication.py:420-433), so
    an allocation-minted requirement could not be credited however well the part was
    built.

    Reachable only under `strict_bindings`, which is on for the VERIFIED statuses.
    A part whose nomination was INAPPLICABLE is forced to PRELIMINARY and never
    demands the criterion -- which is why this hid behind C11 -- so the case that
    hits it is the one where every measurement PASSES. The success case.

    Asserted over ALL mandatory requirements rather than the two new origins, so a
    future origin cannot be added without a criterion and stay silent.
    """

    request = _plain_block_request_with_envelope()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    _axis_feature("overall x span", "overall_size_x", 101.6),
                    _axis_feature("overall y span", "overall_size_y", 76.2),
                ],
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[CNC]",
                    }
                ],
            },
        ),
    )

    criteria_by_requirement: dict[str, int] = {}
    for criterion in state.spec.verification_criteria:
        criteria_by_requirement[criterion.requirement_id] = (
            criteria_by_requirement.get(criterion.requirement_id, 0) + 1
        )

    origins = {
        record.id: getattr(record, "requirement_type", "unknown")
        for record in state.spec.requirements
        if record.mandatory
    }
    assert "allocated_feature" in origins.values()
    assert "host_constraint" in origins.values()

    uncovered = {
        requirement_id: origin
        for requirement_id, origin in origins.items()
        if criteria_by_requirement.get(requirement_id, 0) < 1
    }
    assert not uncovered, (
        "every mandatory requirement needs a canonical verification criterion or it "
        f"can never be credited; missing for {uncovered!r}"
    )

    # Criterion ids must be stable across runs: they feed `required_input_hashes`,
    # and a moving id would change the publication identity of an unchanged part.
    again = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    _axis_feature("overall x span", "overall_size_x", 101.6),
                    _axis_feature("overall y span", "overall_size_y", 76.2),
                ],
                "host_constraints": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "policy_default",
                        "derivation": "PROCESS_MIN_WALL_MM[CNC]",
                    }
                ],
            },
        ),
    )
    assert [item.id for item in state.spec.verification_criteria] == [
        item.id for item in again.spec.verification_criteria
    ]


def test_an_assumed_feature_raises_no_obligation_but_still_reaches_the_author() -> None:
    """#50. An invented fact must not become an obligation.

    P1.4 settled this for material: an unspecified material is omitted from the brief
    rather than invented, "so no obligation is manufactured about a fact the system made
    up". The same applies to a feature the allocator ASSUMED.

    Measured on bench-e2, enclosure/front-panel. The user asked for "a front panel with a
    rectangular display cutout" and said nothing about mounting holes. The allocator
    assumed "4 corner holes for panel mounting screws", basis "assumed". The model built
    5 holes -- the cutout plus four corners, the correct reading of both nominations --
    and the part was refused "nominated hole_count: measured 5 against 4". A
    geometry-correct part lost publication to a host invention. 22 of 62 allocated
    features in that run carried basis "assumed".

    BOTH HALVES MATTER. Dropping the obligation without keeping the author informed would
    reintroduce exactly what AllocatedFeature was built to stop -- unstated internals
    invented by the author, measured as four gears with bores of 20, 20, 28 and 100 mm.
    The author still receives the feature because `_host_design_context` reads structured
    provenance directly rather than these records.
    """

    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: flat rectangular plate cutout; "
        "material: aluminium; milled; overall 250 x 2 x 90 mm."
    )
    allocation = (
        {
            "features": [
                {
                    "name": "fastener hole count",
                    "measurement": "hole_count",
                    "value": 4.0,
                    "comparison": "equals",
                    "basis": "assumed",
                    "derivation": "4 corner holes for panel mounting screws",
                },
                {
                    "name": "stated bore",
                    "measurement": "hole_count",
                    "value": 2.0,
                    "comparison": "at_least",
                    "basis": "stated",
                    "derivation": "user stated two bores",
                },
            ]
        },
    )
    state = GeneratedCadExecutor._canonical_state_for_request(request, allocation)

    by_wording = {
        record.original_wording: record
        for record in state.spec.requirements
        if getattr(record, "requirement_type", "") == "allocated_feature"
    }
    assert set(by_wording) == {"fastener hole count", "stated bore"}

    # The assumption is RETAINED in canonical state -- only its obligation is dropped.
    assert by_wording["fastener hole count"].mandatory is False
    # A stated feature is untouched. Without this the fix could disable every feature.
    assert by_wording["stated bore"].mandatory is True

    # And the author is still told to build it.
    context = generated_cad._host_design_context(allocation)
    assert context is not None
    built = {item["name"] for item in context["internal_features"]}
    assert "fastener hole count" in built

    # The instruction must not promise a comparison that no longer happens for every
    # listed feature.
    assert "compared against its value" not in context["instruction"]


@pytest.mark.parametrize(
    "basis, feature_is_enforced",
    (("stated", True), ("derived", True), ("assumed", False)),
)
def test_c7_still_binds_a_stated_or_derived_absent_feature(
    basis: str, feature_is_enforced: bool
) -> None:
    """The interaction between C7 and #50, which neither test covered alone.

    C7 fails an allocated feature whose precondition is unmet, because the allocator
    ASKED for it and absence is the reason the precondition cannot hold. #50 then made
    an `assumed` feature non-mandatory, and C7 lives inside
    `_nominated_measurement_verdicts`, which filters on `record.mandatory`. So #50 could
    have silently disabled C7 for every feature rather than only for assumptions.

    Measured here across all three bases against an absent bore:
        stated   -> measurements unsupported, C7 names the absent feature
        derived  -> measurements unsupported, C7 names the absent feature
        assumed  -> measurements pass, C7 silent

    READ THE `assumed` ROW CAREFULLY. `measurements: pass` there does NOT mean the bore
    exists -- the part has `hole_count = 0`. It means no obligation was raised about a
    feature the host invented, which is P1.4's ruling and the trade #50 accepted
    explicitly. The author was still told to build it via `_host_design_context`.
    `derived` binds because a value inferred from stated facts is not an invention.
    """

    request = _plain_block_request()
    state = GeneratedCadExecutor._canonical_state_for_request(
        request,
        (
            {
                "features": [
                    {
                        "name": "pinion bore",
                        "measurement": "largest_hole_diameter",
                        "value": 20.0,
                        "comparison": "equals",
                        "basis": basis,
                        "derivation": "shaft diameter",
                    }
                ]
            },
        ),
    )
    checks, limitations, _v, _i, _c, _p = GeneratedCadExecutor._publication_checks(
        request,
        SimpleNamespace(measured_facts=_NO_HOLE_FACTS),
        canonical_state=state,
        verification_report=None,
    )
    named_absent = [item for item in limitations if "feature is absent" in item]

    if feature_is_enforced:
        assert checks.get("measurements") == CheckStatus.UNSUPPORTED
        assert named_absent, f"C7 must still bind a {basis} feature; got {limitations!r}"
    else:
        assert checks.get("measurements") != CheckStatus.UNSUPPORTED
        assert not named_absent


def test_proving_one_claim_does_not_clear_a_second_unproven_one() -> None:
    """#48's intersection must remove classes, and only the ones actually proven.

    The existing tests cover the two extremes: a proof that clears its own class, and a
    partial nomination that must not INVENT a class. Neither covers the middle, which is
    where a false green would live -- a brief carrying two independent quantitative
    claims where only one is measured.

    Measured on a brief stating both a 1 mm minimum wall and a 12 mm bore, with the wall
    measured and the bore not:

        no allocation      incomplete=True  classes=('unit-bearing-scalar', 'feature-or-body-count')
        wall proven only   incomplete=True  classes=('unit-bearing-scalar',)

    One class cleared, one survived. If the intersection ever let a proof clear the whole
    set, the unmeasured bore would publish as covered -- the class-level form of the
    false green C3 was written to stop.
    """

    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: rectangular block flat faces; "
        "material: 6061-T6 aluminium; machined; "
        "overall 101.6 x 76.2 x 50.8 mm; with a minimum wall thickness of 1 mm "
        "and a bore diameter of 12 mm."
    )
    measured = SimpleNamespace(
        measured_facts={
            "is_valid": True,
            "solid_count": 1,
            "hole_count": 1,
            "bounding_box_mm": {"x_size": 101.6, "y_size": 76.2, "z_size": 50.8},
            "scalar_measurements": {"minimum_wall_thickness_mm": 1.0},
        }
    )

    def coverage(allocation):
        state = GeneratedCadExecutor._canonical_state_for_request(request, allocation)
        _c, _l, _v, incomplete, classes, _p = (
            GeneratedCadExecutor._publication_checks(
                request,
                measured,
                canonical_state=state,
                verification_report=None,
            )
        )
        return incomplete, classes

    baseline_incomplete, baseline_classes = coverage(())
    assert baseline_incomplete is True
    assert len(baseline_classes) >= 2, baseline_classes

    proven_incomplete, proven_classes = coverage(
        (
            {
                "features": [
                    {
                        "name": "minimum wall thickness",
                        "measurement": "minimum_wall_thickness",
                        "value": 1.0,
                        "comparison": "at_least",
                        "basis": "stated",
                        "derivation": "stated wall",
                    }
                ]
            },
        )
    )

    # A proof clears something...
    assert set(proven_classes) < set(baseline_classes), (baseline_classes, proven_classes)
    # ...but the unmeasured bore keeps the part incomplete. This is the assertion that
    # matters: proving the wall must never certify the bore.
    assert proven_incomplete is True
    assert proven_classes
