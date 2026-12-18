"""The assembly record must say how strong its weakest placement was.

`spatial_placement.SpatialPlacement.worst_basis` carries this note:

    `make_assembly.py` has asked for this behind a `hasattr` guard since it began
    recording `placement_basis`, and the guard has always failed, so every retained
    assembly carries `placement_basis: null` -- measured 2026-08-05, null on 10 of 10
    in `bench-fleet-20260803`. The per-placement `basis` was mandatory the whole time;
    only the fold was missing.

The fold now exists, so the guard at `make_assembly.py:782` passes. Nothing pinned that.
`test_a_placement_reports_its_weakest_basis.py` exercises the fold DIRECTLY and passes whether
or not the assembly record ever calls it, which is the same shape as the scheduler defect this
repository has already been bitten by twice: a test that drives the helper cannot see the call
site being cut.

This drives `_verify_assembly` and asserts on the record it returns, so it fails when the
wiring between the two is broken rather than when either end is edited.

Why it matters for the goal. `placement_basis` is the only field that says whether a part's
position was DERIVED from a datum chain, STATED by the request, or ASSUMED by the host. A V8
whose parts are placed on assumed positions cannot honestly claim anything about interference,
and the retained four-stroke engine reported `placement_basis: null` beside
`assembly_verification: verified_wrong` with 33 of 78 pairs sharing solid volume. Null there
meant nobody could tell whether the collisions came from bad placement or bad dimensions.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load():
    if "make_assembly" in sys.modules:
        return sys.modules["make_assembly"]
    spec = importlib.util.spec_from_file_location("make_assembly", _ROOT / "make_assembly.py")
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["make_assembly"] = module
    spec.loader.exec_module(module)
    return module


make_assembly = pytest.importorskip("cadquery") and _load()

from design_planner.spatial_placement import (  # noqa: E402
    PartPlacement,
    SpatialPlacement,
)


def _placement(*bases: str) -> SpatialPlacement:
    """One placement per basis, otherwise identical.

    Field names taken from the real model, not guessed: part_key, part_name,
    translation_mm, datum, rotation, basis, derivation.
    """

    placements = [
        PartPlacement(
            part_key=f"node-{index}",
            part_name=f"Plate {index}",
            translation_mm=(0.0, 0.0, float(index)),
            datum="part_min_corner",
            basis=basis,
            # A `derived` placement is validated to show the arithmetic that produced it.
            # A fixture that fails that validator would be testing the validator, not the
            # fold, so the derived case carries real arithmetic.
            derivation=(
                f"z = {index} mm stacked from the datum of the part below"
                if basis == "derived"
                else f"placement basis {basis}"
            ),
        )
        for index, basis in enumerate(bases)
    ]
    return SpatialPlacement(
        placements=placements,
        initially_installed=[placements[0].part_key],
        assembly_order=[item.part_key for item in placements],
    )


def test_the_fold_reports_the_weakest_not_the_best() -> None:
    """Pins the premise. A best-of fold would let one invented number hide in a total."""

    assert _placement("derived", "derived").worst_basis() == "derived"
    assert _placement("derived", "assumed").worst_basis() == "assumed"
    assert _placement("stated", "assumed", "derived").worst_basis() == "assumed"


_ASSEMBLY = _ROOT / "asm-20260805" / "a-two-plate-stack-a-base-20260805-143802"


def _real_outcomes():
    """Two PartOutcomes over the STEP files a real two-plate assembly produced.

    Real artifacts, not a stub: `_verify_assembly` imports these solids and measures them in
    one frame. A fixture that skipped the geometry would not exercise the path that records
    the basis.
    """

    base = _ASSEMBLY / "base-plate" / "base-plate.step"
    cover = _ASSEMBLY / "cover-plate" / "cover-plate.step"
    if not base.exists() or not cover.exists():
        pytest.skip(f"retained two-plate assembly is absent at {_ASSEMBLY}")
    return [
        make_assembly.PartOutcome(
            key="node-0",
            name="Base plate",
            brief="a base plate 80 x 60 x 10 mm",
            ok=True,
            step_path=str(base),
            bbox_mm=(80.0, 60.0, 10.0),
            bbox_min_mm=(0.0, 0.0, 0.0),
            geometry_verified=True,
        ),
        make_assembly.PartOutcome(
            key="node-1",
            name="Cover plate",
            brief="a cover plate 80 x 60 x 6 mm",
            ok=True,
            step_path=str(cover),
            bbox_mm=(80.0, 60.0, 6.0),
            bbox_min_mm=(0.0, 0.0, 0.0),
            geometry_verified=True,
        ),
    ]


def test_the_record_the_assembly_emits_carries_the_basis(monkeypatch) -> None:
    """THE WIRING. This is what a helper-only test cannot see.

    `_verify_assembly` is driven with a placement whose weakest basis is known, over the STEP
    files of a real assembly, and the record it returns must carry that value rather than None.
    """

    monkeypatch.setattr(
        make_assembly, "place_parts", lambda *a, **k: _placement("derived", "assumed")
    )
    record = make_assembly._verify_assembly(
        "a two-plate stack", _real_outcomes(), [], model=object()
    )

    assert "placement_basis" in record, (
        "the assembly record omits placement_basis entirely, so a reader cannot tell whether "
        "the parts were placed on derived, stated or invented positions"
    )
    assert record["placement_basis"] == "assumed", (
        "the assembly record reports "
        f"{record.get('placement_basis')!r} rather than the weakest basis of its placements. "
        "This is the field that was null on 10 of 10 retained assemblies because the fold was "
        "requested behind a hasattr guard that always failed"
    )


def test_an_all_derived_placement_is_reported_as_derived(monkeypatch) -> None:
    """The good case must be distinguishable from the bad one, or the field says nothing."""

    monkeypatch.setattr(
        make_assembly, "place_parts", lambda *a, **k: _placement("derived", "derived")
    )
    record = make_assembly._verify_assembly(
        "a two-plate stack", _real_outcomes(), [], model=object()
    )
    assert record["placement_basis"] == "derived"
