"""Shared closed parameter contracts for every engineering analysis kind."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AnalysisParameterContract:
    """Exact field admission shared by the descriptor and runtime."""

    required: tuple[str, ...]
    optional: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if tuple(sorted(set(self.required))) != self.required:
            raise ValueError("analysis required parameters must be unique and sorted")
        if tuple(sorted(set(self.optional))) != self.optional:
            raise ValueError("analysis optional parameters must be unique and sorted")
        if set(self.required) & set(self.optional):
            raise ValueError("analysis required and optional parameters must be disjoint")


ANALYSIS_PARAMETER_CONTRACTS = {
    "buckling": AnalysisParameterContract(
        required=("elastic_modulus_mpa", "height", "length", "load_n", "width"),
        optional=("effective_length_factor",),
    ),
    "drop_impact": AnalysisParameterContract(
        required=("contact_area", "drop_height", "mass_kg", "stopping_distance"),
        optional=("gravity_m_s2",),
    ),
    "fatigue": AnalysisParameterContract(
        required=(
            "alternating_stress_mpa",
            "endurance_limit_mpa",
            "mean_stress_mpa",
            "notch_factor",
            "ultimate_strength_mpa",
        ),
        optional=("basquin_exponent", "reference_cycles"),
    ),
    "fluid_flow": AnalysisParameterContract(
        required=(
            "density_kg_m3",
            "hydraulic_diameter",
            "length",
            "roughness",
            "viscosity_pa_s",
            "volume_flow_m3_s",
        ),
    ),
    "geometry_optimization": AnalysisParameterContract(
        required=(
            "allowable_deflection",
            "density_kg_m3",
            "elastic_modulus_mpa",
            "height_max",
            "height_min",
            "height_step",
            "length",
            "load_n",
            "safety_factor",
            "width_max",
            "width_min",
            "width_step",
            "yield_strength_mpa",
        ),
    ),
    "kinematics": AnalysisParameterContract(
        required=("coupler", "crank", "ground", "input_end_deg", "input_start_deg", "rocker"),
        optional=("configuration",),
    ),
    "modal": AnalysisParameterContract(
        required=(
            "density_kg_m3",
            "elastic_modulus_mpa",
            "height",
            "length",
            "mode_count",
            "width",
        ),
    ),
    "static_stress": AnalysisParameterContract(
        required=(
            "elastic_modulus_mpa",
            "height",
            "length",
            "load_n",
            "poisson_ratio",
            "width",
            "yield_strength_mpa",
        ),
    ),
    "thermal": AnalysisParameterContract(
        required=(
            "area",
            "cold_temperature_c",
            "conductivity_w_mk",
            "hot_temperature_c",
            "length",
        ),
        optional=("contact_resistance_k_w",),
    ),
    "topology_optimization": AnalysisParameterContract(
        required=(
            "elastic_modulus_mpa",
            "filter_radius",
            "load_n",
            "max_iterations",
            "nelx",
            "nely",
            "penalization",
            "poisson_ratio",
            "tolerance",
            "volume_fraction",
        ),
    ),
}

ANALYSIS_KINDS = tuple(ANALYSIS_PARAMETER_CONTRACTS)


__all__ = ["ANALYSIS_KINDS", "ANALYSIS_PARAMETER_CONTRACTS", "AnalysisParameterContract"]
