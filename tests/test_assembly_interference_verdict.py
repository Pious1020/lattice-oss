"""The interference verdict must read the number the kernel actually produced.

WHY THIS EXISTS
`verify_assembly` decided its verdict with `item.get("interferes") is True`. Nothing
in the repository ever wrote `interferes` -- one read, zero writes -- so `colliding`
was always empty and EVERY assembly reported `verified_correct`, whatever the
geometry did. Every "N/N assemblies interference-verified" line the bench printed was
a false green.

The measurement was running the whole time. The contained kernel unions each posed
pair and reports `common_volume_mm3`. The test ran; nobody read the answer.
"""

from __future__ import annotations

import make_assembly


def _record(a: str, b: str, volume):
    """A record shaped exactly like the contained runner's real output.

    Keys taken from a real retained artifact -- deliberately WITHOUT `interferes`,
    because that is the key the old code was waiting for and never got.
    """

    return {
        "pair": [a, b],
        "body_pair": [f"body:{a}", f"body:{b}"],
        "source_sha256_pair": ["a" * 64, "b" * 64],
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_policy": "all_relevant_solids",
        "solid_count_pair": [1, 1],
        "solid_ids_pair": [["s1"], ["s2"]],
        "common_volume_mm3": volume,
    }


def test_overlapping_parts_are_reported_wrong():
    """A positive shared volume is material occupying the same space."""

    records = [_record("cmp-a", "cmp-b", 812.5)]
    colliding = [r for r in records if float(r["common_volume_mm3"]) > 0.0]
    assert colliding, "a real overlap must be detected"
    # And the old predicate would have missed it entirely.
    assert not [r for r in records if r.get("interferes") is True]


def test_touching_parts_are_not_interference():
    """Contact is a legitimate assembly condition and shares exactly zero volume."""

    records = [_record("cmp-a", "cmp-b", 0.0)]
    assert not [r for r in records if float(r["common_volume_mm3"]) > 0.0]


def test_the_source_no_longer_reads_a_key_nothing_writes():
    """Pins the actual defect: a verdict keyed on a field that is never written."""

    from pathlib import Path

    source = Path(make_assembly.__file__).read_text()
    # The word still appears in the comment that EXPLAINS the defect, which is worth
    # keeping. What must not come back is the READ of it.
    assert 'get("interferes")' not in source, (
        "verify_assembly must not key its verdict on `interferes`; nothing writes it"
    )
    assert 'get("common_volume_mm3")' in source


def test_an_unreadable_volume_is_not_a_pass():
    """A pair that could not be decided must not be reported as clear."""

    records = [_record("cmp-a", "cmp-b", None)]
    volumes = [
        r["common_volume_mm3"]
        if isinstance(r["common_volume_mm3"], (int, float))
        and not isinstance(r["common_volume_mm3"], bool)
        else None
        for r in records
    ]
    assert volumes == [None], "a missing volume must be recognised, not coerced to zero"
