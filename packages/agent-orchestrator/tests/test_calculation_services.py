from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

import pytest
from pydantic import ValidationError

from agent_orchestrator.calculation_services import (
    CalculationInput,
    CalculationReceipt,
    default_calculation_registry,
)


def _input(
    value: float,
    units: str,
    *,
    source: str = "source-user",
    uncertainty: float = 0.0,
    quantity_kind: str | None = None,
) -> dict[str, object]:
    result: dict[str, object] = {
        "value": value,
        "units": units,
        "source_id": source,
        "uncertainty": uncertainty,
    }
    if quantity_kind is not None:
        result["quantity_kind"] = quantity_kind
    return result


def _service_cases() -> dict[str, dict[str, dict[str, object]]]:
    return {
        "statics.force_moment_balance": {
            "force_a": _input(100, "N"),
            "force_b": _input(-40, "N"),
            "arm_a": _input(0.1, "m"),
            "arm_b": _input(0.25, "m"),
        },
        "mechanics.section_rectangular_second_moment": {
            "width": _input(20, "mm"),
            "depth": _input(40, "mm"),
        },
        "mechanics.section_solid_circle_second_moment": {
            "diameter": _input(50, "mm"),
        },
        "mechanics.beam_simply_supported_center_point": {
            "span": _input(1, "m"),
            "load": _input(100, "N"),
            "elastic_modulus": _input(200_000, "MPa"),
            "second_moment": _input(1e-6, "m^4"),
        },
        "mechanics.beam_simply_supported_uniform": {
            "span": _input(1, "m"),
            "line_load": _input(100, "N/m"),
            "elastic_modulus": _input(200_000, "MPa"),
            "second_moment": _input(1e-6, "m^4"),
        },
        "mechanics.beam_cantilever_tip_point": {
            "span": _input(1, "m"),
            "load": _input(100, "N"),
            "elastic_modulus": _input(200_000, "MPa"),
            "second_moment": _input(1e-6, "m^4"),
        },
        "mechanics.beam_cantilever_uniform": {
            "span": _input(1, "m"),
            "line_load": _input(100, "N/m"),
            "elastic_modulus": _input(200_000, "MPa"),
            "second_moment": _input(1e-6, "m^4"),
        },
        "mechanics.solid_round_shaft_torsion": {
            "diameter": _input(50, "mm"),
            "length": _input(1, "m"),
            "torque": _input(100, "N*m"),
            "shear_modulus": _input(80_000, "MPa"),
        },
        "mechanics.cantilever_rectangular": {
            "force": _input(20, "N"),
            "length": _input(100, "mm"),
            "width": _input(20, "mm"),
            "thickness": _input(4, "mm"),
            "elastic_modulus": _input(70_000, "MPa"),
        },
        "thermal.linear_expansion": {
            "length": _input(1, "m"),
            "thermal_expansion_coefficient": _input(23e-6, "1/K"),
            "temperature_change": _input(
                40,
                "K",
                quantity_kind="temperature_difference",
            ),
        },
        "fluids.darcy_weisbach": {
            "friction_factor": _input(0.032, "1"),
            "pipe_length": _input(4, "m"),
            "hydraulic_diameter": _input(20, "mm"),
            "density": _input(998, "kg/m^3"),
            "velocity": _input(0.25, "m/s"),
            "reynolds_number": _input(2000, "1"),
        },
        "tolerance.worst_case_three_term": {
            "nominal_a": _input(10.0, "mm"),
            "nominal_b": _input(20.0, "mm"),
            "nominal_c": _input(30.0, "mm"),
            "tolerance_a": _input(0.1, "mm"),
            "tolerance_b": _input(0.2, "mm"),
            "tolerance_c": _input(0.3, "mm"),
        },
        "tolerance.rss_three_term": {
            "tolerance_a": _input(0.1, "mm"),
            "tolerance_b": _input(0.2, "mm"),
            "tolerance_c": _input(0.3, "mm"),
        },
        "reliability.series_three_component": {
            "reliability_a": _input(0.99, "1"),
            "reliability_b": _input(0.98, "1"),
            "reliability_c": _input(0.97, "1"),
        },
    }


