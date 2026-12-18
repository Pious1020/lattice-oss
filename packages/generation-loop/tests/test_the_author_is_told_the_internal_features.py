"""The features a part is MEASURED against must reach the author that builds it.

Measured 2026-08-06 on the 311-piece V8. `assembly.json` carries 311 feature records --
the cylinder block's are

    cylinder bore count   hole_count             equals  8   "4 cylinders * 2 banks = 8"
    cylinder bore size    largest_hole_diameter  equals  96

-- and the prompt that authored that block contains none of it. Searched verbatim:
`hole_count` ABSENT, `largest_hole_diameter` ABSENT, `cylinder bore` ABSENT,
`design_context` ABSENT. The brief the author received had exactly ten keys:

    assertions, brief_id, category, description, fasteners,
    parameters, process, process_evidence, process_source, title

So the block was told "hollow block, 450 x 420 x 380 mm", then measured against eight
96 mm bores it was never told about.

THE CHANNEL EXISTS AND FEEDS THE OTHER PATH. `_host_design_context` in generated_cad reads
the same structured provenance the verifier reads, deliberately so the two cannot drift,
and its docstring says it is "the internal dimensions the author must build, in the
author's own terms". Its one caller puts it in `host_input["host_design_context"]` for the
model-authored PROJECT path. The recipe path -- the one that authored all 30 designs of
that run -- builds its prompt from `PartBrief.spec_dict()` and never sees it.

This is the repository's own named failure mode, printed in CLAUDE.md: beautiful, tested
machinery whose live caller is not the one that matters.

NOT THROUGH `description`. The brief is the claim source and every clause in it becomes a
mandatory requirement, so writing the features there would create a second copy of a fact
that already exists as a requirement, and the two would drift. A separate key carries them
as construction input, not as a claim.
"""

from __future__ import annotations

import pytest

from generation_loop import models
from generation_loop.models import PartBrief

BORES = (
    {
        "comparison": "equals",
        "measurement": "hole_count",
        "name": "cylinder bore count",
        "unit": "count",
        "value": 8.0,
    },
    {
        "comparison": "equals",
        "measurement": "largest_hole_diameter",
        "name": "cylinder bore size",
        "unit": "mm",
        "value": 96.0,
    },
)


def _brief(**extra) -> PartBrief:
    return PartBrief(
        brief_id="generated-abc123",
        title="Generated engineering CAD part",
        category="generated_cad",
        description="hollow block; material: aluminium; machined; overall 450 x 420 x 380 mm.",
        parameters={"overall_x_mm": 450.0},
        assertions=(),
        allow_no_assertions=True,
        **extra,
    )


def test_the_features_reach_the_authors_brief():
    """The defect: 8 bores measured, 0 briefed."""

    spec = _brief(internal_features=BORES).spec_dict()

    assert "internal_features" in spec, (
        "the author's brief carries no internal features; it is told an envelope and "
        "measured against bores it was never given"
    )
    assert spec["internal_features"][0]["measurement"] == "hole_count"
    assert spec["internal_features"][0]["value"] == 8.0


def test_a_part_with_no_features_carries_no_key():
    """Silence for a plain shaft, and content addressing depends on it.

    `brief_hash` digests `spec_dict`, so an always-present key would change the hash of
    every part that has nothing internal.
    """

    assert "internal_features" not in _brief().spec_dict()


def test_the_description_is_not_touched():
    """The claim source stays exactly as it was.

    Every clause of `description` becomes a mandatory requirement. A feature written
    there would be a second copy of a fact that is already a requirement.
    """

    spec = _brief(internal_features=BORES).spec_dict()

    assert spec["description"].endswith("overall 450 x 420 x 380 mm.")
    assert "hole_count" not in spec["description"]
    assert "96" not in spec["description"]


def test_the_features_are_bounded():
    """A 64-bolt flange must not put 64 records in every prompt and every hash.

    The bound is deliberately NOT the allocator's cap. Two copies of one number that must
    agree is the bug this repository has found nine times; this one is about how long a
    prompt may get, and a real allocation arrives well under it. Read from the module so
    the two cannot drift the moment either moves.
    """

    many = tuple(dict(BORES[0], name=f"feature {i}") for i in range(200))

    spec = _brief(internal_features=many).spec_dict()

    assert 0 < len(spec["internal_features"]) <= models._MAX_BRIEFED_FEATURES
    assert len(spec["internal_features"]) < len(many), "nothing was bounded at all"


@pytest.mark.parametrize(
    "bad",
    [
        "not a sequence",
        ({"measurement": "hole_count"},),
        ({"value": 8.0},),
        ({"measurement": "hole_count", "value": float("nan")},),
        (None,),
    ],
)
def test_a_malformed_feature_never_blocks_authoring(bad):
    """This runs on the authoring path, where raising loses the whole part."""

    spec = _brief(internal_features=bad).spec_dict()

    assert spec["description"]
    assert "internal_features" not in spec or all(
        isinstance(item, dict) for item in spec["internal_features"]
    )
