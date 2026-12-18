from __future__ import annotations

import pytest

from agent_orchestrator.full_plan import extract_quantitative_claims, extract_requested_features


@pytest.mark.parametrize(
    ("brief", "object_type", "feature_ids"),
    [
        (
            "Create a volute with spiral casing, a cutwater, and an outlet throat.",
            "radial_pump_volute",
            {"volute-casing", "volute-spiral-passage", "volute-cutwater", "volute-throat"},
        ),
        (
            "Create an exhaust manifold with primary runners, a collector, and a merge.",
            "exhaust_manifold",
            {"manifold-body", "manifold-primary-runners", "manifold-collector", "manifold-merge"},
        ),
        (
            "Create a crankshaft with main journals, rod journals, crank throws, counterweights, and phases.",
            "crankshaft",
            {
                "crankshaft-body",
                "crankshaft-main-journals",
                "crankshaft-rod-journals",
                "crankshaft-throws",
                "crankshaft-counterweights",
                "crankshaft-phases",
            },
        ),
        (
            "Create a connecting rod with a big end, small end, and I-beam web.",
            "connecting_rod",
            {"connecting-rod-body", "connecting-rod-big-end", "connecting-rod-small-end", "connecting-rod-i-beam-web"},
        ),
        (
            "Create a compressor wheel impeller with blades, splitter blades, exducer, inducer, backsweep, and hub.",
            "compressor_wheel",
            {
                "compressor-wheel-body",
                "compressor-wheel-blades",
                "compressor-wheel-splitter-blades",
                "compressor-wheel-exducer",
                "compressor-wheel-inducer",
                "compressor-wheel-backsweep",
                "compressor-wheel-hub",
            },
        ),
        (
            "Create a 24 tooth gear with a sun, planet, ring, module 2, pressure angle 20 degrees, and helix angle 15 degrees.",
            "gear",
            {"gear-body", "gear-teeth", "gear-planetary-members", "gear-tooth-parameters"},
        ),
    ],
)
def test_complex_object_vocabulary_preserves_explicit_features(
    brief: str,
    object_type: str,
    feature_ids: set[str],
) -> None:
    extracted_type, features = extract_requested_features(brief)

    assert extracted_type == object_type
    assert feature_ids <= {feature.id for feature in features}


def test_quantitative_claims_parse_area_phase_ratio_and_length_tolerance() -> None:
    claims = extract_quantitative_claims(
        "Use a 600 mm² throat area, phases at 0, 180, 180, and 0 degrees, "
        "a gear ratio 2:1, 24 tooth count, and runners equal length within 15 mm."
    )

    actual = {(claim.kind, claim.subject, claim.value, claim.unit) for claim in claims}

    assert ("area", "throat", 600.0, "mm2") in actual
    assert ("ratio", "gear", 2.0, "ratio") in actual
    assert ("count", "teeth", 24.0, "count") in actual
    assert ("dimension", "runner", 15.0, "mm") in actual
    assert sum(
        claim.kind == "angle" and claim.subject == "journal" and claim.unit == "degree"
        for claim in claims
    ) == 4
