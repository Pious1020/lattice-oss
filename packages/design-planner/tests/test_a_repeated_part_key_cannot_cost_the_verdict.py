"""One repeated part key destroys the whole assembly verdict. Measured, not theorised.

Run 10 of the unseen Geneva indexer, after the plan was finally told every part needs a
joint:

    parts_without_declared_interface: 0 of 17     (was 11 of 20)
    declared part pairs:             14           (was 7)
    assembly_verification: not_attempted
      InvalidInterferencePair: pairs[10] repeats or self-pairs an exact body

The planning fix worked completely and the verdict was lost anyway. Reading the record:

    part records: 19, distinct keys: 17
    DUPLICATE KEYS: ['base-mounting-socket-head-cap-screws']

Three pieces share one key. `itertools.combinations(keys, 2)` over a list containing a key
twice yields that key against ITSELF, the runner's `frozenset((body_a, body_b))` collapses to
one element, and it correctly refuses -- "self-pairs an exact body" is exactly what it was
handed. Nineteen parts built and measured, no verdict, over one repeated string.

WHY THE RUNNER IS RIGHT TO REFUSE and the fix belongs here. A body cannot intersect itself,
and a runner that accepted the pair would report a meaningless overlap. The caller is what
must not construct it.

A DUPLICATE KEY IS ALSO A REAL DEFECT IN ITS OWN RIGHT, not just a crash to route around.
Two pieces sharing a key are indistinguishable everywhere downstream: they cannot hold
separate poses, cannot be told apart in an interference record, and cannot be mated
independently. Deduplicating silently would hide that, so the count is reported the same way
`parts_without_declared_interface` is -- the run says what it could not distinguish.
"""

from __future__ import annotations

import make_assembly


def test_a_repeated_key_is_not_paired_with_itself():
    """The defect: one repeated key cost 19 built parts their verdict."""

    unique, repeated = make_assembly._distinct_part_keys(
        ["shaft", "hub", "screw", "screw", "screw"]
    )

    assert unique == ["shaft", "hub", "screw"]
    assert repeated == ["screw"]


def test_the_original_order_is_kept():
    """Pair order feeds a durable record; reordering it makes two runs incomparable."""

    unique, _repeated = make_assembly._distinct_part_keys(["zeta", "alpha", "zeta", "mu"])

    assert unique == ["zeta", "alpha", "mu"]


def test_a_clean_list_reports_nothing_repeated():
    """The common case must add no noise to the verdict."""

    unique, repeated = make_assembly._distinct_part_keys(["shaft", "hub"])

    assert unique == ["shaft", "hub"]
    assert repeated == []


def test_every_repeated_key_is_named_once():
    """Three copies of one key is one defect, not two."""

    _unique, repeated = make_assembly._distinct_part_keys(["a", "a", "a", "b", "b"])

    assert repeated == ["a", "b"]


def test_an_empty_list_is_not_an_error():
    """This runs while assembling a verdict; raising would cost the record it protects."""

    assert make_assembly._distinct_part_keys([]) == ([], [])
