from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import cadquery as cq
import pytest

from agent_orchestrator.cad_verification import (
    ACKNOWLEDGED_GAP_CHECK_ID,
    DECLARED_MANUFACTURING_EVIDENCE_KEY,
    RADIAL_BLADE_PATTERN_CHECK_ID,
    CADVerificationLoop,
    CANONICAL_VIEW_IDS,
    CLAMSHELL_CHECK_IDS,
    CLAMSHELL_CHECK_REQUIREMENTS,
    CLAMSHELL_FEATURE_IDS,
    CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK,
    CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK,
    MAX_VISION_RESPONSE_BYTES,
    CheckRequirement,
    FeatureInspection,
    ModelUsage,
    ReauthorResult,
    VerificationCancelled,
    VerificationContractError,
    VisionInspection,
    VisionResponseContractError,
    ZAIMultiviewInspector,
    _evaluate_check,
    _safe_measurement_result,
    derive_acknowledged_gap_requirements,
    derive_artifact_verification_requirements,
    derive_verification_requirements,
    route_verification_term,
    truthful_completion_report,
    unverified_artifact_quantitative_requirements,
)
from agent_orchestrator.manufacturing import evaluate_declared_manufacturing_evidence
from cad_runner import run_interference


PNG = b"\x89PNG\r\n\x1a\nfixture"
BRACKET_ACCEPTANCE_BRIEF = (
    "Design a wall-mount shelf bracket in millimeters: a 100 mm wide by 60 mm tall "
    "by 6 mm thick rectangular back plate with four 6.5 mm through-holes, each hole "
    "center 10 mm from its nearest two edges. Add a centered horizontal shelf 80 mm "
    "wide by 30 mm deep by 6 mm thick projecting from the front, plus two triangular "
    "gussets between shelf and back plate. Produce verified STEP and STL geometry."
)
CLAMSHELL_ACCEPTANCE_BRIEF = """Design a two-part clamshell enclosure for a Raspberry Pi 4 Model B with active
cooling. Overall external footprint: 100mm × 75mm × 35mm, wall thickness 2.5mm,
PC/ABS blend. Base and lid mate via 4 self-tapping screw bosses at the PCB
mounting-hole positions (Pi 4 standard: 3.5mm holes, 58mm × 49mm spacing), boss
ID 2.2mm, OD 5mm, with a 0.15mm radial clearance pocket around each boss. Lid has
a 40mm × 40mm fan cutout with 4 M3 clearance holes on 32mm bolt spacing, plus a
hex ventilation pattern covering the remaining lid area with minimum 30% open
area. Base has 6 port cutouts for USB-C, micro-HDMI, USB-A, Ethernet, and GPIO.
Base and lid join via a 0.5mm-deep tongue-and-groove perimeter lip. Include 4
corner standoffs on the base floor, 3mm tall. Run the interference check between
lid, base, and a stand-in PCB volume (85mm × 56mm × 1.6mm)."""


@dataclass(frozen=True)
class ClamshellFixture:
    feature_ids: tuple[str, ...]
    operations: tuple[str, ...]
    measured: bool


KNOWN_GOOD = ClamshellFixture(CLAMSHELL_FEATURE_IDS, ("complete_build_plan",), True)
TWO_EXTRUDE_UNDERBUILT = ClamshellFixture(
    ("base_shell", "lid_shell"),
    ("solid.extrude", "solid.extrude"),
    False,
)


class FixtureCapture:
    def __init__(self) -> None:
        self.views: list[str] = []

    def capture(self, model: object, view_id: str) -> bytes:
        assert isinstance(model, ClamshellFixture)
        assert view_id in CANONICAL_VIEW_IDS
        self.views.append(view_id)
        return (
            PNG + view_id.encode() + b":" + b",".join(item.encode() for item in model.feature_ids)
        )


class FixtureInspector:
    def inspect(self, _brief, required_feature_ids, views):
        assert [item.view_id for item in views] == list(CANONICAL_VIEW_IDS)
        visible = set(views[0].content.split(b":", maxsplit=1)[-1].decode().split(","))
        return VisionInspection(
            features=tuple(
                FeatureInspection(
                    feature_id,
                    "pass" if feature_id in visible else "fail",
                    f"{feature_id} {'visible' if feature_id in visible else 'not visible'}",
                )
                for feature_id in required_feature_ids
            ),
            usage=ModelUsage(
                provider="z.ai",
                model_id="glm-5v-turbo",
                purpose="vision_inspection",
                input_tokens=1_000,
                output_tokens=100,
                input_usd_per_mtok=1.2,
                output_usd_per_mtok=4.1,
            ),
        )


class VisionResponseModel:
    # A PRICED model id. Vision usage is now costed from the model that served the
    # call rather than from hardcoded GLM-5.2 constants, and `authoring_usage_rates`
    # refuses an unknown model rather than billing it at another model's price. These
    # tests exercise response PARSING, so the id only needs to be one the governance
    # price table knows.
    model_id = "gemini-3.6-flash"

    def __init__(self, response: object) -> None:
        self.response = response
        self.prompt = ""

    def complete_multimodal(self, prompt, _images, max_tokens):
        self.prompt = prompt
        # Pinned, not incidental: thinking tokens are billed against this same
        # budget, and 2,048 truncated real multi-feature reports mid-JSON.
        assert max_tokens == 8_192
        return self.response, 123, 17


def _inspect_vision_response(response: object):
    model = VisionResponseModel(response)
    result = ZAIMultiviewInspector(model=model).inspect(
        "Create one mounting hole.",
        ("mounting-hole",),
        (),
    )
    return model, result


def _valid_vision_json(*, status: str = "pass") -> str:
    return json.dumps(
        {
            "feature_inspections": [
                {
                    "feature_id": "mounting-hole",
                    "status": status,
                    "note": "The opening is visible in the supplied views.",
                }
            ]
        }
    )


@pytest.mark.parametrize(
    "response",
    [
        _valid_vision_json(),
        f"```json\n{_valid_vision_json()}\n```",
    ],
)
def test_zai_inspector_accepts_raw_or_single_fenced_json(response: str):
    _model, result = _inspect_vision_response(response)

    assert result.features == (
        FeatureInspection(
            "mounting-hole",
            "pass",
            "The opening is visible in the supplied views.",
        ),
    )