def test_cantilever_receipt_is_unit_equivalent_and_cross_checked() -> None:
    registry = default_calculation_registry()
    metric = registry.run(
        "mechanics.cantilever_rectangular",
        {
            "force": _input(100, "N", uncertainty=1),
            "length": _input(0.2, "m", uncertainty=0.001),
            "width": _input(20, "mm", uncertainty=0.05),
            "thickness": _input(5, "mm", uncertainty=0.02),
            "elastic_modulus": _input(70_000, "MPa", source="source-material"),
        },
    )
    imperial = registry.run(
        "mechanics.cantilever_rectangular",
        {
            "force": _input(22.48089430997, "lbf"),
            "length": _input(7.874015748, "in"),
            "width": _input(0.7874015748, "in"),
            "thickness": _input(0.1968503937, "in"),
            "elastic_modulus": _input(10_152_641.0, "psi", source="source-material"),
        },
    )

    assert metric.result_state == "passed_deterministic"
    assert metric.data_source_ids == ["source-material", "source-user"]
    assert len(metric.independent_checks) == 2
    assert all(check.passed for check in metric.independent_checks)
    metric_outputs = {item.output_id: item for item in metric.outputs}
    imperial_outputs = {item.output_id: item for item in imperial.outputs}
    assert metric_outputs["root_bending_stress"].value_si == pytest.approx(
        240_000_000.0
    )
    assert metric_outputs["tip_deflection"].value_si == pytest.approx(
        0.018285714285714287
    )
    assert metric_outputs["root_bending_stress"].display_units == "Pa"
    assert metric_outputs["tip_deflection"].display_units == "m"
    assert metric_outputs["tip_deflection"].uncertainty_si > 0.0
    assert imperial_outputs["root_bending_stress"].value_si == pytest.approx(
        metric_outputs["root_bending_stress"].value_si,
        rel=2e-6,
    )
    assert imperial_outputs["tip_deflection"].value_si == pytest.approx(
        metric_outputs["tip_deflection"].value_si,
        rel=2e-6,
    )


def test_every_installed_service_executes_a_distinct_cross_check() -> None:
    registry = default_calculation_registry()
    cases = _service_cases()
    assert {item.service_id for item in registry.definitions} == set(cases)
    for service_id, inputs in cases.items():
        receipt = registry.run(service_id, inputs)
        assert receipt.result_state == "passed_deterministic", service_id
        assert receipt.independent_checks
        assert all(check.passed for check in receipt.independent_checks)
        assert all(
            check.oracle_kind
            in {
                "built_in_differential_formulation",
                "input_applicability_invariant",
                "standard_library_differential",
            }
            for check in receipt.independent_checks
        )
        assert all(
            "not independently authored and not external or physical validation"
            in check.provenance
            for check in receipt.independent_checks
        )
        assert all(check.limitation for check in receipt.independent_checks)
        assert receipt.receipt_hash
        assert registry.run(service_id, inputs).receipt_hash == receipt.receipt_hash


