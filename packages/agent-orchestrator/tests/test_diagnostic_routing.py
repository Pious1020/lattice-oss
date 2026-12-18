"""A repair must be sent at the defect that actually occurred."""

from agent_orchestrator.generated_cad import _diagnostic_class_for_failure
from engineering_workspaces.repair import route_diagnostic


def _prompt(message: str) -> str | None:
    kind = route_diagnostic(_diagnostic_class_for_failure(message))
    return None if kind is None else kind.value


def test_a_design_intent_rule_is_repaired_as_a_manufacturing_rule():
    """The failure that burned every repair attempt on a real bench part.

    Measured 2026-07-31: "design intent design-intent-cnc-min-wall: CNC wall
    measured 0.0753 mm; expected at least 1 mm" matched NOTHING in the prose table
    -- the rule id says `min-wall`, the pattern said "minimum wall" -- so it fell
    through to RUNTIME_EXCEPTION and the author was told to fix KERNEL TOPOLOGY for
    a wall-thickness violation. The measured wall came back byte-identical on all
    three attempts, because nothing ever told the author what was wrong.
    """

    message = (
        "design intent design-intent-cnc-min-wall: CNC wall measured "
        "0.07538942268184504 mm; expected at least 1 mm"
    )
    assert _diagnostic_class_for_failure(message).value == "manufacturing_rule_failure"
    assert _prompt(message) == "manufacturing"


def test_prose_collisions_no_longer_decide_the_repair():
    """Rule prose contains words the table reserves. The id decides, not the prose."""

    # "mate" inside "MATErial"; "envelope" as a real word in a manufacturing rule.
    for message in (
        "design intent design-intent-fdm-min-ligament: MATErial ligaments are too thin",
        "design intent design-intent-fdm-overhang: walls must be self-supporting envelope",
    ):
        assert _prompt(message) == "manufacturing"


def test_an_unclosed_mesh_is_a_topology_defect_not_an_assembly_one():
    """"...lack an opposite mate" sent a non-manifold solid to the assembly prompt."""

    message = "STL watertight verification failed: STL mesh is not closed: 32 edges lack an opposite mate"
    assert _diagnostic_class_for_failure(message).value == "invalid_solid"
    assert _prompt(message) == "cad_kernel_topology"


# The EMITTED form of a failed dimensional assertion. Note the trailing tolerance:
# `generation_loop.engine` always appends it, and an earlier version of this file
# tested a truncated variant copied from another test's fixture, which is not a shape
# production ever produces.
_REAL_DIMENSIONAL = (
    "bbox_size_z_mm measured 86.225; expected at_most 70.0 with tolerance 0.1"
)
_REAL_RULE = (
    "design intent design-intent-cnc-min-wall: CNC wall measured "
    "0.9999999999999927 mm; expected at least 1 mm"
)


def test_a_failed_dimensional_assertion_reaches_the_dimensional_prompt():
    assert _diagnostic_class_for_failure(_REAL_DIMENSIONAL).value == "dimensional_failure"
    assert _prompt(_REAL_DIMENSIONAL) == "dimensional"


def test_a_mixed_failure_is_repaired_on_the_convergent_signal():
    """A part can miss its envelope AND a wall rule. Which prompt wins matters.

    `_deterministic_repair_prompt_kind` joins every failure reason into one string,
    so ordering inside the structured table decides a mixed case. Measured across
    464 retained run records, classifying these as manufacturing traded a real
    16 mm bounding-box miss -- which has populated `assertion_failures` and a delta
    the author can actually close -- for a wall missing by 7e-15 mm, which no repair
    prompt can converge on. The dimensional entry is ordered first for this case.
    """

    joined = f"{_REAL_DIMENSIONAL} {_REAL_RULE}"
    assert _diagnostic_class_for_failure(joined).value == "dimensional_failure"
    assert _prompt(joined) == "dimensional"
    # ...while a rule failure ON ITS OWN still reaches the manufacturing prompt.
    assert _prompt(_REAL_RULE) == "manufacturing"


def test_deliberate_stem_patterns_still_match():
    """Word-boundary matching was rejected because it breaks these.

    "mass propert" is a stem covering both "property" and "properties", and
    "modulenotfound" has to keep matching "ModuleNotFoundError". Measured against
    the real rule set, word boundaries fixed 1 of 16 collisions and broke these.
    """

    assert _diagnostic_class_for_failure("mass property check failed").value == (
        "mass_property_failure"
    )
    assert _diagnostic_class_for_failure("mass properties disagree").value == (
        "mass_property_failure"
    )
    assert _diagnostic_class_for_failure("ModuleNotFoundError: no module named x").value == (
        "import_error"
    )