@pytest.mark.parametrize(
    "response",
    [
        f"Inspection result:\n{_valid_vision_json()}",
        f"{_valid_vision_json()}\nInspection complete.",
        f"{_valid_vision_json()}\n{_valid_vision_json()}",
        f"```json\n{_valid_vision_json()}\n```\n```json\n{_valid_vision_json()}\n```",
        '{"feature_inspections": [], "feature_inspections": []}',
        '{"feature_inspections": [}',
    ],
)
def test_zai_inspector_rejects_prose_multiple_objects_and_malformed_json(
    response: str,
):
    with pytest.raises(VerificationContractError, match="invalid JSON"):
        _inspect_vision_response(response)


@pytest.mark.parametrize(
    ("response", "diagnostic"),
    [
        ("```json\n{}", "starts with a Markdown fence"),
        ("Inspection result:\n{}", "starts with a non-JSON prefix"),
        ('{"feature_inspections": [}', "JSON syntax at line 1 column"),
        (f"{_valid_vision_json()}\nInspection complete.", "must not be followed by prose"),
    ],
)
def test_zai_inspector_names_strict_json_failure_and_retains_raw_response(
    response: str,
    diagnostic: str,
) -> None:
    with pytest.raises(VisionResponseContractError, match=diagnostic) as captured:
        _inspect_vision_response(response)

    assert captured.value.raw_response == response


def test_zai_inspector_records_exact_raw_text_before_schema_failure() -> None:
    response = json.dumps({"unexpected": []})
    records: list[tuple[str, str]] = []
    inspector = ZAIMultiviewInspector(
        model=VisionResponseModel(response),
        failure_recorder=lambda raw, diagnostic: records.append((raw, diagnostic)),
    )

    with pytest.raises(VisionResponseContractError, match="exactly feature_inspections"):
        inspector.inspect("Create one mounting hole.", ("mounting-hole",), ())

    assert records == [(response, "vision inspection must contain exactly feature_inspections")]


def test_zai_inspector_rejects_response_above_byte_bound():
    response = _valid_vision_json() + (" " * MAX_VISION_RESPONSE_BYTES)

    with pytest.raises(VerificationContractError, match="invalid JSON"):
        _inspect_vision_response(response)


class TruncatedVisionModel:
    """Stands in for a provider client that refused a cut-off completion."""

    # A PRICED model id. Vision usage is now costed from the model that served the
    # call rather than from hardcoded GLM-5.2 constants, and `authoring_usage_rates`
    # refuses an unknown model rather than billing it at another model's price. These
    # tests exercise response PARSING, so the id only needs to be one the governance
    # price table knows.
    model_id = "gemini-3.6-flash"

    def complete_multimodal(self, _prompt, _images, max_tokens):
        raise RuntimeError(
            "Gemini output was truncated: the completion stopped on its token "
            f"limit after 51 characters of partial output; raise max_tokens "
            f"(cap was {max_tokens})"
        )


def test_zai_inspector_surfaces_provider_truncation_verbatim():
    # A truncated inspection must reach the operator as truncation. The failure
    # mode this guards against is the diagnosis, not the outcome: the part fails
    # either way, but "invalid JSON: JSON syntax at line 9 column 21" sends
    # someone to fix the model's formatting when the budget is what ran out. The
    # inspector must not convert a provider truncation into a contract-parse
    # error, and must not attempt a repair or a re-ask on the partial text.
    inspector = ZAIMultiviewInspector(model=TruncatedVisionModel())

    with pytest.raises(RuntimeError, match="truncated") as captured:
        inspector.inspect("Create one mounting hole.", ("mounting-hole",), ())

    assert not isinstance(captured.value, VisionResponseContractError)
    assert "max_tokens" in str(captured.value)


def test_zai_inspector_rejects_evidence_as_note_alias_even_for_failed_feature():
    response = json.dumps(
        {
            "feature_inspections": [
                {
                    "feature_id": "mounting-hole",
                    "status": "fail",
                    "evidence": "The opening is not visible.",
                }
            ]
        }
    )

    with pytest.raises(VerificationContractError, match="exactly.*note"):
        _inspect_vision_response(response)


def test_zai_inspector_prompt_demands_exact_raw_json_schema():
    model, _result = _inspect_vision_response(_valid_vision_json())

    assert "exactly one raw JSON object" in model.prompt
    assert 'exactly the keys "feature_id", "status", and "note"' in model.prompt
    assert "Do not use Markdown, code fences, or surrounding prose" in model.prompt
    assert "evidence note" not in model.prompt


class FixtureMeasurements:
    def run(self, model: object, check_id: str):
        assert isinstance(model, ClamshellFixture)
        if not model.measured:
            return {"implementation_status": "unimplemented", "message": "fixture omitted it"}
        actual = {
            "boss_spacing": {"x_mm": 58.0, "y_mm": 49.0},
            "m3_hole_spacing": {"diameter_mm": 3.0, "spacing_mm": 32.0},
            "vent_open_area": {"ratio": 0.34},
            "wall_thickness": {"minimum_mm": 2.5},
            "interference_check": {
                "pcb_size_mm": [85.0, 56.0, 1.6],
                "pairs": [
                    {"pair_id": "base-pcb", "common_volume_mm3": 0.0},
                    {"pair_id": "lid-pcb", "common_volume_mm3": 0.0},
                ],
            },
        }[check_id]
        return {
            "implementation_status": "implemented",
            "tool_id": check_id,
            "actual": actual,
            "method": (
                "solid_solid_brep_common_volume"
                if check_id == "interference_check"
                else "cadquery_brep_measurement"
            ),
        }


class ScriptedMeasurements:
    def __init__(self, results):
        self.results = results

    def run(self, _model: object, check_id: str):
        result = self.results[check_id]
        return {
            "implementation_status": "implemented",
            "tool_id": result.get("tool_id", check_id),
            "actual": result["actual"],
            "method": result.get("method", "cadquery_brep_measurement"),
        }


