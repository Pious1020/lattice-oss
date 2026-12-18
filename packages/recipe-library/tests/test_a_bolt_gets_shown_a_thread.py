"""A bolt brief is shown three "hex fasteners" that are two smooth cylinders.

Measured 2026-08-06, after the owner opened the delivered parts and said the fasteners have
no threads. They do not, and no fastener this system has ever built does:

    28 fastener- and thread-related authored sources across every Geneva run
    using makeHelix or sweep: 0

Those are the only two ways to cut a thread. The system's own vision check had already said
it -- "The shank is a smooth cylinder lacking the required screw threads" -- and the reason
is the worked examples. `select_few_shot_recipes` on a real bolt brief returns:

    ['rcp-cq-warehouse-fastener-hex-m10',
     'rcp-cq-warehouse-fastener-hex-m12',
     'rcp-cq-warehouse-fastener-hex-m16']

and each of those, in full, is:

    shank = cq.Workplane("XY").circle(shank_diameter / 2.0).extrude(length)
    head = cq.Workplane("XY").workplane(offset=length).circle(head_diameter / 2.0).extrude(head_height)
    return shank.union(head)

Two stacked cylinders. Named "hex" and drawn with a circle. The model copies its example
exactly, so it builds exactly that -- a smooth shank and a round head.

THIS IS THE SAME DEFECT AS THE MORNING, ONE LEVEL IN. The corpus normalizer emits geometry
from about ten hardcoded templates and never reads upstream geometry, so every recipe in a
family renders as the same primitive regardless of what it is called. Freeing the API
changed nothing, and freeing the description changed nothing HERE, because the example a
bolt sees still shows a cylinder.

An authored exemplar is the fix that already worked for loft, revolve, sweep and polygon:
`corpus/exemplars/` sits beside the normalized tree, `select_few_shot_recipes` reads both,
and a recipe with accurate tags becomes reachable the day it lands.
"""

from __future__ import annotations

import pathlib
import re

from generation_loop.prompting import select_few_shot_recipes

BOLT = (
    "Hex head bolt, M6 x 1.0 thread, 25 mm threaded shank length, 10 mm across flats, "
    "washer face; material: steel; machined; overall 10 x 10 x 30 mm."
)


class _Brief:
    title = "Generated engineering CAD part"
    category = "generated_cad"

    def __init__(self, description: str) -> None:
        self.description = description


def _sources_for(description: str) -> str:
    return "\n".join(source for _name, source in select_few_shot_recipes(_Brief(description)))


def test_a_bolt_is_shown_how_a_thread_is_cut():
    """The defect: three examples named 'hex fastener', all two smooth cylinders."""

    sources = _sources_for(BOLT)

    assert re.search(r"makeHelix|\.sweep\(", sources), (
        "a bolt brief is given no example that cuts a thread; picked: "
        + ", ".join(name for name, _ in select_few_shot_recipes(_Brief(BOLT)))
    )


def test_a_bolt_is_shown_actual_flats():
    """'Hex' drawn with `circle` is why every bolt came out round."""

    assert ".polygon(" in _sources_for(BOLT)


def test_the_thread_exemplar_is_policy_validated():
    """An exemplar the runner refuses teaches nothing and costs a part."""

    from cad_runner.source_policy import validate_source

    path = (
        pathlib.Path(__file__).resolve().parents[1]
        / "recipe_library/corpus/exemplars/rcp-lattice-threaded-hex-fastener.py"
    )
    assert path.is_file(), "the threaded fastener exemplar does not exist"

    validate_source(path.read_text(), policy="untrusted_recipe")


def test_the_exemplar_does_not_teach_a_wall_the_rules_refuse():
    """An exemplar copied faithfully must not produce a part the process rules kill.

    Measured 2026-08-06 on the third bolt run. With the thread finally building, it failed
    for a new reason entirely:

        design intent design-intent-cnc-min-wall: CNC wall measured 0.5 mm;
        expected at least 1 mm

    and burned all three deterministic repair attempts on it. That 0.5 mm is not the thread
    -- checking the authored source before blaming the thread, it is
    `washer_face_height = float(params.get("washer_face_height_mm", 0.5))`. The rule is
    right: a 0.5 mm flange is genuinely too thin to machine.

    The author learned it here. This exemplar extruded its washer face 0.8 mm, under the
    same 1 mm baseline, so the one example a bolt is shown demonstrated a feature the
    system's own manufacturing rules refuse. The model copies the example closely, which is
    the whole reason the exemplar works at all, and that cuts both ways.

    A first attempt at this guard scanned the source for `.extrude(<literal>)` and found
    none, because every extrusion here takes a variable. It asserted it had found something
    before judging it, so it failed loudly instead of passing vacuously. Measuring the built
    solid is what the rule itself does, so this measures the built solid.
    """

    path = (
        pathlib.Path(__file__).resolve().parents[1]
        / "recipe_library/corpus/exemplars/rcp-lattice-threaded-hex-fastener.py"
    )
    namespace: dict[str, object] = {}
    exec(compile(path.read_text(), str(path), "exec"), namespace)
    solid = namespace["build"]({}).val()

    # The washer face is the disc under the head. Its height is the gap between the
    # z of the lowest horizontal face above z=0 and z=0 itself.
    horizontal_z = sorted(
        {
            round(face.Center().z, 6)
            for face in solid.Faces()
            if face.geomType() == "PLANE"
            and abs(abs(face.normalAt().z) - 1.0) < 1e-6
            and face.Center().z > 1e-6
        }
    )

    assert horizontal_z, "no horizontal face above z=0; the guard would pass vacuously"
    assert horizontal_z[0] >= 1.0, horizontal_z[:3]


def test_a_part_that_is_not_a_fastener_is_unaffected():
    """Selection is by tags. A plate must not start being shown threads."""

    sources = _sources_for(
        "flat rectangular mounting plate with four clearance holes; overall 80 x 60 x 6 mm."
    )

    assert "makeHelix" not in sources
