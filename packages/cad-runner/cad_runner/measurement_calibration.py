"""Prove a model-authored measurement is RIGHT before trusting it on a real part.

A measurement that is subtly wrong is the most dangerous object in this system. A
missing measurement blocks and says so. A wrong one publishes a part against a number
nobody can reproduce, and every requirement it touches inherits the error silently.

So a new measurement is held against shapes whose answer is fixed by ARITHMETIC
before it is allowed near an artifact. A golden file would only prove the program is
consistent with its own last run; arithmetic proves it agrees with reality.

The fixtures below are deliberately primitive -- box, cylinder, sphere, plate with a
bore. Their volumes, areas and diameters are closed-form, so a disagreement is
unambiguously the program's fault and never the fixture's.
"""

from __future__ import annotations

import math
import random
import secrets
from dataclasses import dataclass
from typing import Any, Callable

# Relative agreement required between a program's answer and the closed-form value.
# Tight enough that a wrong formula fails; loose enough to absorb tessellation and
# floating-point noise in the kernel's own constructors.
CALIBRATION_RELATIVE_TOLERANCE = 1e-6


@dataclass(frozen=True, slots=True)
class CalibrationCase:
    """One shape whose answer is known without running the program."""

    name: str
    build: Callable[[], Any]
    expected: float
    # Why this number is what it is. Recorded so a reader can check the arithmetic
    # rather than trusting that someone once did.
    derivation: str


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    measurement_name: str
    passed: bool
    failures: tuple[str, ...]
    cases_run: int
    # Which specimens this verdict was reached against. The parameters are drawn per
    # run, so a failure is only reproducible if the seed travels with it.
    seed: int = 0

    @property
    def trustworthy(self) -> bool:
        """A program is trusted only if EVERY case agreed.

        Not a majority. A measurement that is right about a box and wrong about a
        cylinder is not partially correct -- it is a program whose behaviour nobody
        can predict on the next shape.
        """

        return self.passed and self.cases_run > 0


def _span(rng: random.Random, low: float, high: float) -> float:
    """One specimen dimension, drawn per run and rounded so derivations stay readable.

    Drawn rather than fixed because a constant in source is a constant an authored
    instrument can recognise. A program that identifies a specimen by its bounding box
    and returns that specimen's known answer measures nothing and would otherwise pass
    every case. The host still knows the answer -- it still chose the number -- but the
    instrument has never seen it.
    """

    return round(rng.uniform(low, high), 3)


def _box(x: float, y: float, z: float) -> Callable[[], Any]:
    def build() -> Any:
        import cadquery as cq

        return cq.Workplane("XY").box(x, y, z).val()

    return build


def _cylinder(radius: float, height: float) -> Callable[[], Any]:
    def build() -> Any:
        import cadquery as cq

        return cq.Workplane("XY").circle(radius).extrude(height).val()

    return build


def _sphere(radius: float) -> Callable[[], Any]:
    def build() -> Any:
        import cadquery as cq

        return cq.Workplane("XY").sphere(radius).val()

    return build


def _bored_plate(x: float, y: float, z: float, bore: float) -> Callable[[], Any]:
    def build() -> Any:
        import cadquery as cq

        return cq.Workplane("XY").box(x, y, z).faces(">Z").hole(bore).val()

    return build


def volume_cases(rng: random.Random) -> tuple[CalibrationCase, ...]:
    bx, by, bz = (_span(rng, 30.0, 90.0) for _ in range(3))
    cr, ch = _span(rng, 8.0, 20.0), _span(rng, 30.0, 70.0)
    sr = _span(rng, 10.0, 22.0)
    px, py, pz = _span(rng, 60.0, 100.0), _span(rng, 40.0, 80.0), _span(rng, 8.0, 16.0)
    bore = _span(rng, 10.0, 24.0)
    return (
        CalibrationCase(
            f"box-{bx}x{by}x{bz}", _box(bx, by, bz), bx * by * bz, f"{bx} * {by} * {bz}"
        ),
        CalibrationCase(
            f"cylinder-r{cr}-h{ch}",
            _cylinder(cr, ch),
            math.pi * cr * cr * ch,
            f"pi * r^2 * h with r={cr}, h={ch}",
        ),
        CalibrationCase(
            f"sphere-r{sr}",
            _sphere(sr),
            4.0 / 3.0 * math.pi * sr**3,
            f"4/3 * pi * r^3 with r={sr}",
        ),
        CalibrationCase(
            f"plate-{px}x{py}x{pz}-bore{bore}",
            _bored_plate(px, py, pz, bore),
            px * py * pz - math.pi * (bore / 2.0) ** 2 * pz,
            f"{px}*{py}*{pz} minus the bore pi * ({bore}/2)^2 * {pz}",
        ),
    )