def _declared_manufacturing_document(
    source_text: str,
    *,
    material_family: str,
    matched_text: tuple[str, ...],
    process: str = "CNC",
    source_form: str | None = None,
) -> dict[str, object]:
    source_sha256 = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    declaration = {
        "alloy": None,
        "material_family": material_family,
        "process": process,
        "source_form": source_form,
        "temper": None,
    }
    common = {
        "evidence_scope": "declared_material_process",
        "method_class": "declared_from_brief",
        "status": "verified_correct",
    }
    return {
        "schema": "lattice.workspace-manufacturing-evidence/v1",
        "records": [
            {
                "assertions": [
                    {
                        "assertion_id": "material_declaration",
                        "details": {
                            "material_family": material_family,
                            "source_sha256": source_sha256,
                        },
                        "message": (
                            "The material declaration was captured from the brief; "
                            "this does not measure physical material."
                        ),
                        **common,
                    },
                    {
                        "assertion_id": "process_declaration",
                        "details": {
                            "declared_process": process,
                            "source_form": source_form,
                            "source_sha256": source_sha256,
                        },
                        "message": (
                            "The process declaration was captured from the brief; "
                            "this does not prove manufacturing occurred."
                        ),
                        **common,
                    },
                ],
                "declaration": declaration,
                "provenance": {
                    "declared_by": "requirement:req-material-process",
                    "matched_text": list(matched_text),
                    "source_kind": "brief",
                    "source_sha256": source_sha256,
                    "source_text": source_text,
                },
            }
        ],
    }


def _evaluated_acknowledged_gap(
    brief: str,
    *,
    declaration_evidence: dict[str, object] | None = None,
):
    requirements = derive_acknowledged_gap_requirements(brief)
    assert len(requirements) == 1
    actual = {}
    if declaration_evidence is not None:
        actual[DECLARED_MANUFACTURING_EVIDENCE_KEY] = declaration_evidence
    return requirements[0], _evaluate_check(
        requirements[0],
        {
            "implementation_status": "implemented",
            "tool_id": ACKNOWLEDGED_GAP_CHECK_ID,
            "actual": actual,
            "method": "opencascade_acknowledged_feature_metrology",
        },
    )


def test_iron_gear_routes_geometry_and_material_obligation() -> None:
    assert route_verification_term("gear") == "visible_geometry"
    assert route_verification_term("iron") == "material"

    requirement, evaluated = _evaluated_acknowledged_gap("iron gear")
    assert requirement.expected == {"material:iron": True}
    assert evaluated.status == "not_attempted"
    assertion = evaluated.actual["assertions"]["material:iron"]
    assert assertion["status"] == "not_attempted"
    assert assertion["evidence_kind"] == "declaration"
    assert assertion["measured"] is None


def test_hardened_shaft_routes_geometry_and_treatment_obligation() -> None:
    assert route_verification_term("shaft") == "visible_geometry"
    assert route_verification_term("hardened") == "treatment"

    requirement, evaluated = _evaluated_acknowledged_gap("hardened shaft")
    assert requirement.expected == {"treatment:hardened": True}
    assert evaluated.status == "not_attempted"
    assertion = evaluated.actual["assertions"]["treatment:hardened"]
    assert assertion["status"] == "not_attempted"
    assert assertion["evidence_kind"] == "declaration"
    assert assertion["measured"] is None


def test_piston_material_and_treatments_pass_only_as_declarations() -> None:
    brief = "Forged aluminium piston, machined after forging."
    report = evaluate_declared_manufacturing_evidence(
        brief,
        declared_by="requirement:req-material-process",
        derived_process="CNC",
    ).to_dict()
    evidence = {
        "schema": "lattice.workspace-manufacturing-evidence/v1",
        "records": [report],
        "counts_by_scope": report["counts_by_scope"],
    }

    requirement, evaluated = _evaluated_acknowledged_gap(
        brief,
        declaration_evidence=evidence,
    )

    assert requirement.expected == {
        "material:aluminium": True,
        "treatment:forged": True,
        "treatment:machined": True,
    }
    assert evaluated.status == "verified_correct"
    assert evaluated.passed is True
    for assertion_id in requirement.expected:
        assertion = evaluated.actual["assertions"][assertion_id]
        assert assertion["status"] == "verified_correct"
        assert assertion["evidence_kind"] == "declaration"
        assert assertion["evidence_scope"] == "declared_material_process"
        assert assertion["method_class"] == "declared_from_brief"
        assert assertion["declared"] is True
        assert assertion["measured"] is None
        assert "no physical material measurement" in assertion["reason"]
        assert assertion["provenance"]["source_sha256"] == hashlib.sha256(
            brief.encode("utf-8")
        ).hexdigest()


def test_arbitrary_explicit_material_uses_generic_declaration_contract() -> None:
    brief = "Robot bracket; material: lunar regolith composite."
    evidence = _declared_manufacturing_document(
        brief,
        material_family="lunar regolith composite",
        matched_text=("lunar regolith composite",),
    )

    requirement, evaluated = _evaluated_acknowledged_gap(
        brief,
        declaration_evidence=evidence,
    )

    assert requirement.expected == {"material:lunar-regolith-composite": True}
    assert evaluated.status == "verified_correct"
    assertion = evaluated.actual["assertions"]["material:lunar-regolith-composite"]
    assert assertion["declaration"]["material_family"] == "lunar regolith composite"
    assert assertion["method_class"] == "declared_from_brief"
    assert assertion["measured"] is None


def test_hash_mismatched_declaration_cannot_satisfy_material_claim() -> None:
    brief = "Iron gear"
    evidence = _declared_manufacturing_document(
        brief,
        material_family="iron",
        matched_text=("Iron",),
    )
    evidence["records"][0]["provenance"]["source_sha256"] = "0" * 64

    _requirement, evaluated = _evaluated_acknowledged_gap(
        brief,
        declaration_evidence=evidence,
    )

    assert evaluated.status == "not_verifiable"
    assertion = evaluated.actual["assertions"]["material:iron"]
    assert assertion["status"] == "not_verifiable"
    assert assertion["measured"] is None


