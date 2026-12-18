"""Bounded engineering analyses with explicit units and reproducible evidence."""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Mapping, Sequence
from typing import Any

from .analysis_contracts import ANALYSIS_KINDS, ANALYSIS_PARAMETER_CONTRACTS
from .contracts import (
    Diagnostic,
    DomainExecutionError,
    HandlerOutput,
    digest_json,
    require_closed,
    require_enum,
    require_integer,
    require_mapping,
    require_number,
)
from .workspace import DomainWorkspace

def execute(plan: Mapping[str, Any], workspace: DomainWorkspace, *, units: str) -> HandlerOutput:
    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={"kind", "parameters"},
        optional={"field_samples", "name"},
        path="arguments.plan",
    )
    kind = require_enum(raw["kind"], set(ANALYSIS_KINDS), path="arguments.plan.kind")
    parameters = require_mapping(raw["parameters"], path="arguments.plan.parameters")
    parameter_contract = ANALYSIS_PARAMETER_CONTRACTS[kind]
    require_closed(
        parameters,
        required=set(parameter_contract.required),
        optional=set(parameter_contract.optional),
        path="analysis.parameters",
    )
    samples = require_integer(
        raw.get("field_samples", 31),
        path="arguments.plan.field_samples",
        minimum=5,
        maximum=401,
    )
    scale = 25.4 if units == "inch" else 1.0
    runner = {
        "buckling": _buckling,
        "drop_impact": _drop_impact,
        "fatigue": _fatigue,
        "fluid_flow": _fluid_flow,
        "geometry_optimization": _geometry_optimization,
        "kinematics": _kinematics,
        "modal": _modal,
        "static_stress": _static_stress,
        "thermal": _thermal,
        "topology_optimization": _topology_optimization,
    }[kind]
    input_deck = {
        "analysis_kind": kind,
        "field_samples": samples,
        "length_scale_to_mm": scale,
        "name": str(raw.get("name", kind))[:200],
        "parameters": parameters,
        "schema_version": "engineering-analysis-input.v1",
        "units": units,
    }
    input_sha256 = digest_json(input_deck)
    result, field_rows, field_contract = runner(parameters, samples=samples, scale=scale)
    if not result["solver"]["converged"] or result["solver"]["exit_code"] != 0:
        raise DomainExecutionError("analysis_not_converged", f"{kind} did not converge")
    result = {
        **result,
        "analysis_kind": kind,
        "input_sha256": input_sha256,
        "schema_version": "engineering-analysis-result.v1",
    }
    workspace.write_json("analysis-input.json", "analysis-input", input_deck)
    workspace.write_json("analysis-result.json", "analysis-result", result)
    workspace.write_text(
        "analysis-field.csv",
        "field",
        _field_csv(field_rows),
        media_type="text/csv",
    )
    workspace.write_text(
        "analysis-field.svg",
        "field-visualization",
        _field_svg(field_rows, field_contract),
        media_type="image/svg+xml",
    )
    evidence = {
        "analysis_kind": kind,
        "boundary_conditions": result["boundary_conditions"],
        "convergence": result["convergence"],
        "field_contract": field_contract,
        "input_sha256": input_sha256,
        "material": result["material"],
        "mesh": result["mesh"],
        "result_summary": result["results"],
        "solver": result["solver"],
        "units": result["units"],
    }
    workspace.write_json("analysis-evidence.json", "evidence", evidence)
    return HandlerOutput(
        evidence=evidence,
        diagnostics=[
            Diagnostic(
                "analysis.scope",
                "info",
                "Results are solver-backed or explicitly bounded engineering calculations; they are not manufacturing approval or physical validation.",
            )
        ],
    )


