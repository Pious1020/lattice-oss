"""The scopes the kernel MINTS and the scopes the validator TRUSTS must agree.

`cad_runner.step_measurements` runs inside containment. Its dependency list is minimal on
purpose, and the sandbox has no `design_state`: importing the shared vocabulary there fails
at runtime with

    ModuleNotFoundError: No module named 'design_state'   (containment_backend darwin-sandbox)

measured 2026-08-05 when exactly that import was tried. So the one-constant-two-readers fix
that works everywhere else in this repository is not available across this boundary, and the
strings have to be written twice.

Two copies of one fact drift -- that is this repository's most-found bug, and adding the X
and Y prismatic scopes on 2026-08-05 immediately produced an instance: `validator.checks`
held its own set and silently scored a complete measurement on those axes as not globally
covered.

Since the copies cannot be merged, the agreement is pinned here instead. This test process is
NOT contained, so it can import both sides and compare them. If someone mints a new scope in
the kernel and does not classify it, this fails and names it.
"""

from __future__ import annotations

import re

import pytest

from design_state.wall_scopes import EXACT_GLOBAL_WALL_SCOPES

cad_runner_step_measurements = pytest.importorskip("cad_runner.step_measurements")

# Scopes the kernel emits that are partial by construction. Listing them explicitly rather
# than inferring from the name means a new one must be classified deliberately.
_KNOWN_PARTIAL_SCOPES = frozenset(
    {
        "incomplete_automatic_face_centers",
        "incomplete_configured_sampling",
        "incomplete_thickness_exceeded_envelope",
        "configured_critical_zones",
        "missing_configured_solid_coverage",
        # An aggregate over a multi-solid part. Not exact-global on its own: each member
        # summary carries its own scope and is checked against the shared set.
        "all_solid_set_members",
    }
)


def _minted_scopes() -> set[str]:
    """Every wall scope string the kernel can assign, read from its own source."""

    import inspect

    source = inspect.getsource(cad_runner_step_measurements)
    # The kernel assigns scopes as `wall_scope = "..."` or carries them in its rotation
    # table, so collect both shapes rather than only the assignments.
    assigned = set(re.findall(r'wall_scope\s*=\s*"([a-z_]+)"', source))
    tabled = set(re.findall(r'"(complete_axis_aligned_[a-z_]+)"', source))
    conditional = set(re.findall(r'"(incomplete_[a-z_]+)"', source))
    # A scope assigned through a NAMED CONSTANT is still minted. The kernel writes
    # one out rather than importing it, because `design_state` is not importable
    # inside the containment boundary, and reading only literal assignments made
    # such a scope look orphaned when it is emitted on every exact-cylinder part.
    named = set(re.findall(r'_WALL_SCOPE_[A-Z_]+\s*=\s*"([a-z_]+)"', source))
    return assigned | tabled | conditional | named


def test_every_minted_scope_is_classified_on_the_other_side():
    minted = _minted_scopes()
    assert minted, "found no wall scope strings in the kernel; the reader is broken"
    unclassified = minted - EXACT_GLOBAL_WALL_SCOPES - _KNOWN_PARTIAL_SCOPES
    assert not unclassified, (
        f"the kernel mints {sorted(unclassified)} but neither EXACT_GLOBAL_WALL_SCOPES nor "
        "the known-partial set classifies them. A scope the validator does not recognise is "
        "silently treated as incomplete coverage."
    )


def test_every_trusted_scope_is_actually_minted():
    """The other direction. A scope the validator trusts that nothing produces is a claim
    about nothing, and would hide a renamed scope rather than surface it."""

    minted = _minted_scopes()
    orphaned = EXACT_GLOBAL_WALL_SCOPES - minted
    assert not orphaned, (
        f"EXACT_GLOBAL_WALL_SCOPES trusts {sorted(orphaned)}, which the kernel never emits"
    )


def test_the_three_prismatic_axes_are_all_trusted_equally():
    """The completeness argument is axis-free, so trusting one axis and not another would
    make a part's measurability depend on how it sits in the assembly frame."""

    for axis in ("x", "y", "z"):
        scope = f"complete_axis_aligned_{axis}_prismatic_boundary_pairs"
        assert scope in EXACT_GLOBAL_WALL_SCOPES, f"the {axis} axis is not trusted"


def test_a_partial_scope_is_never_trusted():
    assert not (_KNOWN_PARTIAL_SCOPES & EXACT_GLOBAL_WALL_SCOPES)