def test_measurement_adapter_cannot_invent_declaration_transport() -> None:
    brief = "Iron gear"
    evidence = _declared_manufacturing_document(
        brief,
        material_family="iron",
        matched_text=("Iron",),
    )

    class DeclarationInjectingRunner:
        def run(self, _model: object, check_id: str):
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "actual": {DECLARED_MANUFACTURING_EVIDENCE_KEY: evidence},
                "method": "cadquery_brep_measurement",
            }

    untrusted = _safe_measurement_result(
        DeclarationInjectingRunner(),
        {"original_brief": brief},
        ACKNOWLEDGED_GAP_CHECK_ID,
    )
    trusted = _safe_measurement_result(
        DeclarationInjectingRunner(),
        {
            "original_brief": brief,
            DECLARED_MANUFACTURING_EVIDENCE_KEY: evidence,
        },
        ACKNOWLEDGED_GAP_CHECK_ID,
    )

    assert DECLARED_MANUFACTURING_EVIDENCE_KEY not in untrusted["actual"]
    assert trusted["actual"][DECLARED_MANUFACTURING_EVIDENCE_KEY] == evidence


def test_total_blade_count_routes_to_existing_typed_requirement() -> None:
    assert route_verification_term("total 22 blades") == "quantitative"
    requirements = derive_artifact_verification_requirements("total 22 blades")
    radial = next(
        item
        for item in requirements.required_checks
        if item.check_id == RADIAL_BLADE_PATTERN_CHECK_ID
    )
    assert radial.expected["blade_count"] == 22
    assert derive_acknowledged_gap_requirements("total 22 blades") == ()


def test_verification_term_router_fails_closed_for_unknown_term() -> None:
    assert route_verification_term("unclassified-rating") == "not_verifiable"


@dataclass(frozen=True)
class RequestedFeatureFixture:
    id: str
    description: str
    acceptable_kinds: tuple[str, ...]
    minimum_count: int = 1


@dataclass(frozen=True)
class ReferencedObjectFixture:
    id: str


@dataclass(frozen=True)
class BuildPlanFixture:
    requested_features: tuple[RequestedFeatureFixture, ...]
    referenced_objects: tuple[ReferencedObjectFixture, ...] = ()


@dataclass
class FixtureReauthor:
    calls: int = 0

    def rewrite(self, model, brief, report):
        assert model == TWO_EXTRUDE_UNDERBUILT
        assert brief
        assert "feature:bosses:fail" in report.missing_or_failed
        self.calls += 1
        return ReauthorResult(
            model=KNOWN_GOOD,
            usage=ModelUsage(
                provider="cerebras",
                model_id="gpt-oss-120b",
                purpose="cad_reauthor",
                input_tokens=2_000,
                output_tokens=500,
                input_usd_per_mtok=CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK,
                output_usd_per_mtok=CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK,
            ),
        )


def _loop(*, reauthor=None, max_iterations=1):
    capture = FixtureCapture()
    return (
        CADVerificationLoop(
            capture=capture,
            inspector=FixtureInspector(),
            measurements=FixtureMeasurements(),
            reauthor=reauthor,
            max_iterations=max_iterations,
        ),
        capture,
    )


def _requested_feature(feature_id, description, kinds=("solid.extrude",), minimum_count=1):
    return {
        "id": feature_id,
        "description": description,
        "acceptable_kinds": list(kinds),
        "minimum_count": minimum_count,
    }


def test_clamshell_defaults_are_named_requirements_with_the_legacy_values():
    assert tuple(item.check_id for item in CLAMSHELL_CHECK_REQUIREMENTS) == (CLAMSHELL_CHECK_IDS)
    assert dict(CLAMSHELL_CHECK_REQUIREMENTS[0].expected) == {
        "x_mm": 58.0,
        "y_mm": 49.0,
        "tolerance_mm": 0.1,
    }
    assert dict(CLAMSHELL_CHECK_REQUIREMENTS[3].expected) == {"minimum_mm": 2.5}


def test_plate_requirements_come_from_mapping_feature_ids_and_request_numbers():
    plan = {
        "requested_features": [
            _requested_feature("plate-body", "rectangular mounting plate"),
            _requested_feature(
                "plate-mounting-holes",
                "four corner M4 holes",
                ("solid.hole",),
                4,
            ),
        ],
        "referenced_objects": [],
    }

    requirements = derive_verification_requirements(
        build_plan=plan,
        request="Create a 120×90×5 mm rectangular mounting plate with four corner M4 holes",
    )

    assert requirements.required_feature_ids == (
        "plate-body",
        "plate-mounting-holes",
    )
    assert requirements.required_check_ids == (
        "overall_envelope",
        "hole_diameter",
    )
    envelope, holes = requirements.required_checks
    assert envelope.kind == "bounding_box"
    assert dict(envelope.expected) == {
        "size_mm": [120.0, 90.0, 5.0],
        "tolerance_mm": 0.1,
    }
    assert holes.kind == "hole_diameter"
    assert dict(holes.expected) == {
        "feature_id": "plate-mounting-holes",
        "minimum_count": 4,
    }


def test_artifact_quantitative_classifier_exempts_only_measured_overall_envelope():
    assert (
        unverified_artifact_quantitative_requirements(
            "Create a sculpted solid with an overall envelope of "
            "101.6 x 76.2 x 50.8 mm and a smooth exterior."
        )
        == ()
    )

    classes = unverified_artifact_quantitative_requirements(
        "Create a 5 mm pitch profile with twenty four teeth, a zero point five "
        "inch bore, 7 slots, and M3 mounting holes; "
        "overall envelope 100 x 80 x 20 mm."
    )

    assert set(classes) == {
        "unit-bearing-scalar",
        "feature-or-body-count",
        "metric-fastener-size",
        "worded-quantity",
    }