def surface_area_cases(rng: random.Random) -> tuple[CalibrationCase, ...]:
    bx, by, bz = (_span(rng, 30.0, 90.0) for _ in range(3))
    cr, ch = _span(rng, 8.0, 20.0), _span(rng, 30.0, 70.0)
    sr = _span(rng, 10.0, 22.0)
    return (
        CalibrationCase(
            f"box-{bx}x{by}x{bz}",
            _box(bx, by, bz),
            2.0 * (bx * by + by * bz + bx * bz),
            f"2(ab + bc + ac) with a={bx}, b={by}, c={bz}",
        ),
        CalibrationCase(
            f"cylinder-r{cr}-h{ch}",
            _cylinder(cr, ch),
            2.0 * math.pi * cr * (cr + ch),
            f"2*pi*r*(r + h) with r={cr}, h={ch}",
        ),
        CalibrationCase(
            f"sphere-r{sr}",
            _sphere(sr),
            4.0 * math.pi * sr * sr,
            f"4 * pi * r^2 with r={sr}",
        ),
    )


# Closed-form suites keyed by what the measurement claims to compute. A model-authored
# measurement declares which one applies to it; declaring none means it cannot be
# calibrated and therefore cannot be trusted.
def total_edge_length_cases(rng: random.Random) -> tuple[CalibrationCase, ...]:
    """A metric the fixed catalogue does not carry, admitted the same way as the rest.

    The catalogue counts edges; it does not measure them. Total edge length is therefore
    a genuinely new quantity, and it is here to prove that a new measurement earns trust
    by arithmetic rather than by being added to a list.

    Every expected value below is closed form and was checked against the kernel before
    it was written down, not after. The three shapes are chosen to disagree with each
    other: a program that sums only straight edges is exactly right about the box and
    wrong about the cylinder, and a program that returns the edge COUNT is wrong about
    all three.
    """

    bx, by, bz = (_span(rng, 30.0, 90.0) for _ in range(3))
    cr, ch = _span(rng, 8.0, 20.0), _span(rng, 20.0, 40.0)
    px, py, pz = _span(rng, 60.0, 100.0), _span(rng, 40.0, 80.0), _span(rng, 8.0, 16.0)
    bore = _span(rng, 10.0, 24.0)
    return (
        CalibrationCase(
            f"box-{bx}x{by}x{bz}",
            _box(bx, by, bz),
            4.0 * (bx + by + bz),
            f"12 straight edges, four of each length: 4 * ({bx} + {by} + {bz})",
        ),
        CalibrationCase(
            f"cylinder-r{cr}-h{ch}",
            _cylinder(cr, ch),
            2.0 * 2.0 * math.pi * cr + ch,
            f"two circular edges plus one seam: 2 * 2*pi*{cr} + {ch}",
        ),
        CalibrationCase(
            f"bored-plate-{px}x{py}x{pz}-bore{bore}",
            _bored_plate(px, py, pz, bore),
            4.0 * (px + py + pz) + 2.0 * 2.0 * math.pi * (bore / 2.0) + pz,
            f"plate edges 4 * ({px} + {py} + {pz}), plus the bore's two circles "
            f"2 * 2*pi*({bore}/2), plus its seam {pz}",
        ),
    )


CALIBRATION_SUITES: dict[str, Callable[[random.Random], tuple[CalibrationCase, ...]]] = {
    "volume_mm3": volume_cases,
    "surface_area_mm2": surface_area_cases,
    "total_edge_length_mm": total_edge_length_cases,
}


def calibrate(
    measurement_name: str,
    run: Callable[[list[Any]], float],
    *,
    suite: str,
    relative_tolerance: float = CALIBRATION_RELATIVE_TOLERANCE,
    seed: int | None = None,
) -> CalibrationResult:
    """Run *run* against every case in *suite* and report whether all agreed.

    `run` receives the solids exactly as the contained program does, so calibration
    exercises the same entry point production will use. A suite name with no cases is
    an error rather than a vacuous pass: zero cases must never read as "calibrated".
    """

    builder = CALIBRATION_SUITES.get(suite)
    if builder is None:
        return CalibrationResult(
            measurement_name=measurement_name,
            passed=False,
            failures=(
                f"no calibration suite named {suite!r}; a measurement that cannot be "
                "held against a known answer cannot be trusted",
            ),
            cases_run=0,
            seed=0,
        )
    # A fresh seed per call, so no specimen a program could have been written against
    # is ever reused. The seed is returned with the verdict, which is the only reason a
    # drawn specimen stays as reproducible as a fixed one.
    drawn_seed = secrets.randbits(64) if seed is None else int(seed)
    cases = builder(random.Random(drawn_seed))
    if not cases:
        return CalibrationResult(
            measurement_name=measurement_name,
            passed=False,
            failures=(f"calibration suite {suite!r} contains no cases",),
            cases_run=0,
            seed=drawn_seed,
        )
    failures: list[str] = []
    for case in cases:
        try:
            actual = run([case.build()])
        except Exception as exc:  # noqa: BLE001 - a program that raises is not trusted
            failures.append(f"{case.name}: raised {type(exc).__name__}: {exc}")
            continue
        if not isinstance(actual, (int, float)) or isinstance(actual, bool):
            failures.append(f"{case.name}: returned a non-number")
            continue
        if not math.isclose(
            float(actual), case.expected, rel_tol=relative_tolerance, abs_tol=0.0
        ):
            failures.append(
                f"{case.name}: measured {float(actual):.6g}, expected "
                f"{case.expected:.6g} ({case.derivation})"
            )
    return CalibrationResult(
        measurement_name=measurement_name,
        passed=not failures,
        failures=tuple(failures),
        cases_run=len(cases),
        seed=drawn_seed,
    )
