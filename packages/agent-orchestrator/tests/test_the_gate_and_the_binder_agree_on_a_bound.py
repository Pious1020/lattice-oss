"""The publication gate and the typed binder must settle a bound identically.

Both hold a measured number against a stated bound. If they disagree, a part passes one
layer and fails the other, and which verdict a run gets depends on which layer looked --
`test_the_gate_and_the_typed_binder_agree_on_availability` already pins the same property
for availability, for the same reason.

They disagree today, on instrument noise. `bind_requirement` allows
`stated +/- _KERNEL_NOISE_MM` and documents at length why that is not a design tolerance:

    A bound is a design intent; this is the resolution of the instrument reading the
    other side of the comparison. A measured value comes out of a BREP kernel and never
    lands exactly on a derived envelope. Measured on the retained turbine run, rotor
    blade: `oriented_size_max_mm` = 59.0000002 against a stated maximum of 59, an excess
    of 2.0e-07 mm. Geometry verified, render passed, publication refused. Three of nine
    comparison refusals across all retained runs have that shape.

`_nominated_measurement_verdicts` compares bare. Measured live 2026-08-05 in
`bench-variance-20260805/run3`, a fresh run of a fixed quadcopter configuration:
`frame-standoff-set` carries `oriented_size_max_mm = 100.00000020000002`, and the run
refused a part with the sentence "measured 40 against a maximum of 40" -- a message that
reads as a tautology precisely because the excess is below its own display precision.

One nanometre is four orders of magnitude below the finest tolerance any process here can
name, so it cannot launder a design miss: the cases below check that 0.95 against a stated
1.0 is still refused by both, and so is a micron.
"""

from __future__ import annotations

import pytest

from design_planner.typed_requirements import _KERNEL_NOISE_MM, bind_requirement
from design_planner.typed_requirements import TypedRequirement

from agent_orchestrator.generated_cad import GeneratedCadExecutor


class _Record:
    def __init__(self, rid, wording, threshold, mandatory=True):
        self.id = rid
        self.original_wording = wording
        self.acceptance_threshold = threshold
        self.mandatory = mandatory
        self.verification_method = "typed requirement measurement"


class _Spec:
    def __init__(self, requirements):
        self.requirements = requirements


class _State:
    def __init__(self, requirements):
        self.spec = _Spec(requirements)


def _gate_credits(measurement, path, comparison, unit, stated, measured) -> bool:
    threshold = {
        "kind": "feature_dimension",
        "measurement": measurement,
        "path": path,
        "unit": unit,
        "value": stated,
        "comparison": comparison,
    }
    proven, _failures, _inapplicable = GeneratedCadExecutor._nominated_measurement_verdicts(
        _State([_Record("r-1", "a stated bound", threshold)]),
        measured_facts={"scalar_measurements": {path.split(".", 1)[1]: measured}},
        verification_report=None,
    )
    return "r-1" in proven


def _binder_credits(measurement, path, comparison, unit, stated, measured) -> bool:
    requirement = TypedRequirement.model_validate(
        {
            "requirement_id": "r-1",
            "source_text": "a stated bound",
            "kind": "feature_dimension",
            "measurement": measurement,
            "axis": None,
            "value": stated,
            "comparison": comparison,
            "rationale": "a bound on a measured scalar",
        }
    )
    facts = {"scalar_measurements": {path.split(".", 1)[1]: measured}}
    return bind_requirement(requirement, facts).verdict == "verified_correct"


_OSM = ("oriented_size_max", "scalar_measurements.oriented_size_max_mm", "mm")
_WALL = ("minimum_wall_thickness", "scalar_measurements.minimum_wall_thickness_mm", "mm")

# (label, catalogue entry, comparison, stated, measured, credited)
_CASES = [
    # The live case. 2.0e-07 mm over a stated maximum is the kernel landing on the
    # envelope, not the part being too big.
    ("kernel noise over a maximum", _OSM, "at_most", 100.0, 100.00000020000002, True),
    ("the retained turbine blade", _OSM, "at_most", 59.0, 59.0000002, True),
    ("exactly on the maximum", _OSM, "at_most", 100.0, 100.0, True),
    # A real miss stays a miss. One nanometre of allowance cannot hide a design error.
    ("half a millimetre over", _OSM, "at_most", 100.0, 100.5, False),
    ("a micron over", _OSM, "at_most", 100.0, 100.001, False),
    # The same, in the other direction, where a permissive answer is the dangerous one.
    ("kernel noise under a minimum", _WALL, "at_least", 1.0, 0.9999998, True),
    ("exactly on the minimum", _WALL, "at_least", 1.0, 1.0, True),
    ("comfortably over the minimum", _WALL, "at_least", 1.0, 35.0, True),
    ("0.95 against a stated 1.0", _WALL, "at_least", 1.0, 0.95, False),
    ("a micron under", _WALL, "at_least", 1.0, 0.999, False),
]


@pytest.mark.parametrize(
    "label,entry,comparison,stated,measured,credited",
    [(c[0], c[1], c[2], c[3], c[4], c[5]) for c in _CASES],
)
def test_the_gate_and_the_binder_reach_the_same_verdict(
    label, entry, comparison, stated, measured, credited
):
    measurement, path, unit = entry
    gate = _gate_credits(measurement, path, comparison, unit, stated, measured)
    binder = _binder_credits(measurement, path, comparison, unit, stated, measured)
    assert gate == binder, (
        f"{label}: gate credited={gate} but binder credited={binder}; a part would pass "
        "one layer and fail the other"
    )
    assert gate is credited, label


def test_the_allowance_is_the_binder_constant_and_not_a_second_copy():
    """Whatever the gate allows must move when the binder's constant moves.

    A number copied into the gate would be a second copy of one fact, which is the defect
    class this repository has found most often. So the boundary is probed rather than the
    constant asserted: a value one nanometre inside the allowance is credited and a value
    ten times the allowance outside it is not.
    """

    just_inside = 100.0 + _KERNEL_NOISE_MM / 2.0
    well_outside = 100.0 + _KERNEL_NOISE_MM * 10.0
    measurement, path, unit = _OSM
    assert _gate_credits(measurement, path, "at_most", unit, 100.0, just_inside)
    assert not _gate_credits(measurement, path, "at_most", unit, 100.0, well_outside)