def test_clamshell_object_derivation_uses_local_request_values_not_legacy_defaults():
    plan = BuildPlanFixture(
        requested_features=(
            RequestedFeatureFixture("base-shell", "base shell", ("solid.shell",)),
            RequestedFeatureFixture("boss-pockets", "four bosses", ("boss",), 4),
            RequestedFeatureFixture("fan-cutout", "fan cutout", ("port_cutout",)),
            RequestedFeatureFixture("m3-holes", "four M3 holes", ("solid.hole",), 4),
            RequestedFeatureFixture("hex-vent-pattern", "hex vent pattern", ("hex_panel",)),
        ),
        referenced_objects=(ReferencedObjectFixture("pcb-stand-in"),),
    )
    request = (
        "Build a 100 x 70 x 30 mm clamshell enclosure with 2 mm walls; "
        "4 bosses on a 58 x 49 mm pattern; a 40 mm fan cutout; 4 M3 holes; "
        "and a hex vent with at least 30 percent open area. Use a stand-in PCB."
    )

    requirements = derive_verification_requirements(build_plan=plan, request=request)
    by_id = {item.check_id: item for item in requirements.required_checks}

    assert requirements.required_feature_ids == tuple(item.id for item in plan.requested_features)
    assert dict(by_id["overall_envelope"].expected)["size_mm"] == [100.0, 70.0, 30.0]
    assert dict(by_id["boss_spacing"].expected) == {
        "feature_id": "boss-pockets",
        "x_mm": 58.0,
        "y_mm": 49.0,
        "tolerance_mm": 0.1,
    }
    assert "cutout_diameter" not in by_id
    assert dict(by_id["hole_diameter"].expected) == {
        "feature_id": "m3-holes",
        "minimum_count": 4,
    }
    assert "hole_spacing" not in by_id
    assert dict(by_id["vent_open_area"].expected) == {
        "feature_id": "hex-vent-pattern",
        "minimum_ratio": 0.30,
    }
    assert dict(by_id["wall_thickness"].expected) == {"minimum_mm": 2.0}
    assert dict(by_id["interference_check"].expected) == {
        "referenced_object_ids": ["pcb-stand-in"],
        "maximum_common_volume_mm3": 1e-6,
    }


def test_exact_bracket_binds_explicit_hole_bore_and_count_without_false_envelope():
    plan = BuildPlanFixture(
        requested_features=(
            RequestedFeatureFixture(
                "bracket-body", "load-bearing bracket body", ("solid.extrude",)
            ),
            RequestedFeatureFixture(
                "bracket-mounting-holes",
                "four bracket mounting holes",
                ("solid.hole",),
                4,
            ),
        )
    )

    requirements = derive_verification_requirements(
        build_plan=plan,
        request=BRACKET_ACCEPTANCE_BRIEF,
    )

    assert requirements.required_feature_ids == (
        "bracket-body",
        "bracket-mounting-holes",
    )
    assert requirements.required_check_ids == ("hole_diameter",)
    assert dict(requirements.required_checks[0].expected) == {
        "feature_id": "bracket-mounting-holes",
        "minimum_count": 4,
        "diameter_mm": 6.5,
        "tolerance_mm": 0.1,
    }


def test_exact_clamshell_binds_each_number_to_its_authored_feature():
    plan = BuildPlanFixture(
        requested_features=(
            RequestedFeatureFixture("base-shell", "base shell", ("solid.shell",)),
            RequestedFeatureFixture("lid-shell", "lid shell", ("solid.shell",)),
            RequestedFeatureFixture("boss-pockets", "four screw bosses", ("boss",), 4),
            RequestedFeatureFixture("fan-cutout", "fan cutout", ("port_cutout",)),
            RequestedFeatureFixture("m3-holes", "four M3 clearance holes", ("solid.hole",), 4),
            RequestedFeatureFixture("hex-vent-pattern", "hex ventilation pattern", ("hex_panel",)),
        ),
        referenced_objects=(ReferencedObjectFixture("pcb-stand-in"),),
    )

    requirements = derive_verification_requirements(
        build_plan=plan,
        request=CLAMSHELL_ACCEPTANCE_BRIEF,
    )
    by_id = {item.check_id: item for item in requirements.required_checks}

    assert requirements.required_check_ids == (
        "overall_envelope",
        "boss_spacing",
        "cutout_size",
        "hole_diameter",
        "hole_spacing",
        "vent_open_area",
        "wall_thickness",
        "interference_check",
    )
    assert dict(by_id["overall_envelope"].expected)["size_mm"] == [100.0, 75.0, 35.0]
    assert dict(by_id["boss_spacing"].expected) == {
        "feature_id": "boss-pockets",
        "x_mm": 58.0,
        "y_mm": 49.0,
        "tolerance_mm": 0.1,
    }
    assert by_id["cutout_size"].kind == "cutout_size"
    assert dict(by_id["cutout_size"].expected) == {
        "feature_id": "fan-cutout",
        "width_mm": 40.0,
        "height_mm": 40.0,
        "tolerance_mm": 0.1,
    }
    assert dict(by_id["hole_diameter"].expected) == {
        "feature_id": "m3-holes",
        "minimum_count": 4,
    }
    assert dict(by_id["hole_spacing"].expected) == {
        "feature_id": "m3-holes",
        "spacing_mm": 32.0,
        "tolerance_mm": 0.1,
    }
    assert dict(by_id["vent_open_area"].expected) == {
        "feature_id": "hex-vent-pattern",
        "minimum_ratio": 0.30,
    }
    assert dict(by_id["wall_thickness"].expected) == {"minimum_mm": 2.5}
    assert all(
        item.expected.get("spacing_mm") != [58.0, 49.0] for item in requirements.required_checks
    )


def test_hole_diameter_and_spacing_are_separate_request_bound_checks():
    plan = {
        "requested_features": [
            _requested_feature("plate", "mounting plate"),
            _requested_feature("mounting-holes", "four holes", ("solid.hole",), 4),
        ]
    }

    requirements = derive_verification_requirements(
        build_plan=plan,
        request=(
            "Create a 60 x 40 x 4 mm plate with four 4.5 mm diameter holes spaced 32 mm apart."
        ),
    )
    by_id = {item.check_id: item for item in requirements.required_checks}

    assert dict(by_id["hole_diameter"].expected)["diameter_mm"] == 4.5
    assert dict(by_id["hole_spacing"].expected)["spacing_mm"] == 32.0