@pytest.mark.parametrize(
    ("service_id", "output_id", "check_id"),
    [
        pytest.param(
            "statics.force_moment_balance",
            "net_force",
            "force-sum",
            id="statics-force",
        ),
        pytest.param(
            "statics.force_moment_balance",
            "net_moment",
            "moment-sum",
            id="statics-moment",
        ),
        pytest.param(
            "mechanics.cantilever_rectangular",
            "root_bending_stress",
            "section-stress",
            id="cantilever-stress",
        ),
        pytest.param(
            "mechanics.cantilever_rectangular",
            "tip_deflection",
            "energy-deflection",
            id="cantilever-deflection",
        ),
        pytest.param(
            "thermal.linear_expansion",
            "length_change",
            "thermal-strain",
            id="thermal",
        ),
        pytest.param(
            "fluids.darcy_weisbach",
            "pressure_drop",
            "head-loss-form",
            id="darcy",
        ),
        pytest.param(
            "tolerance.rss_three_term",
            "stack_uncertainty",
            "variance-sum",
            id="rss",
        ),
        pytest.param(
            "reliability.series_three_component",
            "system_reliability",
            "log-domain-series",
            id="series-reliability",
        ),
    ],
)
def test_cross_formulation_rejects_perturbed_calculation_output(
    service_id: str,
    output_id: str,
    check_id: str,
) -> None:
    registry = default_calculation_registry()
    service = registry._services[service_id]
    calculate = service.calculate

    def calculate_with_perturbed_output(values: dict[str, float]) -> dict[str, float]:
        result = dict(calculate(values))
        nominal = result[output_id]
        result[output_id] = nominal + max(abs(nominal) * 0.01, 1e-6)
        return result

    registry._services[service_id] = replace(
        service,
        calculate=calculate_with_perturbed_output,
    )
    receipt = registry.run(service_id, _service_cases()[service_id])

    failed_check = next(
        check for check in receipt.independent_checks if check.check_id == check_id
    )
    assert receipt.result_state == "failed"
    assert failed_check.passed is False
    assert failed_check.observed != pytest.approx(failed_check.expected)


def test_series_reliability_log_oracle_handles_zero_explicitly() -> None:
    registry = default_calculation_registry()
    receipt = registry.run(
        "reliability.series_three_component",
        {
            "reliability_a": _input(0.0, "1"),
            "reliability_b": _input(0.98, "1"),
            "reliability_c": _input(0.97, "1"),
        },
    )
    check = receipt.independent_checks[0]
    assert receipt.outputs[0].value_si == 0.0
    assert check.check_id == "log-domain-series"
    assert check.expected == 0.0
    assert check.passed is True
    assert "zero guard" in check.method


def test_uncertainty_interval_must_remain_inside_applicability() -> None:
    registry = default_calculation_registry()
    with pytest.raises(ValueError, match="negative"):
        registry.run(
            "tolerance.rss_three_term",
            {
                "tolerance_a": _input(-0.1, "mm"),
                "tolerance_b": _input(0.2, "mm"),
                "tolerance_c": _input(0.3, "mm"),
            },
        )
    with pytest.raises(ValueError, match="leaves the service applicability"):
        registry.run(
            "reliability.series_three_component",
            {
                "reliability_a": _input(0.0, "1", uncertainty=0.01),
                "reliability_b": _input(0.98, "1"),
                "reliability_c": _input(0.97, "1"),
            },
        )
    with pytest.raises(ValueError, match="leaves the service applicability"):
        registry.run(
            "mechanics.cantilever_rectangular",
            {
                "force": _input(100, "N"),
                "length": _input(100, "mm"),
                "width": _input(20, "mm"),
                "thickness": _input(5, "mm", uncertainty=5),
                "elastic_modulus": _input(70_000, "MPa"),
            },
        )


def test_laminar_limit_disagreement_fails_instead_of_laundering_result() -> None:
    registry = default_calculation_registry()
    receipt = registry.run(
        "fluids.darcy_weisbach",
        {
            "friction_factor": _input(0.1, "1"),
            "pipe_length": _input(1, "m"),
            "hydraulic_diameter": _input(10, "mm"),
            "density": _input(1000, "kg/m^3"),
            "velocity": _input(0.1, "m/s"),
            "reynolds_number": _input(1000, "1"),
        },
    )
    assert receipt.result_state == "failed"
    assert next(
        check for check in receipt.independent_checks if check.check_id == "laminar-friction"
    ).passed is False


