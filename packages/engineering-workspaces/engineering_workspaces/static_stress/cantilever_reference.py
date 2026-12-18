"""Independent analytical cantilever oracle used only by verification tests."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CantileverReference:
    tip_displacement_mm: float
    root_bending_stress_mpa: float
    reaction_force_n: float
    reaction_moment_n_mm: float
    factor_of_safety: float | None


def rectangular_cantilever_reference(
    *,
    length_mm: float,
    width_mm: float,
    height_mm: float,
    elastic_modulus_mpa: float,
    end_load_n: float,
    yield_strength_mpa: float | None = None,
) -> CantileverReference:
    """Euler-Bernoulli endpoint solution; never used as an FEA solver fallback."""

    values = (length_mm, width_mm, height_mm, elastic_modulus_mpa, end_load_n)
    if any(value <= 0.0 for value in values):
        raise ValueError("cantilever dimensions, stiffness, and load must be positive")
    if yield_strength_mpa is not None and yield_strength_mpa <= 0.0:
        raise ValueError("yield strength must be positive when supplied")
    second_moment_mm4 = width_mm * height_mm**3 / 12.0
    tip = end_load_n * length_mm**3 / (3.0 * elastic_modulus_mpa * second_moment_mm4)
    stress = end_load_n * length_mm * (height_mm / 2.0) / second_moment_mm4
    return CantileverReference(
        tip_displacement_mm=tip,
        root_bending_stress_mpa=stress,
        reaction_force_n=end_load_n,
        reaction_moment_n_mm=end_load_n * length_mm,
        factor_of_safety=(None if yield_strength_mpa is None else yield_strength_mpa / stress),
    )