def test_multiple_hole_feature_groups_keep_separate_count_only_requirements():
    plan = {
        "requested_features": [
            _requested_feature("mounting-holes", "mounting holes", ("solid.hole",), 4),
            _requested_feature("alignment-holes", "alignment holes", ("solid.hole",), 2),
        ]
    }

    requirements = derive_verification_requirements(
        build_plan=plan,
        request="Add four mounting holes and two alignment M3 holes.",
    )

    assert requirements.required_check_ids == (
        "hole_diameter",
        "hole_diameter:alignment-holes",
    )
    assert [dict(item.expected) for item in requirements.required_checks] == [
        {"feature_id": "mounting-holes", "minimum_count": 4},
        {"feature_id": "alignment-holes", "minimum_count": 2},
    ]


def test_multiple_hole_features_reject_one_shared_explicit_bore_dimension():
    plan = {
        "requested_features": [
            _requested_feature("mounting-holes", "mounting holes", ("solid.hole",), 4),
            _requested_feature("alignment-holes", "alignment holes", ("solid.hole",), 2),
        ]
    }

    with pytest.raises(VerificationContractError, match="ambiguous across multiple"):
        derive_verification_requirements(
            build_plan=plan,
            request=(
                "Add mounting holes and alignment holes in one shared group of "
                "3.5 mm diameter holes."
            ),
        )


def test_whole_part_feature_does_not_false_match_hole_substring():
    requirements = derive_verification_requirements(
        build_plan={
            "requested_features": [
                _requested_feature("whole-part-solid", "requested whole-part solid")
            ]
        },
        request="Create a 20 x 10 x 3 mm whole-part solid mentioning M4 holes.",
    )

    assert requirements.required_check_ids == ("overall_envelope",)


def test_no_numeric_or_external_requirement_fails_closed_without_clamshell_fallback():
    requirements = derive_verification_requirements(
        build_plan={
            "requested_features": [
                _requested_feature("whole-part-solid", "requested whole-part solid")
            ]
        },
        request="Create a smooth abstract solid.",
    )
    loop, _capture = _loop()

    assert requirements.required_checks == ()
    with pytest.raises(VerificationContractError, match="must be non-empty"):
        loop.run(
            brief="Create a smooth abstract solid.",
            model=KNOWN_GOOD,
            required_feature_ids=requirements.required_feature_ids,
            required_checks=requirements.required_checks,
        )


def test_known_good_fixture_passes_all_visual_and_measured_gates():
    loop, capture = _loop()

    report = loop.run(brief="Build the specified PCB clamshell.", model=KNOWN_GOOD)

    assert report.success is True
    assert capture.views == list(CANONICAL_VIEW_IDS)
    assert [item.status for item in report.feature_inspections] == ["pass"] * len(
        CLAMSHELL_FEATURE_IDS
    )
    assert [item.check_id for item in report.measured_checks] == list(CLAMSHELL_CHECK_IDS)
    assert [item.status for item in report.measured_checks] == ["pass"] * 5
    assert report.model_usage[0].model_id == "glm-5v-turbo"
    assert report.total_cost_usd == pytest.approx(0.00161)
    assert truthful_completion_report(report.to_dict()).success is True


def test_two_extrude_underbuilt_fixture_names_gaps_and_zero_checks_never_passes():
    loop, _capture = _loop()

    assert TWO_EXTRUDE_UNDERBUILT.operations == ("solid.extrude", "solid.extrude")
    report = loop.run(brief="Build the specified PCB clamshell.", model=TWO_EXTRUDE_UNDERBUILT)

    assert report.success is False
    assert "feature:bosses:fail" in report.missing_or_failed
    assert "feature:vent_panel:fail" in report.missing_or_failed
    assert "measurements:0_validations" in report.missing_or_failed
    assert "check:interference_check:not_run" in report.missing_or_failed
    assert all(item.status == "not_run" for item in report.measured_checks)
    assert "completed" not in str(report.to_dict()).casefold()


def test_failed_fixture_is_reauthored_once_then_reverified_with_summed_cost():
    reauthor = FixtureReauthor()
    loop, capture = _loop(reauthor=reauthor, max_iterations=2)

    report = loop.run(brief="Build the specified PCB clamshell.", model=TWO_EXTRUDE_UNDERBUILT)

    assert report.success is True
    assert report.iteration == 2
    assert reauthor.calls == 1
    assert capture.views == [*CANONICAL_VIEW_IDS, *CANONICAL_VIEW_IDS]
    assert [item.model_id for item in report.model_usage] == [
        "glm-5v-turbo",
        "gpt-oss-120b",
        "glm-5v-turbo",
    ]
    expected = 0.00161 * 2 + (2_000 * 0.35 + 500 * 0.75) / 1_000_000
    assert report.total_cost_usd == pytest.approx(expected)


def test_required_measurement_outage_stops_without_geometry_reauthoring():
    class MeasurementOutage:
        def run(self, _model: object, _check_id: str):
            return {
                "implementation_status": "not_attempted",
                "message": "measurement service unavailable",
            }

    @dataclass
    class UnexpectedReauthor:
        calls: int = 0

        def rewrite(self, _model, _brief, _report):
            self.calls += 1
            raise AssertionError("a measurement outage must not trigger reauthoring")

    reauthor = UnexpectedReauthor()
    loop = CADVerificationLoop(
        capture=FixtureCapture(),
        inspector=FixtureInspector(),
        measurements=MeasurementOutage(),
        reauthor=reauthor,
        max_iterations=2,
    )

    report = loop.run(
        brief="Measure a radial blade pattern.",
        model=KNOWN_GOOD,
        required_feature_ids=("base_shell",),
        required_checks=(
            CheckRequirement(
                RADIAL_BLADE_PATTERN_CHECK_ID,
                {"blade_count": 12},
                RADIAL_BLADE_PATTERN_CHECK_ID,
            ),
        ),
    )

    assert report.success is False
    assert report.iteration == 1
    assert report.measured_checks[0].status == "not_attempted"
    assert reauthor.calls == 0


