# Permissive seed recipe corpus

This directory contains a reproducible seed corpus derived only from pinned,
redistributable CadQuery ecosystem sources.  Vendored Python is inert input:
the build never imports or executes it.

`raw/<source>/PROVENANCE.json` pins the upstream URL, exact commit, SPDX
license, retrieval date, license-file digest, and every vendored script digest.
The source order is `cq_warehouse`, `cadquery-contrib`, `cadquery-core`,
`cq_gears`, then `build123d`.  The final two sources are included only because
their pinned checkout LICENSE files were verified as Apache-2.0.

`normalizer.py` uses bounded source-specific adapters.  Each adapter first
parses the raw file and asserts a known upstream marker.  It then emits exactly
one `build(params)` function, lifts every exposed numeric input to `params.get`
with a matching default and conservative bound schema, strips all display and
export behavior by construction, and calls
`cad_runner.source_policy.validate_source(..., policy="untrusted_recipe")`.

`normalized/` contains policy-admitted source and metadata.  The metadata is
also convertible to the existing canonical `RecipeRecord` and
`SQLiteRecipeRepository` pipeline.  Those records deliberately enter with
`admission_status="quarantined"`: static policy admission does not bypass the
feature flag, strong containment, split verifier, or measured-proof gates.

`quarantine/` contains a reason JSON file for every selected upstream example
that has no clean bounded translation.  `BUILD_REPORT.json` reports recipe
yield and raw-file coverage, so there are no silent drops.

Rebuild from already-vendored input:

```bash
uv run python -m recipe_library.corpus.normalizer
```

Run the scoped gate:

```bash
uv run pytest -q packages/recipe-library/recipe_library/corpus/tests
```
