"""License-pinned, statically admitted seed recipes.

The corpus builder never imports or executes vendored source.  It translates
known upstream constructs into the narrow ``untrusted_recipe`` grammar and
stores the resulting canonical records in quarantine until the normal runtime
admission gate has measured split-verifier evidence.
"""

# Keep package import inert.  In particular, this avoids pre-importing the
# builder when it is invoked with ``python -m recipe_library.corpus.normalizer``.
__all__: list[str] = []