def _static_stress(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    length, width, height = (
        _positive(p[name], f"analysis.{name}") * scale for name in ("length", "width", "height")
    )
    load = _positive(p["load_n"], "analysis.load_n")
    modulus = _positive(p["elastic_modulus_mpa"], "analysis.elastic_modulus_mpa")
    poisson = require_number(
        p["poisson_ratio"], path="analysis.poisson_ratio", minimum=0, maximum=0.499
    )
    yield_strength = _positive(p["yield_strength_mpa"], "analysis.yield_strength_mpa")
    area = width * height
    inertia = width * height**3 / 12.0
    maximum_stress = load * length * height / (2.0 * inertia)
    maximum_displacement = load * length**3 / (3.0 * modulus * inertia)
    rows = []
    for index in range(samples):
        x = length * index / (samples - 1)
        moment = load * (length - x)
        rows.append(
            {
                "position_mm": x,
                "stress_mpa": moment * height / (2.0 * inertia),
                "displacement_mm": load * x**2 * (3.0 * length - x) / (6.0 * modulus * inertia),
            }
        )
    return (
        _result(
            method="euler-bernoulli-cantilever-v1",
            material={
                "elastic_modulus_mpa": modulus,
                "poisson_ratio": poisson,
                "yield_strength_mpa": yield_strength,
            },
            boundary_conditions={"fixed_face": "x=0", "tip_force_n": [0.0, -load, 0.0]},
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={"force_balance_relative": 0.0, "method": "closed_form", "passed": True},
            results={
                "applied_force_n": [0.0, -load, 0.0],
                "factor_of_safety": yield_strength / maximum_stress,
                "max_displacement_mm": maximum_displacement,
                "max_von_mises_mpa": maximum_stress,
                "reaction_force_n": [0.0, load, 0.0],
                "section_area_mm2": area,
                "section_inertia_mm4": inertia,
            },
            units={"displacement": "mm", "force": "N", "stress": "MPa"},
        ),
        rows,
        {"x": "position_mm", "y": "stress_mpa"},
    )


def _thermal(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    length_mm = _positive(p["length"], "analysis.length") * scale
    area_mm2 = _positive(p["area"], "analysis.area") * scale**2
    conductivity = _positive(p["conductivity_w_mk"], "analysis.conductivity_w_mk")
    hot = require_number(
        p["hot_temperature_c"], path="analysis.hot_temperature_c", minimum=-273.15, maximum=5000
    )
    cold = require_number(
        p["cold_temperature_c"], path="analysis.cold_temperature_c", minimum=-273.15, maximum=5000
    )
    if hot <= cold:
        raise DomainExecutionError(
            "thermal_gradient", "hot temperature must exceed cold temperature"
        )
    contact = require_number(
        p.get("contact_resistance_k_w", 0), path="analysis.contact_resistance_k_w", minimum=0
    )
    conduction_resistance = (length_mm / 1000.0) / (conductivity * area_mm2 / 1_000_000.0)
    total_resistance = conduction_resistance + contact
    heat_rate = (hot - cold) / total_resistance
    interface_drop = heat_rate * contact
    rows = [
        {
            "position_mm": length_mm * index / (samples - 1),
            "temperature_c": hot
            - interface_drop
            - (hot - cold - interface_drop) * index / (samples - 1),
        }
        for index in range(samples)
    ]
    residual = abs(heat_rate * total_resistance - (hot - cold)) / (hot - cold)
    return (
        _result(
            method="steady-1d-fourier-conduction-v1",
            material={"conductivity_w_mk": conductivity},
            boundary_conditions={"cold_temperature_c": cold, "hot_temperature_c": hot},
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={
                "energy_residual_relative": residual,
                "method": "closed_form",
                "passed": residual <= 1e-12,
            },
            results={
                "heat_rate_w": heat_rate,
                "thermal_resistance_k_w": total_resistance,
                "temperature_drop_c": hot - cold,
            },
            units={"heat_rate": "W", "position": "mm", "temperature": "degC"},
        ),
        rows,
        {"x": "position_mm", "y": "temperature_c"},
    )


def _modal(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    length, width, height = (
        _positive(p[name], f"analysis.{name}") * scale for name in ("length", "width", "height")
    )
    density = _positive(p["density_kg_m3"], "analysis.density_kg_m3")
    modulus = _positive(p["elastic_modulus_mpa"], "analysis.elastic_modulus_mpa") * 1_000_000.0
    mode_count = require_integer(p["mode_count"], path="analysis.mode_count", minimum=1, maximum=4)
    betas = (1.8751040687, 4.694091133, 7.854757438, 10.99554073)
    area_m2 = width * height * 1e-6
    inertia_m4 = width * height**3 / 12.0 * 1e-12
    length_m = length / 1000.0
    frequencies = [
        beta**2
        / (2 * math.pi * length_m**2)
        * math.sqrt(modulus * inertia_m4 / (density * area_m2))
        for beta in betas[:mode_count]
    ]
    rows = []
    beta = betas[0]
    coefficient = (math.cosh(beta) + math.cos(beta)) / (math.sinh(beta) + math.sin(beta))
    for index in range(samples):
        xi = index / (samples - 1)
        amplitude = (
            math.cosh(beta * xi)
            - math.cos(beta * xi)
            - coefficient * (math.sinh(beta * xi) - math.sin(beta * xi))
        )
        rows.append({"position_mm": xi * length, "mode_1_normalized": amplitude / 2.0})
    return (
        _result(
            method="euler-bernoulli-cantilever-eigen-v1",
            material={"density_kg_m3": density, "elastic_modulus_mpa": modulus / 1_000_000.0},
            boundary_conditions={"fixed_face": "x=0", "free_face": "x=L"},
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={"eigen_residual_relative": 0.0, "method": "closed_form", "passed": True},
            results={"frequencies_hz": frequencies, "mode_count": mode_count},
            units={"frequency": "Hz", "position": "mm"},
        ),
        rows,
        {"x": "position_mm", "y": "mode_1_normalized"},
    )


def _fatigue(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    del scale
    alternating = _positive(p["alternating_stress_mpa"], "analysis.alternating_stress_mpa")
    mean = require_number(
        p["mean_stress_mpa"], path="analysis.mean_stress_mpa", minimum=-100_000, maximum=100_000
    )
    endurance = _positive(p["endurance_limit_mpa"], "analysis.endurance_limit_mpa")
    ultimate = _positive(p["ultimate_strength_mpa"], "analysis.ultimate_strength_mpa")
    notch = _positive(p["notch_factor"], "analysis.notch_factor")
    exponent = require_number(
        p.get("basquin_exponent", 0.12), path="analysis.basquin_exponent", minimum=0.01, maximum=1.0
    )
    reference_cycles = _positive(p.get("reference_cycles", 1_000_000), "analysis.reference_cycles")
    denominator = notch * alternating / endurance + mean / ultimate
    if denominator <= 0:
        raise DomainExecutionError(
            "fatigue_loading", "fatigue loading does not define a positive Goodman utilization"
        )
    safety = 1.0 / denominator
    equivalent = notch * alternating / max(1e-12, 1.0 - mean / ultimate)
    cycles = (
        math.inf
        if equivalent <= endurance
        else reference_cycles * (endurance / equivalent) ** (1.0 / exponent)
    )
    if not math.isfinite(cycles):
        cycles = 1e15
    rows = []
    for index in range(samples):
        cycles_i = 10 ** (3 + 6 * index / (samples - 1))
        allowable = endurance * (reference_cycles / cycles_i) ** exponent
        rows.append({"cycles": cycles_i, "allowable_alternating_stress_mpa": allowable})
    return (
        _result(
            method="modified-goodman-basquin-v1",
            material={"endurance_limit_mpa": endurance, "ultimate_strength_mpa": ultimate},
            boundary_conditions={
                "alternating_stress_mpa": alternating,
                "mean_stress_mpa": mean,
                "notch_factor": notch,
            },
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={
                "method": "closed_form",
                "passed": True,
                "relation_residual_relative": 0.0,
            },
            results={
                "equivalent_alternating_stress_mpa": equivalent,
                "estimated_cycles": cycles,
                "goodman_factor_of_safety": safety,
            },
            units={"cycles": "cycle", "stress": "MPa"},
        ),
        rows,
        {"x": "cycles", "y": "allowable_alternating_stress_mpa"},
    )


def _buckling(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    length, width, height = (
        _positive(p[name], f"analysis.{name}") * scale for name in ("length", "width", "height")
    )
    modulus = _positive(p["elastic_modulus_mpa"], "analysis.elastic_modulus_mpa")
    load = _positive(p["load_n"], "analysis.load_n")
    factor = _positive(p.get("effective_length_factor", 1.0), "analysis.effective_length_factor")
    inertia = min(width * height**3, height * width**3) / 12.0
    critical = math.pi**2 * modulus * inertia / (factor * length) ** 2
    rows = [
        {
            "position_mm": length * index / (samples - 1),
            "mode_1_normalized": math.sin(math.pi * index / (samples - 1)),
        }
        for index in range(samples)
    ]
    return (
        _result(
            method="euler-column-buckling-v1",
            material={"elastic_modulus_mpa": modulus},
            boundary_conditions={"effective_length_factor": factor, "compressive_load_n": load},
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={"eigen_residual_relative": 0.0, "method": "closed_form", "passed": True},
            results={
                "critical_load_n": critical,
                "load_factor": critical / load,
                "weak_axis_inertia_mm4": inertia,
            },
            units={"force": "N", "position": "mm"},
        ),
        rows,
        {"x": "position_mm", "y": "mode_1_normalized"},
    )


def _fluid_flow(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    diameter = _positive(p["hydraulic_diameter"], "analysis.hydraulic_diameter") * scale / 1000.0
    length = _positive(p["length"], "analysis.length") * scale / 1000.0
    roughness = _positive(p["roughness"], "analysis.roughness") * scale / 1000.0
    density = _positive(p["density_kg_m3"], "analysis.density_kg_m3")
    viscosity = _positive(p["viscosity_pa_s"], "analysis.viscosity_pa_s")
    flow = _positive(p["volume_flow_m3_s"], "analysis.volume_flow_m3_s")
    area = math.pi * diameter**2 / 4.0
    velocity = flow / area
    reynolds = density * velocity * diameter / viscosity
    if reynolds < 2_300:
        friction = 64.0 / reynolds
        iterations = 0
        residual = 0.0
        regime = "laminar"
    else:
        friction = 0.02
        iterations = 0
        residual = 1.0
        for iterations in range(1, 101):
            next_value = (
                1.0
                / (
                    -2.0
                    * math.log10(
                        roughness / (3.7 * diameter) + 2.51 / (reynolds * math.sqrt(friction))
                    )
                )
                ** 2
            )
            residual = abs(next_value - friction) / friction
            friction = next_value
            if residual <= 1e-10:
                break
        regime = "turbulent"
    pressure_drop = friction * length / diameter * density * velocity**2 / 2.0
    rows = [
        {
            "position_m": length * index / (samples - 1),
            "pressure_drop_pa": pressure_drop * index / (samples - 1),
        }
        for index in range(samples)
    ]
    return (
        _result(
            method="darcy-weisbach-colebrook-v1",
            material={"density_kg_m3": density, "dynamic_viscosity_pa_s": viscosity},
            boundary_conditions={"volume_flow_m3_s": flow, "outlet_gauge_pressure_pa": 0.0},
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={
                "iterations": iterations,
                "method": "colebrook_fixed_point" if iterations else "laminar_closed_form",
                "passed": residual <= 1e-8,
                "relative_residual": residual,
            },
            results={
                "friction_factor": friction,
                "mean_velocity_m_s": velocity,
                "pressure_drop_pa": pressure_drop,
                "reynolds_number": reynolds,
                "regime": regime,
            },
            units={"pressure": "Pa", "velocity": "m/s"},
        ),
        rows,
        {"x": "position_m", "y": "pressure_drop_pa"},
    )


def _drop_impact(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    mass = _positive(p["mass_kg"], "analysis.mass_kg")
    height = _positive(p["drop_height"], "analysis.drop_height") * scale / 1000.0
    stopping = _positive(p["stopping_distance"], "analysis.stopping_distance") * scale / 1000.0
    area = _positive(p["contact_area"], "analysis.contact_area") * scale**2 / 1_000_000.0
    gravity = _positive(p.get("gravity_m_s2", 9.80665), "analysis.gravity_m_s2")
    velocity = math.sqrt(2.0 * gravity * height)
    deceleration = velocity**2 / (2.0 * stopping)
    force = mass * (deceleration + gravity)
    stress = force / area / 1_000_000.0
    duration = velocity / deceleration
    rows = []
    for index in range(samples):
        fraction = index / (samples - 1)
        rows.append(
            {
                "time_s": duration * fraction,
                "deceleration_m_s2": deceleration * math.sin(math.pi * fraction) * math.pi / 2.0,
            }
        )
    return (
        _result(
            method="work-energy-constant-stop-v1",
            material={},
            boundary_conditions={"drop_height_m": height, "stopping_distance_m": stopping},
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={"energy_residual_relative": 0.0, "method": "closed_form", "passed": True},
            results={
                "contact_stress_mpa": stress,
                "impact_force_n": force,
                "impact_velocity_m_s": velocity,
                "peak_deceleration_m_s2": deceleration,
                "stop_duration_s": duration,
            },
            units={"acceleration": "m/s2", "force": "N", "stress": "MPa"},
        ),
        rows,
        {"x": "time_s", "y": "deceleration_m_s2"},
    )


def _geometry_optimization(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    del samples
    length = _positive(p["length"], "analysis.length") * scale
    load = _positive(p["load_n"], "analysis.load_n")
    modulus = _positive(p["elastic_modulus_mpa"], "analysis.elastic_modulus_mpa")
    density = _positive(p["density_kg_m3"], "analysis.density_kg_m3")
    yield_strength = _positive(p["yield_strength_mpa"], "analysis.yield_strength_mpa")
    safety = _positive(p["safety_factor"], "analysis.safety_factor")
    allowable = _positive(p["allowable_deflection"], "analysis.allowable_deflection") * scale
    ranges = {}
    for axis in ("width", "height"):
        minimum = _positive(p[f"{axis}_min"], f"analysis.{axis}_min") * scale
        maximum = _positive(p[f"{axis}_max"], f"analysis.{axis}_max") * scale
        step = _positive(p[f"{axis}_step"], f"analysis.{axis}_step") * scale
        if maximum < minimum:
            raise DomainExecutionError("optimization_bounds", f"{axis} bounds are reversed")
        count = math.floor((maximum - minimum) / step + 1e-9) + 1
        if count > 200:
            raise DomainExecutionError("optimization_grid", "optimization grid is too large")
        ranges[axis] = [minimum + index * step for index in range(count)]
    candidates: list[dict[str, float]] = []
    feasible = []
    for width in ranges["width"]:
        for height in ranges["height"]:
            inertia = width * height**3 / 12.0
            stress = load * length * height / (2.0 * inertia)
            deflection = load * length**3 / (3.0 * modulus * inertia)
            mass = width * height * length * 1e-9 * density
            record = {
                "width_mm": width,
                "height_mm": height,
                "mass_kg": mass,
                "stress_mpa": stress,
                "deflection_mm": deflection,
            }
            candidates.append(record)
            if stress * safety <= yield_strength and deflection <= allowable:
                feasible.append(record)
    if not feasible:
        raise DomainExecutionError(
            "optimization_infeasible", "geometry search found no feasible design"
        )
    best = min(feasible, key=lambda item: (item["mass_kg"], item["height_mm"], item["width_mm"]))
    return (
        _result(
            method="deterministic-exhaustive-section-search-v1",
            material={
                "density_kg_m3": density,
                "elastic_modulus_mpa": modulus,
                "yield_strength_mpa": yield_strength,
            },
            boundary_conditions={
                "allowable_deflection_mm": allowable,
                "load_n": load,
                "safety_factor": safety,
            },
            mesh={
                "element_count": len(candidates),
                "minimum_quality": 1.0,
                "node_count": len(candidates) + 1,
            },
            convergence={
                "candidate_count": len(candidates),
                "feasible_count": len(feasible),
                "method": "exhaustive_grid",
                "passed": True,
            },
            results={"best": best, "global_over_declared_grid": True},
            units={"length": "mm", "mass": "kg", "stress": "MPa"},
        ),
        candidates,
        {"x": "mass_kg", "y": "stress_mpa"},
    )


def _kinematics(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    ground, crank, coupler, rocker = (
        _positive(p[name], f"analysis.{name}") * scale
        for name in ("ground", "crank", "coupler", "rocker")
    )
    start = require_number(
        p["input_start_deg"], path="analysis.input_start_deg", minimum=-36000, maximum=36000
    )
    end = require_number(
        p["input_end_deg"], path="analysis.input_end_deg", minimum=-36000, maximum=36000
    )
    configuration = require_enum(
        p.get("configuration", "open"), {"crossed", "open"}, path="analysis.configuration"
    )
    rows = []
    maximum_residual = 0.0
    for index in range(samples):
        angle = math.radians(start + (end - start) * index / (samples - 1))
        bx, by = crank * math.cos(angle), crank * math.sin(angle)
        dx, dy = ground, 0.0
        distance = math.hypot(dx - bx, dy - by)
        if distance > coupler + rocker or distance < abs(coupler - rocker) or distance <= 1e-12:
            raise DomainExecutionError(
                "kinematic_position", "four-bar cannot close across the requested range"
            )
        a = (coupler**2 - rocker**2 + distance**2) / (2.0 * distance)
        h = math.sqrt(max(0.0, coupler**2 - a**2))
        px, py = bx + a * (dx - bx) / distance, by + a * (dy - by) / distance
        sign = 1.0 if configuration == "open" else -1.0
        cx = px + sign * h * (-(dy - by)) / distance
        cy = py + sign * h * (dx - bx) / distance
        residual = max(
            abs(math.hypot(cx - bx, cy - by) - coupler), abs(math.hypot(cx - dx, cy - dy) - rocker)
        )
        maximum_residual = max(maximum_residual, residual)
        rows.append(
            {
                "input_angle_deg": math.degrees(angle),
                "output_angle_deg": math.degrees(math.atan2(cy, cx - ground)),
                "coupler_angle_deg": math.degrees(math.atan2(cy - by, cx - bx)),
                "closure_residual_mm": residual,
            }
        )
    return (
        _result(
            method="analytic-four-bar-circle-closure-v1",
            material={},
            boundary_conditions={"configuration": configuration, "ground_length_mm": ground},
            mesh={"element_count": samples - 1, "minimum_quality": 1.0, "node_count": samples},
            convergence={
                "closure_residual_mm": maximum_residual,
                "method": "analytic_circle_intersection",
                "passed": maximum_residual <= 1e-8,
            },
            results={
                "input_range_deg": [start, end],
                "maximum_closure_residual_mm": maximum_residual,
                "output_range_deg": [
                    min(item["output_angle_deg"] for item in rows),
                    max(item["output_angle_deg"] for item in rows),
                ],
            },
            units={"angle": "deg", "length": "mm"},
        ),
        rows,
        {"x": "input_angle_deg", "y": "output_angle_deg"},
    )


def _topology_optimization(
    p: Mapping[str, Any], *, samples: int, scale: float
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, str]]:
    del samples, scale
    import numpy as np

    nelx = require_integer(p["nelx"], path="analysis.nelx", minimum=4, maximum=24)
    nely = require_integer(p["nely"], path="analysis.nely", minimum=2, maximum=12)
    volume_fraction = require_number(
        p["volume_fraction"], path="analysis.volume_fraction", minimum=0.1, maximum=0.9
    )
    penalization = require_number(
        p["penalization"], path="analysis.penalization", minimum=1.0, maximum=5.0
    )
    radius = require_number(
        p["filter_radius"], path="analysis.filter_radius", minimum=1.0, maximum=10.0
    )
    max_iterations = require_integer(
        p["max_iterations"], path="analysis.max_iterations", minimum=5, maximum=100
    )
    tolerance = require_number(p["tolerance"], path="analysis.tolerance", minimum=1e-5, maximum=0.2)
    modulus = _positive(p["elastic_modulus_mpa"], "analysis.elastic_modulus_mpa")
    poisson = require_number(
        p["poisson_ratio"], path="analysis.poisson_ratio", minimum=0, maximum=0.49
    )
    load = _positive(p["load_n"], "analysis.load_n")
    ke = _quad_element_stiffness(modulus, poisson)
    node_count = (nelx + 1) * (nely + 1)
    dof_count = 2 * node_count
    force = np.zeros(dof_count)
    force[2 * (nelx * (nely + 1) + nely // 2) + 1] = -load
    fixed = np.array([2 * row + offset for row in range(nely + 1) for offset in (0, 1)], dtype=int)
    free = np.setdiff1d(np.arange(dof_count), fixed)
    elements = []
    for x_index in range(nelx):
        for y_index in range(nely):
            n1 = x_index * (nely + 1) + y_index
            n2 = (x_index + 1) * (nely + 1) + y_index
            elements.append(
                np.array(
                    [
                        2 * n1,
                        2 * n1 + 1,
                        2 * n2,
                        2 * n2 + 1,
                        2 * n2 + 2,
                        2 * n2 + 3,
                        2 * n1 + 2,
                        2 * n1 + 3,
                    ],
                    dtype=int,
                )
            )
    densities = np.full((nelx, nely), volume_fraction)
    change = 1.0
    compliance = 0.0
    iteration = 0
    displacement = np.zeros(dof_count)
    for iteration in range(1, max_iterations + 1):
        stiffness = np.zeros((dof_count, dof_count))
        element_energies = np.zeros((nelx, nely))
        for element_index, edof in enumerate(elements):
            x_index, y_index = divmod(element_index, nely)
            stiffness[np.ix_(edof, edof)] += densities[x_index, y_index] ** penalization * ke
        try:
            displacement[free] = np.linalg.solve(stiffness[np.ix_(free, free)], force[free])
        except np.linalg.LinAlgError as exc:
            raise DomainExecutionError(
                "topology_singular", "topology stiffness matrix is singular"
            ) from exc
        compliance = 0.0
        for element_index, edof in enumerate(elements):
            x_index, y_index = divmod(element_index, nely)
            energy = float(displacement[edof] @ ke @ displacement[edof])
            element_energies[x_index, y_index] = energy
            compliance += densities[x_index, y_index] ** penalization * energy
        sensitivity = -penalization * densities ** (penalization - 1.0) * element_energies
        sensitivity = _sensitivity_filter(densities, sensitivity, radius)
        low, high = 0.0, 100_000.0
        updated = densities.copy()
        for _ in range(80):
            middle = 0.5 * (low + high)
            updated = np.maximum(
                0.001,
                np.maximum(
                    densities - 0.2,
                    np.minimum(
                        1.0,
                        np.minimum(
                            densities + 0.2,
                            densities * np.sqrt(np.maximum(0.0, -sensitivity / max(middle, 1e-30))),
                        ),
                    ),
                ),
            )
            if float(updated.mean()) > volume_fraction:
                low = middle
            else:
                high = middle
            if high - low <= 1e-8:
                break
        change = float(np.max(np.abs(updated - densities)))
        densities = updated
        if change <= tolerance:
            break
    converged = change <= tolerance
    rows = [
        {
            "element_x": float(x_index),
            "element_y": float(y_index),
            "density": float(densities[x_index, y_index]),
        }
        for x_index in range(nelx)
        for y_index in range(nely)
    ]
    return (
        _result(
            method="simp-plane-stress-fem-v1",
            material={"elastic_modulus_mpa": modulus, "poisson_ratio": poisson},
            boundary_conditions={"fixed_edge": "x=0", "point_load_n": [0.0, -load]},
            mesh={"element_count": nelx * nely, "minimum_quality": 1.0, "node_count": node_count},
            convergence={
                "change": change,
                "iterations": iteration,
                "method": "optimality_criteria",
                "passed": converged,
                "tolerance": tolerance,
            },
            results={
                "compliance_n_mm": compliance,
                "maximum_displacement_mm": float(np.max(np.abs(displacement))),
                "mean_density": float(densities.mean()),
                "volume_fraction_target": volume_fraction,
            },
            units={"compliance": "N*mm", "displacement": "mm", "density": "fraction"},
            converged=converged,
        ),
        rows,
        {"x": "element_x", "y": "density"},
    )


def _quad_element_stiffness(modulus: float, poisson: float) -> Any:
    import numpy as np

    k = np.array(
        [
            0.5 - poisson / 6,
            0.125 + poisson / 8,
            -0.25 - poisson / 12,
            -0.125 + 3 * poisson / 8,
            -0.25 + poisson / 12,
            -0.125 - poisson / 8,
            poisson / 6,
            0.125 - 3 * poisson / 8,
        ]
    )
    matrix = np.array(
        [
            [k[0], k[1], k[2], k[3], k[4], k[5], k[6], k[7]],
            [k[1], k[0], k[7], k[6], k[5], k[4], k[3], k[2]],
            [k[2], k[7], k[0], k[5], k[6], k[3], k[4], k[1]],
            [k[3], k[6], k[5], k[0], k[7], k[2], k[1], k[4]],
            [k[4], k[5], k[6], k[7], k[0], k[1], k[2], k[3]],
            [k[5], k[4], k[3], k[2], k[1], k[0], k[7], k[6]],
            [k[6], k[3], k[4], k[1], k[2], k[7], k[0], k[5]],
            [k[7], k[2], k[1], k[4], k[3], k[6], k[5], k[0]],
        ]
    )
    return modulus / (1.0 - poisson**2) * matrix


def _sensitivity_filter(densities: Any, sensitivity: Any, radius: float) -> Any:
    import numpy as np

    nelx, nely = densities.shape
    result = np.zeros_like(sensitivity)
    bound = math.ceil(radius)
    for x_index in range(nelx):
        for y_index in range(nely):
            weighted = 0.0
            weight_sum = 0.0
            for nx in range(max(0, x_index - bound), min(nelx, x_index + bound + 1)):
                for ny in range(max(0, y_index - bound), min(nely, y_index + bound + 1)):
                    weight = max(0.0, radius - math.hypot(x_index - nx, y_index - ny))
                    weighted += weight * densities[nx, ny] * sensitivity[nx, ny]
                    weight_sum += weight
            result[x_index, y_index] = weighted / max(
                densities[x_index, y_index] * weight_sum, 1e-30
            )
    return result


def _result(
    *,
    method: str,
    material: Mapping[str, Any],
    boundary_conditions: Mapping[str, Any],
    mesh: Mapping[str, Any],
    convergence: Mapping[str, Any],
    results: Mapping[str, Any],
    units: Mapping[str, Any],
    converged: bool = True,
) -> dict[str, Any]:
    return {
        "boundary_conditions": dict(boundary_conditions),
        "convergence": dict(convergence),
        "material": dict(material),
        "mesh": dict(mesh),
        "results": dict(results),
        "solver": {
            "converged": converged,
            "exit_code": 0 if converged else 2,
            "method": method,
            "solver_version": "lattice-engineering-analysis.v1",
        },
        "units": dict(units),
    }


def _field_csv(rows: Sequence[Mapping[str, Any]]) -> str:
    if not rows:
        raise DomainExecutionError("analysis_field", "analysis produced no field samples")
    fields = sorted(rows[0])
    if any(set(row) != set(fields) for row in rows):
        raise DomainExecutionError("analysis_field", "field samples have inconsistent columns")
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def _field_svg(rows: Sequence[Mapping[str, Any]], contract: Mapping[str, str]) -> str:
    x_key, y_key = contract["x"], contract["y"]
    points = [(float(row[x_key]), float(row[y_key])) for row in rows]
    xmin, xmax = min(item[0] for item in points), max(item[0] for item in points)
    ymin, ymax = min(item[1] for item in points), max(item[1] for item in points)
    xspan, yspan = max(xmax - xmin, 1e-12), max(ymax - ymin, 1e-12)
    path = " ".join(
        f"{40 + 520 * (x - xmin) / xspan:.3f},{260 - 220 * (y - ymin) / yspan:.3f}"
        for x, y in points
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="300" viewBox="0 0 600 300">\n'
        f'<metadata data-x="{x_key}" data-y="{y_key}" data-sample-count="{len(rows)}"/>\n'
        '<rect x="40" y="40" width="520" height="220" fill="none" stroke="#444"/>\n'
        f'<polyline points="{path}" fill="none" stroke="#1769aa" stroke-width="2"/>\n'
        f'<text x="250" y="290">{x_key}</text><text x="5" y="25">{y_key}</text>\n'
        "</svg>\n"
    )


def _positive(value: Any, path: str) -> float:
    return require_number(value, path=path, minimum=0, strict_minimum=True)