def test_receipt_tampering_and_dimension_mismatch_fail_closed() -> None:
    registry = default_calculation_registry()
    receipt = registry.run(
        "thermal.linear_expansion",
        {
            "length": _input(1, "m"),
            "thermal_expansion_coefficient": _input(12e-6, "1/K"),
            "temperature_change": _input(
                25,
                "K",
                quantity_kind="temperature_difference",
            ),
        },
    )
    payload = receipt.model_dump(mode="json")
    tampered = deepcopy(payload)
    tampered["outputs"][0]["value_si"] = 42
    with pytest.raises(ValidationError, match="hash binding"):
        CalculationReceipt.model_validate(tampered)

    tampered_provenance = deepcopy(payload)
    tampered_provenance["independent_checks"][0]["provenance"] = (
        "unrecorded external validation"
    )
    with pytest.raises(ValidationError, match="receipt hash binding"):
        CalculationReceipt.model_validate(tampered_provenance)

    with pytest.raises(ValueError, match="dimensions mismatch"):
        registry.run(
            "thermal.linear_expansion",
            {
                "length": _input(1, "kg"),
                "thermal_expansion_coefficient": _input(12e-6, "1/K"),
                "temperature_change": _input(
                    25,
                    "K",
                    quantity_kind="temperature_difference",
                ),
            },
        )


def test_temperature_change_uses_difference_not_absolute_offset() -> None:
    registry = default_calculation_registry()
    common = {
        "length": _input(2, "m"),
        "thermal_expansion_coefficient": _input(12e-6, "1/K"),
    }
    kelvin = registry.run(
        "thermal.linear_expansion",
        {
            **common,
            "temperature_change": _input(
                20,
                "K",
                quantity_kind="temperature_difference",
            ),
        },
    )
    celsius = registry.run(
        "thermal.linear_expansion",
        {
            **common,
            "temperature_change": _input(
                20,
                "°C",
                quantity_kind="temperature_difference",
            ),
        },
    )
    fahrenheit = registry.run(
        "thermal.linear_expansion",
        {
            **common,
            "temperature_change": _input(
                36,
                "°F",
                quantity_kind="temperature_difference",
            ),
        },
    )
    assert kelvin.outputs[0].value_si == pytest.approx(0.00048)
    assert celsius.outputs[0].value_si == pytest.approx(
        kelvin.outputs[0].value_si
    )
    assert fahrenheit.outputs[0].value_si == pytest.approx(
        kelvin.outputs[0].value_si
    )

    with pytest.raises(ValueError, match="quantity kind mismatch"):
        registry.run(
            "thermal.linear_expansion",
            {
                **common,
                "temperature_change": _input(
                    20,
                    "°C",
                    quantity_kind="absolute_temperature",
                ),
            },
        )


def test_registry_reports_broad_families_as_governed_gaps_not_fake_services() -> None:
    registry = default_calculation_registry()
    states = {item.capability_id: item.state for item in registry.capabilities}
    assert states["analysis.first_principles_foundation"] == "installed"
    assert states["analysis.structural_external"] == "capability_gated"
    assert states["analysis.dynamics_motion"] == "unavailable"
    assert states["analysis.thermal_fluid_external"] == "unavailable"
    with pytest.raises(KeyError, match="unavailable"):
        registry.run("cfd.uninstalled_solver", {})


def test_calculation_input_preserves_original_units_and_source() -> None:
    record = CalculationInput(
        input_id="length",
        value=1,
        units="in",
        source_id="source-user-language",
        original_text="one inch",
        uncertainty=0.01,
    )
    assert record.value == 1
    assert record.units == "in"
    assert record.canonical_value == pytest.approx(0.0254)
    assert record.canonical_uncertainty == pytest.approx(0.000254)
    assert record.source_id == "source-user-language"
    with pytest.raises(ValidationError, match="identity"):
        CalculationInput(
            input_id="force",
            value=1,
            units="N",
            source_id="",
        )
