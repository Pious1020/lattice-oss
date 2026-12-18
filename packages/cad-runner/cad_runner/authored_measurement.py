"""Admit an authored measurement, then let it read one verified artifact.

The three pieces this joins already existed separately. `measurement_program`
executes an authored program behind an information barrier and returns a number.
`measurement_calibration` runs a program against shapes whose answers are known
without running it. Neither one called the other, so an authored program could
reach a real artifact without ever having reproduced a known answer -- and a
program that returns a constant is indistinguishable from one that measures, right
up until it is believed.

Calibration is therefore the admission gate, and it runs BEFORE the artifact is
opened. A program that cannot reproduce known answers never sees the part. That
ordering is the whole point: it means a refusal can never be mistaken for a
measurement of zero, and it means the failing cases are available to name in the
refusal.

Refusal is a first-class outcome here, not an error path. An obligation with no
calibration suite has no known answer to be held against, so the honest result is
to refuse and say which suite was missing -- never to measure it anyway.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .measurement_calibration import calibrate
from .measurement_program import MeasurementProgramError, run_program


@dataclass(frozen=True)
class AuthoredMeasurement:
    """One number, the program that produced it, and the bytes it was taken from.

    The artifact digest travels with the value because a number that cannot be
    tied to specific bytes cannot be re-derived, and a claim nobody can re-derive
    is not evidence.

    What this is NOT is proof. Unanimity over a finite suite says the program
    agreed on every case that was drawn; it says nothing about behaviour outside
    them, and for any suite there are indefinitely many programs that agree on
    the drawn cases and diverge on unrepresented topology, near degeneracies, or
    production solids that do not resemble the generator. Randomising the
    specimens defeats memorisation. It does not convert sampling into proof.

    `evidence_status` therefore states what was actually established, so a caller
    has to decide rather than inherit authority from the fact that a number came
    back at all.
    """

    measurement_name: str
    value: float
    artifact_sha256: str
    program_sha256: str
    calibration_suite: str
    calibration_cases_run: int
    calibration_seed: int

    @property
    def evidence_status(self) -> str:
        return "calibration_passed"

    @property
    def authorises_publication(self) -> bool:
        """Never, on this evidence alone.

        Two questions remain open that calibration does not touch. Whether the
        program measures the characteristic and feature the requirement actually
        names is a separate question from whether it computes something
        correctly -- a program admitted against one suite and bound to a
        different obligation passes admission and means nothing. And a sampled
        agreement is not the mechanically checked semantics a published claim is
        supposed to rest on.
        """

        return False


class AuthoredMeasurementRefused(RuntimeError):
    """The program was not admitted, or the artifact was not the declared one."""

    def __init__(self, reason: str, *, failures: tuple[str, ...] = ()) -> None:
        super().__init__(reason)
        self.failures = failures


def measure_with_authored_program(
    *,
    measurement_name: str,
    program: str,
    calibration_suite: str,
    step_path: Path,
    step_sha256: str,
) -> AuthoredMeasurement:
    """Calibrate the program, then run it against the artifact it declares.

    Raises `AuthoredMeasurementRefused` with the exact reason whenever the program
    cannot be trusted or the artifact is not the one whose bytes were declared.
    """

    calibration = calibrate(
        measurement_name,
        lambda solids: run_program(program, solids),
        suite=calibration_suite,
    )
    if not calibration.trustworthy:
        raise AuthoredMeasurementRefused(
            f"authored measurement {measurement_name!r} was not admitted against "
            f"calibration suite {calibration_suite!r}",
            failures=calibration.failures,
        )

    # Only now is the artifact opened. Hashing before parsing means a value can
    # never be produced from bytes other than the ones the caller declared.
    try:
        data = step_path.read_bytes()
    except OSError as exc:
        raise AuthoredMeasurementRefused(
            f"artifact for {measurement_name!r} could not be read: {exc}"
        ) from exc
    digest = hashlib.sha256(data).hexdigest()
    if digest != step_sha256:
        raise AuthoredMeasurementRefused(
            f"artifact for {measurement_name!r} does not match its declared hash"
        )

    import cadquery as cq

    shape = cq.importers.importStep(str(step_path))
    solids = list(shape.solids().vals())
    try:
        value = run_program(program, solids)
    except MeasurementProgramError as exc:
        raise AuthoredMeasurementRefused(
            f"authored measurement {measurement_name!r} failed on the artifact: {exc}"
        ) from exc

    return AuthoredMeasurement(
        measurement_name=measurement_name,
        value=value,
        artifact_sha256=digest,
        program_sha256=hashlib.sha256(program.encode("utf-8")).hexdigest(),
        calibration_suite=calibration_suite,
        calibration_cases_run=calibration.cases_run,
        calibration_seed=calibration.seed,
    )