def test_unknown_measurement_failure_stops_without_inventing_an_authoring_defect():
    class FailingMeasurement:
        def run(self, _model: object, _check_id: str):
            raise RuntimeError("unclassified local failure")

    @dataclass
    class UnexpectedReauthor:
        calls: int = 0

        def rewrite(self, _model, _brief, _report):
            self.calls += 1
            raise AssertionError("an unclassified verifier failure is not a geometry defect")

    reauthor = UnexpectedReauthor()
    loop = CADVerificationLoop(
        capture=FixtureCapture(),
        inspector=FixtureInspector(),
        measurements=FailingMeasurement(),
        reauthor=reauthor,
        max_iterations=2,
    )

    report = loop.run(
        brief="Check an unclassified requirement.",
        model=KNOWN_GOOD,
        required_feature_ids=("base_shell",),
        required_checks=(CheckRequirement("unknown_check", {"value": True}),),
    )

    assert report.success is False
    assert report.authoring_defect_established is False
    assert report.iteration == 1
    assert report.measured_checks[0].status == "not_run"
    assert reauthor.calls == 0


def test_initial_orchestrator_and_code_writer_usage_are_included_in_turn_total():
    loop, _capture = _loop()
    initial = (
        ModelUsage(
            provider="z.ai",
            model_id="glm-5.2",
            purpose="orchestration",
            input_tokens=500,
            output_tokens=100,
            input_usd_per_mtok=1.2,
            output_usd_per_mtok=4.1,
        ),
        ModelUsage(
            provider="cerebras",
            model_id="gpt-oss-120b",
            purpose="cad_authoring",
            input_tokens=2_000,
            output_tokens=500,
            input_usd_per_mtok=CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK,
            output_usd_per_mtok=CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK,
        ),
    )

    report = loop.run(
        brief="Build the specified PCB clamshell.",
        model=KNOWN_GOOD,
        initial_model_usage=initial,
    )

    assert [item.model_id for item in report.model_usage] == [
        "glm-5.2",
        "gpt-oss-120b",
        "glm-5v-turbo",
    ]
    expected = (500 * 1.2 + 100 * 4.1) / 1_000_000
    expected += (2_000 * 0.35 + 500 * 0.75) / 1_000_000
    expected += 0.00161
    assert report.total_cost_usd == pytest.approx(expected)


def test_unimplemented_contract_three_stub_is_not_run_instead_of_crashing():
    loop, _capture = _loop()
    report = loop.run(brief="Build the specified PCB clamshell.", model=TWO_EXTRUDE_UNDERBUILT)

    interference = next(
        item for item in report.measured_checks if item.check_id == "interference_check"
    )
    assert interference.status == "not_run"
    assert interference.message == "fixture omitted it"


def test_request_derived_wall_expectation_drives_run_and_truthful_recompute():
    loop = CADVerificationLoop(
        capture=FixtureCapture(),
        inspector=FixtureInspector(),
        measurements=ScriptedMeasurements({"wall_thickness": {"actual": {"minimum_mm": 2.0}}}),
        max_iterations=1,
    )

    report = loop.run(
        brief="Use a minimum wall thickness of 2 mm.",
        model=KNOWN_GOOD,
        required_feature_ids=("base_shell",),
        required_checks=(CheckRequirement("wall_thickness", {"minimum_mm": 2.0}),),
    )

    assert report.success is True
    assert dict(report.measured_checks[0].expected) == {"minimum_mm": 2.0}
    assert truthful_completion_report(report.to_dict()).success is True

    tampered_actual = report.to_dict()
    tampered_actual["measured_checks"][0]["actual"]["minimum_mm"] = 1.5
    with pytest.raises(VerificationContractError, match="contradicts kernel values"):
        truthful_completion_report(tampered_actual)

    tampered_status = report.to_dict()
    tampered_status["measured_checks"][0]["status"] = "fail"
    with pytest.raises(VerificationContractError, match="contradicts kernel values"):
        truthful_completion_report(tampered_status)


def test_truthful_recompute_keeps_generic_expected_equals_actual_fixture_compatible():
    loop = CADVerificationLoop(
        capture=FixtureCapture(),
        inspector=FixtureInspector(),
        measurements=ScriptedMeasurements(
            {
                "bracket_dimensions": {
                    "tool_id": "measure",
                    "actual": {"bounded": True},
                }
            }
        ),
        max_iterations=1,
    )

    report = loop.run(
        brief="Design a bounded bracket.",
        model=KNOWN_GOOD,
        required_feature_ids=("base_shell",),
        required_checks=(CheckRequirement("bracket_dimensions", {"bounded": True}),),
    )

    assert report.success is True
    assert truthful_completion_report(report.to_dict()).success is True


def test_suffixed_boss_spacing_rejects_the_wrong_measurement_tool():
    check_id = "boss_spacing:secondary-bosses"
    loop = CADVerificationLoop(
        capture=FixtureCapture(),
        inspector=FixtureInspector(),
        measurements=ScriptedMeasurements(
            {
                check_id: {
                    "tool_id": "measure",
                    "actual": {"x_mm": 58.0, "y_mm": 49.0},
                }
            }
        ),
        max_iterations=1,
    )

    report = loop.run(
        brief="Space the secondary bosses 58 mm by 49 mm.",
        model=KNOWN_GOOD,
        required_feature_ids=("base_shell",),
        required_checks=(
            CheckRequirement(
                check_id,
                {"x_mm": 58.0, "y_mm": 49.0, "tolerance_mm": 0.1},
                "boss_spacing",
            ),
        ),
    )

    assert report.success is False
    assert report.measured_checks[0].status == "not_run"
    assert report.measured_checks[0].message == ("measurement used the wrong Contract III tool")
    assert truthful_completion_report(report.to_dict()).success is False


