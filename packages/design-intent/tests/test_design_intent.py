from pathlib import Path

import yaml

from design_intent import build_critic_prompt, evaluate_rules, load_rubric
from design_state import ValidationResult
from recipe_library.fixtures.hardware import get_fastener_dimensions


def _by_check(findings: list[ValidationResult], check: str) -> list[ValidationResult]:
    return [finding for finding in findings if finding.check == check]


def test_rams_rubric_has_ten_cited_scoring_questions() -> None:
    entries = load_rubric("rams")

    assert len(entries) == 10
    assert len({entry["id"] for entry in entries}) == 10
    assert all(set(entry) == {"id", "principle", "scoring_question", "citation"} for entry in entries)
    assert all("vitsoe.com" in entry["citation"] for entry in entries)


def test_all_curated_rubrics_are_available_and_distillations_are_cited() -> None:
    entries = load_rubric()

    assert len(entries) == 22
    assert any(entry["id"] == "apple-agency" for entry in entries)
    assert any(entry["id"] == "vitsoe-evolve" for entry in entries)
    assert all(entry["citation"].startswith(("Dieter Rams", "Distilled from")) for entry in entries)


def test_fdm_scalar_rules_evaluate_synthetic_pass_and_failure_facts() -> None:
    findings = evaluate_rules(
        {
            "process": "FDM",
            "minimum_wall_mm": 1.8,
            "minimum_ligament_mm": 1.0,
            "maximum_unsupported_overhang_deg_from_vertical": 55,
            "minimum_hole_diameter_mm": 2.2,
            "maximum_absolute_hole_diameter_error_mm": 0.3,
        }
    )

    assert _by_check(findings, "design-intent-fdm-min-wall")[0].status == "pass"
    assert _by_check(findings, "design-intent-fdm-min-ligament")[0].status == "fail"
    assert _by_check(findings, "design-intent-fdm-overhang")[0].status == "fail"
    assert _by_check(findings, "design-intent-fdm-min-hole")[0].status == "pass"
    assert _by_check(findings, "design-intent-fdm-hole-accuracy")[0].status == "warn"


def test_iso273_clearance_imports_canonical_hardware_values() -> None:
    canonical = get_fastener_dimensions("M3").clearance_diameter("normal")
    findings = evaluate_rules(
        {
            "fastener_clearance_holes": [
                {"id": "ok", "size": "M3", "fit": "normal", "diameter_mm": canonical},
                {"id": "small", "size": "M3", "fit": "normal", "diameter_mm": canonical - 0.1},
            ]
        }
    )
    clearance = _by_check(findings, "design-intent-iso273-clearance")

    assert [finding.status for finding in clearance] == ["pass", "fail"]
    assert all(finding.expected["minimum_diameter_mm"] == canonical for finding in clearance)
    assert all("recipe_library.fixtures.hardware" in finding.expected["source"] for finding in clearance)


def test_nasa_engagement_rules_cover_pitch_locking_and_blind_holes() -> None:
    findings = evaluate_rules(
        {
            "fastener_engagements": [
                {"id": "nut", "kind": "nut", "size": "M3", "protrusion_mm": 1.0},
                {
                    "id": "lock",
                    "kind": "prevailing_torque_lock",
                    "fully_formed_threads_engaged": False,
                },
                {
                    "id": "blind",
                    "kind": "blind_hole",
                    "bottom_or_incomplete_thread_interference": False,
                },
            ]
        }
    )

    assert _by_check(findings, "design-intent-nasa-nut-protrusion")[0].status == "pass"
    assert _by_check(findings, "design-intent-nasa-locking-engagement")[0].status == "fail"
    assert _by_check(findings, "design-intent-nasa-blind-hole-interference")[0].status == "pass"


def test_mil_ergonomic_rules_select_handwear_thresholds() -> None:
    findings = evaluate_rules(
        {
            "ergonomic_clearances": [
                {"id": "finger", "kind": "finger_access", "handwear": "gloved", "diameter_mm": 37},
                {"id": "probe", "kind": "test_point", "handwear": "bare", "clearance_mm": 19},
                {"id": "handle", "kind": "handle_obstruction", "clearance_mm": 55},
            ]
        }
    )

    assert _by_check(findings, "design-intent-mil-finger-access")[0].status == "fail"
    assert _by_check(findings, "design-intent-mil-test-point-clearance")[0].status == "pass"
    assert _by_check(findings, "design-intent-mil-handle-clearance")[0].status == "pass"


def test_results_match_validator_shape_and_missing_facts_skip() -> None:
    findings = evaluate_rules({})

    assert findings
    assert all(isinstance(finding, ValidationResult) for finding in findings)
    process = next(
        item
        for item in findings
        if item.check == "design-intent-manufacturing-process"
    )
    assert process.status == "not_evaluated"
    assert all(
        finding.status == "skip"
        for finding in findings
        if finding.check != "design-intent-manufacturing-process"
    )
    assert all(finding.id.startswith("vr-design-intent-") for finding in findings)


def test_critic_prompt_embeds_facts_rubric_and_structured_schema() -> None:
    prompt = build_critic_prompt({"minimum_wall_mm": 1.8}, load_rubric("rams")[:1])

    assert '"minimum_wall_mm": 1.8' in prompt
    assert '"id": "rams-innovative"' in prompt
    assert '"findings"' in prompt
    assert '"suggested_fix"' in prompt
    assert "Return JSON only" in prompt


def test_public_domain_reference_extracts_have_provenance_and_pdf_signatures() -> None:
    reference_dir = Path(__file__).parents[1] / "data" / "references"
    sources = yaml.safe_load((reference_dir / "SOURCES.yaml").read_text(encoding="utf-8"))

    assert len(sources["references"]) == 2
    assert all(reference["source_url"].startswith("https://") for reference in sources["references"])
    for reference in sources["references"]:
        assert (reference_dir / reference["file"]).read_bytes().startswith(b"%PDF")


def test_a_wall_short_by_floating_point_noise_is_not_a_thin_wall():
    """Kernel arithmetic must not fail a hard gate by 7 femtometres.

    Measured across 464 retained run records, the min-wall rule is the single
    largest source of repairable failures, and several are 0.9999999999999927 mm
    and 0.9999999999999688 mm against a 1 mm threshold -- roughly 7e-15 mm short.
    No repair prompt can converge on that: the author is asked to thicken a wall
    that is already thick enough, so the attempt budget burns and the measured value
    comes back byte-identical.
    """

    def wall(value: float) -> str:
        findings = [
            item
            for item in evaluate_rules({"minimum_wall_mm": value, "process": "CNC"})
            if "min-wall" in str(getattr(item, "check", ""))
        ]
        assert findings, "the min-wall rule did not evaluate"
        return str(findings[0].status)

    # Arithmetic residue passes.
    assert wall(0.9999999999999927) == "pass"
    assert wall(0.9999999999999688) == "pass"
    assert wall(1.0) == "pass"
    # A wall genuinely under the process minimum still FAILS. The tolerance is about
    # a picometre; a real violation misses by micrometres at least.
    assert wall(0.85) == "fail"
    assert wall(0.5) == "fail"
