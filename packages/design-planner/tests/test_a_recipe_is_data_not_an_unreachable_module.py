"""A corpus recipe is read by path. Counting it as an unreachable module is noise.

Measured 2026-08-06. `b29612aa4` added seven authored exemplar recipes to teach the CAD
author operations the normalized corpus never demonstrates, and the unreachable-module
ratchet went 548 -> 555. Seven files, seven modules. The ratchet fired correctly by its own
rule and on the wrong thing.

WHY IT IS THE WRONG THING. `scripts/unreachable_modules.py` exists to find "beautiful,
tested, unused machinery" -- code with no live caller. A recipe has no caller by
construction: `select_few_shot_recipes` finds them with `rglob` and reads their text, and
importing one would EXECUTE it, which is the opposite of what the corpus is for. Every one
of the 178 normalized recipes is already sitting in the 548 baseline for the same reason, so
185 of the modules that ratchet is guarding are data files that can never become reachable.

That is not a technicality. A ratchet whose count is one-third noise cannot be lowered by
the work it exists to motivate, and raising it by 7 to admit the exemplars would have taught
exactly the wrong lesson -- the file says so itself: "raising it means a module was added
that nothing can reach, and that is what fails here."

So the corpus comes out of the walk and both ratchets are re-measured against what is left.
The guard gets stronger: it now counts only files that could have had a caller.
"""

from __future__ import annotations

import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))

from unreachable_modules import analyse  # noqa: E402

CORPUS = REPO / "packages/recipe-library/recipe_library/corpus"


def test_the_corpus_is_not_walked_as_source():
    """The exemplars and the normalized tree are both data."""

    _, _, unreachable = analyse(include_scripts=True)

    corpus_modules = [name for name in unreachable if ".corpus." in name]
    assert not corpus_modules, (
        f"{len(corpus_modules)} corpus recipes counted as unreachable modules, "
        f"first: {corpus_modules[:3]}"
    )


def test_the_corpus_files_really_are_python_on_disk():
    """The guard against fixing this by deleting the evidence.

    If the recipes stopped being .py files the test above would pass for a reason that has
    nothing to do with the exclusion.
    """

    recipes = list(CORPUS.rglob("*.py"))

    assert len(recipes) > 100, f"only {len(recipes)} recipe sources found under {CORPUS}"
    assert any("exemplars" in str(path) for path in recipes)


def test_real_package_code_is_still_walked():
    """The exclusion must be the corpus and nothing else.

    `recipe_library` itself is live code with live callers, and excluding a whole package
    to silence its data directory would blind the ratchet to the package.
    """

    reachable, _, _ = analyse(include_scripts=True)

    assert "recipe_library.selection" in reachable or any(
        name.startswith("recipe_library.") for name in reachable
    ), "no recipe_library module survived the exclusion"