def test_hole_minimum_count_is_recomputed_from_executed_evidence():
    requirement = CheckRequirement(
        "hole_diameter",
        {
            "feature_id": "bracket-mounting-holes",
            "minimum_count": 4,
            "diameter_mm": 6.5,
            "tolerance_mm": 0.1,
        },
        "hole_diameter",
    )
    loop = CADVerificationLoop(
        capture=FixtureCapture(),
        inspector=FixtureInspector(),
        measurements=ScriptedMeasurements(
            {
                "hole_diameter": {
                    "actual": {
                        "count": 4,
                        "hole_count": 4,
                        "diameter_mm": 6.5,
                    }
                }
            }
        ),
        max_iterations=1,
    )
    report = loop.run(
        brief=BRACKET_ACCEPTANCE_BRIEF,
        model=KNOWN_GOOD,
        required_feature_ids=("base_shell",),
        required_checks=(requirement,),
    )

    assert report.success is True
    tampered = report.to_dict()
    tampered["measured_checks"][0]["actual"]["count"] = 3
    tampered["measured_checks"][0]["actual"]["hole_count"] = 3
    with pytest.raises(VerificationContractError, match="contradicts kernel values"):
        truthful_completion_report(tampered)


def test_rectangular_cutout_size_is_independently_recomputed():
    requirement = CheckRequirement(
        "cutout_size",
        {
            "feature_id": "fan-cutout",
            "width_mm": 40.0,
            "height_mm": 40.0,
            "tolerance_mm": 0.1,
        },
        "cutout_size",
    )
    loop = CADVerificationLoop(
        capture=FixtureCapture(),
        inspector=FixtureInspector(),
        measurements=ScriptedMeasurements(
            {"cutout_size": {"actual": {"width_mm": 40.0, "height_mm": 40.0}}}
        ),
        max_iterations=1,
    )
    report = loop.run(
        brief="Use a 40 mm by 40 mm rectangular fan cutout.",
        model=KNOWN_GOOD,
        required_feature_ids=("base_shell",),
        required_checks=(requirement,),
    )

    assert report.success is True
    tampered = report.to_dict()
    tampered["measured_checks"][0]["actual"]["width_mm"] = 35.0
    with pytest.raises(VerificationContractError, match="contradicts kernel values"):
        truthful_completion_report(tampered)


def test_cancellation_probe_stops_before_reauthoring_between_iterations():
    reauthor = FixtureReauthor()
    loop, _capture = _loop(reauthor=reauthor, max_iterations=2)
    states = iter((False, True))

    with pytest.raises(VerificationCancelled, match="verification cancelled"):
        loop.run(
            brief="Build the specified PCB clamshell.",
            model=TWO_EXTRUDE_UNDERBUILT,
            cancelled=lambda: next(states),
        )

    assert reauthor.calls == 0


def test_required_checks_cannot_exceed_public_report_bound():
    loop, _capture = _loop()
    checks = tuple(
        CheckRequirement(f"generic_check_{index}", {"value": index}) for index in range(129)
    )

    with pytest.raises(VerificationContractError, match="exceed the report bound"):
        loop.run(
            brief="Build a bounded part.",
            model=KNOWN_GOOD,
            required_feature_ids=("base_shell",),
            required_checks=checks,
        )


def _export(shape: cq.Workplane, path: Path) -> Path:
    cq.exporters.export(shape, str(path))
    return path


def _pair(first: Path, second: Path, pair_id: str):
    left, right = pair_id.split("-")
    identity = {
        "translation_mm": [0.0, 0.0, 0.0],
        "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
    }
    return {
        "id_a": f"cmp-{left}",
        "body_id_a": f"body:cmp-{left}:solid:0",
        "step_a": str(first),
        "source_frame_id_a": f"frm-{left}",
        "target_frame_id_a": "frm-world",
        "pose_a": identity,
        "id_b": f"cmp-{right}",
        "body_id_b": f"body:cmp-{right}:solid:0",
        "step_b": str(second),
        "source_frame_id_b": f"frm-{right}",
        "target_frame_id_b": "frm-world",
        "pose_b": identity,
    }


def test_true_solid_interference_result_passes_clear_and_locates_collision(tmp_path: Path):
    pcb = _export(cq.Workplane("XY").box(85.0, 56.0, 1.6), tmp_path / "pcb.step")
    base_clear = _export(
        cq.Workplane("XY").box(95.0, 66.0, 2.5).translate((0, 0, -5)),
        tmp_path / "base.step",
    )
    lid_clear = _export(
        cq.Workplane("XY").box(95.0, 66.0, 2.5).translate((0, 0, 5)),
        tmp_path / "lid.step",
    )
    clear = run_interference([_pair(base_clear, pcb, "base-pcb"), _pair(lid_clear, pcb, "lid-pcb")])
    assert clear.ok, clear.error
    assert [item["common_volume_mm3"] for item in clear.facts["interference"]] == [
        pytest.approx(0.0, abs=1e-6),
        pytest.approx(0.0, abs=1e-6),
    ]

    lid_collision = _export(
        cq.Workplane("XY").box(95.0, 66.0, 2.5).translate((0, 0, 1)),
        tmp_path / "lid-collision.step",
    )
    collision = run_interference([_pair(lid_collision, pcb, "lid-pcb")])
    assert collision.ok, collision.error
    record = collision.facts["interference"][0]
    assert record["common_volume_mm3"] > 0
    lid_body = next(item for item in collision.facts["bodies"] if item["component_id"] == "cmp-lid")
    pcb_body = next(item for item in collision.facts["bodies"] if item["component_id"] == "cmp-pcb")
    lid_box = lid_body["solids"][0]["posed_bbox_mm"]
    pcb_box = pcb_body["solids"][0]["posed_bbox_mm"]
    located_collision = [
        (
            max(lid_box["min"][axis], pcb_box["min"][axis])
            + min(lid_box["max"][axis], pcb_box["max"][axis])
        )
        / 2
        for axis in range(3)
    ]
    assert located_collision == pytest.approx([0.0, 0.0, 0.275])


def test_report_rejects_advertised_pass_when_interference_values_collide():
    loop, _capture = _loop()
    payload = loop.run(brief="Build the specified PCB clamshell.", model=KNOWN_GOOD).to_dict()
    interference = next(
        item for item in payload["measured_checks"] if item["check_id"] == "interference_check"
    )
    interference["actual"]["pairs"][0]["common_volume_mm3"] = 12.0

    with pytest.raises(VerificationContractError, match="contradicts kernel values"):
        truthful_completion_report(payload)
