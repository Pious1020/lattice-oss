"""The worked-example pool must demonstrate shape-making, not only a box.

WHY THIS EXISTS

`select_few_shot_recipes` hands the CAD author three worked examples on every
authoring call, headed as policy-conformant recipes to conform to. Measured
2026-08-06, the pool it draws from demonstrates only `box`, `circle`, `extrude`,
`union`, `translate`, `rotate`, `hole` and `cut`.

MEASURED, normalized tree (`recipe_library/corpus/normalized/`):

    178 recipe `.py` files, 178 `.json` sidecars.
    A scan of all 178 for
        loft|revolve|sweep|shell|fillet|chamfer|polarArray|makeHelix
        |polyline|spline|mirror|twistExtrude|polygon
    finds ZERO occurrences. Every shape-making operation is absent.

MEASURED, upstream raw tree (`recipe_library/corpus/raw/`):

    50 vendored `.py` files, 25 of which carry rich operations. Ten of those
    normalize cleanly under `recipe_library.ingest.normalize_source_code` with
    their operations still intact:

        Ex018_Making_Lofts (loft)
        Ex022_Revolution (revolve)
        Ex025_Swept_Helix (makeHelix + polyline + sweep)
        Ex017_Shelling_to_Create_Thin_Features (shell)
        Ex010_Defining_an_Edge_with_a_Spline (spline)
        Ex008_Polygon_Creation (polygon)
        Ex009_Polylines (polyline + mirror)
        Ex020_Rounding_Corners_with_Fillets (fillet)
        Ex003_Pillow_Block_With_Counterbored_Holes (fillet)
        Parametric_Enclosure (fillet + shell)

    The operations are not lost upstream. `recipe_library/corpus/normalizer.py`
    renders every normalized recipe from one of ten hardcoded string templates
    (`_render`, normalizer.py:580-705) and never reads the upstream geometry, so
    Ex018 (a loft), Ex022 (a revolve) and Ex025 (a swept helix) all emit the same
    body:

        cq.Workplane("XY").circle(outer/2).circle(inner/2).extrude(height)

WHY THE GAP MATTERS

Three of these reach the model on every call. A V8 block came out box-plus-hole
at 0.76 fill, a valve spring came out a plain rod, and a cylinder head came out a
twelve-triangle box, while 306 CadQuery methods sat permitted by
`cad_runner.source_policy` and unused. An example that contradicts the brief is
worse than no example.

WHICH TREE THIS SCANS, AND WHY IT IS NOT ONLY `normalized/`

`corpus/tests/test_corpus.py` requires the normalized tree to rebuild byte-for-byte
from vendored upstream input with licence and provenance intact
(test_corpus.py:179-201), and `build_corpus` deletes and regenerates the tree on
every run (normalizer.py:866-867). A hand-authored recipe therefore cannot live in
`normalized/` and should not. That fence is right.

`select_few_shot_recipes` already reads a second directory for exactly this reason
(prompting.py:450: `sorted(corpus.rglob("*.json")) + sorted(exemplars.glob("*.json"))`).
This test scans the union the selector can actually reach, because that union is
what reaches the CAD author. An operation demonstrated in neither tree cannot be
selected under any brief.

STATUS AT WRITING: loft, revolve, sweep, fillet, polygon and polyline are reachable
via `corpus/exemplars/`. `shell` and `spline` are reachable from nowhere.
"""

from __future__ import annotations

import re
from pathlib import Path

import recipe_library

CORPUS_ROOT = Path(recipe_library.__file__).resolve().parent / "corpus"

# The eight operations a part author needs to make anything that is not a box:
# a cavity, a curve, a round, a solid of revolution, a swept profile.
REQUIRED_OPERATIONS = (
    "loft",
    "revolve",
    "sweep",
    "shell",
    "fillet",
    "spline",
    "polygon",
    "polyline",
)


def _selectable_recipes() -> tuple[Path, ...]:
    """Every recipe the few-shot selector can reach: sidecar plus source.

    `select_few_shot_recipes` scores `*.json` sidecars and then reads the sibling
    `.py`, so a `.py` with no sidecar is unreachable and does not count.
    """

    sidecars = sorted((CORPUS_ROOT / "normalized").rglob("*.json"))
    sidecars += sorted((CORPUS_ROOT / "exemplars").glob("*.json"))
    return tuple(
        source for source in (path.with_suffix(".py") for path in sidecars)
        if source.is_file()
    )


def _demonstrations() -> dict[str, tuple[str, ...]]:
    """Map each required operation to the recipe file names that demonstrate it."""

    recipes = _selectable_recipes()
    assert recipes, f"no selectable recipes found under {CORPUS_ROOT}"

    found: dict[str, list[str]] = {name: [] for name in REQUIRED_OPERATIONS}
    for source in recipes:
        text = source.read_text(encoding="utf-8")
        for operation in REQUIRED_OPERATIONS:
            # Match a call, not a comment or a capability tag: `.loft(` or
            # `makeLoft(`. A recipe that merely mentions the word teaches nothing.
            if re.search(rf"\.\w*{operation}\w*\s*\(", text, re.IGNORECASE):
                found[operation].append(source.name)
    return {name: tuple(names) for name, names in found.items()}


def test_the_worked_example_pool_demonstrates_every_shape_making_operation() -> None:
    """Each of the eight operations must be demonstrated by at least one recipe.

    Without this, no brief can ever be shown how to make the shape it asks for --
    the selector cannot hand over an example that does not exist.
    """

    demonstrations = _demonstrations()
    missing = sorted(name for name, files in demonstrations.items() if not files)

    assert not missing, (
        f"{len(missing)} of {len(REQUIRED_OPERATIONS)} shape-making operations are "
        f"demonstrated by no recipe the selector can reach: {missing}. "
        f"Scanned {len(_selectable_recipes())} recipes under {CORPUS_ROOT}. "
        "Land an operation-preserving recipe for each into corpus/exemplars/."
    )
